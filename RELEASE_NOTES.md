# Release v2.1.1: Polish live SSE isolation, SQLite WAL caching, async offloading, and UI resilience

## Overview

This patch release strengthens runtime reliability, backend concurrency, live stream isolation, asset delivery, and frontend responsiveness across Vigil (`systemalerts`) while expanding automated regression test coverage.

## Reliability & Performance (`main.py`, `api.py`)

- **SQLite Concurrency & Schema Caching**: Enabled SQLite WAL mode alongside `busy_timeout = 5000` and a schema initialization cache to prevent lock contention and eliminate redundant schema checks on hot paths.
- **Hardened Subprocess Execution**: Added explicit timeouts and `GIT_TERMINAL_PROMPT=0` across all subprocess calls so non-interactive background checks never hang waiting for terminal input.
- **Async Event Loop Offloading**: Offloaded blocking I/O and system inspection work via `asyncio.to_thread` in evaluator loops, the Docker event listener, and heavy API routes.
- **Live Telemetry Burst Caching**: Added a 50ms burst cache for `psutil.disk_io_counters()` inside `get_live_telemetry_tick()` to keep high-frequency SSE ticks lightweight under concurrent load.

## Live Stream & Asset Optimization (`api.py`)

- **Per-Subscriber SSE Isolation & Pruning**: Isolated SSE view and filter state (`logs`, `processes`, etc.) per subscriber and added automatic pruning for orphaned subscriptions older than 5 minutes.
- **SSE-Safe Compression & Asset Caching**: Configured GZip middleware safely around SSE streams to preserve real-time chunk flushing, and enabled immutable caching headers for versioned (`?v=...`) static assets.

## Frontend Polish & Packaging (`static/app.js`, `README.md`, `install.sh`, `packaging/debian/postinst`)

- **Snappier Startup & Stream-First Auth**: Staggered idle warmup batches and transitioned login to an SSE-first flow without duplicate background polling.
- **Responsive Search & Keyboard Navigation**: Added monotonic request-sequence guards with 200ms debouncing across search views, unified `Escape` modal/drawer dismissal, and a `/` quick-search keyboard shortcut.
- **Branding & GPU Group Permissions**: Updated Vigil branding and `README.md` documentation, and configured `video` and `render` GPU group permissions in `install.sh` and `packaging/debian/postinst`.

## Regression Suite (`tests/test_polish_and_hardening.py`, `tests/test_sse_stream.py`)

- Added 14 new polish and hardening regression tests in `tests/test_polish_and_hardening.py` and stabilized multi-pass telemetry micro-benchmarks in `tests/test_sse_stream.py`.
