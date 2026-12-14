# Release v2.2.0: Native ZFS & Btrfs Storage Pool Monitoring, Scrubbing & Snapshots

## Overview
Native ZFS & Btrfs storage pool telemetry, scrub orchestration, snapshot management, and degraded-pool alerting alongside existing `mdadm` RAID monitoring.

## Highlights & Enhancements
- Native ZFS (`zpool`/`zfs`) and Btrfs (`btrfs`) discovery with capacity, fragmentation/dedup ratio, RAID/profile topology, vdev/device trees with read/write/checksum error counters, and dataset/zvol/subvolume & snapshot breakdowns.
- Interactive pool scrub start/stop controls with live progress tracking and adaptive 5-second fast-polling over SSE/WebSocket during active scrubs, resilvers, or degraded states.
- Point-in-time snapshot creation modal (`#storage-snapshot-modal`, supporting optional read-only Btrfs subvolume snapshots and Escape key dismissal) and snapshot deletion with strict input/path-traversal validation, non-root `sudo` privilege enforcement (`storage.pool.scrub`, `storage.snapshot.create`, `storage.snapshot.delete`), SQLite audit logging, and updated `packaging/debian/vigil.sudoers.example`.
- Cooldown-deduplicated degraded ZFS/Btrfs threshold alerting with forensic snapshots and unified Storage & RAID overview fallback summaries when no `mdadm` array is present.

## Reliability & Fixes
- Graceful non-root degradation (`requires_elevation`) for Btrfs subvolume listing and clean missing-CLI fallback badges when `zpool`/`zfs` or `btrfs` utilities are not installed.
- XSS escaping across untrusted pool, dataset, and snapshot identifiers and non-paging `gh release view ... | cat` output in `scripts/trunk_release.sh`.
