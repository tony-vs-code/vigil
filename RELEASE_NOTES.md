# Release v1.7.2: Allowlistable Trunk Release Script & Sudo Audit Diagnostics

## Overview
Vigil v1.7.2 introduces a single allowlistable trunk-based release entrypoint (`scripts/trunk_release.sh`) with strict pre-flight safety guards and enriches `security.privilege.denied` audit log metadata with sanitized sudo/PAM failure snippets for faster operational troubleshooting.

## Highlights & Enhancements

### 1. Allowlistable Trunk-Based Release Script (`scripts/trunk_release.sh`, `tests/test_trunk_release_script.py`)
- **Single Fixed Release Entrypoint**: Added `./scripts/trunk_release.sh <branch> <version> "<summary>" [--dry-run]`, enabling one-time command allowlisting for hands-free trunk-based releases.
- **Strict Branch, Semver & Documentation Guards**: Enforces short-lived PR branch naming (`feat/*`, `fix/*`, `chore/*`, `refactor/*`, `docs/*`, `perf/*` — strictly rejecting `release/*`, `main`, and `master`), validates `pyproject.toml` and `uv.lock` version parity, and verifies non-empty `RELEASE_NOTES.md` and matching `CHANGELOG.md` version entries before making any changes.
- **Safe Staging & End-to-End Automation**: Excludes sensitive and build artifacts (`.env`, `.agents/`, `dist/`, `*.sqlite3`, `*.key`) from staging, opens the PR with `--body-file RELEASE_NOTES.md`, enables auto-merge, watches CI workflows, syncs `main` with published tags, and verifies the resulting GitHub Release.

### 2. Actionable Sudo Denial Diagnostics (`main.py`)
- **Sanitized `detail_snippet` Audit Metadata**: Enriched `security.privilege.denied` audit events in `PrivilegeManager` with a sanitized `detail_snippet` (capped at 160 characters with passwords and bare `Password:` prompts stripped) so operators can inspect non-sensitive `su`/`sudo` failure reasons directly from audit logs.

## Reliability & Fixes
- **Trunk Release Script E2E Test Suite (`tests/test_trunk_release_script.py`)**: Added 5 tests covering executable permissions & bash syntax, branch/semver guard rejections, version parity & curated doc checks, non-mutating `--dry-run` validation, and full E2E execution against a local bare origin with a shimmed `gh` CLI.
- **Cross-Tier Quality Gate**: Verified with `552` passing tests, `8` passing subtests, `0` failures, `0` contract errors, `0` shell syntax errors, and `0` personal identifiers in the Public Repo Hygiene audit.
