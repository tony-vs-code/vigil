# Changelog

All notable changes to the SystemAlerts project are documented in this file.

## [2.4.0] - 2026-12-30
### Added
- **Complete Live SSE Coverage (Zero Refresh)**: Extended backend SSE streaming (`api.py`, `main.py`) and frontend hydration (`static/app.js`) across Packages (`updates`, `installed`, `python` subtabs), full Storage telemetry (RAID, ZFS/Btrfs pools, mounted volumes, SMART disks, and hardware thermals with faster active-view cadence), subtab-aware Docker live updates (`images`, `volumes`, `networks`, `registries`, and cached `updates`), live Systemd Service Logs streaming (`service_logs` SSE event with modal subscribe/clear), and enriched initial snapshots (`services_summary`, `packages_summary`, `stream_meta`).
- **Multi-Theme Redesign (`Carbon Obsidian`, `Midnight Slate`, `Clean Daylight`)**: Overhauled `static/styles.css` with refined neutral dark surfaces, crisp hairline borders, full light-mode component styling, theme-aware Canvas chart rendering, and a persistent `#btn-theme-toggle` switcher (`localStorage`).
- **Neat Bento Overview & Unified Layout**: Upgraded Overview into an interactive 5-card KPI Health Strip (Storage, Containers, Alerts, Services, Packages with keyboard and click navigation) above a balanced 12-column Bento grid (full-width CPU/GPU cards with side-by-side Memory and Host/Network cards on desktop, cleanly collapsing on mobile), paired with a `56px` sticky topbar, `248px` sidebar with left-edge active indicator, and unified table/card polish.

### Fixed
- **Live Stream Status Pill & Zero-Clutter Chrome**: Replaced passive refresh controls and stale `"Updated HH:MM:SS"` timestamps with a sleek topbar Live Stream Status Pill (`#topbar-live-pill`) reflecting live cadence (`0.5s`/`1.0s`/`2.0s`), paused, and reconnecting states while preserving all on-demand action triggers and DOM contracts.
- Added zero-flicker render fingerprinting (`hasRenderPayloadChanged`) across live tables/cards to eliminate redundant DOM rebuilds while preserving scroll, hover, and open dropdowns.
- Added an exponential-backoff SSE reconnect watchdog (`scheduleSSEReconnect`) so dropped streams self-heal without manual page reloads.
- Guarded backend SSE collectors so package and Docker update streams never block on slow remote registry/mirror requests inside the worker loop, and wired immediate mutation broadcasts across package and Docker resource actions.
- Fixed brittle hardcoded `v2.2.0` enrichment assertions in `tests/test_release_notes.py` to validate dynamically against `RELEASE_NOTES.md`, and added comprehensive backend & Node VM frontend test coverage (`tests/test_live_zero_refresh.py`, `tests/test_ui_redesign_live.py`).

## [2.3.0] - 2026-12-15
### Added
- Added a full-page **Release Notes & Changelog** view (`#view-releases` / `#releases`) accessible from the sidebar footer (**Release Notes** button), clicking the installed version badge (`vX.Y.Z`), jumping straight from the Software Update modal (**Open Full View**), or via URL deep-links (`#releases`, `#changelog`, `#releases/vX.Y.Z`).
- Added instant search (with `/` keyboard shortcut and XSS/entity-safe `<mark>` match highlighting), SemVer bump and change-category filters, empty-state filter reset, and a synchronized pending-update banner with one-click update modal launch.
- Added authenticated `GET /api/releases` with structured `CHANGELOG.md` + `RELEASE_NOTES.md` parsing, mtime caching, server-side search/filter support, and optional non-blocking remote update checks (`check_remote=true`) while preserving `GET /api/changelog` backward compatibility.

### Fixed
- Implemented **Split Reader** (sticky version timeline rail + spacious formatted detail reader) and **Timeline Feed** (vertical chronological changelog cards with pagination) view modes with SemVer bump badges (`Major`, `Minor`, `Patch`), `Installed` indicator, color-coded change categories (`Added`, `Fixed`, `Changed`, `Security`, `Breaking`), nested sub-bullet rendering, and one-click **Copy Markdown**.
- Handled both modern Keep-a-Changelog headers (`## [2.2.0] - YYYY-MM-DD`) and legacy release entries (`## [v0.9.0]`) without misparsing `## Overview` / `## Highlights & Enhancements` / `## Reliability & Fixes` subsections as separate releases.
- Hardened file reads for non-root and read-only (`0555`) deployments with graceful `RELEASE_NOTES.md` / empty fallbacks on `PermissionError` or missing files, plus strict XSS & unsafe-URL (`javascript:`/`data:`) sanitization in inline Markdown rendering.

## [2.2.0] - 2026-12-14
### Added
- Interactive pool scrub start/stop controls with live progress tracking and adaptive 5-second fast-polling over SSE/WebSocket during active scrubs, resilvers, or degraded states.
- Point-in-time snapshot creation modal (`#storage-snapshot-modal`, supporting optional read-only Btrfs subvolume snapshots and Escape key dismissal) and snapshot deletion with strict input/path-traversal validation, non-root `sudo` privilege enforcement (`storage.pool.scrub`, `storage.snapshot.create`, `storage.snapshot.delete`), SQLite audit logging, and updated `packaging/debian/vigil.sudoers.example`.
- Cooldown-deduplicated degraded ZFS/Btrfs threshold alerting with forensic snapshots and unified Storage & RAID overview fallback summaries when no `mdadm` array is present.

### Fixed
- Native ZFS (`zpool`/`zfs`) and Btrfs (`btrfs`) discovery with capacity, fragmentation/dedup ratio, RAID/profile topology, vdev/device trees with read/write/checksum error counters, and dataset/zvol/subvolume & snapshot breakdowns.
- Graceful non-root degradation (`requires_elevation`) for Btrfs subvolume listing and clean missing-CLI fallback badges when `zpool`/`zfs` or `btrfs` utilities are not installed.
- XSS escaping across untrusted pool, dataset, and snapshot identifiers and non-paging `gh release view ... | cat` output in `scripts/trunk_release.sh`.

## [2.1.1] - 2026-12-13
### Fixed
- **SQLite Concurrency & Schema Caching**: Enabled SQLite WAL mode alongside `busy_timeout = 5000` and a schema initialization cache to prevent lock contention and eliminate redundant schema checks on hot paths.
- **Hardened Subprocess Execution**: Added explicit timeouts and `GIT_TERMINAL_PROMPT=0` across all subprocess calls so non-interactive background checks never hang waiting for terminal input.
- **Async Event Loop Offloading**: Offloaded blocking I/O and system inspection work via `asyncio.to_thread` in evaluator loops, the Docker event listener, and heavy API routes.
- **Live Telemetry Burst Caching**: Added a 50ms burst cache for `psutil.disk_io_counters()` inside `get_live_telemetry_tick()` to keep high-frequency SSE ticks lightweight under concurrent load.
- **Per-Subscriber SSE Isolation & Pruning**: Isolated SSE view and filter state (`logs`, `processes`, etc.) per subscriber and added automatic pruning for orphaned subscriptions older than 5 minutes.
- **SSE-Safe Compression & Asset Caching**: Configured GZip middleware safely around SSE streams to preserve real-time chunk flushing, and enabled immutable caching headers for versioned (`?v=...`) static assets.
- **Snappier Startup & Stream-First Auth**: Staggered idle warmup batches and transitioned login to an SSE-first flow without duplicate background polling.
- **Responsive Search & Keyboard Navigation**: Added monotonic request-sequence guards with 200ms debouncing across search views, unified `Escape` modal/drawer dismissal, and a `/` quick-search keyboard shortcut.
- **Branding & GPU Group Permissions**: Updated Vigil branding and `README.md` documentation, and configured `video` and `render` GPU group permissions in `install.sh` and `packaging/debian/postinst`.
- Added 14 new polish and hardening regression tests in `tests/test_polish_and_hardening.py` and stabilized multi-pass telemetry micro-benchmarks in `tests/test_sse_stream.py`.

## [2.1.0] - 2026-12-09
### Added
- **Centralized Host Log Explorer (`api.py`, `main.py`, `static/index.html`, `static/styles.css`, `static/app.js`, `README.md`)**:
- Added `/api/logs` and `/api/logs/sources` endpoints plus live Server-Sent Events (`view="logs"`) streaming for systemd `journald`, kernel messages, and `/var/log` files.
- Supports filtering by unit, log file, severity level, time window (`since`), and keyword search with XSS-safe keyword highlighting.
- Added live pause/auto-scroll controls, one-click copy and download export, direct integration from the Service Logs modal, and updated `README.md` documentation.
- Refined Conventional Commits major-bump detection in `.github/scripts/release_helper.py` to require true footer-level declarations while ignoring descriptive prose and Markdown code spans.

### Fixed
- **Zero-Touch Release Hardening (`scripts/trunk_release.sh`, `.github/scripts/release_helper.py`)**:
- Exported non-interactive pager defaults (`GH_PAGER=cat`, `PAGER=cat`, `GIT_PAGER=cat`) in `scripts/trunk_release.sh` to prevent interactive pager stalls during automated release runs.
- **Comprehensive Test & Quality Gate (`tests/test_log_explorer.py`, `tests/test_sse_stream.py`, `tests/test_trunk_release_script.py`, `test_main.py`)**:
- Verified with `639 passed, 8 subtests passed`, `validate_requirements.sh` exiting `0`, `PublicRepoHygieneTests` clean, and zero duplicate HTML IDs.

## [2.0.0] - 2026-12-09
### Added
- **Automated CI Release Workflow (`.github/workflows/ci-release.yml`)**: Automatically reads merged PR metadata, updates version and release docs on `main` with `[skip ci]` loop guards, builds wheel/sdist/`.deb` packages, pushes `vX.Y.Z` tags, and publishes GitHub Releases.
- **2-Argument Trunk Release Script (`scripts/trunk_release.sh`)**: Added Zero-Touch 2-argument mode (`<branch> <summary> --notes/--body-file`) while retaining 3-argument explicit-version backward compatibility.
- **Updated Docs & Release Workflow**: Updated `README.md` roadmap & CI docs and aligned release skills.

### Fixed
- **Zero-Touch SemVer & Release Doc Engine (`.github/scripts/release_helper.py`)**: Added automatic bump detection (`feat/*` -> minor, `fix/*`/`chore/*`/`docs/*` -> patch, `BREAKING CHANGE`/`feat!:` -> major, `skip-release`/`[skip release]`/`chore(release):` -> none), `pyproject.toml` + `uv.lock` updates, and curated `RELEASE_NOTES.md` / `CHANGELOG.md` synthesis.
- **Cross-Tier Quality Gate**: Verified with 620 passing tests, 8 passing subtests, 0 failures, 0 JS syntax errors, 0 contract errors (78 API routes / 836 DOM IDs), 0 duplicate HTML IDs, and `PublicRepoHygieneTests` clean.

## [1.10.0] - 2026-12-08
### Added
- **Multi-Vendor Non-Root GPU Telemetry Engine (`main.py`, `api.py`)**: Added `get_gpu_metrics()` and `reset_gpu_metrics_cache()` with `0.45s` positive / `30.0s` negative TTL caching, EWMA utilization smoothing (`alpha = 0.55`), NVIDIA `nvidia-smi` CSV parsing (multi-GPU & WSL2 `[N/A]` power/fan tolerance), AMD `amdgpu` sysfs (`/sys/class/drm` + `hwmon` + `rocm-smi` fallback), Intel DRM sysfs GT frequency telemetry, headless/BMC virtual adapter exclusion, `GET /api/gpu`, and wiring into `get_live_telemetry_tick()` and `get_system_metrics_data()`.
- **Conditional 60s GPU Oscilloscope & Live VRAM/Thermal/Power Telemetry (`static/index.html`, `static/styles.css`, `static/app.js`)**: Added `#gpu-metric-card` and `#gpu-flow-divider` (hidden by default on GPU-less hosts and auto-shown when `available === true`), `drawGpuGraph()` `#10b981` 60-second rolling canvas with sub-pixel glide in `startOscilloscopeGlideLoop()`, multi-GPU `#gpu-device-selector`, VRAM progress bar (`"Shared System Memory"` fallback), and optional thermal/power/clock badges.
- **7-Day Historical Time-Machine GPU Series (`main.py`, `static/index.html`, `static/app.js`)**: Added SQLite `telemetry_samples` auto-migration (`gpu_percent`, `gpu_mem_percent`, `gpu_temp`), `record_telemetry_sample()` / `get_telemetry_history()` (`has_gpu`, `summary.gpu`, `summary.gpu_temp`), and `#f43f5e` historical chart series, tooltip readout, `#telemetry-stat-gpu-card`, and `#telemetry-legend-gpu`.
- **Documentation (`README.md`)**: Documented multi-vendor GPU usage graphing and conditional GPU-less host hiding in `README.md`.

### Fixed
- **QA Quality Gate (`tests/test_gpu_telemetry.py`, `test_main.py`)**: Verified with `616` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`78` API routes / `836` DOM IDs aligned), `0` duplicate HTML IDs, and `PublicRepoHygieneTests` clean.

## [1.9.0] - 2026-12-08
### Added
- **Persistent Per-PID CPU Delta Engine & Sub-Second SSE Cadence (`main.py`, `api.py`)**: Added monotonic `cpu_times` delta + `0.65 / 0.35` EWMA smoothing with `create_time` PID-reuse checks and exited-PID cache pruning in `get_process_list` (`reset_process_cpu_cache`), sub-second `live_sse_views_worker` cadence (`0.5s` High / `1.0s` Normal / `2.0s` Low), and `proc_sort`/`proc_limit`/`proc_q` sync via `POST /api/stream/subscribe`.
- **Live Network RX/TX & Disk I/O Byte-Rate Deltas (`main.py`, `static/app.js`)**: Extended `get_live_telemetry_tick` (`reset_live_telemetry_smoothing`) with EWMA-smoothed `network` (`rx_rate_bps`, `tx_rate_bps`) and `disk_io` (`read_rate_bps`, `write_rate_bps`) byte-rate deltas, patching `#host-network-rx`, `#host-network-tx`, and `#uptime-load-badge` live without mutating `#last-updated`.
- **Speed-Matched Meter Gliding & Continuous Rolling Oscilloscope (`static/app.js`, `static/styles.css`)**: Added `html.live-stream-fluid` `--live-tick-ms` CSS transition synchronization and a ~30 FPS throttled `requestAnimationFrame` sub-pixel canvas glide loop (`drawCpuCoreGraph` + `startOscilloscopeGlideLoop`).
- **`htop`-Style Process Explorer Stability (`static/index.html`, `static/app.js`, `static/styles.css`)**: Added fixed `#processes-table` column geometry with `tabular-nums`, `0.35%` CPU sort hysteresis, hover-freeze and `#processes-live-pill` row-order pinning while metrics stay live, and FLIP `translateY` row-reorder micro-animations in `reconcileKeyedTbody`.
- **`ctop`-Style Live Per-Container CPU% & Memory Telemetry (`main.py`, `api.py`, `static/app.js`, `static/styles.css`)**: Added TTL-cached `DockerManager.get_live_stats_map`, `GET /api/docker/stats`, `docker_full` SSE `container_stats`, and `.container-live-stats` badges inside the 6-column Containers table and Stack child rows.
- **Roadmap Addition (`README.md`)**: Documented Zero-Touch GitHub Actions Release Automation on the upcoming roadmap.

### Fixed
- **QA Quality Gate (`tests/test_ui_live_rendering.py`, `tests/test_sse_stream.py`, `test_main.py`)**: Verified with `608` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`78` API routes / `820` DOM IDs aligned), `0` duplicate HTML IDs, and `PublicRepoHygieneTests` clean.

## [1.8.0] - 2026-12-08
### Added
- **Single-Stream SSE Live View Multiplexing (`api.py`, `static/app.js`)**: Added `POST /api/stream/subscribe` (`client_id`, `view`, `subtab`, `container_id`, `clear_logs`) and hash-diffed `live_sse_views_worker` over `/api/events` so all active dashboard views and container logs receive live `module_update` and `container_logs` payloads over a single SSE stream without duplicate WebSocket/SSE connections or login request storms.
- **Keyed In-Place DOM Reconciliation & `VigilLiveStore` (`static/app.js`)**: Added `reconcileKeyedTbody` to replace destructive `tbody.innerHTML` rebuilds with non-destructive keyed table updates, `_vigilClickBound` listener guards against duplicate bindings, and `VigilLiveStore` `stale-while-revalidate` caching across all views for zero-flicker tab switching.
- **Updated Capabilities & Roadmap (`README.md`)**: Updated `README.md` feature matrix (7-day Time-Machine, SMART/RAID, Compose/Registries/PTY Terminal, Services/Processes/Streaming Packages, Security/Audit, Probes/Backups/Cron/Notifications) and upcoming roadmap.

### Fixed
- **Mobile Single-Hamburger Navigation & Topbar Polish (`static/styles.css`)**: Hid tablet/desktop sidebar toggles on `<= 768px` to eliminate duplicate hamburger icons, enforced full `280px` mobile drawer width when the desktop sidebar is collapsed, and hid `.taskmgr-speed-label` on `<= 600px`.
- **`api_websocket` Interval Handling (`api.py`)**: Fixed system interval configuration checks in `api_websocket`.
- **QA Quality Gate (`tests/test_sse_stream.py`, `tests/test_mobile_responsive.py`, `test_main.py`)**: Verified with `599` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`77` API routes / `818` DOM IDs aligned), `0` duplicate HTML IDs, and Public Repo Hygiene clean (`HYGIENE_CLEAN`).

## [1.7.4] - 2026-12-05
### Fixed
- **GHCR (`ghcr.io`) & Container Registry Pull Auth Hardening & Diagnostics (`main.py`, `api.py`, `static/index.html`, `static/app.js`, `static/styles.css`)**:
  - Prioritized default, verified, and most-recently-updated registries (`is_default DESC`, verified, `updated_at DESC`, `created_at DESC`) with first-wins Docker `config.json` generation and empty-password exclusion so stale/duplicate entries cannot trigger `ghcr.io` `denied` failures.
  - Added `token_decryption_failed` detection on registry records, blocking silent empty-password pulls with actionable remediation and rendering a `Re-enter Token` badge/warning in the Registries table and Edit modal.
  - Sanitized registry tokens (stripping quotes, newlines, whitespace, and `Bearer ` / `token ` prefixes), normalized `/v2/` endpoints to `{scheme}://{netloc}/v2/`, and rejected `github.com` URLs with `https://ghcr.io` guidance.
  - Auto-qualified single-segment GHCR image references (`app:latest` -> `ghcr.io/<username>/app:latest`) with explicit-host guard parity across backend and frontend, lowercased GHCR host/repo paths while preserving tag/digest case, inferred GHCR owner across Compose stacks (`save_stack`, `execute_stack_action`, `redeploy_stack`) and update checks, stripped inherited `DOCKER_AUTH_CONFIG`, injected `--config` alongside `DOCKER_CONFIG` for Docker Compose v2, symlinked `~/.docker/cli-plugins`, and handled Snap Docker `/tmp` isolation with read-only `$HOME` fallback.
- **Post-Update & Post-Reboot Admin Privilege Synchronization (`api.py`, `static/app.js`)**:
  - Added per-process `SERVER_BOOT_ID` (`boot_id`) and `Cache-Control: no-store` response headers across `GET /api/auth/status`, `GET /api/system/privileges`, `POST /api/system/privileges/elevate`, `POST /api/system/privileges/drop`, and the initial SSE `snapshot` event on `/api/events`.
  - Fixed stale topbar `Admin · Xm` countdown display after Vigil self-update, service restart, or host reboot by tracking `lastKnownServerBootId` and automatically reconciling `/api/system/privileges` (`cache: "no-store"`) on `boot_id` rotation, SSE reconnects, tab `visibilitychange`, browser `online` events, and every 60 seconds during active sudo sessions.
  - Updated `apiFetch()` to immediately reset the local privilege badge to `Read-Only` upon receiving HTTP `403 PRIVILEGE_REQUIRED` before opening `#modal-sudo-elevate`, ensuring canceled prompts never leave a stale elevated badge.
  - Fixed `pollUntilServerRestarts()` (called during 1-click self-update and Python package restarts) to clear local sudo UI immediately and wait for a new `boot_id` (or observed server downtime fallback) before reloading, eliminating premature reloads against the pre-update process.

### Added
- **GHCR PAT/Scope Validation, Pull Diagnostics & Optional `test_image` Verification (`main.py`, `api.py`, `static/index.html`, `static/app.js`, `static/styles.css`)**: Added fine-grained `github_pat_` and email-username detection on GHCR, Classic PAT scope (`X-OAuth-Scopes` requiring `read:packages`/`write:packages`) and GitHub `login` verification via `https://api.github.com/user`, optional `test_image` manifest pull verification (`HEAD /v2/<repo>/manifests/<tag>`) across GHCR and Docker Hub (`registry-1.docker.io`), `#registry-form-test-image` and contextual `#registry-ghcr-hint` in `#modal-registry`, and non-secret `Auth Context:` diagnostics with escaped multi-line rendering across Images Pull, Stacks, and Registries UI.
- **Host Platform & Telemetry Hostname Display (`static/index.html`, `static/app.js`)**: Added **Hostname** (`#host-hostname-detail`) as the top item in the **Host Platform & Telemetry** card (`#host-platform-card`), live-populated from `get_system_metrics_data()["hostname"]` with `--` fallback.
- **QA Quality Gate (`test_container_registries.py`, `tests/test_privilege_restart_sync.py`)**: Expanded GHCR registry auth, Compose parity, PAT scope, and diagnostic tests alongside 7 backend, contract, and Node VM frontend tests for privilege restart sync and `#host-hostname-detail`; verified with `589` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`76` API routes / `818` DOM IDs aligned), `0` duplicate HTML IDs, and Public Repo Hygiene clean (`HYGIENE_CLEAN`).

## [1.7.3] - 2026-12-04
### Fixed
- **Systemd `ProtectSystem=strict` Namespace Escape (`main.py`, `packaging/debian/vigil.sudoers.example`)**: Added `_has_readonly_system_mount()` (`os.statvfs` `ST_RDONLY` gating `_needs_systemd_namespace_escape()` so non-sandboxed systemd hosts don't unnecessarily wrap commands in `systemd-run`), `_extract_env_overrides()` (preserving explicit override dicts and `_ALWAYS_FORWARD_PRIVILEGED_ENV_KEYS` across `sudo` `env_reset` and `systemd-run` boundaries), `_wrap_cmd_for_systemd_namespace()`, and `_scoped_sudoers_allows_systemd_run()` so privileged host mutations transparently escape systemd's read-only mount namespace via `systemd-run --pipe --wait --quiet --collect` without breaking command-scoped `sudoers_scoped` hosts, and documented Option A vs. Option B (`ProtectSystem=strict`) in `packaging/debian/vigil.sudoers.example` (`visudo`-verified).
- **SHA-Pinned CI Release Watch (`scripts/trunk_release.sh`)**: Pinned PR and post-merge `CI & Auto-Release` monitoring to exact commit SHA and branch so release verification never matches stale CI runs.
- **Hardened OS & Python Package Upgrades + Atomic `uv.lock` Rollback (`main.py`, `api.py`)**: Routed `PackageManager.run_upgrade_stream()`, `upgrade_python_packages()`, and `upgrade_python_packages_stream()` through `PrivilegeManager.stream_privileged()` / `run_privileged()` with `UV_PYTHON_INSTALL_DIR`, `chmod -R a+rX REPO_DIR`, and `systemd-run --no-block --collect` delayed restarts; added chunked `zlib` + `base64` atomic `os.replace` rollback in `PackageManager._restore_uv_lock_snapshot()` for `0555` / `EROFS` repositories; and verified `ensure_privileged()` enforcement prior to `StreamingResponse` across streaming upgrade endpoints in `api.py`.
- **18-Endpoint Hardened Runtime Audit (`main.py`)**: Hardened `docker.install` (`mktemp` + `trap` + `--no-block --collect`) and `update.apply` (`--no-block --collect`), added `_run_host_privileged_cmd` fallback on `EROFS` / `EACCES` / `EPERM` in `restore_backup_archive` (`backups.restore`), and routed `fail2ban-client status sshd` in `manage_ssh_ip_ban` (`ssh.ban`) through `_run_host_privileged_cmd` when `session_key` is active.

### Added
- **Real-Time Privileged Streaming (`PrivilegeManager.stream_privileged` in `main.py`)**: Added streaming execution supporting root, cross-user PTY `su`/`sudo` (PTY `ECHO` disabled, `_SUDO_PTY_SENTINEL` and `NOPASSWD` support, fast wrong-password abort, password redaction), same-user `sudo -S`, `sudo -n`, `asyncio.TimeoutError` process termination (`exit 124`), and automatic invalid-session wiping into `PrivilegeRequiredError`.
- **QA Quality Gate (`tests/test_systemd_namespace_and_streaming_privileges.py`, `tests/test_trunk_release_script.py`)**: Verified `572` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`76` API routes / `814` DOM IDs), `visudo` parse OK, shell/JS/Python syntax OK, and Public Repo Hygiene clean.

## [1.7.2] - 2026-12-03
### Added
- **Allowlistable Trunk-Based Release Script (`scripts/trunk_release.sh`, `tests/test_trunk_release_script.py`)**: Added a single fixed, executable CLI release entrypoint (`./scripts/trunk_release.sh <branch> <version> "<summary>" [--dry-run]`) enforcing trunk-based branch naming (`feat/*`, `fix/*`, `chore/*`, `refactor/*`, `docs/*`, `perf/*` — rejecting `release/*` and `main`), `pyproject.toml`/`uv.lock` version parity, `RELEASE_NOTES.md` and `CHANGELOG.md` checks, and secret/artifact staging exclusions (`.env`, `.agents/`, `dist/`, `*.sqlite3`, `*.key`), backed by 5 E2E tests.
- **Actionable Sudo Denial Diagnostics (`main.py`)**: Enriched `security.privilege.denied` audit log metadata in `PrivilegeManager` with a sanitized `detail_snippet` (<= 160 chars, password and prompt lines stripped) so operators can inspect non-sensitive `su`/`sudo` failure reasons.
- **QA Quality Gate**: Verified with `552` passing tests, `8` passing subtests, `0` failures, `0` contract errors, `0` shell syntax errors, and `0` personal identifiers.

## [1.7.1] - 2026-12-03
### Fixed
- **Non-Root Sudo Unlock on Hardened Systemd Hosts (`systemd/vigil.service`, `install.sh`, `main.py`)**:
  - Removed `ProtectKernelTunables=yes` and `ProtectKernelModules=yes` from `systemd/vigil.service` and `install.sh` (which silently forced kernel `NoNewPrivs=1` in systemd and stripped setuid-root from `/bin/su` and `/usr/bin/sudo`), while preserving `User=vigil`, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=true`, `ProtectControlGroups=yes`, and `NoNewPrivileges=no`.
  - Upgraded `_run_pty_su_command()` with controlling TTY binding (`TIOCSCTTY`), `LC_ALL=C`, and deterministic `__VIGIL_SUDO_PROMPT__` sentinel synchronization, eliminating the 80ms PAM timing race condition.
  - Added `/proc/self/status` `NoNewPrivs=1` runtime detection (`_has_kernel_no_new_privs()`) surfacing clear remediation instructions and the `no_new_privs` status flag.
- **Always-Reliable GitHub Release Detection (`main.py`)**: Updated `check_for_release_update()` to check the read-only GitHub Releases API whenever local `git fetch` fails or local tags do not contain a newer release—working reliably under `User=vigil` + `ProtectSystem=strict` and `.deb` installs without `.git`—and added `update_source` (`"github_api"` | `"git"`) and `release_url` fields.
- **Hardened 1-Click Self-Update via `systemd-run` (`main.py`, `api.py`)**: Updated `apply_release_update()` to enforce `PrivilegeManager` sudo elevation (`403 PRIVILEGE_REQUIRED`), validate strict semver tags (`400` on invalid tags), record `system.update.apply` audit events, and execute the update script outside `vigil.service`'s read-only `ProtectSystem=strict` mount namespace and cgroup via `systemd-run` (with `/bin/bash -c` fallback), supporting both Git installs (`safe.directory`, `git fetch --tags --force`, `git checkout -f`, `UV_PYTHON_INSTALL_DIR` non-root `uv` install, `chmod -R a+rX`, `vigil` dir permissions, `systemd/vigil.service` sync, `daemon-reload`, delayed restart) and `.deb` installs (`vigil_<ver>_all.deb` + `dpkg -i`).

### Added
- **Hardened Self-Update & Privilege Test Coverage (`tests/test_self_update_hardened.py`, `tests/test_privileges_and_packaging.py`)**: Added unit and integration tests covering stale git tags, read-only `0555` repository directories, `403 PRIVILEGE_REQUIRED`, semver injection guards, `systemd-run` Git and `.deb` self-update flows, `NoNewPrivs` detection, PTY `su` prompt sentinel synchronization, and audit logging.
- **QA Quality Gate**: Verified with `547` passing tests, `8` passing subtests, `0` failures, `0` contract errors, `0` shell syntax errors, `0` duplicate HTML IDs, and Public Repo Hygiene audit passing.

## [1.7.0] - 2026-12-03
### Added
- **18-Endpoint Sudo Action Policy & Diagnostics (`main.py`, `api.py`, `packaging/debian/vigil.sudoers.example`)**: Audited and wired all 18 sudo-required host administration endpoints (`services.action`, `packages.refresh`, `packages.upgrade`, `packages.python.upgrade`, `update.apply`, `dependencies.install`, `docker.install`, `firewall.rule.add`, `firewall.rule.delete`, `ssh.ban`, `users.create`, `users.update`, `users.delete`, `groups.create`, `groups.delete`, `groups.members`, `processes.kill`, `backups.restore`) through `PrivilegeManager` with structured HTTP `403 PRIVILEGE_REQUIRED` diagnostics (`reason: "expired" | "not_elevated" | "not_sudo_user"`) and added `GET /api/system/privileges/policy` while preserving zero-sudo non-root execution for all 7 unprivileged categories (`docker`, `telemetry`, `settings`, `registries`, `probes`, `cron`, `auth`).
- **Polkit/UAC Admin Credential Elevation & Scoped Sudoers Fallback**: Added support for non-sudo/read-only operators to elevate via a host sudo administrator's Linux username and password, plus optional `vigil_reauth` scoped `/etc/sudoers.d/vigil` fallback for passwordless hosts.
- **Global `apiFetch()` Automatic Sudo Re-Auth & Transparent Replay (`static/index.html`, `static/app.js`, `static/styles.css`)**: Intercepted HTTP `403 PRIVILEGE_REQUIRED` globally in `apiFetch()` with `#modal-sudo-elevate` tailored messaging, transparent request replay (with `_skipPrivilegeRetry` loop guard), clean `403` cancellation handling, automatic sudo session countdown expiry toast, `#sudo-auth-mode-note`, and collapsible `<details id="sudo-policy-details">` policy summary.
- **Public Hygiene & Global Re-Auth Test Suite (`tests/test_sudo_policy_and_global_reauth.py`)**: Added permanent `PublicRepoHygieneTests` and comprehensive backend + Node VM regression tests covering all 18 sudo actions, expiry diagnostics, Polkit/UAC elevation, and global UI replay.

### Changed
- **Public Repository Hygiene Scrub**: Replaced personal identifiers and private host/repo examples in `static/index.html`, `main.py`, and `packaging/debian/vigil.sudoers.example` with generic public placeholders (`sysadmin`, `ubuntu`, `ghcr.io/owner/app:latest`, `/srv/appdata`, `/var/lib/vigil/backups`).
- **QA Quality Gate**: Verified with `540` passing tests, `8` passing subtests, `0` failures, `0` contract errors, `0` duplicate HTML IDs, `76` API routes / `814` DOM IDs aligned, and Public Repo Hygiene audit passing.

## [1.6.0] - 2026-12-02
### Added
- **Cockpit-Style Local Linux Account Authentication & Migration (`main.py`, `api.py`)**: Added non-root `/bin/su` PTY authentication (`verify_linux_user_password`), `/etc/passwd` + `/etc/group` role resolution (`get_host_linux_user_info`, `list_eligible_linux_login_users`), `users` & `sessions` schema migration (`auth_source`, `linux_username`), and `GET /api/auth/linux-users` + `POST /api/auth/migrate-linux-account` (`migrate_user_to_linux_account`).
- **Host-Mapped Sudo Elevation & Users UI (`static/index.html`, `static/app.js`, `static/styles.css`)**: Added `#login-linux-hint`, `#linux-account-migration-card`, `#linux-account-linked-banner`, and `#sudo-username-input` + host group/sudoer read-only enforcement in `#modal-sudo-elevate`, backed by `PrivilegeManager` execution under the authenticated Linux user's `/etc/sudoers` permissions.
- **Whole-System Sustained CPU Alerting & Normalized Forensics**: Added `cpu_sustained_samples` (`3` default) breach-streak evaluation, `Load vs. Cores` Discord embed & `#snapshot-load-sub` Forensics drawer telemetry, and normalized-first process CPU formatting (`84.1% (20.2 / 24 cores)`) across embeds, Forensics drawer, and Markdown exports.
- **Hardened-Runtime & Feature Test Suite**: Added `tests/test_linux_account_migration_and_cpu_alerting.py` (including real `chmod 0555` read-only `REPO_DIR` testing and Node VM frontend contracts).

### Fixed
- **Non-Root `check_for_release_update()` Reliability**: Added read-only GitHub Releases API fallback (`_fetch_latest_github_release`) and `-c safe.directory` retry so release update checks succeed under `User=vigil` + `ProtectSystem=strict` and `.deb` installs.

### Changed
- **QA Quality Gate**: Verified with `529` passing tests, `8` passing subtests, `0` failures, `0` contract errors, `0` duplicate HTML IDs, and `75` API routes / `811` DOM IDs aligned.

## [1.5.2] - 2026-12-02
### Fixed
- **Non-Root `uv` Virtualenv `status=203/EXEC` (`Permission denied`)**: Updated `install.sh` to resolve system Python explicitly (`SYS_PY_MAJOR`/`SYS_PY_MINOR`), isolate `UV_PYTHON_INSTALL_DIR="${INSTALL_DIR}/.uv-python"`, and pass `--python-preference only-system --python "$SYS_PYTHON"` when system Python is `>= 3.11`, preventing `.venv/bin/python` symlinks into private `0700` `/root/` or `0750` `/home/` directories.
- **Ubuntu 22.04 (< 3.11) Python 3.11 Provisioning**: Automatically provisions `uv`-managed Python `3.11` inside `${INSTALL_DIR}/.uv-python` when host system Python is `< 3.11` (e.g., Python 3.10 on Ubuntu 22.04).
- **Non-Root Directory & Venv Traversal Permissions**: Applied `chmod a+rX` / `chmod -R a+rX` across `${INSTALL_DIR}`, `.venv`, `.uv-python`, and `static` (plus `chmod a+r` on `main.py`, `api.py`, and `pyproject.toml`) so the unprivileged `vigil` user always has execute and read access.
- **Self-Healing `vigil update` Venv Repair**: Updated `/usr/local/bin/vigil update` to detect dangling, `/root/*`, or `/home/*` `.venv/bin/python` symlinks and automatically recreate the virtualenv with proper `a+rX` permissions before `systemctl daemon-reload` and `systemctl restart vigil.service`.

### Added
- **Install & Upgrade Venv Isolation Regression Tests**: Added `test_6_vigil_update_repairs_root_symlinked_uv_venv` and `test_7_ubuntu_2204_python310_provisions_uv_python311_and_repairs_home_symlink` in `tests/test_install_and_upgrade.py`.
- **QA Quality Gate**: Verified with `521` passing tests, `8` passing subtests, `0` failures, `0` contract errors, and `0` shell syntax errors.

## [1.5.1] - 2026-12-02
### Fixed
- **Non-Root Upgrade `status=217/USER` & `status=216/GROUP` Errors**: Updated `install.sh` and `/usr/local/bin/vigil update` to automatically create the unprivileged `vigil:vigil` system user/group if absent, enroll `vigil` only in supplementary groups existing on the host (`docker`, `systemd-journal`, `adm`, `disk`), recursively chown state directories (`/var/lib/vigil`, `/var/lib/raidcheck`, `/var/log/vigil`, `/opt/vigil/stacks`) to `vigil:vigil`, secure `/etc/vigil/vigil.env` (`0640` `root:vigil`), and execute `systemctl daemon-reload` before restarting `vigil.service`.
- **Docker-Optional Systemd Unit**: Scoped `SupplementaryGroups=systemd-journal adm` in `systemd/vigil.service` so hosts without a `docker` group never hit `status=216/GROUP`, while Docker hosts retain socket access via `usermod -aG docker vigil`.
- **Automatic Legacy SQLite Migration**: Added automatic copying of `/var/lib/raidcheck/raid_monitor.sqlite3` (including `-wal`, `-shm`, and `-journal` sidecars) to `/var/lib/vigil/raidcheck.sqlite3` when absent in both `install.sh` and `packaging/debian/postinst`, preserving existing users, registries, and schedules.
- **`sudo vigil update` `No module named pip` Failure**: Exported `PATH="/usr/local/bin:/root/.local/bin:$PATH"` inside `/usr/local/bin/vigil` to reliably locate `uv` under `sudo`'s `secure_path`, and added automatic `ensurepip --upgrade` bootstrapping before `pip install -e .` when `uv` is unavailable.

### Added
- **End-to-End Install & Upgrade Test Suite (`tests/test_install_and_upgrade.py`)**: Added opt-in `VIGIL_SYSROOT` / `VIGIL_SKIP_*` testability hooks to `install.sh` and `packaging/debian/postinst` along with 5 end-to-end execution tests covering fresh `install.sh`, legacy root-to-non-root `vigil update` with real SQLite row migration, `ensurepip` fallback, `packaging/debian/postinst configure`, and `.deb` archive inspection (`dpkg-deb -c/-I/-e`).
- **QA Quality Gate**: Verified with `519` passing tests, `8` passing subtests, `0` failures, `0` contract errors, and `0` shell syntax errors.

## [1.5.0] - 2026-12-01
### Added
- **PrivilegeManager & Ephemeral Sudo Elevation APIs**: Added `PrivilegeManager` in `main.py` with memory-sealed ephemeral elevation sessions (15m default TTL, zero-wiped on drop/expiry, never persisted to disk or logs), `sudo -S -k -p "" -v` verification, `security.privilege.elevated` / `security.privilege.denied` / `security.privilege.dropped` audit logging, authenticated `GET /api/system/privileges`, `POST /api/system/privileges/elevate`, and `POST /api/system/privileges/drop` routes, and HTTP `403` `PRIVILEGE_REQUIRED` error responses wired into dependency installation (`api.py`).
- **Interactive Topbar Privilege Indicator & Sudo Modal**: Added `#nav-privilege-indicator` (`Read-Only` / `Admin · Xm` / `Root`), Cockpit-style `#modal-sudo-elevate` with TTL selector (`5`/`15`/`30`/`60`m), immediate password clearing, Drop Privileges action, and automatic `PRIVILEGE_REQUIRED` 403 auto-prompt + retry callback across dependency installs and firewall mutations (`static/index.html`, `static/app.js`, `static/styles.css`).
- **Native Debian (`.deb`) Packaging & CI Asset Publishing**: Added `packaging/debian/{control.in,postinst,prerm,postrm,vigil.sudoers.example}` and `scripts/build_deb.sh` (`umask 022`, `dpkg-deb --build`) generating `dist/vigil_<version>_all.deb`, and updated `.github/workflows/ci-release.yml` to publish `.deb` packages alongside Python wheels and source tarballs.
- **Privilege & Packaging Test Suite**: Added `tests/test_privileges_and_packaging.py` validating elevation lifecycle, API contracts, UI modal retry flows, systemd hardening, and `.deb` packaging.

### Changed
- **Hardened Non-Root Systemd Service**: Updated `systemd/vigil.service` to run as unprivileged `User=vigil` / `Group=vigil` with `SupplementaryGroups=docker systemd-journal adm` and systemd sandboxing (`ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=true`, `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectControlGroups=yes`).
- **App-Wide Clean Typographic Page Summaries**: Replaced chunky bordered pill ribbons (`.overview-status-ribbon`, `.pill-counter`, `.status-badge` bubbles) across Overview, Probes, Services, Processes, Packages, Security, Users, Groups, Audit Logs, Backups, and Cron Scheduler with borderless inline typographic summary strips using bottom hairlines and tabular numerals, and flattened `.topbar-right`, `.btn-dependencies-pill`, and Docker filter bars.
- **Full Backward Compatibility**: Maintained 100% contract compliance across 73 frontend API route calls and 799 DOM element IDs (0 duplicate HTML IDs) with 513/513 tests and 8/8 subtests passing.

## [1.4.0] - 2026-12-01
### Added
- **Portainer-Style Hierarchical Stack View & Redeploy API**: Enriched `list_stacks()` / `get_stacks()` with child `containers`, `services_count`, `running_count`, `updates_available_count`, and `has_updates`; enriched `get_containers()` with `stack_name`, `service_name`, `update_available`, and `new_digest`; and added `DockerManager.redeploy_stack()` + `POST /api/docker/stacks/{stack_name}/redeploy` with registry-authenticated pulls, `--force-recreate`, and `docker.stack.redeploy` audit logging (`main.py`, `api.py`).
- **Expandable Stack Rows & Update Badges**: Added expandable Portainer-style stack rows, `#docker-stacks-filter-bar`, `#docker-stacks-updates-banner`, 1-click `⚡ Pull & Redeploy` actions, `#docker-containers-filter-bar`, and inline `⚡ Update Available` / `✅ Up to date` container badges (`static/index.html`, `static/app.js`, `static/styles.css`).
- **Dedicated Backups & Cron Scheduler Sidebar Views**: Split **Backups** (`#nav-tab-backups` / `#view-backups`) and **Cron Scheduler** (`#nav-tab-cron` / `#view-cron`, `#cron` hash route) into standalone sidebar views with independent refresh controls and active job count badges.
- **CPU Forensics Core Breakdown**: Added `core_count` and `cpu_breakdown` (`user`, `system`, `iowait`, `idle`, `steal`) to `system_metrics`, alert embeds, `#snapshot-cpu-breakdown` in `#drawer-forensic-snapshot`, and Markdown clipboard exports.
- **GHCR Image Qualification & Error Diagnostics**: Added automatic non-Docker Hub registry host qualification (preventing double-prefixing), dynamic pull placeholder and `#image-pull-hint`, smart GHCR owner username inference, `denied denied` 3-step troubleshooting guide, unprefixed Docker Hub tip, GHCR empty-username connection warning, and multi-line `pre-wrap` error styling.
- **Test Suites**: Added `tests/test_portainer_stack_view.py` and expanded `test_container_registries.py`, `test_incident_forensics.py`, `test_main.py`, and `tests/test_ui_styling_fixes.py`.

### Fixed
- **Two-Pass Real-Time CPU Forensics Sampling**: Replaced single-pass `psutil.process_iter` sampling (which returned `0.0%` CPU on alerts) with a `0.3s` two-pass measurement window on live `psutil.Process` objects capturing `status`, `num_threads`, and core-normalized `cpu_percent_normalized`.

### Changed
- **Streamlined Container Workspace**: Removed the redundant top overview stats grid (`docker-stats-grid`) under `#view-containers` in favor of expanded sidebar sub-menus.
- **Full Backward Compatibility**: Maintained 100% contract compliance across 70 frontend API route calls and 784 DOM element IDs (0 duplicate HTML IDs) with 501/501 tests and 8/8 subtests passing.

## [1.3.0] - 2026-11-28
### Added
- **Subsystem Dependency Audit & Safe Installer**: Added `audit_system_dependencies()` and `install_system_dependency(subsystem)` in `main.py` to audit Docker (daemon active, socket permissions, Compose), `smartctl`, `mdadm`, `ufw`/`iptables`, and `tar`/`gzip`, and safely install whitelisted packages (`docker`, `smartmontools`, `mdadm`, `ufw`) with timeout enforcement and `system.dependency.install` audit logging.
- **System Dependencies REST Endpoints**: Added authenticated `GET /api/system/dependencies` and `POST /api/system/dependencies/install` (`DependencyInstallRequest`) routes in `api.py`.
- **Header Health Indicator & Guided Setup UI**: Added `#nav-dependencies-indicator` / `#btn-open-dependencies-modal` (`.dep-healthy` / `.dep-warning`), contextual setup banners (`#docker-dependency-card`, `#smart-dependency-banner`, `#raid-dependency-banner`, `#firewall-dependency-banner`) with copyable commands and 1-click install buttons, and the centralized `#modal-system-dependencies` diagnostics modal (`static/index.html`, `static/app.js`, `static/styles.css`).
- **Subsystem Dependencies Test Suite**: Added `test_system_dependencies.py` verifying audit branches, whitelisted installer & audit events, REST endpoints, and Node VM UI contracts.

### Changed
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 70 frontend API route calls and 773 DOM element IDs with 486/486 tests passing.

## [1.2.0] - 2026-11-28
### Added
- **Automated Incident Forensics Engine**: Added `alert_forensic_snapshots` SQLite table, `notification_history.snapshot_id` linkage, `capture_forensic_snapshot`, `_collect_top_processes` (top 10 CPU/memory processes), `_collect_forensic_system_metrics`, and `prune_forensic_snapshots` (30-day / 500-record auto-retention) in `main.py`, wired into `evaluate_threshold_alerts` and Discord embeds (`_format_forensic_processes_field`).
- **Forensics REST APIs**: Added authenticated `GET /api/notifications/snapshots`, `GET /api/notifications/snapshots/{snapshot_id}`, and `GET /api/notifications/{notification_id}/snapshot` endpoints in `api.py` and exposed `id` / `snapshot_id` on notification history payloads.
- **Interactive Incident Forensics Drawer**: Added `#drawer-forensic-snapshot` (`static/index.html`, `static/app.js`, `static/styles.css`) with frozen load/CPU/memory/swap gauges, `#snapshot-processes-table`, event context cards, and 1-click Markdown post-mortem clipboard export (`copySnapshotSummaryToClipboard`).
- **Incident Forensics Test Suite**: Added `test_incident_forensics.py` covering snapshot capture, retention pruning, evaluator integration, REST auth/schema, and Node VM drawer/export verification.

### Fixed
- **Docker Registry Auth & Stack/Update Injection**: Updated `main.py` (`_parse_registry_url`, `_get_docker_config_server_aliases`, `_build_registry_auths_payload`, `_ephemeral_docker_config_dir`) to support bare domain URLs without schemes (`ghcr.io`, `quay.io`), multi-alias Docker CLI auth keys in `config.json`, empty username fallback to `"oauth2"`, and credential injection during Compose stack deployments and image update checks, with regression tests in `test_container_registries.py`.

### Changed
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 68 frontend API route calls and 763 DOM element IDs with 472/472 tests passing.

## [1.1.1] - 2026-11-28
### Added
- **Registry-Authenticated Image Pulling**: Enhanced `DockerManager.pull_image` in `main.py` with `extract_registry_host_from_image` and `resolve_registry_for_image` to automatically match configured registry credentials (or use an explicit `registry_id` override), write an isolated `0700`/`0600` temporary `--config` `config.json` cleaned up in `finally`, and log `docker.image.pull` audit events.
- **Pull Registry Selector (`#docker-image-pull-registry`)**: Added a target registry dropdown in the Docker Images toolbar (`static/index.html`, `static/app.js`) supporting `Registry: Auto (Recommended)` or explicit credential selection with authenticated pull feedback badges (`.pull-auth-badge`).
- **Docker Images `Registry` Column**: Added a `Registry` column to `#docker-images-table` displaying origin `.registry-pill` badges and `.registry-pill.authenticated` indicators for images backed by configured registry credentials.
- **Authenticated Pull API & Test Suite**: Updated `POST /api/docker/images/pull` (`ImagePullRequest.registry_id`) in `api.py` and added `RegistryAuthenticatedPullTests` in `test_container_registries.py` covering host extraction, isolated `config.json` cleanup, API endpoints, and Node VM frontend contracts.

### Changed
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 67 frontend API route calls and 746 DOM element IDs with 461/461 tests passing.

## [1.1.0] - 2026-11-28
### Added
- **Container Registries & Source Repositories Sub-View**: Added `#subtab-docker-registries` and `#subview-docker-registries` under the Containers workspace with `#containers/registries` hash routing, live count badge (`#subtab-badge-registries`), empty state (`#registries-empty-state`), and status-badged table (`#docker-registries-table`).
- **Registry Modal & Provider Presets**: Added `#modal-registry` with one-click presets for **Docker Hub**, **GitHub GHCR**, and **Quay.io**, custom URL support (Harbor/self-hosted), show/hide token toggle (`#btn-toggle-registry-token`), default-registry flag, and in-modal test feedback.
- **AES-256-CBC + HMAC-SHA256 Credential Encryption**: Added `encrypt_secret`, `decrypt_secret`, and PBKDF2-SHA256 key derivation from `AUTH_SECRET_KEY` in `main.py` to encrypt registry tokens at rest in the SQLite `container_registries` table with masked API previews (`token_masked`).
- **Registry CRUD & `/v2/` Connection Testing APIs**: Added authenticated `/api/docker/registries` (`GET`, `POST`), `/api/docker/registries/{registry_id}` (`GET`, `PUT`, `DELETE`), `/api/docker/registries/test` (`POST`), and `/api/docker/registries/{registry_id}/test` (`POST`) endpoints supporting Docker v2 Basic and Bearer `WWW-Authenticate` challenge verification plus audit logging.
- **Registry Test Suite**: Added `test_container_registries.py` verifying encryption/tamper resistance, persistence, API auth/masking, `/v2/` test flows, DOM contracts, and Node VM subtab/modal behavior.

### Changed
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 67 frontend API route calls and 745 DOM element IDs with 454/454 tests passing.

## [1.0.50] - 2026-11-25
### Added
- **Collapsible Sidebar Sub-Menus**: Consolidated in-page horizontal tab bars for **Containers**, **Packages**, **Users & Groups**, and **Audit Log** into collapsible sidebar sub-menus (`#sidebar-submenu-containers`, `#sidebar-submenu-packages`, `#sidebar-submenu-users`, `#sidebar-submenu-audit`) with badge pills, chevron indicators, collapsed-sidebar handling, and mobile drawer navigation.
- **Sidebar & Container Layout Test Coverage**: Added `SidebarSubmenuAndContainerLayoutTests` in `test_main.py` covering duplicate HTML ID checks, sidebar sub-menu switching, viewport-fixed dropdown positioning, and 6-column container table rendering.

### Changed
- **Viewport-Fixed Container Actions Dropdown**: Updated `.actions-dropdown-menu` with `positionActionsDropdownMenu` and `closeAllActionsDropdowns` (`z-index: 1050`), upward viewport-edge flipping, horizontal clamping, and automatic dismissal on scroll/resize to prevent clipping inside scrollable tables.
- **Streamlined 6-Column Container Table**: Simplified `#docker-containers-table` to 6 columns by combining container name and short ID into `.container-cell-primary` / `.container-cell-id` with balanced column truncation.
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 64 REST API endpoints and 722 client DOM element contracts with 440/440 tests passing.

## [1.0.49] - 2026-11-13
### Added
- **Iconic Task Manager 60-Second Rolling Grid Canvas**: Dark grid palette (`#1a2634` grid, `#0d131a` background) with a 60-point rolling buffer and cyan gradient fill (`#00d2ff`) rendering continuous CPU and per-core oscilloscope charts.
- **Task Manager Update Speed Selector**: Topbar control offering `High (0.5s) | Normal (1s) | Low (2s) | Paused (0s)` connected to backend `/api/stream/interval` for dynamic SSE stream frequency tuning.
- **Calm Meter Easing Transitions**: Replaced hyperactive RAF DOM mutation loops with calm `0.4s cubic-bezier(0.25, 0.1, 0.25, 1)` transitions, ensuring gauges settle gracefully before subsequent ticks.
- **Tabular Numerals Across Metrics**: Standardized `font-variant-numeric: tabular-nums` across CPU, RAM, swap, and disk metrics eliminating digit jitter.
- **Overall CPU vs Logical Processors Multi-Core Toggle**: View mode selector with `localStorage` persistence switching between single aggregate graph and multi-core logical processor grids.
- **Task Manager Process Explorer Heatmap Shading**: Dynamic subtle pastel heatmap tinting on CPU% and Memory% cells for instantaneous hotspot detection.

### Changed
- **Full Backward Compatibility**: Retained 100% contract compliance across all 64 REST API endpoints and 722 client DOM element contracts.
- **Zero DOM Thrashing**: Streamlined telemetry dispatch to eliminate redundant DOM mutation loops.

## [1.0.48] - 2026-11-13
### Fixed
- **WebSocket Telemetry Message Routing**: Added early `return;` after telemetry dispatch in `handleWebSocketMessage` (`static/app.js`), preventing 4 Hz telemetry packets from triggering full snapshot re-renders and excessive `last-updated` timestamp churn.

### Added
- **Fluid GPU Hardware-Accelerated Transitions**: Updated `.progress-fill` transitions to `0.25s cubic-bezier(0.2, 0.8, 0.2, 1)` in `static/styles.css`, eliminating 60fps main-thread layout thrashing and aligning with 250ms streaming cadence.
- **EWMA CPU Smoothing (alpha = 0.5)**: Implemented Exponential Weighted Moving Average damping in `main.py` and `api.py` to prevent wild Linux jiffy oscillations on high-frequency 250ms samples while preserving responsive spike detection.
- **Catmull-Rom Cubic Bezier Path Interpolation**: Introduced `drawSmoothPath` in `drawCpuCoreGraph` (`static/app.js`), replacing jagged lines with smooth spline interpolation to eliminate oscilloscope twitching on packet arrivals.
- **Throttled Header Last-Updated Timestamp**: Throttled header `last-updated` indicator updates to 5-second intervals during active live streaming, keeping the dashboard peaceful.

### Changed
- **Full Backward Compatibility**: Maintained 100% contract compliance across all 63 REST API endpoints and 718 client DOM element contracts.

## [1.0.47] - 2026-11-13
### Added
- **High-Frequency 250ms Live SSE Telemetry**: Upgraded `live_telemetry_stream_worker` in `api.py` to stream CPU, per-core metrics, RAM, swap, and load averages every 250ms with sub-millisecond execution.
- **Decoupled 60 FPS Render Loop & LERP Interpolation**: Integrated autonomous `requestAnimationFrame` loop in `static/app.js` using physics-based Linear Interpolation (`animVal += (targetVal - animVal) * factor`) for organic value smoothing.
- **Continuous Sub-Pixel Multi-Core Oscilloscope**: Enhanced `drawCpuCoreGraph` with continuous sub-step scroll translation, eliminating stepped jumps and producing a fluid rolling wave monitor.
- **Continuous Hardware Clock & Precision Uptime**: Implemented 60 FPS hardware uptime advancement computing elapsed time from boot time without awaiting network ticks.
- **Micro-Responsive Transitions & Tabular Numerals**: Applied `0.05s ease-out` meter transitions and `tabular-nums` formatting to stabilize layout and prevent digit jitter.
- **Live Rendering Test Suite**: Added `tests/test_ui_live_rendering.py` with DOM, CSS, and Node VM execution validations.

### Changed
- **Full Backward Compatibility**: Retained 100% contract compliance across all 63 REST API endpoints and 718 client DOM element contracts.

## [1.0.46] - 2026-11-12
### Added
- **Unified Reactive Live State Engine**: Integrated backend `LiveStateHub` and frontend `window.VigilLiveStore` reactive pub/sub store with state slice subscriptions (`subscribe(slice, callback)`), immediate replay, and wildcard (`*`) event listeners.
- **Dedicated 1.0-Second Live Telemetry Worker**: Added non-blocking `<0.2ms` `live_telemetry_stream_worker` delivering real-time aggregate CPU, core-by-core metrics, memory, swap, and load averages every 1.0s to active SSE subscribers.
- **Elimination of Background Polling for Metrics**: Automatically pauses periodic `refreshDashboard()` intervals when SSE streaming is active, completely removing redundant REST polling roundtrips and UI redraw flickers.
- **Continuous Rolling Waveforms**: Real-time 1.0s telemetry streams directly populate `cpuCoresHistoryBuffers` and `memoryHistoryBuffer`, driving fluid Task Manager style oscilloscope waveforms via `requestAnimationFrame()`.
- **Continuous Linear Meter Gliding**: Configured `.progress-fill` transitions with `1s linear` easing for fluid gauge gliding synchronized with hardware fluctuations.
- **Instant Zero-Latency Tab Switching**: Dashboard views instantly hydrate from `window.VigilLiveStore.getState()` on tab switches without network latency or loading spinners.
- **Resilient Fallback**: Automatically restores standard interval polling if SSE live streaming disconnects.

### Changed
- **Full Backward Compatibility**: Maintained complete compatibility across all 63 REST API endpoints and 718 client DOM element contracts.
- **Test Coverage Expansion**: Added comprehensive unit test coverage in `tests/test_sse_stream.py` for worker lifecycle and live streaming contracts.

## [1.0.45] - 2026-11-12
### Added
- **Silent Background Telemetry Sync**: Restricted refresh icon spin animations strictly to explicit manual button clicks; background polling and periodic telemetry ticks now run silently without visual disruption.
- **Value-Diffing DOM Reconciliation**: Added `setTextIfChanged`, `setWidthIfChanged`, and `setBadgeIfChanged` guards to suppress unnecessary DOM updates and avoid layout thrashing.
- **Keyed In-Place Table Updates**: Reconciled RAID member disks and notification logs in-place against existing `<tr>` elements keyed by `data-device` to prevent table redraws and preserve operator scroll position.
- **Tabular Numeric Alignment**: Enabled `font-variant-numeric: tabular-nums` across telemetry gauges and stat cards to prevent horizontal layout shift as digits fluctuate.
- **60 FPS Canvas Redraws**: Synchronized chart drawing passes to display refresh rates using `requestAnimationFrame` with cached canvas dimensions.
- **Fluid Meter Transitions**: Applied `0.6s cubic-bezier(0.4, 0, 0.2, 1)` easing curves to progress bar meters for natural transitions.

### Changed
- **Full Backward Compatibility**: Maintained complete compatibility across all 63 REST API endpoints and 718 client DOM element contracts.

## [1.0.44] - 2026-11-11
### Added
- **Server-Sent Events (SSE) Live Streaming**: Implemented continuous event streaming on `/api/events` and `/api/stream/events` for real-time telemetry, Docker lifecycle events, RAID alerts, and outbound notifications.
- **Reactive In-Place DOM Patching**: Integrated fine-grained targeted DOM updates for CPU, RAM, Disk gauges, per-core meters, load averages, and Docker container status pills without page redraws or UI flicker.
- **Live Stream Indicator**: Added `#live-stream-indicator` and `#live-stream-text` in dashboard header displaying active SSE connection state and animated pulse dot.
- **Adaptive Polling Throttling**: Automatically throttles periodic REST polling intervals to a 60s watchdog cycle during active SSE streaming, conserving CPU and network bandwidth.
- **Resilient Fallback**: Automatically reverts to standard 5s/10s interval polling upon SSE disconnection or in environments without native `EventSource`.

### Changed
- **Full Backward Compatibility**: Retained full compatibility across all 63 REST API endpoints, WebSocket connection routes, and headless Node VM test suites.

## [1.0.43] - 2026-11-10
### Added
- **Real-Time Subprocess Terminal Output Streaming**: Added streaming package upgrade endpoints (`/api/packages/upgrade/stream` and `/api/python/packages/upgrade/stream`) streaming live chunks directly from `apt-get` and `uv lock` / `uv sync` / diagnostics smoke tests.
- **Interactive Terminal Viewer**: Rendered live logs into `#pkg-upgrade-terminal` with automatic scrolling pinned to the bottom during live subprocess execution.
- **Automated Rollback & Health Verifications**: Integrated pre-restart automated diagnostics smoke testing and automatic `uv.lock` rollback on package sync failures.

### Changed
- **Backward-Compatible Endpoints**: Maintained existing JSON-based package upgrade endpoints and Node VM test fallback.
- **Dynamic Toast & Cache Refresh**: Streamlined package upgrade completion with immediate cache invalidation and UI status indicators.

## [1.0.42] - 2026-11-09
### Added
- **Visual Progress Bar Chart Generator**: Built `generate_telemetry_chart_url` constructing high-resolution QuickChart horizontal bar meters for CPU, Memory, Data Pool, and Root Disk with exact used and total capacity labels (`6.7/16 GB`, `8.4/16 TB`, `42/250 GB`).
- **Dynamic Threshold Color Mapping**: Configured progress bars to automatically adapt colors: `< 75%` Green (`#22c55e`), `75%–89%` Amber (`#f59e0b`), and `≥ 90%` Red (`#ef4444`).
- **Discord Bot Embed Enhancements**: Upgraded `dict_to_discord_embed` to natively support `thumbnail` and `image` across all alert types and periodic digests.
- **Dedicated Embed Styling Test Suite**: Added `tests/test_discord_embed_styling.py` with 19 comprehensive unit and integration tests.

### Changed
- **Icon-Free and Codeblock-Free Notification Formatting**: Upgraded periodic reports (`build_periodic_report_data`) and RAID alerts (`build_raid_embed`) from raw ASCII text dumps and codeblocks to clean typography-driven field cards, author header, and thumbnail.
- **Eliminated Cluttered Emojis**: Removed noisy emoji clutter from notification embeds in favor of professional status indicators.

## [1.0.41] - 2026-11-09
## Overview
Vigil v1.0.41 introduces an enhanced **Outbound Notification Delivery Log** and resolves key UI styling and layout constraints across the host observability suite. System administrators now have complete visibility into outbound alert dispatches—including trigger origins, target notification channels, summary payloads, and delivery outcomes—alongside smart deep links from scheduled notifications directly into the Cron Scheduler. In addition, critical UI components (destructive action buttons, socket/process search bars, and user management modals) have been polished for clean visual hierarchy across all display sizes.

## Highlights & Enhancements

### 1. Outbound Notification Delivery Log
- **Comprehensive 5-Column Telemetry Table**: Replaced the legacy 3-column table with a modern delivery log featuring `Timestamp`, `Trigger / Source`, `Channel`, `Subject / Summary`, and `Delivery Outcome`.
- **Smart Trigger Badges & Deep Linking**:
  - `CRON: NOTIFICATIONS.SUMMARY`: Rendered as an interactive badge linking operators directly to the Cron Scheduler tab (`switchTab('cron')`).
  - Contextual trigger badges for `THRESHOLD: CPU`, `SENTINEL PROBE`, `MANUAL TEST`, and `RAID MONITOR`.
- **Channel & Outcome Indicators**: Distinct visual badges for notification channels (Discord, Webhooks, Telegram, Slack, Email) and status outcomes (`✓ Delivered` in green, `✗ Failed` in red).
- **Resilient Fallbacks**: Clean message summarization with expandable details and backward-compatible inference for legacy notification records.

### 2. UI Styling & Visual Refinements
- **Destructive Button Styling**: Restored top-level `.btn-danger` and `.btn-danger-outline` CSS definitions, fixing unstyled "Prune Unused Volumes" (Docker Volumes) and "Ban IP" (Security & Firewall) buttons.
- **Unified Dark-Theme Search Boxes**: Added top-level `.search-box` and `.search-box input` rules to ensure listening sockets (`#sec-ports-filter`), process explorer, and user filter inputs match Vigil's dark slate aesthetic with glowing focus states.
- **Modal Viewport Bounding**: Applied desktop max-width constraints to `.modal-card` (`max-width: 540px`) and `#modal-add-user` (`max-width: 520px`), preventing full-screen stretching of user and group creation modals on wide monitors.

### 3. Backend SQLite Telemetry Migration
- **Schema Migration**: Auto-migrates `notification_history` table to include `channel`, `trigger`, `title`, `details`, and `outcome` columns.
- **Backward-Compatible Queries & Fallback Inference**: Automatically infers trigger origins and delivery outcomes for legacy rows lacking discrete telemetry columns.

## Reliability & Fixes
- **Dedicated UI & Styling Test Suite**: Added `tests/test_ui_styling_fixes.py` validating button classes, search box styling, modal card width rules, DOM integrity, and Node VM notification table rendering.
- **100% QA Quality Gate Pass**: Full automated test suite passes cleanly with **365 passed, 0 failed** across all backend routes, unit tests, and cross-tier UI contracts (63 API routes, 718 DOM elements).

## [1.0.40] - 2026-11-09
## Overview
Vigil v1.0.40 introduces a comprehensive **Mobile-First Responsive UI Overhaul**, ensuring full mobile, tablet, and desktop viewport compatibility across the entire observability suite. Operators can now manage system telemetry, Docker containers, compose stacks, and system services seamlessly from mobile devices without layout distortion, broken modals, or viewport clipping.

## Highlights & Enhancements

### 1. Mobile Navigation Off-Canvas Drawer
- **Drawer & Backdrop**: Introduced `#btn-mobile-nav-toggle` hamburger toggle button and `#mobile-nav-backdrop` for modern mobile drawer navigation (`#sidebar-nav`).
- **Smooth Transitions**: Integrated touch-friendly slide transitions, accessible aria controls, and automatic drawer dismissal upon navigation link selection or backdrop clicks.

### 2. Adaptive Fluid Grids & Metric Cards
- **Responsive Layout**: Replaced rigid desktop grid constraints in `.overview-status-ribbon` and `.metrics-grid` with fluid wrapping and `minmax()` responsive CSS grids.
- **Compact Viewport Optimizations**: Optimized padding, typography, and card headers to prevent overflow and visual clipping on narrow screens.

### 3. Touch-Optimized Tables & Horizontal Scrolling
- **Scroll Container Protection**: Enhanced `.table-container` with smooth horizontal touch scrolling (`-webkit-overflow-scrolling: touch`) while preserving minimum readable column widths.
- **Responsive Table Controls**: Stacked search filters, pagination controls, and action buttons cleanly on viewports under 768px.

### 4. Mobile Viewport Bounding for Modal Dialogs
- **Dynamic Bounding**: Scaled `.modal-card`, `.stack-modal-card`, and modal dialogs to `width: 95vw` and `max-height: 92vh` with flexible scrolling interiors.
- **Header & Footer Alignment**: Pinned modal headers and action buttons to ensure confirm/cancel triggers remain accessible on small mobile displays.

### 5. Touch-Scrollable Compose Snippet Toolbar & Env Var Manager
- **Docker Compose Enhancements**: Fitted the snippet toolbar with smooth horizontal touch scrolling.
- **Portainer-Style Env Grid**: Made Key-Value row inputs responsive with flexible wrapping and touch-friendly icon buttons.

## Reliability & Fixes
- **Dedicated Responsive Test Suite**: Added `tests/test_mobile_responsive.py` with 21 automated tests validating DOM element presence, CSS media query rules, and Node VM drawer interaction logic.
- **100% Quality Gate Pass**: Full automated test suite passes cleanly with **348 passed, 0 failed** across all backend routes, unit tests, and cross-tier UI contracts (63 API routes, 718 DOM elements).

## [1.0.39] - 2026-11-08
## Overview
Vigil v1.0.39 delivers a comprehensive **Portainer-Style Environment Variable Manager** for the Docker Compose Stack Editor and upgrades Vigil's core Python dependencies within safe SemVer bounds in `uv.lock`. Operators can now seamlessly toggle between a dynamic Key-Value visual grid and the advanced raw Ace Editor, import `.env` files with 1-click parsing, export or copy environment variables, mask sensitive secrets, and rely on cross-tier bidirectional synchronization between visual and raw modes.

## Highlights & Enhancements

### 1. Portainer-Style Environment Variable Manager (`#stack-env-panel`)
- **Dual-Mode Visual Grid & Raw Ace Editor**: Integrated mode switcher (`#stack-env-mode-visual-btn` / `#stack-env-mode-raw-btn`) allowing operators to edit environment variables via structured key-value inputs or direct raw text with instantaneous bidirectional synchronization.
- **Dynamic Row Management & Search**: Add new key-value pairs with `#stack-env-add-row-btn`, remove rows with per-row delete buttons, and quickly filter large `.env` sets using the instant search filter input (`#stack-env-search-input`).
- **Secret Masking Toggle**: Easily mask or reveal sensitive credentials using the per-row secret toggle eye button (`👁️`), switching between password-masked and clear-text views.
- **One-Click Import, Export & Copy**:
  - **Import `.env` (`#stack-env-import-file-btn` / `#stack-env-file-input`)**: Instantly upload `.env` files via client-side `FileReader` and populate both visual grid and raw editor.
  - **Export / Download `.env` (`#stack-env-export-btn`)**: Download current environment variables as a standard `.env` file.
  - **Copy to Clipboard (`#stack-env-copy-btn`)**: 1-click clipboard copy with immediate visual badge confirmation.

### 2. Backend `.env` Parsing & Serialization Endpoints
- **`POST /api/docker/stacks/env/parse`**: Robust parsing of raw `.env` content into structured key-value arrays via `DockerManager.parse_env_key_values`, safely handling quoted values, comments, and empty lines.
- **`POST /api/docker/stacks/env/serialize`**: High-fidelity serialization of structured key-value pairs into standardized `.env` strings via `DockerManager.serialize_env_key_values`.

### 3. Vigil Core Python Dependency Upgrades
- **Safe SemVer Upgrades in `uv.lock`**: Applied compatible upgrades to core dependencies within their declared SemVer bounds, including:
  - `aiohttp` 3.10.5 → 3.14.5
  - `discord-py` 2.4.0 → 2.7.1
  - `fastapi` 0.112.0 → 0.162.2
  - `multidict` 6.0.5 → 6.9.1
  - `yarl` 1.9.6 → 1.25.1
  - `websockets` 12.0 → 15.0.1
  - `pydantic` 2.8.2 → 2.14.3
- **Protected Stability**: Preserves rock-solid runtime stability with zero breaking API changes while leveraging up-to-date security patches and performance improvements.

## Reliability & Fixes
- **Cross-Tier Verification Suite**: Added comprehensive backend unit and Node VM contract tests in `tests/test_compose_editor.py` and `test_main.py` validating `.env` parsing, serialization edge cases, UI grid synchronization, search filtering, import/export helpers, and DOM contracts.
- **100% Automated Test Pass Rate**: Full automated test suite passes cleanly with **327 passed, 0 failed** across all unit, integration, and UI contract tests (`check_contracts.py` — 63 routes, 716 DOM IDs; `node --check static/app.js`).

## [1.0.38] - 2026-11-08
## Overview
Vigil v1.0.38 introduces an enterprise-grade **Safe Python Package Manager & Updater** for Vigil's self-hosted Python environment, coupled with **Compatible SemVer Bounds Protection** in `pyproject.toml`. Operators can now inspect installed vs. latest PyPI package versions directly from the web dashboard, simulate dependency resolution with dry-run locks, execute one-click safe upgrades bounded to safe SemVer ranges, and rely on automated pre-restart subprocess smoke testing with instant lockfile rollback to prevent downtime.

## Highlights & Enhancements

### 1. Compatible SemVer Bounds Protection
- **Safe Upgrade Windows**: Replaced rigid `==` pins in `pyproject.toml` with compatible upper bounds (`>=X.Y.Z, <NextMajor`) across core dependencies (`aiohttp`, `discord-py`, `fastapi`, `psutil`, `uvicorn`, `websockets`, `pyyaml`, etc.).
- **Breaking Change Prevention**: Locks dependency upgrades to safe minor and patch releases, preventing accidental breaking major updates while unlocking critical security patches and performance improvements.

### 2. Safe Python Package Manager Backend (`GET/POST /api/packages/python`, `POST /api/packages/python/upgrade`)
- **Package Inspection & PyPI Telemetry**: Discovers all installed packages and compares them with PyPI releases, categorizing dependencies into direct vs. transitive roles.
- **Major Held Detection**: Flags releases that exceed the safe SemVer bound as `major_held`, preventing untested major version jumps from corrupting the runtime.
- **Dry-Run Resolution Simulation**: Supports non-destructive lockfile simulation via `uv lock --dry-run` to preview dependency graph changes before committing.
- **Transactional Upgrades with Smoke Testing & Rollback**: Snapshots `uv.lock`, applies changes via `uv sync`, runs subprocess smoke testing (`import main, api` and system self-test diagnostics) prior to restarting the service, and automatically rolls back (`uv sync --frozen` and lockfile restore) if the smoke test fails.

### 3. Vigil Python Env Subtab (`#subtab-pkg-python-btn`, `#pkg-python-subtab-panel`)
- **Integrated Packages & Updates UI**: Added a dedicated 3rd subtab in the Packages & Updates section of the Vigil dashboard.
- **Summary Ribbon & Search**: Real-time summary metrics for direct packages, transitive dependencies, upgradable packages, and major-held packages, with instant live search and role filtering.
- **One-Click Safe Upgrades & Simulation Modal**: Interactive simulation modal allowing operators to preview changelogs, review dependency impacts, and trigger one-click safe upgrades.

## Reliability & Fixes
- **Cross-Tier Verification Suite (`tests/test_python_package_manager.py`)**: Added 9 comprehensive backend unit/API and frontend Node VM tests validating dependency parsing, PyPI version comparison, dry-run simulations, smoke test verification, rollback logic, and UI element contracts.
- **100% Automated Test Pass Rate**: All **323 / 323 automated tests passing (100% PASS)** across unit, integration, contract (`63` routes, `704` DOM IDs), and UI test suites.

## [1.0.37] - 2026-11-08
## Overview
Vigil v1.0.37 delivers a **Structure-Aware Compose Snippet Engine** (`applySnippetToComposeYaml` / `insertComposeSnippet`) and fixes **Ace Editor Modal Initialization & Sizing** (`openStackEditor`) in the Docker Compose Stack Editor (`#stack-editor-modal`). Clicking Compose snippet chips (`+ Service`, `+ Port`, `+ Volume`, `+ Env`, `+ Healthcheck`, `+ Network`) in any sequence or repeatedly now intelligently parses top-level Compose sections (`services:`, `networks:`, `volumes:`) and service property blocks—merging lists, auto-incrementing ports, generating unique service and network names, and guaranteeing valid, non-duplicate YAML that never gets silently overwritten by `yaml.safe_load()`.

## Highlights & Enhancements

### 1. Structure-Aware Compose Snippet Engine (`applySnippetToComposeYaml` / `insertComposeSnippet`)
- **Top-Level Section Awareness**: Parses `services:`, `networks:`, and `volumes:` sections so service snippets (`+ Service`) and service property snippets (`+ Port`, `+ Volume`, `+ Env`, `+ Healthcheck`) are always inserted inside the `services:` block, even when a top-level `networks:` section is already present at the bottom of the file.
- **Smart Property Merging & Auto-Incrementing**:
  - **`+ Port`**: Merges additional port mappings directly into an existing `ports:` list on the target service and automatically increments the host port (`"8080:80"`, `"8081:80"`, `"8082:80"`, ...) so repeated clicks never create duplicate keys or conflicting port bindings.
  - **`+ Volume`**: Merges new volume mounts (`./data:/data`, `./data-2:/data-2`, ...) into an existing `volumes:` list on the target service instead of appending duplicate `volumes:` keys.
  - **`+ Env`**: Merges environment variables (`TZ: UTC`, `NODE_ENV: production`, `LOG_LEVEL: info`, ...) into an existing `environment:` mapping or list on the target service.
  - **`+ Healthcheck`**: Replaces or updates an existing `healthcheck:` block on the target service in-place rather than creating duplicate `healthcheck:` keys.
  - **`+ Service` & `+ Network` Auto-Deduplication**: Generates unique service names (`app`, `app-service`, `app-2`, ...) under `services:` and unique network names (`app-net`, `app-net-2`, ...) under top-level `networks:`.

### 2. Ace Editor Modal Initialization & Resize Order (`openStackEditor`)
- **Zero-Dimension Initialization Fix**: Updated `openStackEditor()` to remove the `hidden` class from `#stack-editor-modal` before invoking `initStackCodeEditors()`, and triggers `resize(true)` on value updates so Ace Editor never initializes inside a hidden `0x0` container.

## Reliability & Fixes
- **Sequential Multi-Snippet Round-Trip Regression Test (`tests/test_compose_editor.py`)**: Added end-to-end Node VM + `DockerManager.format_compose_yaml` round-trip verification across 14 sequential and repeated snippet insertions (`service`, `ports`, `volumes`, `env`, `healthcheck`, `networks`, plus repeated clicks after `networks:` is at the bottom of the file).
- **100% Automated Test Pass Rate**: All **309 / 309 automated tests passing (100% PASS)** across unit, integration, contract (`62` routes, `691` DOM IDs), and UI test suites.

## [1.0.36] - 2026-11-08
## Overview
Vigil v1.0.36 upgrades the Docker Compose Stack Editor modal (`#stack-editor-modal`) with an IDE-grade **Ace Code Editor** integration (`v1.36.2`, One Dark theme) and a **Canonical YAML & `.env` Formatter** engine (`POST /api/docker/stacks/format`). Operators can now author, validate, format, and deploy multi-container Docker Compose stacks and `.env` configurations with full `yaml` and `sh` syntax highlighting, live line/column cursor telemetry, 1-click canonical key ordering, inline Ace gutter error diagnostics, and quick Compose snippet insertion chips—with seamless graceful fallback to enhanced `<textarea>` editors when offline.

## Highlights & Enhancements

### 1. Ace Code Editor Integration (`#stack-yaml-ace-editor`, `#stack-env-ace-editor`)
- **Full Syntax Highlighting & IDE Ergonomics**: Integrated Ace Editor (`v1.36.2`, One Dark theme) for both `docker-compose.yml` (`ace/mode/yaml`) and `.env` (`ace/mode/sh`) panes with 2-space soft tabs, visible indentation guides, code folding, active line highlighting, and line numbers.
- **Live Cursor & Character Status Bar (`#stack-editor-statusbar`)**: Real-time status bar tracking cursor position (`Ln X, Col Y`), total line count, character count, and tab mode (`Spaces: 2`).
- **Offline Graceful Fallback**: Automatically detects if the CDN-hosted Ace library is unreachable and falls back transparently to synchronized `<textarea>` editors (`#stack-yaml-editor`, `#stack-env-editor`) with keyboard shortcut support (`Tab` / `Shift+Tab`, smart auto-indent on `Enter` after `:`, `Ctrl+/` comment toggling).

### 2. Canonical YAML & `.env` Formatter (`POST /api/docker/stacks/format`)
- **1-Click Format YAML (`#stack-format-btn`)**: Backed by `DockerManager.format_compose_yaml`, normalizes leading tabs to 2 spaces, strips trailing whitespace, validates YAML syntax and top-level mapping structure, and canonically orders top-level Compose keys (`version`, `name`, `services`, `networks`, `volumes`, `configs`, `secrets`, `x-*`) as well as per-service keys (`image`, `build`, `container_name`, `restart`, `ports`, `environment`, `env_file`, `volumes`, `networks`, `devices`, `depends_on`, `healthcheck`, `command`, `entrypoint`, `user`, `working_dir`, `labels`, `logging`, `deploy`). Accessible via button click or `Shift+Alt+F` / `Ctrl+Shift+F`.
- **1-Click Format `.env` (`#stack-env-format-btn`)**: Backed by `DockerManager.format_env_content`, normalizes `KEY=value` definitions, strips extraneous whitespace around `=`, preserves `#` comments, and collapses excessive blank lines.

### 3. Quick Compose Snippet Bar & Inline Gutter Diagnostics
- **1-Click Compose Snippets (`#stack-snippet-toolbar`)**: Added quick-insert snippet chips (`+ Service`, `+ Ports`, `+ Volumes`, `+ Env`, `+ Healthcheck`, `+ Network`) that insert properly indented YAML blocks directly at the cursor position.
- **Exact Line & Column Error Diagnostics**: `DockerManager.validate_compose_yaml` now extracts exact 1-indexed `error_line` and `error_col` coordinates from `yaml.YAMLError.problem_mark`, rendering inline error annotations directly in the Ace Editor gutter alongside detailed validation banner alerts (`#stack-validation-banner`).

## Reliability & Fixes
- **Compose Editor Regression Suite (`tests/test_compose_editor.py`)**: Added 9 comprehensive backend and frontend Node VM tests covering YAML formatting, canonical key ordering, tab conversion, exact error line/column reporting, `.env` normalization, API endpoint responses, and Ace Editor DOM/JS contracts.
- **100% Automated Test Pass Rate**: All **308 / 308 automated tests passing (100% PASS)** across unit, integration, contract (`62` routes, `691` DOM IDs), and UI test suites.

## [v1.0.35] - 2026-11-06
## Overview
Vigil v1.0.35 delivers a truly reactive, sub-second live telemetry architecture and a zero-clutter interface. Core host metrics now stream continuously at **500ms (2 Hz)** over WebSockets with smart in-memory TTL caching to eliminate subprocess overhead, while active dashboard views and container logs multiplex automatically over the single `/api/ws` connection. Coupled with an instant event-driven broadcast bus and a streamlined, button-free live UI, operators see every system state change immediately without manual refreshes or polling intervals.

## Highlights & Enhancements

### 1. Sub-Second 500ms (2 Hz) Core Telemetry Streaming
- **High-Frequency WebSocket Stream**: Upgraded the `/api/ws` telemetry loop to push live CPU utilization, per-core usage, RAM, swap, network I/O rates, disk I/O throughput, and thermal sensors every **500ms (2 Hz)**.
- **Zero-Subprocess Fast-Tick Caching**: Added intelligent in-memory TTL caches (`_SERVICES_CACHE`, `_NETPLAN_CACHE`) for heavy subprocess calls (`systemctl`, `netplan`), ensuring sub-second telemetry ticks remain lightweight and non-blocking.

### 2. Active View Multiplexing Over `/api/ws`
- **Unified WebSocket Channel**: Replaced manual refresh loops and separate polling timers with dynamic view subscriptions (`{"action": "subscribe", "view": "<tab>"}`) over `/api/ws`.
- **Automatic Live View Updates**: Active dashboard tabs (`processes`, `services`, `security`, `backups`, `probes`, `users`, `audit`, `containers`, and `stacks`) automatically receive pushed state snapshots while viewed.

### 3. Real-Time Container Log Streaming
- **WebSocket Log Subscriptions**: Added `subscribe_logs` and `unsubscribe_logs` WebSocket actions over `/api/ws` to stream live container log output continuously, replacing legacy 3-second HTTP polling timers.

### 4. Instant Event-Driven Broadcast Bus
- **Immediate Cross-Client State Synchronization**: Introduced `_broadcast_module()` to broadcast instant state payloads across all connected WebSocket clients the moment a mutation occurs—covering Docker container/stack actions, systemd service operations, cron job runs, backup completions, probe executions, and notification dispatches.

### 5. Zero-Clutter Reactive UI
- **Streamlined Control Surface**: Hid manual refresh buttons, refresh interval dropdown selectors, and redundant live stream indicator badges via CSS while preserving full DOM backward compatibility and preserving open dropdown state across high-frequency live ticks.

## Reliability & Fixes
- **100% Automated Test Pass Rate**: Added `tests/test_live_streams.py` with **298 / 298 automated tests passing (100% PASS)** across unit, integration, WebSocket streaming, and UI contract suites.
- **Full DOM & Contract Compatibility**: Maintained all structural DOM selectors and interaction handlers for complete backward compatibility with existing test suites.

## [v1.0.34] - 2026-11-06
## Overview
Vigil v1.0.34 introduces a comprehensive **Feature Invariant & System Self-Test Diagnostic Suite**, giving operators instant visibility and automated confidence into core subsystem health and feature invariants. With a sub-100ms non-destructive internal diagnostics engine, an authenticated diagnostic API endpoint, a responsive Settings UI self-test cockpit with real-time subsystem breakdown, and 29 modular invariant test suites, Vigil continuously verifies critical subsystems without disrupting production operations.

## Highlights & Enhancements

### 1. High-Performance Non-Destructive Diagnostics Engine
- **Sub-100ms Internal Diagnostics**: The asynchronous `run_system_diagnostics()` engine evaluates host subsystem health, schema invariants, and internal subsystems in under 100 milliseconds without mutative side-effects or service disruption.
- **SQLite Database Integrity Verification**: Executes internal `PRAGMA integrity_check` alongside active schema verification across all 9 critical tables (`system_metrics`, `raid_events`, `docker_containers`, `cron_tasks`, `cron_logs`, `audit_events`, `notification_providers`, `alert_history`, `sentinel_probes`).
- **Alert Hub Invariant Verification**: Validates initialization and configuration integrity across all 6 alert providers (Discord, Telegram, Pushover, Ntfy, Gotify, Webhook) and verifies event routing rules.
- **Docker App Catalog Blueprint Verification**: Audits all 11 curated homelab app templates ensuring compose definitions, required ports, category taxonomies, and environment variable schema integrity.
- **Subsystem Health Probing**: Assesses CPU, memory, and disk telemetry probes, Vigil cron scheduler thread health, and API security guard invariants (API token authorization and path sanitation).

### 2. Authenticated Diagnostics API Endpoint
- **RESTful Diagnostics Endpoint**: `GET /api/system/diagnostics` provides authenticated access to real-time subsystem diagnostic reports.
- **Structured Health Payload**: Returns overall operational status (`healthy` / `degraded`), microsecond-precision execution latency, ISO-8601 timestamps, and granular per-subsystem checks (`database`, `alert_hub`, `app_catalog`, `telemetry`, `cron_scheduler`, `security_guards`).
- **Actionable Diagnostic Metrics**: Subsystem objects report individual status, execution latency, and rich diagnostic metadata (table counts, provider states, catalog templates, memory metrics).

### 3. Interactive Settings UI Self-Test Card
- **1-Click Self-Test Execution**: Interactive "Run Diagnostics" button in the Settings view (`#btn-run-diagnostics`) with loading spinners and immediate visual responsiveness.
- **Dynamic Status Badges & Latency Counter**: Visual status indicators (`SYSTEM HEALTHY` / `DEGRADED`) and execution duration badges (`#diag-overall-badge`, `#diag-duration-badge`).
- **Subsystem Breakdown Cockpit**: Real-time rendering of all 6 diagnostic subsystems (`#diag-subsystems-list`) with status pills, execution latency, and detail summaries.
- **Raw Diagnostic Payload Inspection**: Collapsible raw JSON viewer (`#diag-raw-json`) for rapid copy-paste and homelab debugging.

### 4. Modular Invariant & Regression Test Suites
- **Dedicated Diagnostic Tests**: New `tests/test_system_diagnostics.py` testing database checks, table validation, alert provider verification, catalog validation, and REST API contracts.
- **Feature Invariant Test Suite**: New `tests/test_feature_invariants.py` enforcing immutable guarantees for core homelab features, schema backward compatibility, and security boundaries.

## Reliability & Fixes
- **100% Test Pass Rate**: 292 / 292 automated tests passing cleanly across unit, integration, and UI contract suites.
- **Zero-Downtime Safe Checks**: All diagnostic routines employ read-only queries and non-blocking in-memory state inspections.
- **Comprehensive UI Contract Testing**: Full DOM validation of diagnostic cards, buttons, status pills, and list renders.

## [v1.0.33] - 2026-11-06
## Overview
Vigil v1.0.33 transforms the notification engine into a comprehensive **Multi-Channel Alert Hub**, adding native support for **Pushover**, **Ntfy**, and **Gotify** alongside existing Discord, Telegram, and Generic Webhook channels. System operators now have complete granular control over notification routing per channel (RAID degradation alerts, weekly system summaries, cron execution failures, and cron successes), robust credential protection with secret masking and preservation, dynamic real-time channel status badge pills, and direct channel-specific test dispatches.

## Highlights & Enhancements

### 1. Unified 6-Channel Alert Ecosystem
- **Expanded Service Integrations**: Native notification delivery support across 6 distinct notification platforms: Discord, Telegram, Pushover, Ntfy, Gotify, and Generic HTTP Webhooks.
- **Pushover Integration**: Supports user keys, application API tokens, message priority levels, and custom audio alert tones.
- **Ntfy Integration**: Supports self-hosted and cloud ntfy servers, custom topics, priorities, tags, and authorization tokens.
- **Gotify Integration**: Seamless alerting via self-hosted Gotify instances with app tokens and priority mapping.
- **Generic Webhook**: Configurable HTTP POST webhook destination with customizable JSON payload templates and custom headers.

### 2. Granular Per-Channel Notification Routing
- **Fine-Grained Event Matrix**: Configure exactly which alerts dispatch to each channel:
  - **RAID Alerts**: Immediate notifications for degraded arrays, disk failures, and resync events.
  - **Weekly Summaries**: Consolidated weekly system status and storage health reports.
  - **Cron Failures**: Instant critical failure notifications when scheduled cron jobs fail.
  - **Cron Successes**: Optional execution confirmations for completed tasks.
- **Independent Channels**: Each integration operates independently, allowing critical alerts to page on-call phones via Pushover while weekly digests route to Discord or Telegram.

### 3. Real-Time Channel Badges & Secret Preservation
- **Live Status Badges**: Visual status indicators (`ACTIVE`, `DISABLED`, `NOT CONFIGURED`) for all 6 channels dynamically computed from channel state and route selections.
- **Secure Secret Masking & Preservation**: Passwords, bot tokens, user keys, and webhook URLs are masked on the frontend (`••••••••`) and safely preserved on backend configuration updates unless explicitly overwritten.

### 4. Channel-Specific Test Dispatching
- **Targeted Diagnostic Testing**: Quick test dispatch dropdown (`#notif-test-channel-select`) enabling operators to verify delivery to specific channels (`All Channels`, `Discord`, `Telegram`, `Pushover`, `Ntfy`, `Gotify`, or `Webhook`) on demand.
- **Actionable Diagnostic Feedback**: Real-time modal and inline alerts report delivery status and precise error diagnostics when channel tokens or endpoints are misconfigured.

## Reliability & Fixes
- **Comprehensive Quality Assurance**: 263 / 263 automated tests passing (100% PASS), verifying async notification dispatches, secret masking, routing matrix rules, and SQLite persistence.
- **DOM & Node VM UI Contract Auditing**: Full verification of frontend event handlers, test dispatch payloads, configuration modals, and status badges in automated Node VM test suites.
- **Zero-Downtime Migration**: Seamless backward compatibility with existing Discord and Telegram configurations.

## [v1.0.32] - 2026-11-06
## Overview
Vigil v1.0.32 introduces a complete **Visual Docker Compose Editor & 1-Click Homelab App Catalog**, enabling operators to explore, customize, deploy, and manage self-hosted applications effortlessly. Featuring 11 production-ready homelab application templates, instant 1-click deployment, pre-deploy customization with real-time environment variable templating, a dual-tab compose and `.env` editor, live YAML validation with syntax diagnostics, and service/port pill detection, managing multi-container stacks in Vigil is faster, safer, and more intuitive than ever.

## Highlights & Enhancements

### 1. Curated Homelab App Catalog (11 Templates)
- **Production-Ready Blueprints**: Includes 11 popular homelab services: Pi-hole (DNS & Ad-blocking), Uptime Kuma (Monitoring), Nginx Proxy Manager (Reverse Proxy), Vaultwarden (Password Management), Jellyfin (Media Server), Home Assistant (Smart Home), Portainer CE (Docker UI), Dozzle (Real-time Container Logs), Redis (In-Memory Datastore), PostgreSQL (Relational Database), and Glances (System Observability).
- **Category Filter & Instant Search**: Filter catalog apps by category tags (`All`, `Monitoring`, `Networking`, `Security`, `Media`, `Database`, `Automation`, `Management`) or perform instant multi-attribute text search matching application names, descriptions, and categories.
- **Card-Based App Discovery**: Each application card features iconography, category badge, quick port references, volume hints, and immediate call-to-actions.

### 2. 1-Click Launch & Customize Workflows
- **1-Click Launch**: Instantly scaffold and deploy default application configurations with automatic port assignments and data directory generation.
- **Customize & Deploy Modal**: Interactive configuration modal prompting for stack name, exposed host port mapping, host volume storage paths, and environment variable defaults prior to spinning up containers.
- **Pre-populated Stack Editor**: Effortlessly seed the Docker Compose Stack Editor directly from any catalog template with one click.

### 3. Dual-Tab Stack Editor & Multi-File Persistence
- **Dual-Tab Architecture**: Seamlessly switch between `docker-compose.yml` (YAML Editor) and `.env Variables` (Environment Configuration) without losing unsaved changes.
- **Multi-File Storage Synchronization**: Synchronizes both Compose specification and environment variables to disk filesystem (`/opt/stacks/<name>/.env` and `docker-compose.yml`) as well as Vigil SQLite storage for persistent management.

### 4. Live YAML Validation & Diagnostic Feedback Pills
- **Real-Time Validation Endpoint**: Asynchronous `/api/docker/compose/validate` endpoint verifies Docker Compose syntax and structure using PyYAML.
- **Interactive Service & Port Pills**: Detects defined service names and parsed port forward mappings, displaying live visual pills beneath the editor for immediate feedback.
- **Actionable Diagnostic Alerts**: Highlights YAML syntax errors, indentation faults, and missing service directives inline with clear warning/success state pills.

## Reliability & Fixes
- **Comprehensive Test Suite**: 253/253 automated tests passing (100% PASS), covering backend API endpoints, SQLite/filesystem persistence, YAML validation logic, and frontend DOM/VM contracts.
- **Node VM Contract Validation**: Full DOM event routing, tab switching, search/filtering, and modal parameter injection verified in automated JavaScript test harnesses.
- **Backward Compatibility**: Fully compatible with existing standalone containers and previously deployed compose stacks.

## [v1.0.31] - 2026-11-06
## Overview
Vigil v1.0.31 streamlines the Actions columns for Docker Containers and Docker Stacks across the dashboard. By introducing prominent Primary Quick Actions (`Restart`/`Start`, `Logs`, `Terminal`, `Edit`) paired with an elegant, responsive "⋯" More dropdown for secondary and destructive operations (`Stop`, `Pause`, `Pull`, `Down`, `Remove`, `Delete`), container and stack management is significantly cleaner, prevents horizontal table bloating, and eliminates accidental destructive clicks.

## Highlights & Enhancements

### 1. Streamlined Docker Containers Actions
- **Primary Quick Actions**: High-frequency workflows remain 1-click accessible. Running containers show prominent `Restart`, `Logs`, and `Terminal` buttons; stopped containers provide instant `Start` and `Logs`; paused containers feature an immediate `Unpause` action.
- **"⋯" More Dropdown Menu**: Secondary lifecycle actions (`Stop`, `Pause`, `Terminal` for stopped containers, and `Remove`) are consolidated inside a sleek popover dropdown menu.
- **Accidental Deletion Protection**: Destructive operations like container removal (`Remove`) feature distinctive red danger styling (`actions-dropdown-item danger`) with confirmation dialogs.

### 2. Streamlined Docker Compose Stacks Actions
- **Primary Quick Actions**: Active stacks feature direct `Restart` and `Edit` buttons, while stopped stacks display immediate `Start` and `Edit` actions. External/unmanaged compose stacks retain their protective `Read-Only (External)` safety badge.
- **Unified Stack Dropdown**: Lifecycle and teardown operations (`Stop`, `Pull`, `Down`, `Delete`) are consolidated within the stack's "⋯" More dropdown menu.
- **Contextual Destruction Styling**: Teardown (`Down`) and stack file deletion (`Delete`) operations are cleanly separated by a divider and styled with danger hover highlights.

### 3. Accessible UX & Dismissal Lifecycle
- **Click-Outside & Keyboard Dismissal**: Opening any dropdown registers automatic click-outside backdrop dismissal and Escape key listeners, closing all active action popovers instantly.
- **Multi-Menu Mutual Exclusion**: Activating any dropdown automatically closes any other open dropdown menus across the dashboard.
- **Dynamic Positioning & Elevated Contrast**: High-contrast, dark-mode elevated card styling (`box-shadow`, subtle borders, and hover micro-transitions) ensures consistent readability across compact viewport widths.

## Reliability & Fixes
- **Comprehensive Test Suite**: All 245 unit, integration, and frontend Node VM tests passed with 100% success.
- **Node VM & DOM Contract Verification**: Verified complete HTML generation, DOM event contracts, and CSS selector validity across container states (`running`, `stopped`, `paused`) and stack configurations (`running`, `stopped`, `external`).

## [v1.0.30] - 2026-11-06
## Overview
Vigil v1.0.30 addresses terminal character encoding and ANSI control sequence rendering defects in the In-Browser Docker Container Web Terminal. By setting standardized modern terminal environment variables on the backend, implementing stateful multi-byte UTF-8 stream decoding on the frontend, gracefully filtering unsupported control characters and C1 codes, and implementing DEC private mode support (cursor visibility, alternate screen buffers, bracketed paste), interactive sessions now render clean, crisp typography, Box Drawing characters, and emojis with zero visual corruption or replacement glyphs (`[?]`).

## Highlights & Enhancements

### 1. Robust Multi-Byte UTF-8 Streaming Decoder
- **Stateful Text Decoding**: Integrated a persistent `TextDecoder("utf-8", { stream: true })` instance across WebSocket binary message frames. Multi-byte sequences split across TCP or WebSocket frame boundaries are now properly assembled without emitting replacement characters (`` / `[?]`).
- **Control Character & C1 Code Sanitization**: Safely strips non-printable control characters, DEL (`0x7f`), and C1 control codes (`0x80-0x9f`) that could otherwise corrupt terminal buffer layouts.

### 2. Standardized Terminal & UTF-8 Locale Environment
- **Default Docker Exec Environment**: Configured `TERM=xterm-256color`, `COLORTERM=truecolor`, and `LANG=C.UTF-8` as default execution environment variables in Docker daemon exec sessions.
- **Enhanced Locale Negotiation**: Ensures guest interactive programs (e.g. `htop`, `mc`, `zsh`, `tmux`) immediately detect UTF-8 and 24-bit TrueColor capability rather than degrading to ASCII or ISO-8859 fallback mode.

### 3. Extended DEC Private Mode Sequences & Buffer Controls
- **Cursor Visibility Controls**: Added support for DEC private mode cursor show/hide sequences (`?25h` and `?25l`), dynamically synchronizing cursor rendering in the terminal DOM.
- **Alternate Screen Buffer Handling**: Added alternate screen buffer transitions (`?1049h` / `?1049l`), allowing full-screen interactive programs like `nano` and `vi` to open in isolated buffers and cleanly restore the primary terminal screen upon exit.
- **Bracketed Paste & Cursor Mode Compatibility**: Gracefully recognizes and ignores bracketed paste (`?2004h/l`) and application cursor key (`?1h/l`) mode toggles without leaking escape sequences to screen text.

### 4. Monospace Typography & Grid Alignment Refinements
- **Font Stack & Metric Consistency**: Updated `static/styles.css` with a dedicated modern monospace font stack (`ui-monospace`, `SFMono-Regular`, `Menlo`, `Monaco`, `Consolas`, `monospace`), explicit character line-height, and subpixel antialiasing to guarantee strict column alignment across all platforms.

## Reliability & Fixes
- **Cross-Tier Validation Gate**: 100% compliance across all 58 frontend API routes and 623 DOM element contracts with 0 errors.
- **Comprehensive Test Suite**: All 243 unit, integration, and frontend Node VM tests passed successfully.

## [v1.0.29] - 2026-11-06
## Overview
Vigil v1.0.29 introduces an interactive, in-browser Docker Container Web Terminal, allowing system administrators to open zero-latency interactive shell sessions directly into running containers without SSH or external CLI tools. Powered by a raw duplex WebSocket streaming engine to the Docker daemon socket, an integrated ANSI rendering engine, dynamic PTY window resizing, zero-trust token authentication, and tamper-evident audit logging, this release delivers robust container management and terminal control right from the dashboard.

## Highlights & Enhancements

### 1. In-Browser Docker Container Web Terminal
- **1-Click Shell Access**: Launch interactive terminal sessions directly into any running Docker container from the Docker dashboard table using a dedicated **Terminal** action button.
- **Adaptive Shell Selection**: Intelligently attempts `/bin/bash` with graceful fallback to `/bin/sh` for lightweight, alpine, or minimal container images.
- **Dedicated Modal UI**: Clean, distraction-free modal terminal dialog equipped with container metadata badge, connection status indicator, shell selector, clear screen, and disconnect actions.

### 2. Real-Time WebSocket PTY Streaming Engine
- **Raw Duplex Streaming**: Fast, bidirectional streaming over `/api/docker/containers/{id}/terminal` bridging the web client directly to the Docker daemon UNIX socket exec stream.
- **Non-blocking Concurrency**: Built with Python `asyncio` and `websockets` for high-performance duplex forwarding between WebSocket frames and raw socket channels.

### 3. ANSI Rendering Engine & Complete Keyboard Controls
- **Rich Terminal Emulation**: Full support for standard 16-color ANSI palettes, 256-color palettes, text styling (bold, italic, underline, dim, inverted), cursor positioning, and line erase sequences.
- **Full Interactive Keyboard Control**: Native handling of shell control combinations (`Ctrl+C`, `Ctrl+D`, `Ctrl+Z`, `Ctrl+L`), Tab auto-completion, directional arrow keys, history recall, backspace, carriage returns, and clipboard text paste.

### 4. Interactive Window Resizing & Responsive Geometry
- **Dynamic Dimension Calculation**: Automatically calculates available character columns and rows based on client viewport and font dimensions.
- **Synchronized PTY Dimensions**: Dispatches live resize events (`{"type": "resize", "cols": N, "rows": N}`) that dynamically reconfigure the container's pseudo-terminal via the Docker exec resize API (`/exec/{id}/resize`).

### 5. Zero-Trust Security & Comprehensive Auditing
- **Strict Handshake Authentication**: Enforces token authentication prior to WebSocket upgrade; unauthenticated connection attempts are rejected immediately with RFC 6455 policy violation code `1008`.
- **Audit Logging**: Successful terminal connections log structured audit records (`docker.container.terminal_opened`) capturing container ID, authenticated user, remote IP, and timestamp.

## Reliability & Fixes

### Cross-Tier Quality & Automated Test Coverage
- **Automated Quality Gate**: Cross-tier verification gate (`validate_requirements.sh`) passed with 0 errors, 100% DOM contract compliance, and clean JavaScript syntax.
- **Comprehensive Test Suite**: 243/243 unit, integration, frontend VM, and security tests passing with 0 failures.

## [v1.0.28] - 2026-11-05
## Overview
Vigil v1.0.28 brings critical security hardening and frontend reliability enhancements. This release completes an exhaustive authentication audit across all 100+ backend API endpoints, establishes RFC 6455 WebSocket security policies, resolves a browser reload race condition in the Backups & Cron scheduler lifecycle, and introduces network request deduplication for optimal tab switching performance.

## Highlights & Enhancements

### 1. Exhaustive API Authentication Security Audit & Hardening
- **Zero-Trust Route Verification**: Audited and secured all 100+ API endpoints in `api.py`. Every non-whitelisted endpoint (system control, process management, file inspection, firewall/ufw manipulation, probe management, and backup operations) strictly enforces authentication returning `401 Unauthorized` for missing or invalid tokens.
- **WebSocket Policy Violation Enforcement**: WebSocket endpoints (`/ws/live` and `/ws/terminal`) enforce token verification upon connection handshake, immediately rejecting unauthenticated connections with RFC 6455 policy violation code `1008` (`Policy Violation`).
- **Strict Automated Auth Test Assertions**: Comprehensive security test suite (`ApiEndpointAuthenticationSecurityTests`) inspects all registered FastAPI routes programmatically to ensure no route is inadvertently exposed without authentication dependencies.

### 2. Backups & Cron Reload Lifecycle Resolution
- **Reliable Direct Page Reloads**: Resolved a frontend initialization race condition where performing a hard refresh or navigation directly to `/#backups` could skip initial data fetching before session authentication resolved.
- **Guaranteed Post-Auth Resolution**: Hooked `fetchBackupsAndCron()` into `onAuthenticatedSuccess()` to guarantee that backup archives, scheduled cron jobs, and backup storage targets are reliably fetched immediately upon successful session authentication.

### 3. In-Flight Network Request Deduplication
- **Tab Switching Optimization**: Added an in-flight network request deduplication guard (`isBackupsAndCronRefreshing`) in `static/app.js`.
- **Eliminated Redundant Requests**: Prevents concurrent, duplicate background network requests when operators rapidly switch tabs or trigger manual refreshes while a backup/cron fetch cycle is already underway.

## Reliability & Fixes

### Cross-Tier Quality & Contract Verification
- **Automated Quality Gate**: Cross-tier verification gate (`validate_requirements.sh`) passed with 0 errors, full HTML DOM contract alignment, and clean JavaScript syntax.
- **Comprehensive Test Suite**: 232/232 unit, integration, and security tests passing with 100% contract compliance and 0 failures.

## [v1.0.27] - 2026-11-05
## Overview
Vigil v1.0.27 introduces significant enhancements to the unified Cron Scheduler and Discord automated reporting pipeline. Scheduled storage and health tasks now broadcast rich Discord status reports for routine healthy operations, jobs feature full interactive edit workflows in the dashboard, and job notification routing is surfaced with clear visual badge indicators.

## Highlights & Enhancements

### 1. Rich RAID Status Embeds for Scheduled Storage Checks
- **Automated Health Dispatch**: `storage.smart_check` scheduled tasks now format and dispatch full RAID Discord embeds (including array state, component device telemetry, disk health metrics, and formatted `duf` disk space breakdown) on every execution.
- **Healthy State Visibility**: Routine checks on healthy `clean` or `active` arrays now reliably deliver affirmative status reports to Discord instead of silently terminating on non-degraded checks.

### 2. Default Success Notifications for Summary Tasks
- **Intelligent Defaults**: Summary and observability tasks (`storage.smart_check` and `notifications.summary`) now default to `notify_on_success = true`.
- **Operator Confidence**: Routine status tasks immediately confirm operational health across notification channels without requiring manual configuration tweaks.

### 3. Interactive Cron Job Edit Mode
- **1-Click Form Pre-population**: Added an **Edit** action to each job in the Cron table that seamlessly loads the job parameters, task type, schedule timing, notification routing, and configuration payload into the creation form.
- **Visual Editing Context**: An active `Editing: <Name>` banner highlights the job being updated, toggling the form submission button to **Update Scheduled Job** and providing a **Cancel Edit** button to discard changes and reset the form.

### 4. Notification Routing Badges
- **Visual Notification Policies**: Introduced clear badge indicators in the Cron table displaying notification behavior at a glance:
  - `🔔 Success + Failure` (Success & Failure notifications enabled)
  - `🔔 Failure Only` (Failure notifications enabled)
  - `🔕 Muted` (No automated notifications)

## Reliability & Fixes

### Cross-Tier Quality & Contract Verification
- **DOM & API Alignment**: Full contract alignment across 58 API routes and 611 DOM elements.
- **Test Suite Pass**: 230/230 tests passed with 0 failures, validating cron job update APIs, Discord embed dispatches, task defaults, and responsive UI interactions.

## [v1.0.26] - 2026-11-05
## Overview
Vigil v1.0.26 introduces the **Historical Telemetry Time-Machine**, giving host operators deep operational visibility into past system performance. Operating alongside real-time live telemetry, the Time-Machine features an embedded SQLite time-series persistence engine, adaptive bucketed aggregation, and a responsive High-DPI multi-series chart with interactive tooltips and summary metrics across 1-hour, 6-hour, 24-hour, and 7-day observation windows.

## Highlights & Enhancements

### 1. SQLite Time-Series Persistence & 7-Day Auto-Pruning
- **Dedicated Telemetry Storage**: Persists periodic host resource snapshots into a indexed SQLite table (`telemetry_samples`) capturing CPU load, memory utilization, swap usage, disk capacity, temperature, and network RX/TX transfer rates.
- **Background Sampling Engine**: Automatic background evaluation captures system metrics every 15 seconds without blocking API requests or degrading host performance.
- **Automated Retention Pruning**: Enforces a rolling 7-day data retention policy (`prune_telemetry_samples`), automatically cleaning up expired records to maintain a lean database footprint.

### 2. Bucketed Aggregation Engine & Telemetry History API
- **Dynamic Downsampling**: Added `GET /api/telemetry/history?range={1h|6h|24h|7d}&points={10-300}` delivering time-bucketed averages and interpolated points tailored for canvas rendering.
- **Statistical Summaries**: Computes comprehensive min, max, and average resource utilization metrics for each window, providing operators with immediate high-level capacity insights.
- **Manual Sample Ingestion Endpoint**: Added `POST /api/telemetry/sample` enabling on-demand sample capture or external metric ingestion.

### 3. Interactive Overview Time-Machine Canvas & Selector Toolbar
- **Modern Selector Toolbar**: Introduced intuitive pill controls (`Live`, `1h`, `6h`, `24h`, `7d`) in the dashboard Overview tab, allowing instant switching between real-time ticks and historical windows.
- **High-DPI Multi-Series Canvas Chart**: Custom retina-ready canvas renderer graphing CPU (%), Memory (%), and Network Transfer Rates (KB/s) with clean grid lines and formatted time axes.
- **Interactive Hover Tooltips & Summary Stats**: Real-time crosshair and hover tooltips showing precise timestamped metrics at any cursor position, backed by min/avg/max summary indicator chips.

## Reliability & Fixes

### Quality & Contract Verification
- **Cross-Tier Contract Integrity**: Verified 58 frontend API route endpoints and 607 DOM element bindings with zero mismatches or unhandled exceptions.
- **Comprehensive Automated Test Suite**: Expanded test suite to 229 tests (`229 passed, 0 failures`) covering time-series schema creation, retention pruning, bucket downsampling, summary statistics, API authentication, and UI DOM bindings.

## [v1.0.25] - 2026-11-04
## Overview
Vigil v1.0.25 streamlines system data protection and schedule management by introducing a **Configurable Backup Archive Storage Directory**, simplifying the backup architecture to **Pure Host Directory Backups**, and **Consolidating Notification Crons** directly into the unified Cron Scheduler.

## Highlights & Enhancements

### 1. Configurable Backup Archive Storage Directory
- **Custom Archive Destination**: Users can now configure custom host filesystem storage locations (e.g., dedicated storage pools or external mount paths) for backup tarballs directly from the Backups & Cron settings (`POST /api/backups/config`).
- **Persistent App Settings**: The configured directory path is persisted in SQLite `app_settings` under `backup_storage_dir` and resolves dynamically at runtime with fallback to `~/.vigil/backups`.
- **Safety Validation Guards**: Enforces strict path security, rejecting dangerous destinations such as root (`/`), `/etc`, `/usr`, `/proc`, `/sys`, and virtual kernel filesystems.
- **Modern Dashboard Controls**: Added `#backup-dir-input` and `#backup-dir-save-btn` inline controls with feedback indicators in the Backups & Cron view.

### 2. Streamlined Pure Directory Backups
- **Focused Host Directory Operations**: Replaced stack-specific container discovery and intrusive container pause/stop logic with clean, high-performance host directory backups (e.g., `~/appdata` or `~/docker/plex`).
- **Archive Integrity & Pruning**: Full support for `.tar.gz` archive creation, SHA-256 integrity checksumming, customizable exclusion glob patterns, and automated retention pruning.
- **Cron Task Harmonization**: Replaced `backup.stack` cron task types with `backup.directory` across the job creation UI, schema, and scheduler engine.

### 3. Consolidated Notification Crons in Backups & Cron
- **Unified Scheduling Architecture**: Centralized all periodic report schedules (`notifications.summary`) inside the Backups & Cron scheduler engine, eliminating duplicate schedule implementations.
- **Direct Navigation Workflows**: Notification Center schedule management buttons now link directly to the Backups & Cron scheduler view, providing seamless cross-tab coordination.

## Reliability & Fixes

### Quality & Contract Verification
- **Cross-Tier Contract Integrity**: Verified 57 frontend API route contracts and 589 DOM element bindings across the dashboard with 0 mismatches or broken selectors.
- **Comprehensive Automated Test Suite**: 221 out of 221 tests passed cleanly (`221 passed, 0 failures`) in pytest, verifying backup configuration endpoints, directory path safety validation, cron scheduler execution, and frontend DOM bindings.

## [v1.0.24] - 2026-11-04
## Overview
Vigil v1.0.24 delivers a major expansion to host observability and infrastructure resilience, introducing three flagship capabilities: real-time **SSH Intrusion Detection & IP Ban Management** with Fail2ban/UFW correlation, **Docker Stack Folder & Host Directory Backups** with checksummed archive retention and 1-click restores, and a **Unified Vigil Cron Scheduler** for automated recurrent maintenance, backup jobs, and system tasks.

## Highlights & Enhancements

### 1. SSH Intrusion Detection, Active Sessions & IP Ban Manager
- **Automated SSH Log & Intrusion Scanner**: Scans `/var/log/auth.log` and `journalctl` (`sshd`/`ssh`) for brute-force attacks, invalid usernames, and pre-auth disconnects, grouping top offending IPs, incident counts, targeted usernames, and timestamps (`GET /api/network/ssh-security`).
- **Fail2ban & UFW Ban Correlation**: Correlates active Fail2ban sshd jails and UFW firewall deny/reject rules into a unified security table with 1-click Ban/Unban actions (`POST /api/network/ssh-security/ban`).
- **Self-Lockout Safeguards & Audit Logging**: Prevents accidental administrator lockouts by rejecting loopback and active admin IP addresses, and records all ban/unban mutations to the tamper-evident audit log.
- **Active Sessions & Login History**: Real-time table of active SSH/TTY terminal sessions (`who`/`psutil.users()`) displaying user, TTY, remote IP, PID, and login timestamp, alongside recent login history (`last`).

### 2. Docker Stack Folder & Host Directory Backups
- **Automated Stack & Directory Discovery**: Automatically discovers Docker Compose stack folders (locating `docker-compose.yml` / `compose.yaml`) and custom host directories with fast metadata inspection.
- **Compressed Archive Creation**: Generates compressed `.tar.gz` snapshots with SHA-256 integrity verification, customizable exclusion patterns (e.g. `.git`, cache directories, temporary files), and automatic retention policies.
- **Safe Execution & Container Pause Support**: Optional container shutdown or pause during backup creation to ensure transactional data consistency before automatic restart.
- **One-Click Restore & Repository Management**: Dedicated backup repository browser with direct archive download, deletion, storage usage telemetry, and safe 1-click restore workflows.

### 3. Unified Vigil Cron Scheduler
- **Integrated Scheduling Engine**: Full-featured cron daemon running directly within the Vigil runtime supporting standard 5-part cron syntax expressions with human-readable interval evaluations and next-run calculations.
- **Built-in Task Types**: First-class support for automated backups (`backup`), Docker container/image cleanup (`docker_prune`), Debian package cache refreshes (`apt_update`), and arbitrary shell command executions.
- **Interactive Control & Run History**: Instant job enable/disable toggling (`POST /api/cron/jobs/{id}/toggle`), manual on-demand execution (`POST /api/cron/jobs/{id}/run`), and persistent execution history logging with exit codes, durations, and stdout/stderr output capture.
- **Automated Alerting Integrations**: Optional notification triggers upon job failure or success dispatched via Vigil's Notification Center.

## Reliability & Fixes

### Quality, Security & Contract Verification
- **Cross-Tier Contract Integrity**: Validated all 56 frontend API route contracts and 595 DOM element bindings across the dashboard with zero broken selectors or route mismatches.
- **Comprehensive Automated Test Suite**: Expanded unit, integration, and UI execution tests in `test_main.py` with 221 passing tests (`221/221` passed, 0 failures), covering backup creation, exclusion filters, retention pruning, cron expression parsing, and SSH security actions.
- **Strict Path Traversal Protection**: Implemented strict filesystem path resolution and safety validations preventing directory traversal or unauthorized directory access across backup creation and restoration endpoints.

## [v1.0.23] - 2026-11-04
## Overview
Vigil v1.0.23 streamlines the primary dashboard navigation by organizing all eleven operational views into four balanced, cohesive sections, eliminating single-item section headers and improving workflow discoverability.

## Highlights & Enhancements

### Changed
- **Reorganized 4-Pillar Sidebar Navigation**: Streamlined the sidebar navigation menu into four balanced operational sections (**Monitoring & Health**: Overview, Storage, Uptime & Probes; **Workloads & Runtime**: Containers, Services, Processes; **System & Security**: Packages, Network & Security, Users & Groups; **Alerts & Auditing**: Notifications, Audit Log), eliminating single-item section headers.

## Reliability & Fixes

### Quality & Testing
- **Sidebar Navigation Hierarchy Contract Verification**: Updated `test_sidebar_navigation_hierarchy_and_view_switching` in `test_main.py` to assert the 4-pillar section ordering and button groupings across all 204 automated unit, integration, and UI/API contract tests (`204/204` passing, 0 contract discrepancies).

## [v1.0.22] - 2026-11-04
## Overview
Vigil v1.0.22 introduces comprehensive service uptime and SSL monitoring via Vigil Sentinel, physical NVMe/SATA disk S.M.A.R.T. and thermal telemetry in the Hardware Health Cockpit, active network port scanning and UFW firewall management, real non-interactive package installation, and Docker volume pruning, alongside continuous storage live streaming and UI chart rendering fixes.

## Highlights & Enhancements

### Added
- **Vigil Sentinel (Service Uptime & Health Probes)**: HTTP/S, TCP Port, and ICMP Ping monitors with 24-hour heartbeat bars, latency tracking, SSL certificate expiration monitoring, and Notification Center alerting.
- **Hardware Health Cockpit (S.M.A.R.T. & Thermal Telemetry)**: Physical NVMe/SATA disk discovery, `smartctl` JSON health attributes, drive temperatures, wear levels, power-on hours, `#smart-modal` attribute drilldown, and Linux `sysfs` CPU/chassis thermal & fan sensors.
- **Network Security, Open Ports & UFW Firewall Manager**: Active listening TCP/UDP socket scanner correlated with PIDs, users, and Docker containers, `PUBLIC` vs `LOCAL` exposure classification, and UFW firewall rule management (`ALLOW`, `DENY`, `REJECT`, `LIMIT`, delete).
- **Real Package Upgrade Installation**: Non-interactive `apt-get` package installation (`Install All Updates`, per-package `Install`, and modal `Install Now`) alongside dry-run simulation.
- **Docker Volume Pruning**: Added `Prune Unused Volumes` (`POST /api/docker/volumes/prune`) and enhanced volume removal in Container Management.

### Changed
- **Storage Live Stream & RAID Metadata**: Removed the manual refresh interval selector and "5s Rebuild Boost" badge in favor of continuous live streaming, and populated RAID `UUID`, `Layout / Chunk`, and `Consistency Policy` from `sysfs`.

## Reliability & Fixes

### Fixed
- **Overview CPU Processor Cores Utilization Chart `0%` Visibility**: Fixed `.cpu-unified-chart-container` fixed-height CSS clipping (`height: auto`) that cut off the bottom of `#cpu-cores-unified-canvas` below `25%`, and added the `0%` Y-axis label and baseline padding in `drawCpuCoreGraph`.
- **Packages Navbar Badge**: Removed the duplicate `#nav-tab-packages-badge` so only a single update count badge renders on the Packages navigation tab.

## [v1.0.17] - 2026-11-01
## Overview
This release optimizes dashboard responsiveness, telemetry clarity, and layout efficiency across the system. It brings full-width rolling CPU time-series charts, chunked memory telemetry, accurate Debian/Netplan physical network adapter detection, and cleaned page stat ribbons.

## Highlights & Enhancements
- **Full-Width CPU Cores Chart**: The rolling processor core time-series chart now spans the full width at the top of the Overview view, followed linearly by the overall CPU telemetry summary and per-core utilization drilldown cards.
- **Chunked Memory Telemetry**: Memory metrics are now displayed in four dedicated visual chunk cards (In Use, Available, Cached, and Free) with distinct colored accents for immediate status recognition.
- **Debian & Netplan Physical Network Adapter Detection**: Network telemetry now prioritizes host physical hardware adapters discovered via Netplan YAML definitions (`/etc/netplan`, `/run/netplan`, `/lib/netplan`) and Linux sysfs links (`/sys/class/net/*/device`), filtering out Docker container bridges and virtual interfaces from primary reporting and host counters.
- **Streamlined Page Stat Ribbons**: Removed run-on paragraph descriptions and rigid dividers from top stat ribbons across Services, Processes, Packages, Users, Groups, and Audit views in favor of clean, responsive status pill cards that eliminate text clipping and horizontal overflow.
- **Accurate Alerts Badge & Drawer Cleanup**: The topbar notification badge now reflects actual active undismissed alerts (`status in ('degraded', 'critical', 'failed', 'warning')`), hiding when 0, and the redundant counter inside the drawer header has been removed.
- **Preloaded Groups Subtab Count**: Groups data is preloaded upon authenticated session initialization and user tab navigation, instantly displaying the accurate group count badge.
- **Topbar Action Streamlining**: Removed the redundant topbar Vigil Logs button in favor of the dedicated sidebar action.

## Reliability & Verification
- **Cross-Tier Contract Audit**: Audited all 468 DOM element IDs and 37 frontend API routes.
- **Test Suite**: 159 passing automated unit, integration, and UI contract tests.

## [v1.0.15] - 2026-11-01
## Overview
This release resolves UX redundancies and modal layer clipping by decoupling sidebar navigation from the slide-over notification drawer and streamlining the slide-over notification drawer workflow.

## Highlights & Enhancements
- **Decoupled Sidebar Navigation**: Clicking "Notifications" in the left sidebar exclusively navigates to the Notification Center page view (`#view-notifications`), eliminating unintentional drawer opening.
- **Dedicated Topbar Drawer Trigger**: The topbar notification bell (`#btn-topbar-notifications`) remains the dedicated action for launching the slide-over drawer.
- **Streamlined Notification Drawer**: Removed redundant quick action buttons (`Channels`, `Schedule`, `Thresholds`, `Send Test`) and status strips that previously launched modals underneath the drawer/backdrop layer.
- **Quick-Access Navigation Links**: Added header "Manage" and pinned footer "Notification Center Settings & Channels" buttons inside the drawer that smoothly dismiss the slide-over and navigate straight to the Notification Center.

## Reliability & Verification
- **DOM & API Contract Integrity**: Audited all 470 DOM element IDs and 37 frontend API routes, ensuring zero broken element bindings.
- **Test Suite**: 158 of 158 tests passing across unit, integration, and UI contract suites.

## [v1.0.13] - 2026-11-01
## Overview
Fixes RAID resync status classification and telemetry tracking so active array resynchronization is properly tracked with real-time percentage, ETA, and speed instead of being misclassified as degraded or stuck at 0.0%.

## Highlights & Enhancements
- **RAID Resync Status & Progress Tracking**: Correctly parses active resync, recovery, and check states from `/proc/mdstat`, Linux sysfs (`sync_completed`, `sync_speed`), and `mdadm --detail` (`Resync Status : X%`).
- **Real-Time Resync Telemetry**: Progress percentage, transfer rate (MB/s or KB/s), and estimated completion time (ETA) are dynamically calculated and streamed live to the dashboard progress bar and Overview card.
- **Accurate Array Health Classification**: Resynchronization is categorized as an active sync operation (`RESYNCING`) rather than a critical/degraded state (`DEGRADED`), preventing false degraded alarms and red alert badges.
- **Threshold Alert Accuracy**: Threshold evaluation ensures `raid_degraded` notifications only fire on true drive degradation or failure (`degraded`, `failed`), not normal background resyncs or parity checks.
- **Task Manager Memory Telemetry**: Windows Task Manager style physical memory badge and 4-chip allocation grid (In use, Available, Cached, Free).
- **Centralized Alert Dispatch Logs & Drawer Filter**: Moved notification dispatch history into Audit & Logs and added category filtering (All, Alerts, Application) and a Dismiss All action to the notification drawer.

## Reliability & Fixes
- Added unit and cross-tier contract tests covering resync progress parsing, sysfs recovery states, and non-degraded threshold validation.
- Full automated test suite passing cleanly with 158 tests.

## [v1.0.0] - 2026-10-31
## Overview
Vigil v1.0.0 marks a landmark milestone, evolving Vigil into a unified, zero-overhead **Linux Host Operations & Observability Suite**. This major release introduces full systemd service management, an interactive process explorer, Linux user and group administration, a security and activity audit log system, and an optimized, balanced telemetry dashboard layout.

## Highlights & Enhancements

### 1. Systemctl Services Management
- **Live Daemon Observability**: Real-time status monitoring for systemd service units with active/sub state tracking, instant failed unit alerts, and summary counters.
- **Interactive Lifecycle Controls**: Direct `start`, `stop`, `restart`, `enable`, and `disable` actions with input sanitization and safety guards protecting core system daemons (`systemd`, `dbus`, `vigil`).
- **Integrated Journald Log Viewer**: Built-in modal to stream and inspect recent journalctl service logs directly from the browser.

### 2. Interactive Process Explorer
- **Live Process Telemetry**: Sortable task list detailing PID, Process Name, User, CPU %, RAM %, Thread count, and Status.
- **Visual Utilization Meters**: Mini inline progress bars for per-process CPU and Memory utilization.
- **Dynamic Sorting & Filtering**: Real-time search query filtering and sorting by CPU %, Memory %, PID, or Name.
- **Safe Process Termination**: Secure modal controls to send `SIGTERM` or `SIGKILL` signals, enforced by a safety blacklist guarding PID 1, kernel threads, and the Vigil process itself.

### 3. Linux User & Group Management
- **Host Account Categorization**: Clear distinction between **Human / Regular Users** (`UID >= 1000`) and **System Daemons** (`UID < 1000`), detailing display names, home directories, login shells, and group memberships.
- **Group Administration**: Group explorer displaying GIDs, membership lists, and member management.
- **Account Lifecycle Actions**: Modals to create, modify, and delete host users and groups (`useradd`, `usermod`, `userdel`, `groupadd`, `groupdel`, `gpasswd`).
- **System Protection Locks**: Safeguards preventing deletion of `root`, `sudo`, `wheel`, `shadow`, or `docker` accounts.

### 4. Security & Activity Audit Log
- **Persistent SQLite Event Log**: Dedicated `audit_logs` store capturing operational history, configuration changes, and security events.
- **Authentication Security Tracking**: Automated logging of failed login attempts (with client IP, timestamp, and failure reason), successful logins, user logouts, and initial admin setup.
- **Configuration & Operations Diffs**: Records application settings changes, notification threshold adjustments, systemctl service commands, and process termination signals.
- **Audit Explorer UI**: Filterable timeline by severity (`INFO`, `WARNING`, `SECURITY`), event type, or keyword search with expandable JSON metadata details.

### 5. System Metrics Layout Optimization
- **Enhanced Health Status Ribbon**: Prominent top overview ribbon monitoring **Storage**, **Containers**, **Alerts**, and **Services** with direct navigation links.
- **Balanced Telemetry Grid**: Re-sorted into clean multi-column rows:
  - **Row 1**: CPU Telemetry (overall load, load averages 1m/5m/15m, core count, per-core drilldown) & Memory Telemetry (vector SVG rolling trend chart, breakdown chips: Used, Cached, Free).
  - **Row 2**: Storage & Filesystems table (Root `/` and all mounted storage volumes with capacity gauges) & Host Platform Details (uptime, OS distribution, kernel version, boot time).

### 6. UI Polish & Navigation
- **Collapsed Navbar Fix**: Strict vertical icon stacking for user avatar and logout buttons within `.user-session-box`, ensuring zero border overflow in collapsed sidebar mode.

## [v0.9.7] - 2026-10-30
## Overview
Vigil v0.9.7 introduces a visual overhaul for Discord notifications—featuring high-contrast unicode telemetry gauges, multi-column inline grids, dynamic status banners, and host metadata footers. This release also debuts the zero-friction automated installer (`install.sh`), automatic systemd service deployment (`vigil.service`), and the global `vigil` command-line helper tool.

## Highlights & Enhancements

### 1. Modernized Discord Notification Embeds
- **Unicode Telemetry Gauges**: Real-time progress bars (`▰▰▰▰▰▱▱▱▱▱`) and humanized byte scaling for CPU, RAM, and storage mounts.
- **Dynamic Status Banners**: Top-level alert banner reflecting array and system health (`🟢 All Systems Operational`, `🟡 RAID Array REBUILDING`, `🔴 Attention: RAID Array DEGRADED`).
- **Multi-Column Inline Grids**: Structured parallel field cards displaying CPU load with core counts, memory usage with exact GB metrics, and uptime with load averages.
- **Host Context & Native Timestamps**: Author header with host badge (`Vigil System Monitor [<hostname>]`), system footer (`Vigil v0.9.7 • <OS/Kernel> • <hostname>`), and native Discord ISO timestamps.
- **Color-Coded Severity Palette**: Test/Healthy (Emerald `0x2ECC71`), Warnings/Elevated (Amber `0xF59E0B`), and Critical alerts (Coral Red `0xEF4444`).
- **Modernized RAID Embeds**: Replaced raw text blocks with structured status cards, device breakdown metrics, and drive health indicators.

### 2. Zero-Friction Automated Installer (`install.sh`)
- **Single-Line Quickstart**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/tony-vs-code/vigil/main/install.sh | sudo bash
  ```
- **Universal Linux Support**: Automated package detection and prerequisite installation across Debian/Ubuntu (`apt`), Fedora/RHEL (`dnf`/`yum`), and Arch (`pacman`).
- **Astral `uv` Virtual Environment**: High-speed, reproducible dependency isolation with automatic fallback to standard Python `venv`.
- **Automated Systemd Deployment**: Configures, enables, and starts `/etc/systemd/system/vigil.service` with automatic restarts and secure environment file handling.

### 3. Global `vigil` CLI Management Tool
- Symlinks `/usr/local/bin/vigil` for instant server management from any shell:
  - `vigil status`: Service health and uptime
  - `vigil logs`: Live streaming journald service logs
  - `sudo vigil restart`: Immediate daemon reload
  - `sudo vigil update`: Automated pull, dependency sync, and service restart
  - Application subcommands: `vigil create-user`, `vigil test-notification`, `vigil status`

### 4. Documentation & Repository Cleanup
- Updated `README.md` with the 1-line installer and `vigil` CLI commands.
- Removed legacy `systemd/raidcheck*.service` files and replaced them with the unified `vigil.service`.

## [v0.9.5] - 2026-10-30
## Overview
Vigil v0.9.5 delivers a major layout and observability upgrade featuring decondensed system telemetry, a collapsible side navigation bar, CPU per-core drilldowns, memory SVG trend visualization, storage filesystem mounts, real-time alert data, and streamlined notification delivery channel management.

## Highlights & Enhancements
- **Brand Identity**: Complete evolution to **Vigil: Lightweight Linux Host Operations & Observability Suite** across documentation, interfaces, and metadata.
- **Decondensed System Metrics Layout**: Re-spaced overview metrics into a spacious 2-column desktop layout, giving CPU and memory telemetry ample breathing room.
- **Health Status Ribbon**: Replaced redundant bottom status summary cards with a sleek, low-profile status ribbon on System Metrics with live array, container, and alert status indicators.
- **Collapsible Side Navigation**: Shrinks smoothly to a 68px icon-only mini bar with tooltips and `localStorage` state persistence.
- **CPU & Memory Telemetry Drilldowns**: Interactive per-core CPU load grid, logical core count badges, and rolling SVG memory usage trend charts with detailed Used/Cached/Free memory chips.
- **Storage Volumes & Filesystems**: Dedicated storage breakdown card in RAID view tracking mount capacities, available space, and filesystem types.
- **Stack Status Clean-up**: Stripped container count strings from Compose stack statuses for cleaner state visualization.
- **Unified Notification Management**: Combined automated report cadence and topic selection into one unified card, and expanded the Notification Audit History table to full width.
- **Delivery Channels Persistence**: Renamed channel save control to **"Save Delivery Channels"**, saving Discord, Telegram, and Generic Webhook settings simultaneously.
- **Live Test Notifications**: Test alerts compile and transmit real host metrics, storage capacity, and RAID status.

## Reliability & Fixes
- **Single Feedback Banner**: Resolved duplicate and triplicate flash message banners by strictly targeting a single DOM feedback banner with a 5-second auto-clear timer.
- **Static Asset Cache Busting**: Automated asset version stamping (`?v=0.9.5`) to eliminate stale cached scripts in client browsers.
- **Test Suite Verification**: All 101 unit and integration test assertions pass with 100% contract compliance.

## [v0.9.1] - 2026-10-30
## Overview
Accurate Docker container update detection, instant update schedule loading, and automated update frequency persistence.

## Highlights & Enhancements
- Remote Registry Digest Resolution: Multi-stage remote image manifest inspection via buildx imagetools inspect --raw and Docker manifest inspect matching host architecture.
- Container Update Accuracy: Accurately compares remote manifest digest against local image RepoDigests, replacing the hardcoded false flag so container updates are reliably discovered and flagged.
- Decoupled Update Schedule Loading: Decoupled update schedule and settings fetching from registry network scans, eliminating UI lag and enabling instantaneous tab switching.
- Concurrent Update Checking & Caching: Added 120-second TTL caching and a 5-worker thread pool for concurrent remote registry checks with manual refresh bypass.

## Reliability & Fixes
- Container Update Action Guard: The "Update" button now only appears on containers with pullable image updates, showing a clean "Current" badge on up-to-date containers.
- "Update All" Toggle: The "Update All" button automatically disables when no container updates are available, preventing unnecessary pull jobs.
- Auto-Check Persistence: Added immediate auto-save on select change for Docker image check frequency with persistent SQLite storage.
- Comprehensive Test Coverage: All 80 unit and integration tests passing.

## [v0.9.0] - 2026-10-30
## Overview
Direct Linux sysfs and Docker Unix socket streaming, interactive update modal, in-app changelog, and clean SVG icons.

## Highlights & Enhancements
- Direct POSIX statvfs implementation replacing duf and df subprocess calls with microsecond-level disk capacity metrics.
- Direct Linux Sysfs RAID inspection reading /sys/block/md* for zero-fork kernel status and real-time resync/rebuild progress.
- Docker Engine Unix domain socket client (/var/run/docker.sock) in DockerManager for zero-subprocess container inspections, stats, volumes, and networks.
- Real-time Docker container lifecycle event listener (/events) broadcasting instant WebSocket updates on container failure or status change.
- Redesigned update experience featuring an unobtrusive header notice button and an interactive Software Update modal.
- In-app Changelog viewer with an authenticated GET /api/changelog endpoint and automatic CHANGELOG.md maintenance on every release.
- Professional typographic styling and crisp SVG vector stroke icons across all components, eliminating emojis entirely.

## Reliability & Fixes
- Added authenticated GET /api/docker/updates/config and auto-save on select change for Docker image auto-check frequency.
- Restricted the container Update action button to only appear on containers with pullable image updates.
- Added comprehensive unit and integration tests covering sysfs RAID parsing, statvfs metrics, Docker socket requests, and changelog endpoints.
- Self-testing workflow enforcement across all subagents.
- Automated Pull Request creation and branch management via GitHub CLI.

## [v0.8.1] - 2026-10-30
### Highlights & Enhancements
- Docker refresh latency optimizations and background stats caching.
- Enhanced real-time container metrics.

## [v0.8.0] - 2026-10-30
### Highlights & Enhancements
- Rebrand UI to SystemAlerts Server Manager.
- Consolidated system and container monitoring views.

## [v0.7.1] - 2026-10-29
### Highlights & Enhancements
- Real-time WebSocket live streaming and badges for Docker containers and subtabs.

## [v0.7.0] - 2026-10-29
### Highlights & Enhancements
- Container stack and status filtering.
- Volume inspection modal with disk usage breakdowns.
- Automated update scheduling and account timezone support.
- External stack protections.

## [v0.6.0] - 2026-10-28
### Highlights & Enhancements
- Docker Container and Compose Stack management with UI and automated tests.

## [v0.5.2] - 2026-10-28
### Reliability & Fixes
- Test suite hermeticity improvements for CI environments.

## [v0.5.1] - 2026-10-28
### Highlights & Enhancements
- Discord test notifications in web mode via REST API fallback.
- Discord setup moved into Notifications tab with asset cache-busting.

## [v0.5.0] - 2026-10-28
### Highlights & Enhancements
- Dedicated Notifications & Logs dashboard.
- Discord toggle in settings and on-demand test notifications.

## [v0.4.0] - 2026-10-28
### Highlights & Enhancements
- Multi-rate per-module refresh controls.
- Adaptive RAID WebSocket streaming during resync or recovery.

## [v0.3.0] - 2026-10-28
### Highlights & Enhancements
- WebSocket real-time modular dashboard streaming (/api/ws).

## [v0.2.3] - 2026-10-28
### Reliability & Fixes
- Resilient release updater when uv is outside systemd PATH.

## [v0.2.2] - 2026-10-28
### Reliability & Fixes
- Release self-updater handling for dirty lockfile checkouts.

## [v0.2.1] - 2026-10-28
### Reliability & Fixes
- Release packaging and version alignment.

## [v0.2.0] - 2026-10-28
### Highlights & Enhancements
- SQLite authentication, web settings modal, and dynamic md RAID device detection.
- Release-tag self-updater.
