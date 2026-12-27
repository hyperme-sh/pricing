"""Mocked publication never contacts Docker, GitHub or a registry."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import resolve_pricing_digest as resolve

SHA = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64
IMMUTABLE = 'ghcr.io/hyperme-sh/hypermesh-pricing:v0.1.1'
CANDIDATE = 'hypermesh-pricing:candidate'


@pytest.mark.parametrize('message', [
    'ERROR: ghcr.io/hyperme-sh/hypermesh-pricing:sha-abc: not found',
    'manifest unknown',
    'no such manifest: ghcr.io/hyperme-sh/hypermesh-pricing:sha-abc',
])
def test_registry_tag_missing(message):
    assert resolve.registry_tag_missing(message)


def test_transient_registry_errors_are_not_missing():
    assert not resolve.registry_tag_missing('authentication required')
    assert not resolve.registry_tag_missing('503 Service Unavailable')


def test_parse_config_digest_from_raw_manifest():
    raw = json.dumps({'config': {'digest': DIGEST, 'mediaType': 'application/vnd.oci.descriptor.v1+json'}})
    assert resolve.parse_config_digest_from_raw_manifest(raw) == DIGEST


def test_parse_config_digest_from_raw_manifest_rejects_missing_config():
    with pytest.raises(ValueError, match='no config'):
        resolve.parse_config_digest_from_raw_manifest('{}')


def test_inspect_local_config_digest_uses_image_inspect():
    calls = []

    def run(args):
        calls.append(args)
        return DIGEST + '\n'

    assert resolve.inspect_local_config_digest(CANDIDATE, run) == DIGEST
    assert calls == [['docker', 'image', 'inspect', CANDIDATE, '--format', '{{.Id}}']]


def test_optional_remote_config_digest_reads_raw_manifest(monkeypatch):
    raw = json.dumps({'config': {'digest': DIGEST}})

    def imagetools(args, **kwargs):
        assert args == ['docker', 'buildx', 'imagetools', 'inspect', '--raw', IMMUTABLE]
        return subprocess.CompletedProcess(args, 0, stdout=raw)

    monkeypatch.setattr(subprocess, 'run', imagetools)
    assert resolve.optional_remote_config_digest(IMMUTABLE) == DIGEST


def test_optional_remote_config_digest_absent_tag(monkeypatch):
    def imagetools(args, **kwargs):
        return subprocess.CompletedProcess(
            args, 1, stdout='', stderr=f'ERROR: {IMMUTABLE}: not found\n'
        )

    monkeypatch.setattr(subprocess, 'run', imagetools)
    assert resolve.optional_remote_config_digest(IMMUTABLE) is None


def test_workflows_label_before_testing_without_rebuilding():
    root = Path(__file__).resolve().parents[1]
    for name in ('ci.yml', 'publish-azure-runtime-image.yml'):
        source = (root / '.github/workflows' / name).read_text()
        assert 'SOURCE_REVISION: ${{ github.sha }}' in source
        assert source.count('docker build ') == 1
        assert '--label "org.opencontainers.image.revision=$SOURCE_REVISION"' in source
        assert source.index('docker build ') < source.index('run: bash scripts/smoke-image.sh')
