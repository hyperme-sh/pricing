#!/usr/bin/env python3
"""Print the GHCR manifest digest for an existing hypermesh-pricing tag.

The release job already knows the digest it pushed. workflow_dispatch
uses this when the tag is already in the registry. Docker must be logged
in when the package is private. The digest is the top-level manifest the
tag currently points at.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Callable

from bump_panopticon_pin import TAG_RE, normalize_digest, parse_imagetools_digest, require_tag

IMAGE = "ghcr.io/hyperme-sh/hypermesh-pricing"
LATEST_TAG = "latest"
# Legacy moving alias; kept for inspecting historical tags only.
LEGACY_TEST_TAG = "test"
# GITHUB_SHA is 40 hex. A full 64-hex id is also a sha- tag.
_SHA_TAG = re.compile(r"sha-(?:[0-9a-f]{40}|[0-9a-f]{64})")
_TAG_MISSING = re.compile(
    r"(?i)(manifest unknown|no such manifest|name unknown|repository name unknown"
    r"|unexpected status code 404|\b404 not found\b)"
)


def pricing_image_ref(image_ref: str) -> str:
    """Accept only this image's moving, source, legacy, or release tags."""
    text = image_ref.strip()
    prefix = f"{IMAGE}:"
    if not text.startswith(prefix):
        raise ValueError("refusing to inspect that image")
    tag = text[len(prefix):]
    allowed = {LATEST_TAG, LEGACY_TEST_TAG}
    if (
        tag not in allowed
        and _SHA_TAG.fullmatch(tag) is None
        and TAG_RE.fullmatch(tag) is None
    ):
        raise ValueError("refusing to inspect that tag")
    return text


def _imagetools_run(image_ref: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", image_ref],
        check=False,
        capture_output=True,
        text=True,
    )


def registry_tag_missing(detail: str) -> bool:
    text = detail.strip()
    if not text:
        return False
    if _TAG_MISSING.search(text):
        return True
    return bool(re.search(r"(?i): not found\s*$", text))


def inspect_ref(image_ref: str) -> str:
    image_ref = pricing_image_ref(image_ref)
    proc = _imagetools_run(image_ref)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"could not inspect {image_ref}: {detail[:500]}")
    return parse_imagetools_digest(proc.stdout)


def optional_inspect_ref(image_ref: str) -> str | None:
    """Return the manifest digest, None when the tag is absent, or raise on registry errors."""
    image_ref = pricing_image_ref(image_ref)
    proc = _imagetools_run(image_ref)
    if proc.returncode == 0:
        return parse_imagetools_digest(proc.stdout)
    detail = (proc.stderr or proc.stdout or "").strip()
    if registry_tag_missing(detail):
        return None
    raise RuntimeError(f"could not inspect {image_ref}: {detail[:500]}")


def parse_config_digest_from_raw_manifest(raw: str) -> str:
    """Config digest from `docker buildx imagetools inspect --raw` JSON."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("imagetools inspect --raw did not return JSON") from exc
    config = payload.get("config")
    if not isinstance(config, dict):
        raise ValueError("raw manifest has no config object")
    digest = config.get("digest")
    if not isinstance(digest, str):
        raise ValueError("raw manifest config has no digest")
    return normalize_digest(digest)


def inspect_local_config_digest(
    ref: str,
    run: Callable[[list[str]], str] | None = None,
) -> str:
    """Image config digest for a tag in the local Docker image store."""
    if run is None:
        run = lambda args: subprocess.run(  # noqa: E731
            args, check=True, capture_output=True, text=True
        ).stdout
    image_id = run(["docker", "image", "inspect", ref, "--format", "{{.Id}}"]).strip()
    if not image_id:
        raise RuntimeError(f"could not read config digest for {ref}")
    return normalize_digest(image_id)


def _imagetools_raw_run(image_ref: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", "--raw", image_ref],
        check=False,
        capture_output=True,
        text=True,
    )


def remote_config_digest(image_ref: str) -> str:
    image_ref = pricing_image_ref(image_ref)
    proc = _imagetools_raw_run(image_ref)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"could not inspect {image_ref}: {detail[:500]}")
    return parse_config_digest_from_raw_manifest(proc.stdout)


def optional_remote_config_digest(image_ref: str) -> str | None:
    """Return the remote image config digest, or None when the tag is absent."""
    image_ref = pricing_image_ref(image_ref)
    proc = _imagetools_raw_run(image_ref)
    if proc.returncode == 0:
        return parse_config_digest_from_raw_manifest(proc.stdout)
    detail = (proc.stderr or proc.stdout or "").strip()
    if registry_tag_missing(detail):
        return None
    raise RuntimeError(f"could not inspect {image_ref}: {detail[:500]}")


def inspect_digest(tag: str) -> str:
    tag = require_tag(tag)
    return inspect_ref(f"{IMAGE}:{tag}")


def write_output(digest: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"digest={digest}\n")


def main() -> int:
    image_ref = os.environ.get("IMAGE_REF", "").strip()
    try:
        if image_ref:
            # Stdout is only the digest so the image job can compare it.
            print(inspect_ref(image_ref))
            return 0
        digest = inspect_digest(os.environ.get("TAG", ""))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    write_output(digest)
    print(f"resolved {IMAGE}:{os.environ.get('TAG', '').strip()} {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())