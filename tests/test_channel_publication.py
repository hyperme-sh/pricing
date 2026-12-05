"""Mocked publication never contacts Docker, GitHub or a registry."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import publish_image as publisher

SHA = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64


def fixture(fail_source=False, stale=False):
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
    return calls, command


def test_main_verifies_source_before_advancing_both_channels(monkeypatch):
    calls, command = fixture()

    def inspect_command(args, **kwargs):
        assert args[:4] == ['docker', 'buildx', 'imagetools', 'inspect']
        calls.append(['inspect', args[-1]])
        return subprocess.CompletedProcess(args, 0, stdout='Digest: ' + DIGEST + '\n')

    monkeypatch.setattr(subprocess, 'run', inspect_command)
    assert publisher.publish('refs/heads/main', SHA, command) == DIGEST
    immutable = publisher.IMAGE + ':sha-' + SHA
    test = publisher.IMAGE + ':test'
    main = publisher.IMAGE + ':main'
    assert [call[-1] for call in calls if call[:2] == ['docker', 'push']] == [immutable, test, main]
    assert [call[-1] for call in calls if call[0] == 'inspect'] == [immutable, test, main]
    assert calls.index(['inspect', immutable]) < calls.index(['docker', 'push', test])
    assert calls.index(['inspect', test]) < calls.index(['docker', 'push', main])
    assert not any('pulls' in ' '.join(call) for call in calls)


@pytest.mark.parametrize('failure', ['push', 'verification', 'stale'])
def test_failure_before_channel_write_leaves_it_untouched(failure):
    calls, command = fixture(fail_source=failure == 'push', stale=failure == 'stale')
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        publisher.publish('refs/heads/main', SHA, command,
                          lambda target: 'sha256:'+'c'*64 if failure == 'verification' else DIGEST)
    assert not any(call[-1] in {publisher.IMAGE + ':test', publisher.IMAGE + ':main'} for call in calls)


def test_authorized_version_path_only_publishes_the_version_tag():
    calls, command = fixture()
    assert publisher.publish('refs/tags/v0.1.1', SHA, command, lambda target: DIGEST) == DIGEST
    assert [call[-1] for call in calls if call[:2] == ['docker', 'push']] == [publisher.IMAGE + ':v0.1.1']


def test_new_main_revision_after_test_push_blocks_the_remaining_channel():
    calls, command = fixture()

    def changed_head(args):
        if args[:2] == ['gh', 'api'] and ['docker', 'push', publisher.IMAGE + ':test'] in calls:
            return 'c' * 40
        return command(args)

    with pytest.raises(ValueError, match='Superseded main revision'):
        publisher.publish('refs/heads/main', SHA, changed_head, lambda target: DIGEST)
    assert ['docker', 'push', publisher.IMAGE + ':test'] in calls
    assert ['docker', 'push', publisher.IMAGE + ':main'] not in calls


@pytest.mark.parametrize('tag', ['test', 'main'])
def test_channel_write_error_is_not_reported_as_success(tag):
    calls, command = fixture()
    def ambiguous(args):
        if args == ['docker', 'push', publisher.IMAGE + ':' + tag]:
            raise subprocess.CalledProcessError(1, args)
        return command(args)
    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish('refs/heads/main', SHA, ambiguous, lambda target: DIGEST)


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


def test_workflows_label_before_testing_without_rebuilding():
    root = Path(__file__).resolve().parents[1]
    for name in ('ci.yml', 'release.yml'):
        source = (root / '.github/workflows' / name).read_text()
        assert 'SOURCE_REVISION: ${{ github.sha }}' in source
        assert source.count('docker build ') == 1
        assert '--label "org.opencontainers.image.revision=$SOURCE_REVISION"' in source
        assert source.index('docker build ') < source.index('run: bash scripts/smoke-image.sh')
