# Release v2.3.0: Dedicated In-App Release Notes & Changelog Explorer

## Overview
Dedicated full-page in-app Release Notes & Changelog Explorer replacing cramped modal scrolling with a searchable, structured version history workspace.

## Highlights & Enhancements
- Added a full-page **Release Notes & Changelog** view (`#view-releases` / `#releases`) accessible from the sidebar footer (**Release Notes** button), clicking the installed version badge (`vX.Y.Z`), jumping straight from the Software Update modal (**Open Full View**), or via URL deep-links (`#releases`, `#changelog`, `#releases/vX.Y.Z`).
- Implemented **Split Reader** (sticky version timeline rail + spacious formatted detail reader) and **Timeline Feed** (vertical chronological changelog cards with pagination) view modes with SemVer bump badges (`Major`, `Minor`, `Patch`), `Installed` indicator, color-coded change categories (`Added`, `Fixed`, `Changed`, `Security`, `Breaking`), nested sub-bullet rendering, and one-click **Copy Markdown**.
- Added instant search (with `/` keyboard shortcut and XSS/entity-safe `<mark>` match highlighting), SemVer bump and change-category filters, empty-state filter reset, and a synchronized pending-update banner with one-click update modal launch.
- Added authenticated `GET /api/releases` with structured `CHANGELOG.md` + `RELEASE_NOTES.md` parsing, mtime caching, server-side search/filter support, and optional non-blocking remote update checks (`check_remote=true`) while preserving `GET /api/changelog` backward compatibility.

## Reliability & Fixes
- Handled both modern Keep-a-Changelog headers (`## [2.2.0] - YYYY-MM-DD`) and legacy release entries (`## [v0.9.0]`) without misparsing `## Overview` / `## Highlights & Enhancements` / `## Reliability & Fixes` subsections as separate releases.
- Hardened file reads for non-root and read-only (`0555`) deployments with graceful `RELEASE_NOTES.md` / empty fallbacks on `PermissionError` or missing files, plus strict XSS & unsafe-URL (`javascript:`/`data:`) sanitization in inline Markdown rendering.
