# Release v1.9.0: `top`-Style Fluid Live Telemetry, Per-PID CPU Deltas, Hover-Freeze Tables & Live Container Stats

## Overview
Vigil v1.9.0 delivers a `top`/`htop`/`ctop`-grade live telemetry experience across the host overview, Process Explorer, and Docker views. Backed by a persistent per-PID `cpu_times` delta engine, sub-second SSE view streaming, and live network/disk I/O byte-rate deltas, the UI pairs speed-matched CSS progress transitions and a throttled ~30 FPS sub-pixel rolling oscilloscope with flicker-free process row pinning, FLIP row-reorder micro-animations, and live per-container CPU% and memory readouts.

## Highlights & Enhancements

### 1. Persistent Per-PID CPU Delta Engine & Sub-Second SSE Cadence (`main.py`, `api.py`)
- **Per-PID `cpu_times` Delta + EWMA Engine (`get_process_list`)**: Computes non-blocking per-process CPU utilization from monotonic `cpu_times` (`user + system`) deltas smoothed with a `0.65 / 0.35` EWMA filter (verifying `create_time` to guard against PID reuse and automatically pruning exited PIDs from `_PROCESS_CPU_DELTA_CACHE`, with `reset_process_cpu_cache()` for deterministic testing).
- **Sub-Second SSE View Worker (`live_sse_views_worker`)**: Scales SSE loop cadence dynamically to the active telemetry speed (`0.5s` High / `1.0s` Normal / `2.0s` Low) instead of a fixed `1.0s` minimum floor, while keeping `docker_full` and secondary view modules on balanced intervals.
- **Process Query Subscription Sync (`POST /api/stream/subscribe`)**: Added `proc_sort`, `proc_limit`, and `proc_q` to `StreamSubscribeRequest`, `_upsert_sse_subscription`, and `_get_active_process_query_params()` so SSE `processes` updates always reflect the operator's active sort, row limit, and search filter.

### 2. Live Network RX/TX & Disk I/O Byte-Rate Deltas (`main.py`, `static/app.js`)
- **Non-Blocking I/O Rate Telemetry (`get_live_telemetry_tick`)**: Extends live telemetry ticks with `network` (`rx_bytes`, `tx_bytes`, `rx_rate_bps`, `tx_rate_bps` across physical interfaces excluding `lo`/`veth`/`docker`/`br-`/`virbr`) and `disk_io` (`read_bytes`, `write_bytes`, `read_rate_bps`, `write_rate_bps`) computed via EWMA-smoothed monotonic deltas (`reset_live_telemetry_smoothing()`).
- **Zero-Disruption Live Host Patching**: Live ticks patch `#host-network-rx`, `#host-network-tx`, and `#uptime-load-badge` directly in place without mutating `#last-updated`.

### 3. Speed-Matched Smooth Meter Gliding & Rolling Oscilloscope (`static/app.js`, `static/styles.css`)
- **Speed-Matched Progress Gliding (`html.live-stream-fluid`)**: Applies `html.live-stream-fluid` when SSE is connected and unpaused and dynamically sets `--live-tick-ms` (`480ms` / `960ms` / `1920ms`) so `.progress-fill`, `.cpu-core-track .progress-fill`, and `.proc-mini-bar-fill` glide smoothly in sync with the active telemetry cadence.
- **Continuous Sub-Pixel Rolling Oscilloscope (`drawCpuCoreGraph`, `startOscilloscopeGlideLoop`)**: Replaces stepped per-tick graph redraws with a ~30 FPS throttled `requestAnimationFrame` glide loop that interpolates smooth sub-pixel scrolling between live samples while retaining direct render support for hover/inspection interactions.

### 4. `htop`-Style Process Explorer Stability (`static/index.html`, `static/app.js`, `static/styles.css`)
- **Fixed Geometry & `tabular-nums`**: Locked `#processes-table` column widths with `table-layout: fixed` and `tabular-nums` alignment to eliminate horizontal column jitter as CPU%, memory, and thread counts update.
- **`0.35%` Sort Hysteresis & Hover-Freeze Pinning (`#processes-live-pill`)**: Added a `0.35%` CPU sort hysteresis threshold and row-order pinning whenever hovering `#processes-table-body` or toggling `#processes-live-pill` (`LIVE` / `PAUSED`), keeping metric values live while preventing rows from jumping out from under the cursor.
- **FLIP `translateY` Micro-Animations (`reconcileKeyedTbody`)**: Added lightweight FLIP vertical translation animations when keyed rows legitimately swap positions so rank changes remain visually trackable.

### 5. `ctop`-Style Live Per-Container CPU% & Memory Telemetry (`main.py`, `api.py`, `static/app.js`, `static/styles.css`)
- **TTL-Cached Live Stats Map (`DockerManager.get_live_stats_map`, `GET /api/docker/stats`)**: Captures live per-container `cpu_percent`, `mem_percent`, `mem_usage`, and `net_io` (cached with a `2.0s` TTL and exposed both via `GET /api/docker/stats` and `docker_full` SSE `container_stats` payloads).
- **Inline Container & Stack Child Readouts (`.container-live-stats`)**: Renders compact live CPU% and memory usage badges inside the 6-column Containers table and expanded Stack child rows without altering table structure.

### 6. Roadmap Documentation (`README.md`)
- **Zero-Touch GitHub Actions Release Automation**: Added the planned GitHub Actions workflow automation milestone (automated version bumping, changelog/release-note generation, tagging, and package publishing on PR merge) to the `README.md` roadmap.

## Reliability & Fixes
- **Expanded Backend, SSE & Live UI Regression Coverage (`tests/test_ui_live_rendering.py`, `tests/test_sse_stream.py`, `test_main.py`)**: Added unit, contract, and Node VM DOM tests covering per-PID `cpu_times` delta accuracy and exited-PID pruning, `network`/`disk_io` rate deltas, `DockerManager.get_live_stats_map` and `GET /api/docker/stats`, `live_sse_views_worker` sub-second cadence and `proc_sort`/`proc_limit`/`proc_q` subscription sync, `html.live-stream-fluid` `--live-tick-ms`, `startOscilloscopeGlideLoop`, `#processes-live-pill` hover-freeze, `0.35%` sort hysteresis, `reconcileKeyedTbody` FLIP animations, and `.container-live-stats` rendering.
- **Cross-Tier Quality Gate**: Verified with `608` passing tests, `8` passing subtests, `0` failures, `0` JS/Python syntax errors, `0` contract errors (`78` API routes / `820` DOM IDs aligned), `0` duplicate HTML IDs, and a clean Public Repo Hygiene audit (`PublicRepoHygieneTests`).
