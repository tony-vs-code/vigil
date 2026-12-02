# Release v1.5.0: Least Privilege Sudo Elevation, Native Debian Packaging & Clean Page Summaries

## Overview
Vigil v1.5.0 introduces a Principle of Least Privilege (PoLP) security model, native Debian (`.deb`) packaging, and an app-wide typographic UI decluttering pass. The service now runs unprivileged by default under a sandboxed `vigil` system account with Cockpit-style ephemeral in-memory sudo elevation on demand, ships a reproducible `dpkg-deb` package alongside Python wheels and source tarballs, and replaces chunky top summary pill ribbons with sleek borderless typographic strips across every operational view.

## Highlights & Enhancements

### 1. Principle of Least Privilege (PoLP) & Cockpit-Style Sudo Elevation
- **Memory-Sealed Elevation Sessions**: Added `PrivilegeManager` (`main.py`, `api.py`) managing ephemeral privilege sessions (15-minute default TTL) verified via `sudo -S -k -p "" -v`. Passwords are never written to disk or logs and are zero-wiped upon drop or expiry.
- **Privilege Audit & REST API**: Added `security.privilege.elevated`, `security.privilege.denied`, and `security.privilege.dropped` audit events alongside authenticated `GET /api/system/privileges`, `POST /api/system/privileges/elevate`, and `POST /api/system/privileges/drop` endpoints. Dependency installation raises an HTTP `403` `PRIVILEGE_REQUIRED` error when unprivileged.
- **Interactive Topbar Status & Elevation Modal**: Added a minimal topbar status indicator (`#nav-privilege-indicator` displaying `Read-Only`, `Admin · Xm`, or `Root`) and `#modal-sudo-elevate` with TTL selection (`5` / `15` / `30` / `60` minutes), immediate password clearing, Drop Privileges control, and automatic `PRIVILEGE_REQUIRED` 403 prompt-and-retry handling for dependency installs and firewall mutations.

### 2. Hardened Non-Root Systemd Unit & Native Debian (`.deb`) Packaging
- **Sandboxed Systemd Unit**: Updated `systemd/vigil.service` to run as `User=vigil` and `Group=vigil` with `SupplementaryGroups=docker systemd-journal adm` and strict systemd hardening (`ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=true`, `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectControlGroups=yes`).
- **Native `.deb` Build & CI Release Pipeline**: Added `packaging/debian/{control.in,postinst,prerm,postrm,vigil.sudoers.example}` and `scripts/build_deb.sh` (`umask 022`, `dpkg-deb --build`) to produce `dist/vigil_<version>_all.deb`, and updated `.github/workflows/ci-release.yml` to build and attach the Debian package to GitHub Releases alongside the Python wheel and sdist.

### 3. App-Wide UI Decluttering — Clean Typographic Page Summaries
- **Borderless Inline Summary Strips**: Replaced chunky bordered pill ribbons (`.overview-status-ribbon`, `.pill-counter`, and `.status-badge` bubbles) across Overview, Probes, Services, Processes, Packages, Security, Users, Groups, Audit Logs, Backups, and Cron Scheduler views with sleek borderless typographic summary strips featuring bottom hairlines and tabular numerals.
- **Flattened Header & Filter Controls**: Streamlined `.topbar-right`, `.btn-dependencies-pill`, and Docker filter bars while preserving 100% of existing DOM element IDs and semantic state colors.

## Reliability & Fixes
- **Privilege & Packaging Test Suite**: Added `tests/test_privileges_and_packaging.py` covering `PrivilegeManager` lifecycle and zero-wipe semantics, REST privilege routes and `403 PRIVILEGE_REQUIRED` handling, UI modal/retry contracts, hardened systemd directives, and Debian packaging outputs.
- **100% QA Quality Gate Pass**: Verified with `node --check static/app.js`, cross-tier contract checks (73 frontend API route calls, 799 DOM element IDs, 0 duplicate HTML IDs), and **513/513** passing tests (plus **8/8** passing subtests) in `pytest`.
