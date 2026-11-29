# Exercise registry version creation without any registry or Azure access.

from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/publish-azure-runtime.yml').read_text()
PUBLISH = (ROOT / '.github/workflows/publish-azure-runtime-image.yml').read_text()


class AzureRuntimeContract(unittest.TestCase):
    def test_publication_and_signature_have_separate_permissions(self):
        trigger, jobs = WORKFLOW.split('\njobs:\n')
        admission, publish = jobs.split('\n  publish:\n')
        sign, verify = admission.split('\n  verify:\n')
        self.assertIn('  workflow_dispatch:', trigger)
        self.assertNotIn('pull_request', trigger)
        self.assertIn("github.ref == 'refs/heads/main'", sign)
        self.assertIn("github.ref == 'refs/heads/main'", publish)
        self.assertNotIn('azure/login', sign)
        self.assertNotIn('packages: write', sign)
        self.assertIn('attestations: write', sign)
        self.assertIn('uses: ./.github/workflows/publish-azure-runtime-image.yml', publish)
        self.assertIn('workflow_call:', PUBLISH)
        self.assertIn("github.event_name == 'workflow_dispatch'", PUBLISH)
        self.assertIn("github.ref == 'refs/heads/main'", PUBLISH)
        self.assertIn('github.workflow_ref == format(', PUBLISH)
        self.assertIn('environment: acr-runtime-release', PUBLISH)
        self.assertIn('gh attestation verify', verify)
        self.assertIn('attestations: read', verify)
        self.assertNotIn('packages: write', verify)
        self.assertNotIn('GH_TOKEN:', PUBLISH.split('    steps:', 1)[0])
        self.assertIn('needs: [sign, verify]', publish)
        self.assertIn('needs.sign.outputs.manifest', publish)

    def test_version_copy_distinguishes_missing_drift_and_provider_failure(self):
        definitions = PUBLISH.split('          manifest_digest() {\n', 1)[1]
        definitions = definitions.split('          [[ "$(manifest_digest "$source")"', 1)[0]
        script = textwrap.dedent('          manifest_digest() {\n' + definitions)
        # Some owners publish their own GHCR version before the Azure mirror.
        # The test only exercises the target creation function.
        script = script.partition('ensure_version "$source"')[0]
        mock = r'''
docker() {
  case "$1 $2 $3" in
    'buildx imagetools inspect')
      [[ "$6" == '{{printf "%s" .Manifest.Digest}}' ]] || return 8
      case "$STATUS" in
        exact) printf '%s\n' "$DIGEST";;
        drift) printf 'sha256:%064d\n' 2;;
        missing) printf 'ERROR: %s: not found\n' "$4" >&2; return 1;;
        unauthorized) printf 'ERROR: authentication required\n' >&2; return 1;;
      esac ;;
    'buildx imagetools create') printf '%s\n' "$*" > "$CALLS";;
    *) return 9;;
  esac
}
'''
        with tempfile.TemporaryDirectory() as temp:
            for status, success, copy in (
                    ('exact', True, False), ('drift', False, False),
                    ('missing', True, True), ('unauthorized', False, False)):
                with self.subTest(status=status):
                    calls = Path(temp) / status
                    result = subprocess.run(
                        ['bash', '-euo', 'pipefail', '-c',
                         mock + script + '\nensure_version "fixture.azurecr.io/test:v1.2.3"'],
                        env={'STATUS': status, 'DIGEST': 'sha256:' + 'a' * 64,
                             'DOCKER_CONFIG': temp, 'CALLS': str(calls)},
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode == 0, success, result.stderr)
                    self.assertEqual(calls.exists(), copy)


    def test_signer_requires_the_owner_run_and_unambiguous_push_digest(self):
        import json
        import re

        step = WORKFLOW.split('      - name: Bind the release manifest', 1)[1]
        step = step.split('        run: |\n', 1)[1].split('      - uses:', 1)[0]
        script = textwrap.dedent(step)
        workflow = re.search(r'\.path == "([^"]+)"', script)[1]
        branch = 'v1.2.3' if '.head_branch == $version' in script else 'main'
        revision = 'a' * 40
        digest = 'sha256:' + 'b' * 64
        mock = r'''
gh() {
  case "$*" in
    *'/git/ref/tags/'*) printf 'refs/tags/%s\n' "$VERSION_TAG" ;;
    *"/compare/$FIXTURE_SHA...$GITHUB_SHA?per_page=1") printf '%s\n' "$MAIN_COMPARISON" ;;
    *'/attempts/1/jobs'*) printf '%s\n' "$JOBS" ;;
    *'/actions/runs/17') printf '%s\n' "$QUALIFICATION_RUN" ;;
    *'/commits/v1.2.3 '*) printf '%s\n' "$FIXTURE_SHA" ;;
    *) return 4 ;;
  esac
}
'''
        qualification = {
            'head_sha': revision, 'head_branch': branch, 'event': 'push',
            'path': workflow, 'conclusion': 'success', 'run_attempt': 1,
        }
        main_comparison = {'status': 'ahead', 'merge_base_commit': {'sha': revision}}
        job = {'name': f'Qualified OCI {digest}', 'conclusion': 'success'}
        for label, meta, jobs, comparison, expected in (
                ('matching', qualification, [job], main_comparison, True),
                ('off-main source', qualification, [job], {'status': 'diverged', 'merge_base_commit': {'sha': 'c' * 40}}, False),
                ('wrong workflow', {**qualification, 'path': '.github/workflows/pr.yml'}, [job], main_comparison, False),
                ('wrong source', {**qualification, 'head_sha': 'd' * 40}, [job], main_comparison, False),
                ('failed run', {**qualification, 'conclusion': 'failure'}, [job], main_comparison, False),
                ('duplicate digest', qualification, [job, job], main_comparison, False),
                ('no qualifying job', qualification, [], main_comparison, False)):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temp:
                out = Path(temp) / 'job-output'
                result = subprocess.run(
                    ['bash', '-euo', 'pipefail', '-c', mock + script],
                    env={'VERSION_TAG': 'v1.2.3', 'TEST_RUN': '17',
                         'GITHUB_REPOSITORY': 'fixture/owner', 'GITHUB_RUN_ID': '20', 'GITHUB_RUN_ATTEMPT': '1',
                         'RUNNER_TEMP': temp, 'GITHUB_OUTPUT': str(out), 'FIXTURE_SHA': revision,
                         'GITHUB_SHA': 'e' * 40, 'MAIN_COMPARISON': json.dumps(comparison),
                         'QUALIFICATION_RUN': json.dumps(meta), 'JOBS': json.dumps([{'jobs': jobs}])},
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode == 0, expected, result.stderr)
                self.assertEqual(out.exists(), expected)
                if expected:
                    self.assertIn(f'digest={digest}', out.read_text())
                    manifest = json.loads((Path(temp) / 'acr-release-20-1/runtime-release-manifest.json').read_text())
                    self.assertEqual((manifest['source_sha'], manifest['version'], manifest['digest']),
                                     (revision, 'v1.2.3', digest))


if __name__ == '__main__':
    unittest.main()
