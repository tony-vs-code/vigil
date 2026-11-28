# Release v1.3.0: Subsystem Dependency Diagnostics & Guided 1-Click Setup

## Overview
Vigil v1.3.0 introduces **Subsystem Dependency Diagnostics & Guided 1-Click Setup**. Operators now get proactive visibility into optional host subsystems—Docker Engine, S.M.A.R.T. (`smartctl`), Linux RAID (`mdadm`), Firewall (`ufw` / `iptables`), and Backups (`tar` / `gzip`)—with actionable remediation commands, contextual setup banners across views, a centralized audit modal, and whitelisted 1-click installation.

## Highlights & Enhancements

### 1. Subsystem Dependency Audit Engine & Safe 1-Click Installer
- **Comprehensive Subsystem Auditing**: Added `audit_system_dependencies()` in `main.py` inspecting Docker (binary, daemon active state, socket permissions, and Compose availability), S.M.A.R.T. (`smartctl`), Linux software RAID (`mdadm`), Firewall (`ufw` active status / `iptables` fallback), and Backups (`tar` / `gzip`), returning structured statuses and remediation instructions.
- **Whitelisted Safe Installer**: Added `install_system_dependency(subsystem)` supporting whitelisted installation of `docker`, `smartmontools`, `mdadm`, and `ufw` with execution timeouts and `system.dependency.install` audit logging.
- **Authenticated REST APIs**: Added `GET /api/system/dependencies` and `POST /api/system/dependencies/install` in `api.py` (automatically returning refreshed dependency audit status after installation).

### 2. Header Health Indicator, Contextual Banners & Audit Modal
- **Topbar Subsystem Health Pill**: Added `#nav-dependencies-indicator` and `#btn-open-dependencies-modal`, surfacing `.dep-healthy` (`Subsystems OK`) or `.dep-warning` (`Dependencies (N)`) status at a glance.
- **Contextual Guided Setup Cards**: Added `#docker-dependency-card` (with `#btn-install-docker-dep` and copyable command) in the Containers view, `#smart-dependency-banner` and `#raid-dependency-banner` in Storage, and `#firewall-dependency-banner` in Security.
- **Centralized Dependency Diagnostics Modal (`#modal-system-dependencies`)**: Displays per-subsystem status cards (`#dependencies-subsystems-list`), overall health badge (`#dependencies-overall-badge`), 1-click install actions, copyable CLI remediation commands, and live re-audit refresh (`#btn-refresh-dependencies`).

## Reliability & Fixes
- **Dependency Diagnostics Test Suite**: Added `test_system_dependencies.py` covering subsystem audit states (Docker daemon/socket/compose, `smartctl`, `mdadm`, `ufw`/`iptables`, `tar`/`gzip`), whitelisted installer validation and audit logging, REST endpoint authorization/error handling, and Node VM DOM/modal/banner contract tests.
- **100% QA Quality Gate Pass**: Validated with `node --check static/app.js`, cross-tier contract checks (70 frontend API routes and 773 DOM element IDs), and **486/486** passing tests (plus 8 passing subtests) in `pytest`.
