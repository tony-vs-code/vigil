# Release v2.0.0: Zero-touch GitHub Actions release automation on PR merge

## Overview
Vigil now offloads semantic version bumping, changelog/release note generation, Git tagging, and package publishing entirely to GitHub Actions upon PR merge to main.

## Highlights & Enhancements
- **Zero-Touch SemVer & Release Doc Engine (`.github/scripts/release_helper.py`)**: Added automatic bump detection (`feat/*` -> minor, `fix/*`/`chore/*`/`docs/*` -> patch, `BREAKING CHANGE`/`feat!:` -> major, `skip-release`/`[skip release]`/`chore(release):` -> none), `pyproject.toml` + `uv.lock` updates, and curated `RELEASE_NOTES.md` / `CHANGELOG.md` synthesis.
- **Automated CI Release Workflow (`.github/workflows/ci-release.yml`)**: Automatically reads merged PR metadata, updates version and release docs on `main` with `[skip ci]` loop guards, builds wheel/sdist/`.deb` packages, pushes `vX.Y.Z` tags, and publishes GitHub Releases.
- **2-Argument Trunk Release Script (`scripts/trunk_release.sh`)**: Added Zero-Touch 2-argument mode (`<branch> <summary> --notes/--body-file`) while retaining 3-argument explicit-version backward compatibility.
- **Updated Docs & Release Workflow**: Updated `README.md` roadmap & CI docs and aligned release skills.

## Reliability & Fixes
- **Cross-Tier Quality Gate**: Verified with 620 passing tests, 8 passing subtests, 0 failures, 0 JS syntax errors, 0 contract errors (78 API routes / 836 DOM IDs), 0 duplicate HTML IDs, and `PublicRepoHygieneTests` clean.
