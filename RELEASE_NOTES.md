# Release v1.5.2: Non-Root `uv` Virtualenv Isolation & Ubuntu 22.04 Python 3.11 Provisioning

## Overview
Vigil v1.5.2 is a targeted reliability hotfix resolving systemd `status=203/EXEC` (`Permission denied`) startup failures on hosts where `uv` created `.venv/bin/python` as a symlink into a private `0700` `/root/` or `0750` `/home/` directory inaccessible to the unprivileged `vigil` service user. It also introduces automatic `uv`-managed Python 3.11 provisioning inside the installation directory for hosts running older system Python versions (such as Ubuntu 22.04 with Python 3.10) and self-healing virtualenv repair during `vigil update`.

## Highlights & Enhancements

### 1. Non-Root `uv` Virtualenv Isolation (`status=203/EXEC` Fix)
- **System Python Resolution & Shared Toolchain Directory**: `install.sh` now resolves the system Python binary explicitly (`SYS_PYTHON`, `SYS_PY_MAJOR`/`SYS_PY_MINOR`) and sets `UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python"`. On hosts with system Python `>= 3.11`, virtualenvs are created with `--python-preference only-system --python "$SYS_PYTHON"` so `.venv/bin/python` never points into private `/root/.local/share/uv` or `/home/*` user caches.
- **Automatic Python 3.11 Provisioning for Ubuntu 22.04 (< 3.11)**: On distributions with system Python `< 3.11` (such as Ubuntu 22.04 with Python 3.10), `install.sh` and `vigil update` automatically provision `uv`-managed Python 3.11 directly inside `${INSTALL_DIR}/.uv-python`, keeping the interpreter self-contained and accessible to the `vigil` user.
- **Explicit Non-Root Read/Execute Permissions**: Added `chmod a+rX` / `chmod -R a+rX` across `${INSTALL_DIR}`, `.venv`, `.uv-python`, and `static` (along with `chmod a+r` on `main.py`, `api.py`, and `pyproject.toml`) so the unprivileged `vigil` service account always has read and execute traversal permissions regardless of root `umask`.

### 2. Self-Healing `vigil update` Virtualenv Repair
- **Automatic Broken & Private Symlink Detection**: `/usr/local/bin/vigil update` now inspects `.venv/bin/python` (via both `readlink -f` and `readlink`) and automatically rebuilds the virtualenv if the symlink is dangling or targets `/root/*` or `/home/*`, applying proper `a+rX` permissions before running `systemctl daemon-reload` and restarting `vigil.service`.

## Reliability & Fixes
- **Expanded E2E Install & Upgrade Regression Coverage**: Added `test_6_vigil_update_repairs_root_symlinked_uv_venv` and `test_7_ubuntu_2204_python310_provisions_uv_python311_and_repairs_home_symlink` in `tests/test_install_and_upgrade.py` verifying `/root/*` and `/home/*` symlink repair, `UV_PYTHON_INSTALL_DIR` isolation, Ubuntu 22.04 Python 3.10 fallback to `uv`-managed Python 3.11, and non-root `a+rX` permissions.
- **100% QA Quality Gate Pass**: Verified with `node --check static/app.js`, shell syntax validation (`bash -n install.sh`, `sh -n packaging/debian/postinst`), cross-tier contract checks (`0` errors), and **521/521** passing tests (plus **8/8** passing subtests) with **0 failures** in `pytest`.
