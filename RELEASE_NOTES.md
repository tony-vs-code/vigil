# Release v2.1.0: Centralized Host Log Explorer with live journald and /var/log streaming

## Overview
Introduces the **Centralized Host Log Explorer** for real-time host observability across systemd `journald`, kernel messages, and `/var/log` files, alongside hardening improvements to the zero-touch release pipeline.

## Highlights & Enhancements
- **Centralized Host Log Explorer (`api.py`, `main.py`, `static/index.html`, `static/styles.css`, `static/app.js`, `README.md`)**:
  - Added `/api/logs` and `/api/logs/sources` endpoints plus live Server-Sent Events (`view="logs"`) streaming for systemd `journald`, kernel messages, and `/var/log` files.
  - Supports filtering by unit, log file, severity level, time window (`since`), and keyword search with XSS-safe keyword highlighting.
  - Added live pause/auto-scroll controls, one-click copy and download export, direct integration from the Service Logs modal, and updated `README.md` documentation.
- **Zero-Touch Release Hardening (`scripts/trunk_release.sh`, `.github/scripts/release_helper.py`)**:
  - Exported non-interactive pager defaults (`GH_PAGER=cat`, `PAGER=cat`, `GIT_PAGER=cat`) in `scripts/trunk_release.sh` to prevent interactive pager stalls during automated release runs.
  - Refined Conventional Commits major-bump detection in `.github/scripts/release_helper.py` to require true footer-level declarations while ignoring descriptive prose and Markdown code spans.

## Reliability & Fixes
- **Comprehensive Test & Quality Gate (`tests/test_log_explorer.py`, `tests/test_sse_stream.py`, `tests/test_trunk_release_script.py`, `test_main.py`)**:
  - Verified with `639 passed, 8 subtests passed`, `validate_requirements.sh` exiting `0`, `PublicRepoHygieneTests` clean, and zero duplicate HTML IDs.
