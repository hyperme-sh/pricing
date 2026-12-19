"""Mocked publication never contacts Docker, GitHub or a registry."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import publish_image as publisher
import resolve_pricing_digest as resolve

SHA = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64
IMMUTABLE = publisher.IMAGE + ':sha-' + SHA
LATEST = publisher.IMAGE + ':latest'


def fixture(fail_source=False, stale=False, immutable_digest=None):
    calls = []

    def command(args):
        calls.append(args)
        if args[:3] == ['docker', 'image', 'inspect']:
            return SHA + '\n'
        if args[:2] == ['gh', 'api']:
            return ('c'*40 if stale else SHA) + '\n'
        if args[:2] == ['docker', 'push']:
            if fail_source:
                raise subprocess.CalledProcessError(1, args)
            return 'digest: ' + DIGEST + ' size: 123\n'
        return ''

    def inspect_optional(target):
        calls.append(['optional', target])
        if immutable_digest is None:
            return None
        if target == IMMUTABLE:
            return immutable_digest
        return DIGEST

    return calls, command, inspect_optional


def imagetools_runner(calls, immutable_digest=None):
    def inspect_command(args, **kwargs):
        assert args[:4] == ['docker', 'buildx', 'imagetools', 'inspect']
        ref = args[-1]
        calls.append(['inspect', ref])
        if ref.endswith(':sha-' + SHA) and immutable_digest is None:
            return subprocess.CompletedProcess(
                args, 1, stdout='', stderr=f'ERROR: {ref}: not found\n'
            )
        if ref == publisher.CANDIDATE or ref.endswith(':sha-' + SHA) or ref.endswith(':latest') or ':v' in ref:
            return subprocess.CompletedProcess(args, 0, stdout='Digest: ' + DIGEST + '\n')
        return subprocess.CompletedProcess(args, 1, stdout='', stderr='manifest unknown\n')

    return inspect_command


def test_main_verifies_source_before_advancing_latest(monkeypatch):
    calls, command, optional = fixture()
    runner = imagetools_runner(calls)
    monkeypatch.setattr(subprocess, 'run', runner)
    assert publisher.publish(
        'refs/heads/main', SHA, command, lambda target: DIGEST, optional
    ) == DIGEST
    assert [call[-1] for call in calls if call[:2] == ['docker', 'push']] == [IMMUTABLE, LATEST]
    assert calls.index(['optional', IMMUTABLE]) < calls.index(['docker', 'push', IMMUTABLE])
    assert calls.index(['inspect', publisher.CANDIDATE]) < calls.index(['docker', 'push', IMMUTABLE])
    assert calls.index(['docker', 'push', IMMUTABLE]) < calls.index(['docker', 'push', LATEST])
    assert not any('pulls' in ' '.join(call) for call in calls)


def test_reuses_matching_immutable_without_repushing(monkeypatch):
    calls, command, optional = fixture(immutable_digest=DIGEST)
    monkeypatch.setattr(subprocess, 'run', imagetools_runner(calls, DIGEST))
    assert publisher.publish(
        'refs/heads/main', SHA, command, lambda target: DIGEST, optional
    ) == DIGEST
    pushed = [call[-1] for call in calls if call[:2] == ['docker', 'push']]
    assert pushed == [LATEST]


@pytest.mark.parametrize('failure', ['push', 'verification', 'stale'])
def test_failure_before_latest_write_leaves_it_untouched(failure, monkeypatch):
    calls, command, optional = fixture(fail_source=failure == 'push', stale=failure == 'stale')
    monkeypatch.setattr(subprocess, 'run', imagetools_runner(calls))

    def inspect(target):
        if failure == 'verification' and target == LATEST:
            return 'sha256:' + 'c' * 64
        return DIGEST

    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        publisher.publish('refs/heads/main', SHA, command, inspect, optional)
    if failure == 'verification':
        assert ['docker', 'push', LATEST] in calls
    else:
        assert ['docker', 'push', LATEST] not in calls


def test_authorized_version_path_only_publishes_the_version_tag():
    calls, command, _ = fixture()
    assert publisher.publish('refs/tags/v0.1.1', SHA, command, lambda target: DIGEST) == DIGEST
    assert [call[-1] for call in calls if call[:2] == ['docker', 'push']] == [publisher.IMAGE + ':v0.1.1']


def test_latest_write_error_is_not_reported_as_success(monkeypatch):
    calls, command, optional = fixture()
    monkeypatch.setattr(subprocess, 'run', imagetools_runner(calls))

    def ambiguous(args):
        if args == ['docker', 'push', LATEST]:
            raise subprocess.CalledProcessError(1, args)
        return command(args)

    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish('refs/heads/main', SHA, ambiguous, lambda target: DIGEST, optional)


@pytest.mark.parametrize('label', ['', '<no value>', 'c' * 40, SHA + '\nextra'])
def test_missing_or_foreign_image_revision_prevents_all_publication(label):
    calls = []

    def command(args):
        calls.append(args)
        if args[:3] != ['docker', 'image', 'inspect']:
            pytest.fail('Unverified candidate reached publication')
        return label

    with pytest.raises(ValueError, match='source revision differs'):
        publisher.publish('refs/heads/main', SHA, command, lambda _: DIGEST)
    assert len(calls) == 1


def test_immutable_digest_mismatch_fails_before_latest(monkeypatch):
    calls, command, optional = fixture(immutable_digest='sha256:' + 'c' * 64)
    monkeypatch.setattr(subprocess, 'run', imagetools_runner(calls, 'sha256:' + 'c' * 64))
    with pytest.raises(ValueError, match='different image'):
        publisher.publish('refs/heads/main', SHA, command, lambda target: DIGEST, optional)


def test_registry_errors_fail_closed(monkeypatch):
    calls, command, optional = fixture()
    monkeypatch.setattr(subprocess, 'run', imagetools_runner(calls))

    def broken(target):
        calls.append(['optional', target])
        raise RuntimeError('503 Service Unavailable')

    with pytest.raises(RuntimeError):
        publisher.publish('refs/heads/main', SHA, command, lambda target: DIGEST, broken)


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


def test_workflows_label_before_testing_without_rebuilding():
    root = Path(__file__).resolve().parents[1]
    for name in ('ci.yml', 'release.yml'):
        source = (root / '.github/workflows' / name).read_text()
        assert 'SOURCE_REVISION: ${{ github.sha }}' in source
        assert source.count('docker build ') == 1
        assert '--label "org.opencontainers.image.revision=$SOURCE_REVISION"' in source
        assert source.index('docker build ') < source.index('run: bash scripts/smoke-image.sh')