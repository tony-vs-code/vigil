# Release v1.4.0: Portainer-Style Stack Hierarchy, Dedicated Backups & Cron Pages, Two-Pass CPU Forensics & GHCR Pull Diagnostics

## Overview
Vigil v1.4.0 delivers a major operational upgrade across container stack management, host navigation, incident forensics, and private registry diagnostics. Operators gain a Portainer-style expandable stack hierarchy with inline out-of-date container detection and 1-click redeploy, first-class **Backups** and **Cron Scheduler** sidebar views, accurate two-pass real-time CPU forensics with core-state breakdowns, and smart GHCR image qualification with actionable troubleshooting guidance.

## Highlights & Enhancements

### 1. Portainer-Style Hierarchical Stack View & Inline Update Detection
- **Stack-to-Container Hierarchy**: Enriched `list_stacks()` / `get_stacks()` (`main.py`) with member `containers`, `services_count`, `running_count`, `updates_available_count`, and `has_updates`, while `get_containers()` now attaches `stack_name`, `service_name`, `update_available`, and `new_digest`.
- **1-Click Stack Redeploy**: Added `DockerManager.redeploy_stack()` and `POST /api/docker/stacks/{stack_name}/redeploy` (`api.py`) executing registry-authenticated pulls followed by `--force-recreate` and `docker.stack.redeploy` audit logging.
- **Expandable Stack & Container Controls**: Added expandable Portainer-style stack rows in `#view-containers` displaying member containers, registry pills, and `⚡ Update Available` / `✅ Up to date` badges alongside `#docker-stacks-filter-bar`, `#docker-stacks-updates-banner`, 1-click `⚡ Pull & Redeploy` actions, and `#docker-containers-filter-bar`.

### 2. Streamlined Container Navigation & Dedicated Backups / Cron Views
- **Cleaner Container Workspace**: Removed the redundant top overview stats grid (`docker-stats-grid`) under `#view-containers` to reclaim vertical screen space while retaining live navigation and counts in expanded sidebar sub-menus.
- **First-Class Backups & Cron Scheduler Pages**: Split **Backups** (`#nav-tab-backups` / `#view-backups`) and **Cron Scheduler** (`#nav-tab-cron` / `#view-cron` with `#cron` hash routing) into dedicated sidebar pages with independent refresh controls and active job count badges.

### 3. Incident Forensics Two-Pass CPU Sampling & Core Breakdown
- **Accurate Real-Time Process CPU Sampling**: Replaced single-pass `psutil.process_iter` reads (which could report `0.0%` CPU on alerts) with a `0.3s` two-pass measurement window on live `psutil.Process` objects, capturing process `status` (`running`, `disk-sleep`), `num_threads`, and core-normalized `cpu_percent_normalized`.
- **CPU State Breakdown & Exports**: Added `core_count` and `cpu_breakdown` (`user`, `system`, `iowait`, `idle`, `steal`) to forensic `system_metrics`, Discord alert embeds, the Incident Forensics drawer (`#snapshot-cpu-breakdown`), and Markdown clipboard post-mortem exports.

### 4. GHCR & Private Registry Pull Diagnostics
- **Automatic Registry Image Qualification**: Unprefixed image tags pulled against non-Docker Hub registries (for example, `tony-vs-code/stock-check` -> `ghcr.io/tony-vs-code/stock-check`) are automatically qualified in both backend and UI without double-prefixing, paired with a dynamic pull input placeholder and `#image-pull-hint`.
- **Actionable Auth & Error Guidance**: Added smart GHCR owner username inference when username is omitted, a 3-step `denied denied` GHCR troubleshooting guide, an unprefixed Docker Hub pull tip, a GHCR empty-username connection test warning, and multi-line `pre-wrap` error rendering.

## Reliability & Fixes
- **Expanded Automated Test Coverage**: Added `tests/test_portainer_stack_view.py` and expanded `test_container_registries.py`, `test_incident_forensics.py`, `test_main.py`, and `tests/test_ui_styling_fixes.py`.
- **100% QA Quality Gate Pass**: Verified with `node --check static/app.js`, cross-tier contract checks (70 frontend API route calls, 784 DOM element IDs, 0 duplicate HTML IDs), and **501/501** passing tests (plus 8 passing subtests) in `pytest`.
