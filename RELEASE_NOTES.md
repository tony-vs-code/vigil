# Release v1.10.0: Conditional Multi-Vendor GPU Telemetry, 60s Live Oscilloscope & 7-Day GPU History

## Overview
Vigil v1.10.0 introduces non-root, multi-vendor GPU observability across NVIDIA, AMD, and Intel accelerators—automatically surfacing a Task Manager-style 60-second GPU oscilloscope, live VRAM/thermal/power/clock telemetry, and 7-day Time-Machine historical GPU trends when hardware GPUs are detected while remaining completely hidden on GPU-less servers and virtual hosts.

## Highlights & Enhancements

### 1. Multi-Vendor Non-Root GPU Telemetry Engine (`main.py`, `api.py`)
- **Unified Multi-Vendor Collectors (`get_gpu_metrics`, `reset_gpu_metrics_cache`)**: Discovers and normalizes GPU telemetry across NVIDIA (`nvidia-smi` CSV parsing including multi-GPU setups and WSL2 `[N/A]` power/fan fields), AMD (`amdgpu` `/sys/class/drm` + `hwmon` sysfs with `rocm-smi` fallback), and Intel DRM sysfs GT frequency telemetry—all without root privileges.
- **Headless/BMC Exclusion, Caching & EWMA Smoothing**: Filters out headless/virtual display adapters (ASPEED, Matrox, VirtIO, Bochs, VMware, Cirrus, QXL, and Microsoft/dxgkrnl stubs), caches probes with a `0.45s` positive / `30.0s` negative TTL, and smooths utilization samples with an EWMA filter (`alpha = 0.55`).
- **API & Live Stream Wiring**: Exposes `GET /api/gpu` and wires `gpu` payloads into both `get_system_metrics_data()` and `get_live_telemetry_tick()` so live host overview updates stay synchronized over SSE.

### 2. Conditional 60s GPU Oscilloscope & Live VRAM/Thermal/Power Telemetry (`static/index.html`, `static/styles.css`, `static/app.js`)
- **Zero-Noise Conditional Rendering (`#gpu-metric-card`, `#gpu-flow-divider`)**: Hidden by default on GPU-less hosts and automatically revealed only when `gpu.available === true`.
- **60-Second Rolling Emerald Oscilloscope (`drawGpuGraph`, `startOscilloscopeGlideLoop`)**: Renders a `#10b981` emerald 60-second rolling utilization canvas integrated with the sub-pixel oscilloscope glide loop, plus a `#gpu-device-selector` toggle group for multi-GPU hosts.
- **VRAM & Hardware Badges**: Displays dedicated VRAM usage progress (`"Shared System Memory"` fallback for integrated/unified GPUs) alongside optional temperature, power draw/limit, and core clock badges.

### 3. 7-Day Historical Time-Machine GPU Series (`main.py`, `static/index.html`, `static/app.js`)
- **Automatic SQLite Schema Migration (`telemetry_samples`)**: Automatically migrates `gpu_percent`, `gpu_mem_percent`, and `gpu_temp` columns in `telemetry_samples` and records them in `record_telemetry_sample()`.
- **Time-Machine Chart & Summary Cards (`get_telemetry_history`)**: Returns `has_gpu`, `summary.gpu`, and `summary.gpu_temp`, conditionally revealing `#telemetry-stat-gpu-card` and `#telemetry-legend-gpu` and plotting the `#f43f5e` historical GPU series with tooltip readouts.

### 4. Documentation (`README.md`)
- **Feature Matrix Update**: Documented multi-vendor GPU usage graphing, conditional hiding on GPU-less hosts, 60-second live oscilloscope, and 7-day Time-Machine GPU history in `README.md`.

## Reliability & Fixes
- **Expanded GPU Telemetry Test Suite (`tests/test_gpu_telemetry.py`, `test_main.py`)**: Added backend collector, cache TTL, EWMA smoothing, headless adapter exclusion, SQLite schema migration, API endpoint, contract alignment, and Node VM frontend DOM tests covering NVIDIA/WSL2, AMD sysfs/`rocm-smi`, Intel DRM, conditional visibility, `#gpu-device-selector`, and 7-day Time-Machine GPU rendering.
- **Cross-Tier Quality Gate**: Verified with `616` passing tests, `8` passing subtests, `0` failures, `0` contract errors (`78` API routes / `836` DOM IDs aligned), `0` duplicate HTML IDs, and a clean Public Repo Hygiene audit (`PublicRepoHygieneTests`).
