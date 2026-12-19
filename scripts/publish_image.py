"""Publish the tested image on main pushes and authorized version tags."""
import os
import re
import subprocess

from resolve_pricing_digest import (
    IMAGE,
    LATEST_TAG,
    inspect_local_config_digest,
    inspect_ref,
    optional_remote_config_digest,
    write_output,
)
from bump_panopticon_pin import require_tag

CANDIDATE = "hypermesh-pricing:candidate"


def command(args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def verify_candidate_revision(revision, run=command):
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Full source revision required")
    observed = run(
        [
            "docker",
            "image",
            "inspect",
            CANDIDATE,
            "--format",
            '{{ index .Config.Labels "org.opencontainers.image.revision" }}',
        ]
    ).strip()
    if observed != revision:
        raise ValueError("Tested image source revision differs; no publication performed")


def push_digest(target, run=command, inspect=inspect_ref):
    output = run(["docker", "push", target])
    matches = set(re.findall(r"digest: (sha256:[0-9a-f]{64})(?:\s|$)", output))
    if len(matches) != 1:
        raise ValueError("Image push did not identify exactly one digest")
    pushed = matches.pop()
    if inspect(target) != pushed:
        raise ValueError("Published image differs from verified candidate")
    return pushed


def assert_main_tip(revision, run=command):
    current = run(["gh", "api", "repos/hyperme-sh/pricing/commits/main", "--jq", ".sha"]).strip()
    if current != revision:
        raise ValueError("Superseded main revision; latest left unchanged")


def publish_main(
    revision,
    run=command,
    inspect=inspect_ref,
    inspect_optional=optional_remote_config_digest,
):
    immutable_tag = "sha-" + revision
    immutable_ref = IMAGE + ":" + immutable_tag
    local_config = inspect_local_config_digest(CANDIDATE, run)
    existing_config = inspect_optional(immutable_ref)
    if existing_config is not None and existing_config != local_config:
        raise ValueError("Immutable sha tag already names a different image")
    if existing_config is None:
        run(["docker", "tag", CANDIDATE, immutable_ref])
        manifest_digest = push_digest(immutable_ref, run, inspect)
        if inspect_optional(immutable_ref) != local_config:
            raise ValueError("Published immutable image differs from the tested candidate")
    else:
        manifest_digest = inspect(immutable_ref)
    assert_main_tip(revision, run)
    latest_ref = IMAGE + ":" + LATEST_TAG
    run(["docker", "tag", CANDIDATE, latest_ref])
    if push_digest(latest_ref, run, inspect) != manifest_digest:
        raise ValueError("Published latest image differs from the verified immutable tag")
    return manifest_digest


def publish_version(revision, version_tag, run=command, inspect=inspect_ref):
    verify_candidate_revision(revision, run)
    target = IMAGE + ":" + version_tag
    run(["docker", "tag", CANDIDATE, target])
    return push_digest(target, run, inspect)


def publish(ref, revision, run=command, inspect=inspect_ref, inspect_optional=optional_remote_config_digest):
    verify_candidate_revision(revision, run)
    if ref == "refs/heads/main":
        return publish_main(revision, run, inspect, inspect_optional)
    if ref.startswith("refs/tags/"):
        return publish_version(revision, require_tag(ref.removeprefix("refs/tags/")), run, inspect)
    raise ValueError("Unsupported publication ref")


if __name__ == "__main__":
    digest = publish(os.environ["GITHUB_REF"], os.environ["GITHUB_SHA"])
    write_output(digest)
    line = "image digest: " + IMAGE + "@" + digest
    print(line)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(line + "\n")