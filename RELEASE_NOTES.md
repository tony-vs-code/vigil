# Release v2.4.0: Zero-Refresh Live SSE Streaming, Multi-Theme Redesign & Bento Overview Layout

## Overview
Elevates Vigil into a true zero-refresh, real-time operational console with complete Server-Sent Events (SSE) coverage across every view and subtab, a modernized Carbon Obsidian multi-theme design system (Obsidian Dark, Midnight Slate, Clean Daylight Light), and a cleaner 12-column Bento dashboard layout.

## Highlights & Enhancements
- **Complete Live SSE Coverage (Zero Refresh)**: Extended backend SSE streaming (`api.py`, `main.py`) and frontend hydration (`static/app.js`) across Packages (`updates`, `installed`, `python` subtabs), full Storage telemetry (RAID, ZFS/Btrfs pools, mounted volumes, SMART disks, and hardware thermals with faster active-view cadence), subtab-aware Docker live updates (`images`, `volumes`, `networks`, `registries`, and cached `updates`), live Systemd Service Logs streaming (`service_logs` SSE event with modal subscribe/clear), and enriched initial snapshots (`services_summary`, `packages_summary`, `stream_meta`).
- **Live Stream Status Pill & Zero-Clutter Chrome**: Replaced passive refresh controls and stale `"Updated HH:MM:SS"` timestamps with a sleek topbar Live Stream Status Pill (`#topbar-live-pill`) reflecting live cadence (`0.5s`/`1.0s`/`2.0s`), paused, and reconnecting states while preserving all on-demand action triggers and DOM contracts.
- **Multi-Theme Redesign (`Carbon Obsidian`, `Midnight Slate`, `Clean Daylight`)**: Overhauled `static/styles.css` with refined neutral dark surfaces, crisp hairline borders, full light-mode component styling, theme-aware Canvas chart rendering, and a persistent `#btn-theme-toggle` switcher (`localStorage`).
- **Neat Bento Overview & Unified Layout**: Upgraded Overview into an interactive 5-card KPI Health Strip (Storage, Containers, Alerts, Services, Packages with keyboard and click navigation) above a balanced 12-column Bento grid (full-width CPU/GPU cards with side-by-side Memory and Host/Network cards on desktop, cleanly collapsing on mobile), paired with a `56px` sticky topbar, `248px` sidebar with left-edge active indicator, and unified table/card polish.

## Reliability & Fixes
- Added zero-flicker render fingerprinting (`hasRenderPayloadChanged`) across live tables/cards to eliminate redundant DOM rebuilds while preserving scroll, hover, and open dropdowns.
- Added an exponential-backoff SSE reconnect watchdog (`scheduleSSEReconnect`) so dropped streams self-heal without manual page reloads.
- Guarded backend SSE collectors so package and Docker update streams never block on slow remote registry/mirror requests inside the worker loop, and wired immediate mutation broadcasts across package and Docker resource actions.
- Fixed brittle hardcoded `v2.2.0` enrichment assertions in `tests/test_release_notes.py` to validate dynamically against `RELEASE_NOTES.md`, and added comprehensive backend & Node VM frontend test coverage (`tests/test_live_zero_refresh.py`, `tests/test_ui_redesign_live.py`).
