# Vigil — Linux Host Operations & Observability Suite

**Vigil** is a modern, lightweight, self-hosted server management and infrastructure observability suite for Linux systems and container fleets. Built on Python (FastAPI, AsyncIO, and psutil) with zero heavy external runtime agents, Vigil unifies bare-metal hardware telemetry, storage health, Docker container lifecycle controls, and multi-channel alerting into a single responsive cockpit.

---

## Core Capabilities

### 1. Hardware & System Telemetry
* **Real-Time Telemetry & 7-Day Time-Machine**: Live sub-second CPU, memory, and network throughput streaming over Server-Sent Events (SSE), backed by a persistent 7-day SQLite telemetry Time-Machine with interactive range inspection (`Live`, `1h`, `6h`, `24h`, `7d`).
* **Per-Core CPU Drill-Down & Oscilloscope**: Task Manager-style overall and logical-processor rolling waveform charts, individual core utilization bars, and load averages (`1m`, `5m`, `15m`).
* **Rolling Memory & Thermal Tracking**: Real-time memory trend graph with Used, Available, Cached, and Free breakdowns alongside hardware sensor and CPU package thermal badges.
* **Multi-Vendor GPU Usage Graphing**: Automatic GPU telemetry for NVIDIA (`nvidia-smi`, including WSL2), AMD (`amdgpu` sysfs / `rocm-smi`), and Intel DRM sysfs with a 60-second rolling oscilloscope, VRAM/thermal/power/clock badges, and 7-day Time-Machine GPU history (automatically hidden on GPU-less hosts).

### 2. Storage, ZFS/Btrfs Pools, `mdadm` RAID & Hardware Health Cockpit
* **ZFS & Btrfs Storage Pool Support**: Native monitoring and management for ZFS (`zpool`/`zfs`) and Btrfs (`btrfs`) storage pools, including capacity and fragmentation metrics, vdev/device trees with read/write/checksum error counters, dataset and subvolume breakdowns, interactive scrub start/stop with progress tracking, and point-in-time snapshot creation and deletion.
* **RAID Array Health & Sync Tracking**: Live status for `mdadm` arrays (`clean`, `active`, `degraded`, `resyncing`, `recovering`) with adaptive fast-polling, rebuild progress bars, and estimated completion times (ETA).
* **SMART & Thermal Diagnostics**: Deep `smartctl` disk health inspection, power-on hours, reallocated/pending sector counts, and NVMe/SATA temperature monitoring with threshold alerting.
* **Storage Volumes & Filesystems**: Comprehensive filesystem table detailing mounted block devices, filesystem types (`ext4`, `zfs`, `btrfs`, `xfs`), capacity bars, and free/used space.

### 3. Container Management, Compose Stacks & Web Terminal
* **Full Container Lifecycle & Logs**: Inspect, start, stop, restart, pause/unpause, remove containers, and stream live container logs from the browser.
* **Compose Stacks & `.env` Editor**: Deploy, edit, pull, and redeploy multi-container Compose stacks with an integrated YAML + `.env` key-value editor and external stack protection.
* **AES-256 Encrypted Private Registries**: Store and test private container registry credentials (GHCR, Docker Hub, self-hosted registries) encrypted with AES-256, plus remote image tag/digest update detection and 1-click redeploy.
* **In-Browser Container Web Terminal**: Interactive PTY WebSocket shell (`docker exec`) directly inside the dashboard.

### 4. Services, Centralized Log Explorer, Processes & Package Managers
* **Centralized Host Log Explorer**: Unified real-time log console combining `systemd` `journald`, kernel `dmesg`, and `/var/log` files with severity filtering (`emerg`–`debug`), time-window selection, keyword highlighting, unit drill-downs, live pause/auto-scroll controls, and clipboard/file export.
* **Systemd Services & `journald`**: Monitor unit health, track failed services (`systemctl --failed`), start/stop/restart daemons, and inspect live `journald` logs in the browser.
* **Interactive Process Explorer**: Real-time `htop`-style process table with CPU/memory heat-shading, search/sorting, thread counts, and safe signal controls (`SIGTERM`/`SIGKILL`).
* **Streaming `apt` & `uv` Package Managers**: Check upgradable OS and Python packages, stream live upgrade output, track reboot requirements (`/var/run/reboot-required`), and roll back supported package states.

### 5. Host Security, Auth & Tamper-Evident Audit Log
* **UFW, Listening Sockets, SSH & Fail2ban**: Inspect public/local listening sockets, manage UFW firewall rules, review active SSH/TTY sessions, and ban/unban offending IPs across UFW and Fail2ban.
* **Cockpit-Style Linux Auth & Google OAuth**: Authenticate against host Linux PAM accounts with sudo/read-only role awareness, migrate legacy accounts to Linux PAM, or enable Google OAuth.
* **Least-Privilege Ephemeral Sudo Elevation**: Runs hardened under `User=vigil` + `ProtectSystem=strict` with explicit, time-limited, password-verified sudo elevation for privileged host mutations.
* **Tamper-Evident Audit Log**: Hash-chained security audit trail recording logins, service actions, firewall changes, package upgrades, and container mutations.

### 6. Probes, Backups, Cron Scheduler, Alerts & Self-Update
* **Vigil Sentinel Probes**: Continuous HTTP/HTTPS (with SSL expiry tracking), TCP, and ICMP ping monitors with 20-pip heartbeat histories and latency metrics.
* **Directory Backups & Unified Cron Scheduler**: Create, verify (SHA-256), download, and restore host directory backup archives alongside a unified 5-field Cron scheduler for backups, Docker pruning, SMART checks, and digests.
* **6-Provider Notification Center & Incident Forensics**: Native alerting for **Discord**, **Telegram**, **Pushover**, **ntfy**, **Gotify**, and **Generic Webhooks** with configurable thresholds, cooldowns, scheduled health digests, and automated CPU/RAM incident forensic snapshots.
* **In-App Release Notes & Changelog Explorer + 1-Click Self-Update**: Browse searchable, filterable release history (`Split Reader` and `Timeline Feed` modes with SemVer bump and category filters) directly inside the dashboard alongside native `.deb` packaging, PyPI wheel/sdist, and 1-click self-update from the UI.

---

## Quickstart Installation

### 1-Line Automated Installation (Recommended)

Run the single-command installer with root privileges:

```bash
curl -fsSL https://raw.githubusercontent.com/tony-vs-code/vigil/main/install.sh | sudo bash
```

Or from a local git clone:

```bash
git clone https://github.com/tony-vs-code/vigil.git
cd vigil
sudo ./install.sh
```

#### What the installer does automatically:
1. **Validates & Installs Dependencies**: Detects your Linux distribution (`apt`, `dnf`, `yum`, or `pacman`), installs Python >= 3.10, and sets up [uv](https://docs.astral.sh/uv/) for high-speed dependency resolution.
2. **Deploys Application**: Configures `/opt/vigil` with an isolated virtual environment and synced dependencies.
3. **Installs & Starts Systemd Service**: Configures `/etc/systemd/system/vigil.service`, enables it to auto-start on boot, and launches the web dashboard immediately.
4. **Installs Global CLI Helper**: Symlinks `/usr/local/bin/vigil` so you can manage your server from anywhere in the terminal.

Once installation finishes, open **`http://<server-ip>:8000`** in your browser.

---

## Managing Vigil (CLI)

The `vigil` command-line helper allows you to manage the background service, inspect logs, and invoke application utilities directly:

```bash
# Check service health and daemon status
vigil status

# Stream live journald logs in real time
vigil logs

# Restart the service (e.g. after configuration changes)
sudo vigil restart

# Stop or start the daemon
sudo vigil stop
sudo vigil start

# Pull latest release, update dependencies, and restart
sudo vigil update

# Create admin user credentials
vigil create-user admin

# Test alert delivery across configured notification channels
vigil test-notification

# View alert schedule and next delivery times
vigil status
```

---

## Manual Development Setup

If you are developing Vigil or wish to run it in user-space without systemd:

```bash
# 1. Clone repository
git clone https://github.com/tony-vs-code/vigil.git
cd vigil

# 2. Install dependencies with uv
uv sync

# 3. Create initial admin user
uv run main.py create-user admin

# 4. Start development web server
uv run main.py web --host 0.0.0.0 --port 8000
```

---

## Running Test Suite

Vigil features an extensive cross-tier test suite covering backend logic, FastAPI endpoints, live SSE & WebSocket streams, and UI contracts:

```bash
uv run pytest -v
```

To run the automated cross-tier quality gate script:
```bash
bash .agents/skills/qa-validate/scripts/validate_requirements.sh
```

### Automated CI & Zero-Touch Releases

Vigil uses an automated trunk-based GitHub Actions release pipeline on merges into `main`:
* **Semantic Version Bumping**: Merging `feat/*` PRs triggers a **minor** bump, `fix/*` / `chore/*` / `docs/*` PRs trigger a **patch** bump, and `BREAKING CHANGE` / `feat!:` triggers a **major** bump (add the `skip-release` label or `[skip release]` in the PR/commit to skip release tagging).
* **Zero-Touch Publishing**: GitHub Actions automatically bumps `pyproject.toml` and `uv.lock`, updates `RELEASE_NOTES.md` and `CHANGELOG.md`, pushes the release commit, tags `vX.Y.Z`, and publishes the Debian `.deb` package, Python wheel, and source distribution (`.tar.gz`) to GitHub Releases.

---

## Upcoming Major Release Roadmap

We are actively expanding Vigil with the following upcoming capabilities:

* **Maintenance Windows & Alert Silencing**: Scheduled mute rules and one-click snooze controls to suppress expected alerts during planned host reboots or upgrades.
* **Two-Factor Authentication (TOTP / Passkeys) & OIDC Federation**: Hardware passkey/WebAuthn support, TOTP authenticator apps, and OpenID Connect SSO integration.
* **Multi-Host Fleet Switcher**: Connect and monitor multiple Vigil nodes from a unified fleet overview and instant host switcher.
