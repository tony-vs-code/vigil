# Release v1.6.0: Local Linux Account Auth & Migration, Whole-System CPU Alerting & Non-Root Update Checks

## Overview
Vigil v1.6.0 introduces Cockpit-style local Linux account authentication, 1-click user migration, and host-mapped `sudo` privilege enforcement so operators can sign in with real host credentials and execute privileged actions strictly under their host Linux identity and `/etc/sudoers` permissions. It also eliminates false-positive CPU micro-spike alerts through sustained multi-sample CPU breach tracking with core-normalized process telemetry, and resolves non-root release update check failures under hardened systemd and `.deb` installations.

## Highlights & Enhancements

### 1. Cockpit-Style Local Linux Account Authentication, Migration & Host-Mapped Permissions
- **Non-Root Linux PAM Authentication & Host Role Mapping (`main.py`, `api.py`)**: Added `/bin/su` PTY password verification (`verify_linux_user_password`) compatible with unprivileged service accounts, `/etc/passwd` and `/etc/group` host role inspection (`get_host_linux_user_info`, `list_eligible_linux_login_users`), and automatic `users` and `sessions` SQLite schema migration (`auth_source`, `linux_username`).
- **1-Click Local Account Migration**: Added `GET /api/auth/linux-users` and `POST /api/auth/migrate-linux-account` (`migrate_user_to_linux_account`) alongside `#linux-account-migration-card` and `#linux-account-linked-banner` under Users, plus `#login-linux-hint` on the sign-in form.
- **Host-Mapped Sudo Elevation & Read-Only Enforcement**: Upgraded `PrivilegeManager` to execute privileged host commands through the authenticated `sudo` user's Linux identity and `/etc/sudoers` policy while enforcing Read-Only mode for non-sudo users, surfaced via `#sudo-username-input` and host group/sudoer indicators in `#modal-sudo-elevate`.

### 2. Whole-System Sustained CPU Alerting & Normalized Process CPU
- **Sustained Multi-Sample CPU Breach Streak**: Added `cpu_sustained_samples` (default `3`, configurable between `1` and `60`) to prevent transient single-sample micro-spikes on multi-core hosts from triggering false-positive CPU threshold alerts.
- **Core-Normalized Telemetry & Load vs. Cores**: Added `Load vs. Cores` context in Discord alert embeds and `#snapshot-load-sub` inside the Incident Forensics drawer (`#drawer-forensic-snapshot`), and standardized process CPU formatting to normalized-first (`84.1% (20.2 / 24 cores)`) across embeds, the Forensics drawer, and Markdown post-mortem exports.

### 3. Non-Root Release Update Checks & Hardened-Runtime Testing
- **Read-Only GitHub Releases Fallback (`main.py`)**: Added `_fetch_latest_github_release()` fallback and `-c safe.directory` git retry inside `check_for_release_update()` so update checks succeed reliably under non-root `User=vigil` + `ProtectSystem=strict` sandboxing and `.deb` package installations.
- **Expanded Regression & Hardened-Runtime Coverage**: Added `tests/test_linux_account_migration_and_cpu_alerting.py` covering Linux PAM login and migration APIs, `PrivilegeManager` PTY sudo elevation and non-sudoer rejection, sustained CPU alerting, real `chmod 0555` read-only `REPO_DIR` hardened-runtime tests, and full Node VM frontend contract checks.

## Reliability & Fixes
- **Cross-Tier Quality Gate**: Verified with `node --check static/app.js`, cross-tier contract validation (`75` API routes and `811` DOM IDs aligned, `0` contract errors, `0` duplicate HTML IDs), and **529/529** passing tests (plus **8/8** passing subtests) with **0 failures** in `pytest`.
