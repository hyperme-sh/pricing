"""The public tree does not point at private infrastructure."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Split so this file does not itself contain the private pointers it rejects.
FORBIDDEN = (
    "self-" + "hosted",
    "Fyber" + "Labs/",
    "hypermesh-" + "docs",
    "df06a" + "323",
)
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "pricing_core.egg-info", "pricing_service.egg-info"}


def test_tracked_text_has_no_private_pointers():
    offenders: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix not in {".py", ".md", ".yml", ".yaml", ".json", ".toml", ".sha256", ""}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle in FORBIDDEN:
            if needle == "Fyber" + "Labs/" and path.name == "AGENTS.md":
                continue
            if needle in text:
                offenders.append(f"{path.relative_to(ROOT)}: {needle}")
    assert offenders == []


def test_ci_uses_github_hosted_runners_and_does_not_deploy():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert workflow.count("runs-on: ubuntu-latest") == 2
    assert workflow.count("runs-on:") == 2
    assert "deploy:" not in workflow
    assert "scripts/smoke-image.sh" in workflow
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert release.count("runs-on: ubuntu-latest") == 1
    assert release.count("runs-on: ubuntu-24.04") == 1
    assert release.count("runs-on:") == 2
    assert "name: Qualified OCI" in release
    assert "deploy:" not in release
    assert "packages: write" in release
    assert "scripts/publish_image.py" in release
    assert "scripts/smoke-image.sh" in release
    assert "bump-panopticon:" not in release
    assert "workflow_dispatch:" not in release
    assert "permission-pull-requests" not in release
    assert "PANOPTICON_BUMP_APP" not in release
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.15-alpine" in dockerfile
    assert "USER pricing" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert 'ENTRYPOINT ["python", "-m", "pricing_service"]' in dockerfile
    assert "/healthz" in dockerfile


def test_workflow_actions_are_pinned_to_full_shas():
    """Every workflow uses: is a 40-hex commit with a version comment."""
    uses_re = re.compile(r"(?m)^[ \t]*(?:-[ \t]*)?uses:[ \t]*([^ \t#]+)")
    pinned = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")
    version_comment = re.compile(r"#[ \t]*v[0-9]")
    offenders: list[str] = []
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows
    for path in workflows:
        text = path.read_text(encoding="utf-8")
        found = False
        for match in uses_re.finditer(text):
            found = True
            ref = match.group(1).strip().strip("'\"")
            line_end = text.find("\n", match.end())
            line = text[match.start(): len(text) if line_end < 0 else line_end]
            if ref == "./.github/workflows/publish-azure-runtime-image.yml" and path.name == "publish-azure-runtime.yml":
                assert (ROOT / ref).is_file()
                continue
            if not pinned.fullmatch(ref):
                offenders.append(f"{path.relative_to(ROOT)}: {ref}")
            elif not version_comment.search(line):
                offenders.append(f"{path.relative_to(ROOT)}: {ref} missing version comment")
        if not found:
            offenders.append(f"{path.relative_to(ROOT)}: no uses")
    assert offenders == []
