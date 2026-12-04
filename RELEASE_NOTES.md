# Release v1.7.3: Hardened Systemd Namespace Escape, Streaming Privileges & 18-Endpoint Audit

## Overview
Vigil v1.7.3 resolves `ProtectSystem=strict` read-only filesystem blocks across privileged host mutations, introduces real-time PTY/sudo streaming via `PrivilegeManager.stream_privileged()`, hardens OS and Python package upgrades with atomic `uv.lock` rollback, and completes an 18-endpoint hardened-runtime audit.

## Highlights & Enhancements

### 1. Systemd `ProtectSystem=strict` Namespace Escape (`main.py`, `packaging/debian/vigil.sudoers.example`)
- **Automatic `systemd-run` Wrapping & Read-Only Mount Detection**: Added `_has_readonly_system_mount()` (via `os.statvfs` `ST_RDONLY`), `_extract_env_overrides()` (preserving explicit override dicts and `_ALWAYS_FORWARD_PRIVILEGED_ENV_KEYS` across `sudo` `env_reset` and `systemd-run` boundaries), `_needs_systemd_namespace_escape()`, and `_wrap_cmd_for_systemd_namespace()` to transparently wrap privileged host commands inside `systemd-run --pipe --wait --quiet --collect` (preserving `--working-directory` and validated `--setenv` overrides without double-wrapping `systemd-run`) only when running inside a systemd service with a read-only system mount, avoiding unnecessary wrapping on non-sandboxed systemd hosts.
- **Scoped Sudoers Compatibility**: Added `_scoped_sudoers_allows_systemd_run()` so command-scoped `sudoers_scoped` hosts do not break on unpermitted `systemd-run` invocations, and documented Option A vs. Option B (`ProtectSystem=strict`) in `packaging/debian/vigil.sudoers.example` (`visudo`-verified).

### 2. Real-Time Privileged Streaming (`PrivilegeManager.stream_privileged` in `main.py`)
- **Full Privilege Mode Parity for Streaming**: Added `PrivilegeManager.stream_privileged()` supporting root execution, cross-user PTY `su`/`sudo` (with PTY `ECHO` disabled, handling both `_SUDO_PTY_SENTINEL` password prompts and `NOPASSWD` sudoers, fast abort on incorrect sudo passwords, and password redaction), same-user `sudo -S`, and `sudo -n`.
- **Timeout & Session Safety**: Enforces `asyncio.TimeoutError` process termination (`exit 124`) and automatically wipes invalid elevation sessions into `PrivilegeRequiredError`.

### 3. Hardened OS & Python Package Upgrades + Atomic `uv.lock` Rollback (`main.py`, `api.py`)
- **Privileged Package Upgrade Streaming**: Routed OS package upgrades (`PackageManager.run_upgrade_stream()`) and Python package upgrades (`upgrade_python_packages()` and `upgrade_python_packages_stream()`) through `PrivilegeManager.stream_privileged()` / `run_privileged()` with `UV_PYTHON_INSTALL_DIR`, `chmod -R a+rX REPO_DIR`, and `systemd-run --no-block --collect` delayed service restarts.
- **Atomic `uv.lock` Rollback on Read-Only Repos**: Added `PackageManager._restore_uv_lock_snapshot()` for safe rollback on read-only `0555` `REPO_DIR` / `EROFS` mounts using chunked `zlib` + `base64` atomic `os.replace` via `run_privileged()`, avoiding `PrivateTmp=true` and `ARG_MAX` limits.
- **Pre-Stream Privilege Enforcement**: Confirmed all streaming upgrade endpoints in `api.py` enforce `ensure_privileged()` before `StreamingResponse` starts, preserving global `apiFetch()` HTTP `403` re-auth and replay.

### 4. 18-Endpoint Hardened Runtime Audit (`main.py`)
- **Self-Update & Docker Installer Hardening**: Updated `docker.install` (`mktemp` + `trap` + `--no-block --collect`) and `update.apply` (`--no-block --collect`).
- **Read-Only Fallback & Fail2Ban Privilege Routing**: Updated `backups.restore` (`restore_backup_archive`) to fall back to `_run_host_privileged_cmd` on `EROFS` / `EACCES` / `EPERM`, and routed `fail2ban-client status sshd` in `ssh.ban` (`manage_ssh_ip_ban`) through `_run_host_privileged_cmd` when `session_key` is active.

## Reliability & Fixes
- **SHA-Pinned Trunk Release CI Monitoring (`scripts/trunk_release.sh`)**: Pinned pre-merge and post-merge GitHub Actions CI monitoring to the exact commit SHA and branch so release verification never matches stale CI runs.
- **Systemd Namespace & Streaming Privileges Test Suite (`tests/test_systemd_namespace_and_streaming_privileges.py`, `tests/test_trunk_release_script.py`)**: Added dedicated tests covering read-only mount detection, privileged env forwarding, systemd namespace escape, scoped sudoers handling, PTY/sudo streaming, atomic `uv.lock` rollback, hardened-runtime endpoint audits, and SHA-pinned release watch guards.
- **Cross-Tier Quality Gate**: Verified with `572` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`76` API routes / `814` DOM IDs aligned), `visudo` parse OK, `0` syntax errors, and a clean Public Repo Hygiene audit.
