# Release v1.7.0: Complete 18-Endpoint Sudo Action Policy, Global UI Re-Auth Replay & Public Repo Hygiene

## Overview
Vigil v1.7.0 completes a full cross-tier audit and unification of `sudo` privilege enforcement across all host administration endpoints while preserving zero-sudo non-root execution for container, telemetry, settings, probe, cron, registry, and auth workflows. It also introduces global `apiFetch()` automatic `PRIVILEGE_REQUIRED` interception with transparent request replay, Polkit/UAC-style admin elevation for read-only operators, scoped `/etc/sudoers.d/vigil` (`vigil_reauth`) support for passwordless hosts, and a permanent public repository hygiene test suite.

## Highlights & Enhancements

### 1. Complete 18-Endpoint Sudo Policy & Polkit/UAC Elevation (`main.py`, `api.py`, `packaging/debian/vigil.sudoers.example`)
- **Full Privilege Audit Across All Host Mutation Endpoints**: Wired all 18 sudo-required host administration actions (`services.action`, `packages.refresh`, `packages.upgrade`, `packages.python.upgrade`, `update.apply`, `dependencies.install`, `docker.install`, `firewall.rule.add`, `firewall.rule.delete`, `ssh.ban`, `users.create`, `users.update`, `users.delete`, `groups.create`, `groups.delete`, `groups.members`, `processes.kill`, `backups.restore`) through `PrivilegeManager` with structured HTTP `403 PRIVILEGE_REQUIRED` diagnostics (`reason: "expired" | "not_elevated" | "not_sudo_user"`).
- **Zero-Sudo Unprivileged Workflows & Policy Endpoint**: Preserved zero-sudo non-root execution across all 7 unprivileged categories (`docker`, `telemetry`, `settings`, `registries`, `probes`, `cron`, `auth`) and added `GET /api/system/privileges/policy` to expose the authoritative policy matrix.
- **Polkit/UAC Admin Elevation & Scoped Sudoers Fallback**: Enabled read-only/non-sudo operators to authorize privileged actions by authenticating with a host sudo administrator's Linux username and password, and added optional `vigil_reauth` scoped `/etc/sudoers.d/vigil` fallback support for passwordless hosts.

### 2. Global `apiFetch()` Sudo Re-Auth & Transparent Replay (`static/index.html`, `static/app.js`, `static/styles.css`)
- **Seamless Interception & Replay**: Global `apiFetch()` intercepts HTTP `403 PRIVILEGE_REQUIRED` responses anywhere in the dashboard, opens `#modal-sudo-elevate` with tailored explanations for expired sessions, read-only accounts, or un-elevated actions, transparently replays the original request upon unlock (guarded by `_skipPrivilegeRetry` to prevent retry loops), and cleanly returns the original `403` when dismissed via Cancel, Escape, or backdrop click.
- **Live Session Countdown & Policy Drawer**: Added automatic countdown expiry detection with a `Sudo Session Expired` toast notification, `#sudo-auth-mode-note` for scoped sudoers hosts, and a collapsible `<details id="sudo-policy-details">` summary (`#sudo-policy-summary`) inside `#modal-sudo-elevate`.

### 3. Public Repository Hygiene Scrub & Permanent QA Guard (`tests/test_sudo_policy_and_global_reauth.py`)
- **Generic Public Documentation & Examples**: Replaced personal identifiers and private environment examples in `static/index.html`, `main.py`, and `packaging/debian/vigil.sudoers.example` with generic public placeholders (`sysadmin`, `ubuntu`, `ghcr.io/owner/app:latest`, `/srv/appdata`, `/var/lib/vigil/backups`).
- **Expanded Regression & Hygiene Coverage**: Added `tests/test_sudo_policy_and_global_reauth.py` with `PublicRepoHygieneTests` plus comprehensive backend API and Node VM UI re-auth replay tests.

## Reliability & Fixes
- **Cross-Tier Quality Gate**: Verified with `node --check static/app.js`, cross-tier contract validation (`76` API routes and `814` DOM IDs aligned, `0` contract errors, `0` duplicate HTML IDs), Public Repo Hygiene audit, and **540/540** passing tests (plus **8/8** passing subtests) with **0 failures** in `pytest`.
