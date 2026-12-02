# Release v1.5.1: Non-Root Upgrade Hotfix, `vigil update` Fix & End-to-End Install/Upgrade Testing

## Overview
Vigil v1.5.1 is a reliability hotfix release resolving systemd user/group startup failures (`status=217/USER` and `status=216/GROUP`), legacy SQLite database migration gaps, and Python package manager path issues (`No module named pip`) when upgrading existing root-mode hosts to the unprivileged `vigil` service account introduced in v1.5.0. It also introduces an automated, isolated end-to-end install and upgrade test suite covering both `install.sh` and native Debian `.deb` lifecycle hooks.

## Highlights & Enhancements

### 1. Seamless Root-to-Non-Root Host Upgrade & SQLite Migration (`status=217/USER` & `status=216/GROUP` Fix)
- **Automatic Unprivileged Account & Permission Provisioning**: Both `install.sh` and `/usr/local/bin/vigil update` now automatically create the unprivileged `vigil:vigil` system user and group if missing, add `vigil` only to supplementary groups that exist on the host (`docker`, `systemd-journal`, `adm`, `disk`), recursively assign ownership of state directories (`/var/lib/vigil`, `/var/lib/raidcheck`, `/var/log/vigil`, `/opt/vigil/stacks`) to `vigil:vigil`, secure `/etc/vigil/vigil.env` (`0640`, `root:vigil`), and run `systemctl daemon-reload` prior to restarting `vigil.service`.
- **Docker-Optional Systemd Service Hardening**: Scoped `SupplementaryGroups=systemd-journal adm` in `systemd/vigil.service` so hosts without Docker installed never fail startup with `status=216/GROUP`, while hosts with Docker receive socket access via `usermod -aG docker vigil`.
- **Automatic Legacy SQLite State Migration**: Both `install.sh` and `packaging/debian/postinst` automatically copy `/var/lib/raidcheck/raid_monitor.sqlite3` (along with `-wal`, `-shm`, and `-journal` sidecar files) to `/var/lib/vigil/raidcheck.sqlite3` when absent, preserving existing users, registries, schedules, and alert history across upgrades.

### 2. Reliable `sudo vigil update` Execution (`ensurepip` & `uv` PATH Fix)
- **Resilient Update PATH & Pip Bootstrap**: `/usr/local/bin/vigil` now exports `PATH="/usr/local/bin:/root/.local/bin:$PATH"` so `uv` is reliably discovered under `sudo`'s restricted `secure_path`. When `uv` is unavailable, it automatically bootstraps `ensurepip --upgrade` before running `pip install -e .`, preventing `/opt/vigil/.venv/bin/python: No module named pip` errors.

### 3. End-to-End Executable Install & Upgrade Test Suite
- **Isolated Sysroot Testability Hooks**: Added opt-in `VIGIL_SYSROOT` and `VIGIL_SKIP_*` environment hooks (defaulting cleanly to standard production host behavior when unset) across `install.sh` and `packaging/debian/postinst`.
- **Comprehensive Lifecycle Verification (`tests/test_install_and_upgrade.py`)**: Added 5 end-to-end execution tests validating fresh `install.sh` provisioning, legacy root-to-non-root `vigil update` upgrades with real SQLite row migration, `ensurepip` fallback behavior, `packaging/debian/postinst configure` execution, and `.deb` archive inspection (`dpkg-deb -c/-I/-e`).

## Reliability & Fixes
- **Expanded Packaging & Upgrade Regression Coverage**: Updated `tests/test_privileges_and_packaging.py` and added `tests/test_install_and_upgrade.py` to continuously validate systemd unit directives, idempotent non-root provisioning, and upgrade paths.
- **100% QA Quality Gate Pass**: Verified with `node --check static/app.js`, shell syntax validation (`bash -n install.sh`, `sh -n packaging/debian/postinst`), cross-tier contract checks, and **519/519** passing tests (plus **8/8** passing subtests) with **0 failures** in `pytest`.
