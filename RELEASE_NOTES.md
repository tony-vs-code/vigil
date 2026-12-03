# Release v1.7.1: Non-Root Sudo Unlock, GitHub Release Detection & Hardened Self-Update

## Overview
Vigil v1.7.1 resolves non-root sudo/PAM unlock failures, release detection issues, and 1-click self-update failures on hardened non-root systemd hosts (`User=vigil`, `ProtectSystem=strict`) and `.deb` package installations. Removing kernel `NoNewPrivs=1`-forcing directives from `vigil.service` restores setuid-root execution for `/bin/su` and `/usr/bin/sudo` alongside deterministic PTY prompt synchronization, while release checks reliably fall back to the read-only GitHub Releases API and self-updates execute in a transient `systemd-run` unit outside the service's read-only mount namespace and cgroup.

## Highlights & Enhancements

### 1. Fixed Non-Root Sudo Unlock on Hardened Systemd Hosts (`systemd/vigil.service`, `install.sh`, `main.py`)
- **Restored Setuid Execution Under Hardened Sandboxing**: Removed `ProtectKernelTunables=yes` and `ProtectKernelModules=yes` from `systemd/vigil.service` and `install.sh` (which silently forced kernel `NoNewPrivs=1` in systemd and stripped setuid-root from `/bin/su` and `/usr/bin/sudo`), while preserving `User=vigil`, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=true`, `ProtectControlGroups=yes`, and `NoNewPrivileges=no`.
- **Deterministic PTY `su` Prompt Synchronization**: Upgraded `_run_pty_su_command()` with controlling TTY binding (`TIOCSCTTY`), `LC_ALL=C`, and deterministic `__VIGIL_SUDO_PROMPT__` sentinel synchronization, eliminating the 80ms PAM timing race condition.
- **Runtime `NoNewPrivs=1` Diagnostics**: Added `/proc/self/status` `NoNewPrivs=1` runtime detection (`_has_kernel_no_new_privs()`) surfacing clear remediation instructions and the `no_new_privs` status flag.

### 2. Always-Reliable GitHub Release Detection (`main.py`)
- **Stale-Tag & Read-Only Repo Fallback**: Updated `check_for_release_update()` to query the read-only GitHub Releases API whenever local `git fetch` fails or local tags do not contain a newer release—working reliably on non-root `ProtectSystem=strict` deployments and `.deb` installs without `.git`.
- **Source & Release Link Metadata**: Added `update_source` (`"github_api"` | `"git"`) and `release_url` fields to the update check payload so the UI and operators have direct visibility into where a release was discovered.

### 3. Hardened 1-Click Self-Update via `systemd-run` (`main.py`, `api.py`)
- **Privilege & Semver Validation**: `apply_release_update()` enforces `PrivilegeManager` sudo elevation (`403 PRIVILEGE_REQUIRED`, triggering the UI sudo modal automatically) and validates strict semver tags (returning HTTP `400` on invalid tags).
- **Out-of-Sandbox `systemd-run` Execution**: Launches the self-update script via `systemd-run` outside `vigil.service`'s `ProtectSystem=strict` mount namespace and cgroup (with a `/bin/bash -c` fallback when `systemd-run` is unavailable), recording `system.update.apply` audit events.
- **Git & `.deb` Installation Paths**: Supports both Git deployments (`safe.directory`, `git fetch --tags --force`, `git checkout -f`, `UV_PYTHON_INSTALL_DIR` non-root `uv` sync, `chmod -R a+rX`, `vigil` directory permissions, `systemd/vigil.service` sync, `daemon-reload`, and delayed restart) and Debian `.deb` installations (downloading `vigil_<version>_all.deb` and applying via `dpkg -i`).

## Reliability & Fixes
- **Hardened Self-Update & Privilege Regression Suites (`tests/test_self_update_hardened.py`, `tests/test_privileges_and_packaging.py`)**: Verified stale local git tags, read-only `0555` repository directories, `403 PRIVILEGE_REQUIRED` enforcement, semver injection guards, `systemd-run` Git and `.deb` self-update flows, `NoNewPrivs` detection, PTY `su` prompt sentinel synchronization, and audit logging.
- **Cross-Tier Quality Gate**: Verified with `node --check static/app.js`, cross-tier contract validation (`0` contract errors, `0` shell syntax errors, `0` duplicate HTML IDs), Public Repo Hygiene audit (`0` personal identifiers), and **547/547** passing tests (plus **8/8** passing subtests) with **0 failures** in `pytest`.
