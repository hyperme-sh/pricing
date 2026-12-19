# Agent notes (pricing)

Operating rules: [FyberLabs/infra/AGENTS.md](https://github.com/FyberLabs/infra/blob/main/AGENTS.md). Architecture and roadmap: [hyperme-sh/docs](https://github.com/hyperme-sh/docs). Durable per-service behavior belongs in `docs/features/<slug>.md` (infra R56).

## Build and test

```bash
uv sync --frozen --no-install-project --no-build --extra service --extra test
uv run --no-sync python -m pytest
python3 .github/scripts/test_check_image_tags.py
```

Public CI (`.github/workflows/ci.yml`) runs pytest and a container smoke check on GitHub-hosted runners. Report unit and contract results only in PRs.

## Repository invariants

- `pricing_core/` is stdlib-only; `pricing_service/` is the optional FastAPI entrypoint (`python -m pricing_service`).
- Published rulesets under `pricing_core/rulesets/` are immutable; tuning is a new JSON file and an update to `PUBLISHED_VERSIONS` in `tests/test_ruleset.py`.
- Container image `ghcr.io/hyperme-sh/hypermesh-pricing`: merges to `main` publish `:sha-<full git sha>` and `:latest` (only while that commit is still the tip of `main`). Pushes of authorized `v*` git tags publish `:vX.Y.Z` only. This repository does not publish `:test` or `:prod` aliases.
- `PRICING_SERVICE_TOKEN` is required at runtime and must not be baked into the image.