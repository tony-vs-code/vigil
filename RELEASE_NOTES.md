# Release v1.8.0: Single-Stream SSE Live Views, Keyed DOM Reconciliation & Mobile Navigation Polish

## Overview
Vigil v1.8.0 consolidates live dashboard streaming onto a single authenticated Server-Sent Events (SSE) connection (`POST /api/stream/subscribe` + `live_sse_views_worker`), introduces keyed in-place DOM reconciliation (`reconcileKeyedTbody`) backed by a `stale-while-revalidate` `VigilLiveStore` across all views for zero-flicker live updates and instant tab switching, resolves the duplicate mobile hamburger icon and narrow-viewport topbar overflow, and refreshes `README.md` with the current capability matrix and roadmap.

## Highlights & Enhancements

### 1. Single-Stream SSE Live View Multiplexing (`api.py`, `static/app.js`)
- **Single-Stream View Subscriptions (`POST /api/stream/subscribe`)**: Replaced duplicate WebSocket + polling loops and login request storms with a single multiplexed SSE stream (`/api/events`) paired with `POST /api/stream/subscribe` (`client_id`, `view`, `subtab`, `container_id`, `clear_logs`).
- **Hash-Diffed `live_sse_views_worker`**: Streams `module_update` and `container_logs` events only when a subscribed module payload or container log output changes (emitting immediate updates on subscription switches), keeping network traffic minimal while ensuring live panels stay current.
- **Unified Stream Lifecycle & Clean `api_websocket` Interval Handling**: Eliminated duplicate WS+SSE telemetry streams on authenticated sessions, prevented login-screen background request storms, and fixed `api_websocket` system interval configuration checks.

### 2. Keyed In-Place DOM Reconciliation & Zero-Flicker `VigilLiveStore` (`static/app.js`)
- **`VigilLiveStore` Across All Live Views**: Expanded `VigilLiveStore` with `stale-while-revalidate` caching across dashboard views so switching tabs renders cached state immediately without blank loading states or visual flicker.
- **Keyed In-Place Table Updates (`reconcileKeyedTbody`)**: Replaced destructive `tbody.innerHTML` rebuilds (e.g., `tbody.innerHTML = ""` / `tbody.innerHTML = ...`) with keyed DOM node reuse (`reconcileKeyedTbody`), preserving scroll position, row focus, text selection, and hover states during live updates.
- **Idempotent Listener Guards (`_vigilClickBound`)**: Added `_vigilClickBound` guards on delegated and interactive row controls so repeated live reconciliations never stack duplicate event handlers.

### 3. Mobile Single-Hamburger Navigation Fix & Topbar Polish (`static/styles.css`)
- **Single Mobile Hamburger Icon (`<= 768px`)**: Hid tablet/desktop sidebar collapse toggles at `<= 768px` so mobile viewports display a single clean hamburger menu button instead of competing navigation icons.
- **Full-Width Mobile Drawer Override**: Ensured the slide-out mobile navigation drawer restores full `280px` width (and non-collapsed nav labels) even when the desktop sidebar was previously toggled into collapsed icon-only mode.
- **Compact Narrow-Viewport Topbar (`<= 600px`)**: Hid `.taskmgr-speed-label` on viewports `<= 600px` to keep topbar telemetry badges aligned without wrapping or horizontal overflow.

### 4. Updated Documentation & Roadmap (`README.md`)
- **Current Capability Matrix & Roadmap**: Refreshed `README.md` to document Vigil's full telemetry Time-Machine, hardware/SMART/RAID cockpit, Docker/Compose/Registries/PTY terminal, systemd/processes/`apt`/`uv` streaming, security/PAM/sudo/audit trail, probes/backups/cron/notifications, and updated upcoming roadmap items.

## Reliability & Fixes
- **Expanded SSE & Mobile Regression Coverage (`tests/test_sse_stream.py`, `tests/test_mobile_responsive.py`, `test_main.py`)**: Added backend, contract, and Node VM DOM/JS tests covering `POST /api/stream/subscribe` view/container subscriptions, hash-diffed `module_update` and `container_logs` emission, `reconcileKeyedTbody` DOM node reuse and `_vigilClickBound` idempotency, `VigilLiveStore` `stale-while-revalidate` tab switching, `api_websocket` interval handling, and `<= 768px` / `<= 600px` mobile navigation CSS rules.
- **Cross-Tier Quality Gate**: Verified with `599` passing tests, `8` passing subtests, `0` failures, `0` JS/Python syntax errors, `0` contract errors (`77` API routes / `818` DOM IDs aligned), `0` duplicate HTML IDs, and a clean Public Repo Hygiene audit (`HYGIENE_CLEAN`).
