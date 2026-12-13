#!/usr/bin/env bash
# ==============================================================================
# Vigil — Automated Installer and Systemd Service Setup
# https://github.com/tony-vs-code/vigil
# ==============================================================================
set -euo pipefail

REPO_URL="https://github.com/tony-vs-code/vigil.git"
VIGIL_SYSROOT="${VIGIL_SYSROOT:-}"
VIGIL_SKIP_ROOT_CHECK="${VIGIL_SKIP_ROOT_CHECK:-0}"
VIGIL_SKIP_SYS_PKGS="${VIGIL_SKIP_SYS_PKGS:-0}"
DEFAULT_INSTALL_DIR="/opt/vigil"
CUSTOM_DIR=false
DEFAULT_PORT=8000
IN_PLACE=false
PORT="$DEFAULT_PORT"

# Parse CLI arguments
while [[ $# -gt 0 ]]; do
    case "$1" in
        --in-place)
            IN_PLACE=true
            shift
            ;;
        --port)
            PORT="$2"
            shift 2
            ;;
        --dir)
            DEFAULT_INSTALL_DIR="$2"
            CUSTOM_DIR=true
            shift 2
            ;;
        -h|--help)
            echo "Usage: sudo ./install.sh [options]"
            echo ""
            echo "Options:"
            echo "  --in-place       Install service pointing to current repository directory"
            echo "  --port <port>    Web dashboard port (default: 8000)"
            echo "  --dir <path>     Target installation directory (default: /opt/vigil)"
            echo "  -h, --help       Show this help message"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

# Root privilege check
if [ "${VIGIL_SKIP_ROOT_CHECK}" != "1" ] && [ "$EUID" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        echo "==> Elevating privileges with sudo..."
        exec sudo bash "$0" "$@"
    else
        echo "ERROR: This installer must be run as root or with sudo." >&2
        exit 1
    fi
fi

echo "================================================================================"
echo "                   Vigil — System Operations & Observability                    "
echo "================================================================================"
echo "==> Starting automated installation..."

# OS and Distro Detection
DISTRO="unknown"
if [ -f "${VIGIL_SYSROOT}/etc/os-release" ]; then
    . "${VIGIL_SYSROOT}/etc/os-release"
    DISTRO="${ID:-unknown}"
elif [ -f /etc/os-release ]; then
    . /etc/os-release
    DISTRO="${ID:-unknown}"
fi

echo "==> Detected OS: ${PRETTY_NAME:-$DISTRO} ($(uname -m))"

# Install System Prerequisites
if [ "${VIGIL_SKIP_SYS_PKGS}" != "1" ]; then
    echo "==> Checking required system packages..."
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq python3 python3-venv python3-pip curl git ca-certificates >/dev/null
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y -q python3 python3-pip curl git ca-certificates
    elif command -v yum >/dev/null 2>&1; then
        yum install -y -q python3 python3-pip curl git ca-certificates
    elif command -v pacman >/dev/null 2>&1; then
        pacman -Sy --noconfirm python python-pip curl git ca-certificates >/dev/null
    else
        echo "==> Notice: Unsupported package manager. Please ensure Python >= 3.10, curl, and git are installed."
    fi
fi

# Ensure Python version is >= 3.10
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 could not be found." >&2
    exit 1
fi

PY_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJOR=$(echo "$PY_VER" | cut -d. -f1)
PY_MINOR=$(echo "$PY_VER" | cut -d. -f2)
if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]; }; then
    echo "ERROR: Vigil requires Python 3.10 or newer (detected Python $PY_VER)." >&2
    exit 1
fi
echo "==> Verified Python version: $PY_VER"

# Ensure Astral uv is installed (fast package management)
if ! command -v uv >/dev/null 2>&1 \
    && [ ! -f "${VIGIL_SYSROOT}/root/.local/bin/uv" ] \
    && [ ! -f "${VIGIL_SYSROOT}/usr/local/bin/uv" ]; then
    echo "==> Installing uv package manager..."
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="${VIGIL_SYSROOT}/usr/local/bin" sh || true
fi

# Ensure uv is in PATH for this script session
if [ -n "$VIGIL_SYSROOT" ]; then
    export PATH="${VIGIL_SYSROOT}/usr/local/bin:${VIGIL_SYSROOT}/root/.local/bin:$PATH"
else
    export PATH="/usr/local/bin:/root/.local/bin:$PATH"
fi

if command -v uv >/dev/null 2>&1; then
    echo "==> Using uv package manager ($(uv --version))"
    USE_UV=true
else
    echo "==> uv not found; falling back to python3 -m venv."
    USE_UV=false
fi

# Target Directory Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IS_LOCAL_REPO=false
if [ -f "$SCRIPT_DIR/pyproject.toml" ] && [ -f "$SCRIPT_DIR/main.py" ]; then
    IS_LOCAL_REPO=true
fi

if [ "$IN_PLACE" = "true" ] && [ "$IS_LOCAL_REPO" = "true" ]; then
    INSTALL_DIR="$SCRIPT_DIR"
    echo "==> Installing in-place at repository path: $INSTALL_DIR"
else
    if [ "$CUSTOM_DIR" = "false" ] && [ -n "$VIGIL_SYSROOT" ]; then
        INSTALL_DIR="${VIGIL_SYSROOT}${DEFAULT_INSTALL_DIR}"
    else
        INSTALL_DIR="$DEFAULT_INSTALL_DIR"
    fi
    echo "==> Target installation directory: $INSTALL_DIR"
    mkdir -p "$INSTALL_DIR"

    if [ "$IS_LOCAL_REPO" = "true" ] && [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
        echo "==> Copying application files to $INSTALL_DIR..."
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --exclude='.venv' --exclude='.git' --exclude='.agents' --exclude='__pycache__' "$SCRIPT_DIR/" "$INSTALL_DIR/"
        else
            cp -r "$SCRIPT_DIR/." "$INSTALL_DIR/"
            rm -rf "$INSTALL_DIR/.venv" "$INSTALL_DIR/.git" "$INSTALL_DIR/.agents"
        fi
    elif [ ! -f "$INSTALL_DIR/pyproject.toml" ]; then
        echo "==> Cloning Vigil repository from $REPO_URL..."
        git clone "$REPO_URL" "$INSTALL_DIR"
    else
        echo "==> Found existing installation in $INSTALL_DIR. Pulling latest release..."
        (cd "$INSTALL_DIR" && git pull --ff-only origin main || true)
    fi
fi

# Build Virtual Environment and Dependencies
echo "==> Setting up Python virtual environment and dependencies in $INSTALL_DIR..."
cd "$INSTALL_DIR"

SYS_PYTHON="$(command -v python3)"
if [ -z "$VIGIL_SYSROOT" ] && [ -x /usr/bin/python3 ]; then
    SYS_PYTHON="/usr/bin/python3"
fi
SYS_PY_VER=$("$SYS_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "${PY_MAJOR:-3}.${PY_MINOR:-11}")
SYS_PY_MAJOR=$(echo "$SYS_PY_VER" | cut -d. -f1)
SYS_PY_MINOR=$(echo "$SYS_PY_VER" | cut -d. -f2)

if [ "$USE_UV" = "true" ]; then
    export UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python"
    if [ "$SYS_PY_MAJOR" -gt 3 ] || { [ "$SYS_PY_MAJOR" -eq 3 ] && [ "$SYS_PY_MINOR" -ge 11 ]; }; then
        if ! UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" uv venv --clear --python-preference only-system --python "$SYS_PYTHON" "$INSTALL_DIR/.venv"; then
            UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" uv venv --clear --python "$SYS_PYTHON" "$INSTALL_DIR/.venv"
        fi
    else
        echo "==> System Python is ${SYS_PY_VER} (< 3.11); provisioning uv-managed Python 3.11 in ${INSTALL_DIR}/.uv-python..."
        UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" uv venv --clear --python 3.11 "$INSTALL_DIR/.venv"
    fi
    UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" uv pip install --python "$INSTALL_DIR/.venv/bin/python" -e .
else
    "$SYS_PYTHON" -m venv "$INSTALL_DIR/.venv"
    "$INSTALL_DIR/.venv/bin/pip" install --upgrade pip setuptools wheel
    "$INSTALL_DIR/.venv/bin/pip" install -e .
fi

# Ensure Configuration Directory Exists
mkdir -p "${VIGIL_SYSROOT}/etc/vigil"
if [ ! -f "${VIGIL_SYSROOT}/etc/vigil/vigil.env" ]; then
    echo "==> Generating initial environment configuration at ${VIGIL_SYSROOT}/etc/vigil/vigil.env..."
    cat <<EOF > "${VIGIL_SYSROOT}/etc/vigil/vigil.env"
# Vigil Host Operations Environment Configuration
PYTHONUNBUFFERED=1
PORT=${PORT}
HOST=0.0.0.0
EOF
fi

ensure_vigil_user_and_dirs() {
    local target_dir="${1:-$INSTALL_DIR}"
    echo "==> Ensuring unprivileged 'vigil' service user and directories..."
    if ! getent group vigil >/dev/null 2>&1; then
        addgroup --system vigil >/dev/null 2>&1 || groupadd --system vigil
    fi
    if ! id -u vigil >/dev/null 2>&1; then
        adduser --system --ingroup vigil --home /var/lib/vigil \
            --no-create-home --shell /usr/sbin/nologin vigil >/dev/null 2>&1 \
            || useradd --system --gid vigil --home-dir /var/lib/vigil \
                --shell /usr/sbin/nologin vigil
    fi

    for g in docker systemd-journal adm disk video render; do
        if getent group "$g" >/dev/null 2>&1; then
            usermod -aG "$g" vigil >/dev/null 2>&1 || true
        fi
    done

    mkdir -p \
        "${VIGIL_SYSROOT}/var/lib/vigil" \
        "${VIGIL_SYSROOT}/var/lib/raidcheck" \
        "${VIGIL_SYSROOT}/var/log/vigil" \
        "${target_dir}/stacks"
    chown -R vigil:vigil \
        "${VIGIL_SYSROOT}/var/lib/vigil" \
        "${VIGIL_SYSROOT}/var/lib/raidcheck" \
        "${VIGIL_SYSROOT}/var/log/vigil" \
        "${target_dir}/stacks"
    chmod 0750 \
        "${VIGIL_SYSROOT}/var/lib/vigil" \
        "${VIGIL_SYSROOT}/var/lib/raidcheck" \
        "${VIGIL_SYSROOT}/var/log/vigil" \
        "${target_dir}/stacks"

    chmod a+rX "$target_dir"
    if [ -d "${target_dir}/.venv" ]; then
        chmod -R a+rX "${target_dir}/.venv"
    fi
    if [ -d "${target_dir}/.uv-python" ]; then
        chmod -R a+rX "${target_dir}/.uv-python"
    fi
    for app_item in "${target_dir}/main.py" "${target_dir}/api.py" "${target_dir}/pyproject.toml"; do
        if [ -f "$app_item" ]; then
            chmod a+r "$app_item"
        fi
    done
    if [ -d "${target_dir}/static" ]; then
        chmod -R a+rX "${target_dir}/static"
    fi

    mkdir -p "${VIGIL_SYSROOT}/etc/vigil"
    chown root:vigil "${VIGIL_SYSROOT}/etc/vigil"
    chmod 0750 "${VIGIL_SYSROOT}/etc/vigil"
    if [ -f "${VIGIL_SYSROOT}/etc/vigil/vigil.env" ]; then
        chown root:vigil "${VIGIL_SYSROOT}/etc/vigil/vigil.env"
        chmod 0640 "${VIGIL_SYSROOT}/etc/vigil/vigil.env"
    fi

    if [ -f "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3" ] && [ ! -f "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3" ]; then
        echo "==> Migrating legacy database from /var/lib/raidcheck/raid_monitor.sqlite3 to /var/lib/vigil/raidcheck.sqlite3..."
        cp -a "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3" "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3"
        for sidecar in -wal -shm -journal; do
            if [ -f "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3${sidecar}" ]; then
                cp -a "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3${sidecar}" "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3${sidecar}"
            fi
        done
        chown -R vigil:vigil "${VIGIL_SYSROOT}/var/lib/vigil"
    fi
}

ensure_vigil_user_and_dirs "$INSTALL_DIR"

SUPP_GROUPS=""
for g in docker systemd-journal adm; do
    if getent group "$g" >/dev/null 2>&1; then
        SUPP_GROUPS="${SUPP_GROUPS:+${SUPP_GROUPS} }${g}"
    fi
done

# Install Systemd Service Unit
echo "==> Installing systemd service unit (${VIGIL_SYSROOT}/etc/systemd/system/vigil.service)..."
mkdir -p "${VIGIL_SYSROOT}/etc/systemd/system"
{
    cat <<EOF
[Unit]
Description=Vigil — Linux Host Operations & Observability Suite
Documentation=https://github.com/tony-vs-code/vigil
After=network.target

[Service]
Type=simple
User=vigil
Group=vigil
EOF
    if [ -n "$SUPP_GROUPS" ]; then
        echo "SupplementaryGroups=${SUPP_GROUPS}"
    fi
    cat <<EOF
WorkingDirectory=${INSTALL_DIR}
Environment="PYTHONUNBUFFERED=1"
Environment="RAID_STATE_DB=${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3"
EnvironmentFile=-${VIGIL_SYSROOT}/etc/vigil/vigil.env
ExecStart=${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py web --host 0.0.0.0 --port ${PORT}
Restart=always
RestartSec=5
TimeoutStopSec=10
LimitNOFILE=65536

# Principle of Least Privilege hardening
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=true
ProtectControlGroups=yes
ReadWritePaths=${VIGIL_SYSROOT}/var/lib/vigil ${VIGIL_SYSROOT}/var/lib/raidcheck ${VIGIL_SYSROOT}/var/log/vigil ${INSTALL_DIR}/stacks
# ProtectKernelTunables/ProtectKernelModules are intentionally omitted because systemd
# implicitly forces NoNewPrivileges=yes when they are enabled, blocking interactive su/sudo elevation.
NoNewPrivileges=no

[Install]
WantedBy=multi-user.target
EOF
} > "${VIGIL_SYSROOT}/etc/systemd/system/vigil.service"

# Install Vigil CLI Helper Symlink
echo "==> Installing 'vigil' command-line helper at ${VIGIL_SYSROOT}/usr/local/bin/vigil..."
mkdir -p "${VIGIL_SYSROOT}/usr/local/bin"
cat <<'EOF' > "${VIGIL_SYSROOT}/usr/local/bin/vigil"
#!/usr/bin/env bash
set -e

VIGIL_SYSROOT="${VIGIL_SYSROOT:-}"
if [ -n "$VIGIL_SYSROOT" ]; then
    export PATH="${VIGIL_SYSROOT}/usr/local/bin:${VIGIL_SYSROOT}/root/.local/bin:$PATH"
else
    export PATH="/usr/local/bin:/root/.local/bin:$PATH"
fi

INSTALL_DIR="${VIGIL_SYSROOT}/opt/vigil"
if [ ! -d "$INSTALL_DIR" ] && [ -f "${VIGIL_SYSROOT}/etc/systemd/system/vigil.service" ]; then
    INSTALL_DIR=$(grep '^WorkingDirectory=' "${VIGIL_SYSROOT}/etc/systemd/system/vigil.service" | head -n1 | cut -d= -f2)
fi

PYTHON_EXEC="${INSTALL_DIR}/.venv/bin/python"
MAIN_SCRIPT="${INSTALL_DIR}/main.py"

case "${1:-}" in
    status)
        systemctl status vigil.service
        ;;
    start)
        systemctl start vigil.service
        ;;
    stop)
        systemctl stop vigil.service
        ;;
    restart)
        systemctl restart vigil.service
        ;;
    logs)
        shift || true
        journalctl -u vigil.service -f "$@"
        ;;
    update)
        echo "==> Updating Vigil to latest release..."
        cd "$INSTALL_DIR"
        git pull origin main --tags

        if ! getent group vigil >/dev/null 2>&1; then
            addgroup --system vigil >/dev/null 2>&1 || groupadd --system vigil
        fi
        if ! id -u vigil >/dev/null 2>&1; then
            adduser --system --ingroup vigil --home /var/lib/vigil \
                --no-create-home --shell /usr/sbin/nologin vigil >/dev/null 2>&1 \
                || useradd --system --gid vigil --home-dir /var/lib/vigil \
                    --shell /usr/sbin/nologin vigil
        fi
        for g in docker systemd-journal adm disk video render; do
            if getent group "$g" >/dev/null 2>&1; then
                usermod -aG "$g" vigil >/dev/null 2>&1 || true
            fi
        done

        mkdir -p \
            "${VIGIL_SYSROOT}/var/lib/vigil" \
            "${VIGIL_SYSROOT}/var/lib/raidcheck" \
            "${VIGIL_SYSROOT}/var/log/vigil" \
            "${INSTALL_DIR}/stacks"
        chown -R vigil:vigil \
            "${VIGIL_SYSROOT}/var/lib/vigil" \
            "${VIGIL_SYSROOT}/var/lib/raidcheck" \
            "${VIGIL_SYSROOT}/var/log/vigil" \
            "${INSTALL_DIR}/stacks"
        chmod 0750 \
            "${VIGIL_SYSROOT}/var/lib/vigil" \
            "${VIGIL_SYSROOT}/var/lib/raidcheck" \
            "${VIGIL_SYSROOT}/var/log/vigil" \
            "${INSTALL_DIR}/stacks"

        mkdir -p "${VIGIL_SYSROOT}/etc/vigil"
        chown root:vigil "${VIGIL_SYSROOT}/etc/vigil"
        chmod 0750 "${VIGIL_SYSROOT}/etc/vigil"
        if [ -f "${VIGIL_SYSROOT}/etc/vigil/vigil.env" ]; then
            chown root:vigil "${VIGIL_SYSROOT}/etc/vigil/vigil.env"
            chmod 0640 "${VIGIL_SYSROOT}/etc/vigil/vigil.env"
        fi

        if [ -f "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3" ] && [ ! -f "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3" ]; then
            echo "==> Migrating legacy database to /var/lib/vigil/raidcheck.sqlite3..."
            cp -a "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3" "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3"
            for sidecar in -wal -shm -journal; do
                if [ -f "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3${sidecar}" ]; then
                    cp -a "${VIGIL_SYSROOT}/var/lib/raidcheck/raid_monitor.sqlite3${sidecar}" "${VIGIL_SYSROOT}/var/lib/vigil/raidcheck.sqlite3${sidecar}"
                fi
            done
            chown -R vigil:vigil "${VIGIL_SYSROOT}/var/lib/vigil"
        fi

        if [ -f "${INSTALL_DIR}/systemd/vigil.service" ] && [ -f "${VIGIL_SYSROOT}/etc/systemd/system/vigil.service" ]; then
            chmod 0644 "${VIGIL_SYSROOT}/etc/systemd/system/vigil.service"
        fi

        UV_BIN="$(command -v uv 2>/dev/null || true)"
        if [ -z "$UV_BIN" ] && [ -x "${VIGIL_SYSROOT}/usr/local/bin/uv" ]; then
            UV_BIN="${VIGIL_SYSROOT}/usr/local/bin/uv"
        elif [ -z "$UV_BIN" ] && [ -x "${VIGIL_SYSROOT}/root/.local/bin/uv" ]; then
            UV_BIN="${VIGIL_SYSROOT}/root/.local/bin/uv"
        fi

        RESOLVED_PY="$(readlink -f "$PYTHON_EXEC" 2>/dev/null || readlink "$PYTHON_EXEC" 2>/dev/null || true)"
        RAW_LINK_PY="$(readlink "$PYTHON_EXEC" 2>/dev/null || true)"
        NEEDS_VENV_REBUILD=false
        if [ -L "$PYTHON_EXEC" ] && [ ! -e "$PYTHON_EXEC" ]; then
            NEEDS_VENV_REBUILD=true
        fi
        case "$RESOLVED_PY" in
            /root/*|/home/*|"${VIGIL_SYSROOT}/root/"*|"${VIGIL_SYSROOT}/home/"*)
                NEEDS_VENV_REBUILD=true
                ;;
        esac
        case "$RAW_LINK_PY" in
            /root/*|/home/*|"${VIGIL_SYSROOT}/root/"*|"${VIGIL_SYSROOT}/home/"*)
                NEEDS_VENV_REBUILD=true
                ;;
        esac

        if [ "$NEEDS_VENV_REBUILD" = "true" ]; then
            SYS_PYTHON="$(command -v python3)"
            if [ -z "$VIGIL_SYSROOT" ] && [ -x /usr/bin/python3 ]; then
                SYS_PYTHON="/usr/bin/python3"
            fi
            SYS_PY_VER=$("$SYS_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "3.10")
            SYS_PY_MAJOR=$(echo "$SYS_PY_VER" | cut -d. -f1)
            SYS_PY_MINOR=$(echo "$SYS_PY_VER" | cut -d. -f2)
            echo "==> Detected broken or private venv Python; recreating $INSTALL_DIR/.venv..."
            if [ -n "$UV_BIN" ]; then
                export UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python"
                if [ "$SYS_PY_MAJOR" -gt 3 ] || { [ "$SYS_PY_MAJOR" -eq 3 ] && [ "$SYS_PY_MINOR" -ge 11 ]; }; then
                    if ! UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" "$UV_BIN" venv --clear --python-preference only-system --python "$SYS_PYTHON" "$INSTALL_DIR/.venv"; then
                        UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" "$UV_BIN" venv --clear --python "$SYS_PYTHON" "$INSTALL_DIR/.venv"
                    fi
                else
                    UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" "$UV_BIN" venv --clear --python 3.11 "$INSTALL_DIR/.venv"
                fi
            else
                rm -rf "$INSTALL_DIR/.venv"
                "$SYS_PYTHON" -m venv "$INSTALL_DIR/.venv"
            fi
        fi

        if [ -n "$UV_BIN" ]; then
            UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python" "$UV_BIN" pip install --python "$PYTHON_EXEC" -e .
        else
            if ! "$PYTHON_EXEC" -m pip --version >/dev/null 2>&1; then
                "$PYTHON_EXEC" -m ensurepip --upgrade || true
            fi
            "$PYTHON_EXEC" -m pip install -e .
        fi

        chmod a+rX "$INSTALL_DIR"
        if [ -d "${INSTALL_DIR}/.venv" ]; then
            chmod -R a+rX "${INSTALL_DIR}/.venv"
        fi
        if [ -d "${INSTALL_DIR}/.uv-python" ]; then
            chmod -R a+rX "${INSTALL_DIR}/.uv-python"
        fi

        systemctl daemon-reload
        systemctl restart vigil.service
        echo "==> Vigil updated and restarted successfully!"
        ;;
    help|--help|-h|"")
        echo "Vigil — Linux Host Operations & Observability Suite"
        echo ""
        echo "Usage: vigil <command> [arguments]"
        echo ""
        echo "Service Commands:"
        echo "  status       Check systemd service status"
        echo "  start        Start background Vigil service"
        echo "  stop         Stop background Vigil service"
        echo "  restart      Restart background Vigil service"
        echo "  logs         Stream live journald service logs"
        echo "  update       Pull latest release, upgrade dependencies, and restart"
        echo ""
        echo "Application Commands:"
        echo "  create-user <username>   Create admin credentials"
        echo "  test-notification        Trigger test delivery across notification channels"
        echo "  logs                     Inspect recent alert history audit logs"
        echo "  status                   Inspect alert schedule and next delivery times"
        ;;
    *)
        cd "$INSTALL_DIR"
        "$PYTHON_EXEC" "$MAIN_SCRIPT" "$@"
        ;;
esac
EOF
chmod +x "${VIGIL_SYSROOT}/usr/local/bin/vigil"

# Clean up legacy services from previous versions (SystemAlerts / RaidCheck)
echo "==> Checking for legacy service units..."
for legacy_svc in raidcheck.service raidcheck-web.service systemalerts.service systemalerts-web.service; do
    if systemctl is-active --quiet "$legacy_svc" 2>/dev/null; then
        echo "==> Stopping legacy service: $legacy_svc..."
        systemctl stop "$legacy_svc" 2>/dev/null || true
    fi
    if systemctl is-enabled --quiet "$legacy_svc" 2>/dev/null; then
        echo "==> Disabling legacy service: $legacy_svc..."
        systemctl disable "$legacy_svc" 2>/dev/null || true
    fi
    if [ -f "${VIGIL_SYSROOT}/etc/systemd/system/$legacy_svc" ]; then
        echo "==> Removing legacy unit file: ${VIGIL_SYSROOT}/etc/systemd/system/$legacy_svc..."
        rm -f "${VIGIL_SYSROOT}/etc/systemd/system/$legacy_svc"
    fi
done

# Reload and Enable Service
echo "==> Reloading systemd daemon and enabling vigil.service..."
systemctl daemon-reload
systemctl enable --now vigil.service

# Detect Host IP
SERVER_IP=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "localhost")

echo ""
echo "================================================================================"
echo "                      Vigil Installation Successful!                           "
echo "================================================================================"
echo "  Web Dashboard:     http://${SERVER_IP}:${PORT} (or http://localhost:${PORT})"
echo "  Service Status:    sudo systemctl status vigil.service"
echo "  Live Logs:         sudo journalctl -u vigil.service -f"
echo "  CLI Management:    vigil --help"
echo "================================================================================"
