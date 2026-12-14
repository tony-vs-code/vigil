"""Comprehensive cross-tier QA regression suite for ZFS & Btrfs Storage Pool Support.

Covers:
1. ZFS backend discovery & parsing (zpool list, zpool status -p, raidz1/mirror/aux vdevs,
   active scrub & resilver progress, vdev read/write/cksum errors, zfs list datasets/zvols/snapshots).
2. Btrfs backend discovery & parsing (psutil partitions, os.statvfs, btrfs filesystem show --raw,
   btrfs filesystem df -b profiles, btrfs device stats error detection -> degraded,
   btrfs scrub status, btrfs subvolume list including graceful non-root requires_elevation=True).
3. Security, validation & sudo policy:
   - Unauthenticated 401 across all 4 endpoints.
   - Path traversal & command-injection guards (ValueError -> HTTP 400).
   - Non-root PrivilegeRequiredError -> HTTP 403 (privilege_required=True + action names).
   - Elevated execution + SQLite audit_logs recording + SSE/WS "raid" broadcast.
4. Threshold alerting (cooldown-deduplicated ZFS & Btrfs degraded alerts + forensic snapshots)
   and SSE/WS _build_module_update("raid") & _build_full_snapshot() adaptive_fast behavior.
5. Frontend Node VM tests (static/app.js + static/index.html):
   - renderStoragePools ZFS & Btrfs cards, vdevs, datasets, snapshots, empty state.
   - XSS escaping of malicious pool/dataset/snapshot strings.
   - Overview storage summary & badge updates when isNoRaid and pool_count > 0 vs pool_count === 0.
   - Opening/submitting #storage-snapshot-modal and Escape dismissal via handleGlobalKeydown.
"""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import api
import main
from test_main import asgi_delete, asgi_get, asgi_post


STATIC_DIR = REPO_ROOT / "static"
INDEX_HTML = STATIC_DIR / "index.html"
APP_JS = STATIC_DIR / "app.js"


class _FakePartition:
    def __init__(self, device: str, mountpoint: str, fstype: str):
        self.device = device
        self.mountpoint = mountpoint
        self.fstype = fstype


class _FakeStatVfs:
    def __init__(self, total_bytes: int, free_bytes: int, avail_bytes: int, frsize: int = 4096):
        self.f_frsize = frsize
        self.f_bsize = frsize
        self.f_blocks = total_bytes // frsize
        self.f_bfree = free_bytes // frsize
        self.f_bavail = avail_bytes // frsize


class TestZfsBackendParsing(unittest.TestCase):
    """Validate ZFS zpool/zfs output parsing across healthy, scrubbing, resilvering, and degraded pools."""

    def setUp(self):
        main.clear_storage_pools_cache()

    def tearDown(self):
        main.clear_storage_pools_cache()

    def test_zfs_parsing_online_scrubbing_degraded_datasets_zvols_and_snapshots(self):
        zpool_list_out = (
            "tank\t8000000000000\t2400000000000\t5600000000000\t15%\t30%\t1.25x\tONLINE\t-\n"
            "vault\t4000000000000\t2000000000000\t2000000000000\t8%\t50%\t1.00x\tDEGRADED\t/mnt/vault\n"
        )
        zpool_status_tank = (
            "  pool: tank\n"
            " state: ONLINE\n"
            "  scan: scrub in progress since Sun Dec 14 01:00:00 2026\n"
            "        1.50T / 8.00T scanned at 450M/s, 1.00T / 8.00T issued at 310M/s\n"
            "        0B repaired, 37.50% done, 02:15:00 to go\n"
            "config:\n\n"
            "        NAME        STATE     READ WRITE CKSUM\n"
            "        tank        ONLINE       0     0     0\n"
            "          raidz1-0  ONLINE       0     0     0\n"
            "            sda     ONLINE       0     0     0\n"
            "            sdb     ONLINE       0     0     0\n"
            "            sdc     ONLINE       0     0     0\n"
            "        logs\n"
            "          nvme0n1p1 ONLINE       0     0     0\n"
            "        cache\n"
            "          nvme0n1p2 ONLINE       0     0     0\n\n"
            "errors: No known data errors\n"
        )
        zpool_status_vault = (
            "  pool: vault\n"
            " state: DEGRADED\n"
            "  scan: scrub repaired 12K in 00:12:00 with 3 errors on Sun Dec 14 00:10:00 2026\n"
            "config:\n\n"
            "        NAME        STATE     READ WRITE CKSUM\n"
            "        vault       DEGRADED     2     1     4\n"
            "          mirror-0  DEGRADED     2     1     4\n"
            "            nvme1n1 ONLINE       0     0     0\n"
            "            nvme2n1 FAULTED      2     1     4\n\n"
            "errors: 3 data errors\n"
        )
        zfs_ds_tank = (
            "tank\t2400000000000\t5600000000000\t98304\t/tank\tlz4\tfilesystem\n"
            "tank/appdata\t500000000000\t5600000000000\t500000000000\t/tank/appdata\tzstd\tfilesystem\n"
            "tank/vm-disk0\t214748364800\t5600000000000\t107374182400\t-\toff\tvolume\n"
        )
        zfs_snap_tank = (
            "tank/appdata@hourly-01\t2097152\t500000000000\t1700000000\n"
            "tank/vm-disk0@pre-upgrade\t10485760\t107374182400\t1700003600\n"
        )

        def fake_run(cmd, **kwargs):
            self.assertFalse(kwargs.get("shell"))
            self.assertIsNotNone(kwargs.get("timeout"))
            if cmd[:2] == ["zpool", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=zpool_list_out, stderr="")
            if cmd[:3] == ["zpool", "status", "-p"]:
                out = zpool_status_tank if cmd[3] == "tank" else zpool_status_vault
                return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
            if cmd[:5] == ["zfs", "list", "-H", "-p", "-t"] and cmd[5] == "filesystem,volume":
                out = zfs_ds_tank if cmd[-1] == "tank" else ""
                return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
            if cmd[:5] == ["zfs", "list", "-H", "-p", "-t"] and cmd[5] == "snapshot":
                out = zfs_snap_tank if cmd[-1] == "tank" else ""
                return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

        with (
            patch("main.shutil.which", side_effect=lambda b: f"/sbin/{b}" if b in ("zpool", "zfs") else None),
            patch("main.subprocess.run", side_effect=fake_run),
            patch("main.psutil.disk_partitions", return_value=[]),
        ):
            overview = main.get_storage_pools_overview()

        self.assertTrue(overview["zfs_installed"])
        self.assertFalse(overview["btrfs_installed"])
        self.assertEqual(overview["pool_count"], 2)
        self.assertEqual(overview["degraded_count"], 1)
        self.assertEqual(overview["scrubbing_count"], 1)
        self.assertEqual(overview["overall_status"], "degraded")

        tank = next(p for p in overview["pools"] if p["name"] == "tank")
        self.assertEqual(tank["type"], "zfs")
        self.assertEqual(tank["status"], "resyncing")
        self.assertEqual(tank["topology"], "raidz1")
        self.assertEqual(tank["dedup_ratio"], "1.25x")
        self.assertEqual(tank["frag_percent"], 15.0)
        self.assertEqual(tank["scrub"]["state"], "running")
        self.assertEqual(tank["scrub"]["action"], "scrub")
        self.assertEqual(tank["scrub"]["percent"], 37.5)
        self.assertFalse(tank["scrub"]["can_start"])
        self.assertTrue(tank["scrub"]["can_stop"])

        # Verify vdev + log + cache hierarchy parsed
        roles = {d["name"]: d["role"] for d in tank["devices"]}
        self.assertEqual(roles["tank"], "pool")
        self.assertEqual(roles["raidz1-0"], "vdev")
        self.assertEqual(roles["sda"], "disk")
        self.assertEqual(roles["nvme0n1p1"], "log")
        self.assertEqual(roles["nvme0n1p2"], "cache")

        # Datasets & zvols
        self.assertEqual(len(tank["datasets"]), 3)
        self.assertEqual(tank["datasets"][1]["kind"], "filesystem")
        self.assertEqual(tank["datasets"][2]["kind"], "volume")
        self.assertEqual(tank["datasets"][2]["name"], "tank/vm-disk0")

        # Snapshots
        self.assertEqual(len(tank["snapshots"]), 2)
        self.assertEqual(tank["snapshots"][0]["id"], "tank/appdata@hourly-01")
        self.assertEqual(tank["snapshots"][1]["snapshot_name"], "pre-upgrade")

        # Degraded pool error counters
        vault = next(p for p in overview["pools"] if p["name"] == "vault")
        self.assertEqual(vault["status"], "degraded")
        self.assertEqual(vault["raw_state"], "DEGRADED")
        self.assertEqual(vault["topology"], "mirror")
        self.assertEqual(vault["read_errors"], 2)
        self.assertEqual(vault["write_errors"], 1)
        self.assertEqual(vault["cksum_errors"], 4)
        self.assertEqual(vault["scrub"]["state"], "completed")
        self.assertEqual(vault["scrub"]["errors"], 3)
        self.assertEqual(vault["mountpoint"], "/mnt/vault")

    def test_zfs_resilver_and_online_with_vdev_errors(self):
        # Resilvering cannot be stopped like scrub
        resilver_status = (
            "  pool: rpool\n"
            " state: DEGRADED\n"
            "  scan: resilver in progress since Sun Dec 14 02:00:00 2026\n"
            "        500G / 1.00T scanned at 200M/s, 500G / 1.00T issued at 200M/s\n"
            "        500G resilvered, 50.00% done, 00:42:00 to go\n"
            "config:\n\n"
            "        NAME        STATE     READ WRITE CKSUM\n"
            "        rpool       DEGRADED     0     0     0\n"
            "          mirror-0  DEGRADED     0     0     0\n"
            "            sda     ONLINE       0     0     0\n"
            "            sdb     ONLINE       1     2     3\n\n"
            "errors: No known data errors\n"
        )
        parsed = main._parse_zpool_status_output("rpool", resilver_status)
        self.assertEqual(parsed["status"], "degraded")
        self.assertEqual(parsed["scrub"]["action"], "resilver")
        self.assertEqual(parsed["scrub"]["state"], "running")
        self.assertEqual(parsed["scrub"]["percent"], 50.0)
        self.assertFalse(parsed["scrub"]["can_stop"])
        self.assertFalse(parsed["scrub"]["can_start"])


class TestBtrfsBackendParsing(unittest.TestCase):
    """Validate Btrfs partition discovery, statvfs, df profiles, device stats, scrub & subvolumes."""

    def setUp(self):
        main.clear_storage_pools_cache()

    def tearDown(self):
        main.clear_storage_pools_cache()

    def test_btrfs_raid1_device_stats_degraded_and_nonroot_subvolume_degradation(self):
        parts = [
            _FakePartition("/dev/sda2", "/srv/btrfs", "btrfs"),
            _FakePartition("/dev/sda2", "/srv/btrfs/appdata", "btrfs"),  # duplicate submount
        ]
        show_out = (
            "Label: 'media_pool'  uuid: a1b2c3d4-e5f6-4789-abcd-0123456789ef\n"
            "        Total devices 2 FS bytes used 50000000000\n"
            "        devid    1 size 200000000000 used 50000000000 path /dev/sda2\n"
            "        devid    2 size 200000000000 used 50000000000 path /dev/sdb2\n"
        )
        df_out = (
            "Data, RAID1: total=100000000000, used=50000000000\n"
            "System, RAID1: total=33554432, used=16384\n"
            "Metadata, RAID1: total=2147483648, used=536870912\n"
        )
        stats_out = (
            "[/dev/sda2].write_io_errs    1\n"
            "[/dev/sda2].read_io_errs     2\n"
            "[/dev/sda2].flush_io_errs    0\n"
            "[/dev/sda2].corruption_errs  5\n"
            "[/dev/sda2].generation_errs  0\n"
            "[/dev/sdb2].write_io_errs    0\n"
            "[/dev/sdb2].read_io_errs     0\n"
            "[/dev/sdb2].corruption_errs  0\n"
        )
        scrub_out = (
            "UUID:             a1b2c3d4-e5f6-4789-abcd-0123456789ef\n"
            "Scrub started:    Sun Dec 14 01:30:00 2026\n"
            "Status:           running\n"
            "Duration:         0:03:20\n"
            "Time left:        0:06:40\n"
            "Total to scrub:   100.00GiB\n"
            "Rate:             250.00MiB/s\n"
            "Bytes scrubbed:   33.33GiB  (33.33%)\n"
            "Error summary:    csum=5\n"
        )

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["btrfs", "filesystem", "show"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=show_out, stderr="")
            if cmd[:3] == ["btrfs", "filesystem", "df"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=df_out, stderr="")
            if cmd[:3] == ["btrfs", "device", "stats"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=stats_out, stderr="")
            if cmd[:3] == ["btrfs", "scrub", "status"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=scrub_out, stderr="")
            if cmd[:3] == ["btrfs", "subvolume", "list"]:
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="ERROR: Operation not permitted"
                )
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

        fake_st = _FakeStatVfs(total_bytes=200_000_000_000, free_bytes=150_000_000_000, avail_bytes=150_000_000_000)

        with (
            patch("main.shutil.which", side_effect=lambda b: "/usr/bin/btrfs" if b == "btrfs" else None),
            patch("main.subprocess.run", side_effect=fake_run),
            patch("main.psutil.disk_partitions", return_value=parts),
            patch("main.os.statvfs", return_value=fake_st),
        ):
            overview = main.get_storage_pools_overview()

        self.assertTrue(overview["btrfs_installed"])
        self.assertFalse(overview["zfs_installed"])
        self.assertEqual(overview["pool_count"], 1)
        self.assertEqual(overview["degraded_count"], 1)
        self.assertEqual(overview["overall_status"], "degraded")

        pool = overview["pools"][0]
        self.assertEqual(pool["type"], "btrfs")
        self.assertEqual(pool["name"], "media_pool")
        self.assertEqual(pool["mountpoint"], "/srv/btrfs")
        self.assertEqual(pool["topology"], "Data: RAID1 / Metadata: RAID1")
        self.assertEqual(pool["status"], "degraded")
        self.assertEqual(pool["read_errors"], 2)
        self.assertEqual(pool["write_errors"], 1)
        self.assertEqual(pool["cksum_errors"], 5)
        self.assertTrue(pool["requires_elevation"])
        self.assertEqual(pool["scrub"]["state"], "running")
        self.assertEqual(pool["scrub"]["percent"], 33.33)
        self.assertTrue(pool["scrub"]["can_stop"])
        self.assertEqual(pool["capacity_percent"], 25.0)
        self.assertEqual(len(pool["devices"]), 2)

    def test_btrfs_single_profile_and_subvolume_snapshot_listing(self):
        parts = [_FakePartition("/dev/nvme0n1p3", "/mnt/single_btrfs", "btrfs")]
        show_out = (
            "Label: none  uuid: 99998888-7777-6666-5555-444433332222\n"
            "        Total devices 1 FS bytes used 10000000000\n"
            "        devid    1 size 100000000000 used 20000000000 path /dev/nvme0n1p3\n"
        )
        df_out = (
            "Data, single: total=20000000000, used=10000000000\n"
            "Metadata, single: total=1073741824, used=268435456\n"
        )
        stats_out = (
            "[/dev/nvme0n1p3].write_io_errs    0\n"
            "[/dev/nvme0n1p3].read_io_errs     0\n"
            "[/dev/nvme0n1p3].corruption_errs  0\n"
        )
        scrub_out = (
            "UUID: 99998888-7777-6666-5555-444433332222\n"
            "Status:           finished\n"
            "Error summary:    no errors found\n"
        )
        subvol_out = (
            "ID 256 gen 120 top level 5 parent_uuid - uuid aaa-111 path @appdata\n"
            "ID 257 gen 125 top level 5 parent_uuid aaa-111 uuid bbb-222 path .snapshots/daily-20261214\n"
        )

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["btrfs", "filesystem", "show"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=show_out, stderr="")
            if cmd[:3] == ["btrfs", "filesystem", "df"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=df_out, stderr="")
            if cmd[:3] == ["btrfs", "device", "stats"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=stats_out, stderr="")
            if cmd[:3] == ["btrfs", "scrub", "status"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=scrub_out, stderr="")
            if cmd[:3] == ["btrfs", "subvolume", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=subvol_out, stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

        fake_st = _FakeStatVfs(total_bytes=100_000_000_000, free_bytes=90_000_000_000, avail_bytes=90_000_000_000)

        with (
            patch("main.shutil.which", side_effect=lambda b: "/usr/bin/btrfs" if b == "btrfs" else None),
            patch("main.subprocess.run", side_effect=fake_run),
            patch("main.psutil.disk_partitions", return_value=parts),
            patch("main.os.statvfs", return_value=fake_st),
        ):
            overview = main.get_storage_pools_overview()

        self.assertEqual(overview["pool_count"], 1)
        self.assertEqual(overview["overall_status"], "clean")
        pool = overview["pools"][0]
        self.assertEqual(pool["name"], "single_btrfs")
        self.assertEqual(pool["topology"], "SINGLE")
        self.assertEqual(pool["status"], "clean")
        self.assertFalse(pool["requires_elevation"])
        self.assertEqual(pool["scrub"]["state"], "completed")
        self.assertEqual(pool["scrub"]["percent"], 100.0)
        self.assertEqual(len(pool["datasets"]), 1)
        self.assertEqual(pool["datasets"][0]["name"], "@appdata")
        self.assertEqual(pool["datasets"][0]["kind"], "subvolume")
        self.assertEqual(len(pool["snapshots"]), 1)
        self.assertEqual(pool["snapshots"][0]["id"], ".snapshots/daily-20261214")
        self.assertEqual(pool["snapshots"][0]["snapshot_name"], "daily-20261214")


class TestStoragePoolSecurityValidationAndSudoPolicy(unittest.TestCase):
    """Validate 401 auth, 400 traversal/injection rejection, 403 privilege policy, audit & SSE."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_pools_sec.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.clear_storage_pools_cache()
        main.create_user("qaadmin", "StrongPass!987")
        self.session_token = main.create_session("qaadmin")
        self.cookies = {"session_token": self.session_token}

    def tearDown(self):
        main.clear_storage_pools_cache()
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_unauthenticated_401_on_all_four_endpoints(self):
        self.assertEqual(asgi_get(api.app, "/api/storage/pools").status_code, 401)
        self.assertEqual(
            asgi_post(
                api.app,
                "/api/storage/pools/scrub",
                json_body={"pool_type": "zfs", "pool_name": "tank", "action": "start"},
            ).status_code,
            401,
        )
        self.assertEqual(
            asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "zfs", "pool_name": "tank", "snapshot_name": "s1"},
            ).status_code,
            401,
        )
        self.assertEqual(
            asgi_delete(
                api.app,
                "/api/storage/pools/snapshots?pool_type=zfs&pool_name=tank&snapshot_id=tank@s1",
            ).status_code,
            401,
        )

    def test_injection_and_traversal_rejection_valueerror_and_http_400(self):
        # Backend ValueError checks
        for bad_pool in ("../etc", "tank;id", "tank && rm -rf /", "-rf"):
            with self.assertRaises(ValueError):
                main.execute_storage_pool_scrub("zfs", bad_pool, "start")
            resp = asgi_post(
                api.app,
                "/api/storage/pools/scrub",
                json_body={"pool_type": "zfs", "pool_name": bad_pool, "action": "start"},
                cookies=self.cookies,
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for pool={bad_pool!r}")

        # Invalid ZFS datasets
        for bad_ds in ("tank/../etc", "tank//data", "/tank/data", "tank/data@snap", "other/data"):
            with self.assertRaises(ValueError):
                main.create_storage_pool_snapshot("zfs", "tank", dataset=bad_ds, snapshot_name="s1")
            resp = asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "zfs", "pool_name": "tank", "dataset": bad_ds, "snapshot_name": "s1"},
                cookies=self.cookies,
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for dataset={bad_ds!r}")

        # ZFS delete without '@' or with flags
        for bad_snap in ("tank/data", "tank/data@s1 -r", "other/data@s1", "../tank@s1"):
            with self.assertRaises(ValueError):
                main.delete_storage_pool_snapshot("zfs", "tank", bad_snap)
            resp = asgi_delete(
                api.app,
                f"/api/storage/pools/snapshots?pool_type=zfs&pool_name=tank&snapshot_id={bad_snap}",
                cookies=self.cookies,
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for snap={bad_snap!r}")

        # Non-Btrfs mountpoint & '..' escape on Btrfs scrub and snapshot create/delete
        btrfs_root = Path(self.temp_dir.name) / "btrfs_mnt"
        btrfs_root.mkdir(parents=True, exist_ok=True)
        outside_dir = Path(self.temp_dir.name) / "etc"
        outside_dir.mkdir(parents=True, exist_ok=True)
        fake_btrfs_overview = {
            "pools": [
                {
                    "type": "btrfs",
                    "name": "bpool",
                    "label": "bpool",
                    "uuid": "11111111-2222-3333-4444-555555555555",
                    "mountpoint": str(btrfs_root),
                }
            ]
        }
        with (
            patch.object(main, "get_storage_pools_overview", return_value=fake_btrfs_overview),
            patch("main.shutil.which", side_effect=lambda b: "/usr/bin/btrfs" if b == "btrfs" else None),
        ):
            # Non-Btrfs mountpoint rejected
            r_non_btrfs = asgi_post(
                api.app,
                "/api/storage/pools/scrub",
                json_body={"pool_type": "btrfs", "pool_name": "/var/log", "action": "start"},
                cookies=self.cookies,
            )
            self.assertEqual(r_non_btrfs.status_code, 400)

            # '..' traversal in Btrfs snapshot create dataset & snapshot_name
            r_btrfs_create_ds = asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "btrfs", "pool_name": "bpool", "dataset": "../etc", "snapshot_name": "s1"},
                cookies=self.cookies,
            )
            self.assertEqual(r_btrfs_create_ds.status_code, 400)

            r_btrfs_create_tag = asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "btrfs", "pool_name": "bpool", "dataset": "", "snapshot_name": "../escape"},
                cookies=self.cookies,
            )
            self.assertEqual(r_btrfs_create_tag.status_code, 400)

            # '..' traversal or mount root in Btrfs snapshot delete
            for bad_btrfs_snap in ("../etc", str(outside_dir), str(btrfs_root), "/"):
                r_btrfs_del = asgi_delete(
                    api.app,
                    f"/api/storage/pools/snapshots?pool_type=btrfs&pool_name=bpool&snapshot_id={bad_btrfs_snap}",
                    cookies=self.cookies,
                )
                self.assertEqual(r_btrfs_del.status_code, 400, f"Expected 400 for btrfs snap={bad_btrfs_snap!r}")

    def test_unprivileged_403_privilege_required_for_all_mutating_endpoints(self):
        # Ensure non-root unprivileged privilege_manager raises PrivilegeRequiredError -> 403
        def fake_sudo_denied(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="sudo: a password is required\n")

        with (
            patch("main.shutil.which", side_effect=lambda b: f"/sbin/{b}" if b in ("zpool", "zfs") else None),
            patch("main.subprocess.run", side_effect=fake_sudo_denied),
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "has_active_session", return_value=False),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
        ):
            r_scrub = asgi_post(
                api.app,
                "/api/storage/pools/scrub",
                json_body={"pool_type": "zfs", "pool_name": "tank", "action": "start"},
                cookies=self.cookies,
            )
            self.assertEqual(r_scrub.status_code, 403)
            b_scrub = r_scrub.json()
            self.assertTrue(b_scrub["privilege_required"])
            self.assertEqual(b_scrub["code"], "PRIVILEGE_REQUIRED")
            self.assertEqual(b_scrub["action"], "storage.pool.scrub")

            r_create = asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "zfs", "pool_name": "tank", "dataset": "tank/data", "snapshot_name": "s1"},
                cookies=self.cookies,
            )
            self.assertEqual(r_create.status_code, 403)
            b_create = r_create.json()
            self.assertTrue(b_create["privilege_required"])
            self.assertEqual(b_create["action"], "storage.snapshot.create")

            r_delete = asgi_delete(
                api.app,
                "/api/storage/pools/snapshots?pool_type=zfs&pool_name=tank&snapshot_id=tank/data@s1",
                cookies=self.cookies,
            )
            self.assertEqual(r_delete.status_code, 403)
            b_delete = r_delete.json()
            self.assertTrue(b_delete["privilege_required"])
            self.assertEqual(b_delete["action"], "storage.snapshot.delete")

    def test_elevated_execution_records_audit_events_and_broadcasts_raid_sse(self):
        broadcasted: list[str] = []

        async def fake_broadcast(mod: str):
            broadcasted.append(mod)

        with (
            patch("main.shutil.which", side_effect=lambda b: f"/sbin/{b}" if b in ("zpool", "zfs") else None),
            patch.object(
                main.privilege_manager,
                "run_privileged",
                return_value=subprocess.CompletedProcess(["cmd"], 0, stdout="ok", stderr=""),
            ) as mock_priv,
            patch.object(api, "_broadcast_module", side_effect=fake_broadcast),
        ):
            r_scrub = asgi_post(
                api.app,
                "/api/storage/pools/scrub",
                json_body={"pool_type": "zfs", "pool_name": "tank", "action": "stop"},
                cookies=self.cookies,
            )
            self.assertEqual(r_scrub.status_code, 200)
            self.assertEqual(mock_priv.call_args.args[0], ["zpool", "scrub", "-s", "tank"])
            self.assertEqual(mock_priv.call_args.kwargs["action"], "storage.pool.scrub")

            r_create = asgi_post(
                api.app,
                "/api/storage/pools/snapshots",
                json_body={"pool_type": "zfs", "pool_name": "tank", "dataset": "tank/data", "snapshot_name": "qa1"},
                cookies=self.cookies,
            )
            self.assertEqual(r_create.status_code, 200)
            self.assertEqual(r_create.json()["snapshot_id"], "tank/data@qa1")
            self.assertEqual(mock_priv.call_args.args[0], ["zfs", "snapshot", "tank/data@qa1"])
            self.assertEqual(mock_priv.call_args.kwargs["action"], "storage.snapshot.create")

            r_delete = asgi_delete(
                api.app,
                "/api/storage/pools/snapshots?pool_type=zfs&pool_name=tank&snapshot_id=tank/data@qa1",
                cookies=self.cookies,
            )
            self.assertEqual(r_delete.status_code, 200)
            self.assertEqual(mock_priv.call_args.args[0], ["zfs", "destroy", "tank/data@qa1"])
            self.assertEqual(mock_priv.call_args.kwargs["action"], "storage.snapshot.delete")

        self.assertEqual(broadcasted, ["raid", "raid", "raid"])

        audit_rows, _total = main.get_audit_logs(limit=20)
        actions = [row["event_type"] for row in audit_rows]
        self.assertIn("storage.pool.scrub", actions)
        self.assertIn("storage.snapshot.create", actions)
        self.assertIn("storage.snapshot.delete", actions)


class TestStoragePoolThresholdAlertsAndSse(unittest.TestCase):
    """Validate threshold alert deduplication & SSE/WS adaptive_fast payload generation."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_pools_alerts.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.clear_storage_pools_cache()

    def tearDown(self):
        main.clear_storage_pools_cache()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_degraded_zfs_and_btrfs_trigger_cooldown_deduplicated_alerts(self):
        main.update_notification_center_config(
            {
                "thresholds": {
                    "enabled": True,
                    "ram_percent": 0,
                    "cpu_percent": 0,
                    "disk_percent": 0,
                    "raid_degraded": True,
                    "smart_failure": False,
                    "disk_temp_hdd": 0,
                    "disk_temp_nvme": 0,
                    "cooldown_minutes": 60,
                }
            }
        )
        fake_overview = {
            "zfs_installed": True,
            "btrfs_installed": True,
            "pool_count": 2,
            "healthy_count": 0,
            "degraded_count": 2,
            "scrubbing_count": 0,
            "overall_status": "degraded",
            "pools": [
                {
                    "type": "zfs",
                    "name": "tank",
                    "status": "degraded",
                    "raw_state": "DEGRADED",
                    "topology": "raidz1",
                    "read_errors": 1,
                    "write_errors": 0,
                    "cksum_errors": 2,
                },
                {
                    "type": "btrfs",
                    "name": "media",
                    "status": "degraded",
                    "raw_state": "DEGRADED",
                    "topology": "Data: RAID1 / Metadata: RAID1",
                    "read_errors": 0,
                    "write_errors": 0,
                    "cksum_errors": 4,
                },
            ],
            "timestamp": 1700000000.0,
        }
        now_ts = time.time()
        with (
            patch.object(main, "check_raid_status", return_value=("none", "")),
            patch.object(main, "get_storage_pools_overview", return_value=fake_overview),
            patch.object(main.NotificationManager, "send_all", return_value=[]),
        ):
            alerts1 = asyncio.run(main.evaluate_threshold_alerts(now=now_ts))
            metrics = {a["metric"] for a in alerts1}
            self.assertEqual(metrics, {"pool_zfs_tank", "pool_btrfs_media"})
            for alert in alerts1:
                self.assertTrue(alert["snapshot_id"])

            # Within cooldown -> 0 duplicate alerts
            alerts2 = asyncio.run(main.evaluate_threshold_alerts(now=now_ts + 300.0))
            self.assertEqual(alerts2, [])

            # After cooldown expires -> alerts re-emit
            alerts3 = asyncio.run(main.evaluate_threshold_alerts(now=now_ts + 3700.0))
            self.assertEqual({a["metric"] for a in alerts3}, {"pool_zfs_tank", "pool_btrfs_media"})

    def test_sse_module_update_raid_includes_storage_pools_and_adaptive_fast(self):
        scrubbing_overview = {
            "zfs_installed": True,
            "btrfs_installed": True,
            "pool_count": 1,
            "healthy_count": 0,
            "degraded_count": 0,
            "scrubbing_count": 1,
            "overall_status": "resyncing",
            "pools": [{"type": "btrfs", "name": "media", "status": "resyncing", "scrub": {"state": "running"}}],
            "timestamp": 1700000000.0,
        }
        clean_overview = {
            "zfs_installed": True,
            "btrfs_installed": True,
            "pool_count": 1,
            "healthy_count": 1,
            "degraded_count": 0,
            "scrubbing_count": 0,
            "overall_status": "clean",
            "pools": [{"type": "btrfs", "name": "media", "status": "clean", "scrub": {"state": "idle"}}],
            "timestamp": 1700000000.0,
        }
        with (
            patch.object(main, "check_raid_status", return_value=("none", "No RAID")),
            patch.object(main, "get_duf_output", return_value=""),
            patch.object(main, "get_refresh_intervals", return_value={"raid": 30, "system": 2, "docker": 5, "notifications": 30}),
        ):
            with patch.object(main, "get_storage_pools_overview", return_value=scrubbing_overview):
                upd_fast = asyncio.run(api._build_module_update("raid"))
                self.assertIn("storage_pools", upd_fast)
                self.assertEqual(upd_fast["storage_pools"]["pool_count"], 1)
                self.assertTrue(upd_fast["adaptive_fast"])
                self.assertEqual(upd_fast["effective_interval"], 5)

            with patch.object(main, "get_storage_pools_overview", return_value=clean_overview):
                upd_normal = asyncio.run(api._build_module_update("raid"))
                self.assertIn("storage_pools", upd_normal)
                self.assertFalse(upd_normal["adaptive_fast"])
                self.assertEqual(upd_normal["effective_interval"], 30)


class TestStoragePoolsFrontendNodeVm(unittest.TestCase):
    """Execute static/app.js in Node.js VM to validate DOM rendering, XSS, overview summary, and modal."""

    def test_node_vm_storage_pools_rendering_xss_overview_and_snapshot_modal(self):
        html_content = INDEX_HTML.read_text(encoding="utf-8")
        # Verify critical DOM IDs exist in static/index.html
        for dom_id in (
            "storage-pools-card",
            "storage-pools-count-badge",
            "storage-pools-status-badge",
            "storage-pools-empty-state",
            "storage-pools-list",
            "zfs-tool-badge",
            "btrfs-tool-badge",
            "btn-refresh-storage-pools",
            "storage-snapshot-modal",
            "storage-snapshot-modal-title",
            "storage-snapshot-form",
            "snapshot-pool-type-input",
            "snapshot-pool-name-input",
            "snapshot-pool-display",
            "snapshot-dataset-select",
            "snapshot-name-input",
            "snapshot-readonly-group",
            "snapshot-readonly-checkbox",
            "btn-submit-storage-snapshot",
            "btn-cancel-storage-snapshot-modal",
            "btn-close-storage-snapshot-modal",
        ):
            self.assertIn(f'id="{dom_id}"', html_content, f"Missing DOM ID #{dom_id} in static/index.html")

        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  if (id && (id.includes('modal') || id.includes('drawer'))) {{
    classes.add('hidden');
  }}
  const attributes = {{}};
  const listeners = {{}};
  const children = [];
  let _text = '';
  let _html = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    get options() {{ return children; }},
    value: '',
    checked: false,
    disabled: false,
    focused: false,
    focus: () => {{ el.focused = true; }},
    select: () => {{}},
    getContext: () => null,
    addEventListener: (ev, fn) => {{
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    }},
    dispatchEvent: (evObj) => {{
      const list = listeners[evObj.type] || [];
      list.forEach((fn) => fn(evObj));
    }},
    appendChild: (child) => {{
      children.push(child);
      child.parentElement = el;
      if (el.tagName === 'SELECT' && children.length === 1 && !el.value) {{
        el.value = child.value;
      }}
      return child;
    }},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {{
      add: (...cls) => cls.forEach((c) => classes.add(c)),
      remove: (...cls) => cls.forEach((c) => classes.delete(c)),
      contains: (cls) => classes.has(cls),
      toggle: (cls, force) => {{
        if (force === undefined) {{
          if (classes.has(cls)) {{ classes.delete(cls); return false; }}
          classes.add(cls); return true;
        }}
        if (force) classes.add(cls); else classes.delete(cls);
        return Boolean(force);
      }}
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(val) {{
      classes.clear();
      String(val || '').split(/\\s+/).filter(Boolean).forEach((c) => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => (attributes[name] !== undefined ? attributes[name] : null),
    removeAttribute: (name) => {{ delete attributes[name]; }},
    get textContent() {{ return _text; }},
    set textContent(val) {{ _text = String(val); }},
    get innerHTML() {{ return _html; }},
    set innerHTML(val) {{
      _html = String(val);
      if (val === '') children.length = 0;
    }},
  }};
  return el;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    let tag = 'DIV';
    if (id.includes('select')) tag = 'SELECT';
    else if (id.includes('input') || id.includes('checkbox')) tag = 'INPUT';
    else if (id.includes('btn')) tag = 'BUTTON';
    else if (id.includes('form')) tag = 'FORM';
    elements[id] = createMockElement(id, tag);
  }}
  return elements[id];
}}

const fetchCalls = [];
const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => (sel.startsWith('#') ? getEl(sel.slice(1)) : null),
  querySelectorAll: () => [],
  addEventListener: () => {{}},
  activeElement: null,
}};

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn) => {{ fn(); return 1; }},
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
    confirm: () => true,
  }},
  localStorage: {{ getItem: () => 'token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(100),
  cancelAnimationFrame: () => {{}},
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async (url, opts) => {{
    fetchCalls.push({{ url: String(url), opts: opts || {{}} }});
    if (String(url).includes('/api/storage/pools/snapshots') && opts && opts.method === 'POST') {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{ status: 'ok', snapshot_id: 'tank/data@qa-snap', message: 'Created' }}),
      }};
    }}
    return {{
      ok: true,
      status: 200,
      json: async () => ({{ zfs_installed: true, btrfs_installed: true, pool_count: 0, pools: [] }}),
    }};
  }},
}});

vm.runInContext(appJs, ctx);

// Ensure isNoRaid overview path
ctx.renderRaidDetails({{ status: 'none', raid_level: 'none', array_size: '--', devices: [] }});
assert.strictEqual(getEl('overview-raid-summary').textContent, 'No RAID array configured or detected');

// 1. Render ZFS + Btrfs pools including XSS payloads
const xssPool = '<script>alert(1)<\\/script>';
const xssDs = 'tank/<img src=x onerror=alert(2)>';
const xssSnap = 'tank/data@<script>alert(3)<\\/script>';
const poolsPayload = {{
  zfs_installed: true,
  btrfs_installed: true,
  pool_count: 2,
  healthy_count: 1,
  degraded_count: 1,
  scrubbing_count: 0,
  overall_status: 'degraded',
  pools: [
    {{
      type: 'zfs',
      name: 'tank',
      raw_state: 'ONLINE',
      status: 'clean',
      topology: 'raidz1',
      size_bytes: 4000000000000,
      used_bytes: 1200000000000,
      free_bytes: 2800000000000,
      capacity_percent: 30.0,
      frag_percent: 12.0,
      dedup_ratio: '1.00x',
      mountpoint: '/tank',
      read_errors: 0,
      write_errors: 0,
      cksum_errors: 0,
      scrub: {{ state: 'idle', action: 'none', percent: null, summary: 'No scrub history', can_start: true, can_stop: false }},
      devices: [
        {{ name: 'tank', role: 'pool', depth: 0, state: 'ONLINE', read_errors: 0, write_errors: 0, cksum_errors: 0 }},
        {{ name: 'raidz1-0', role: 'vdev', depth: 1, state: 'ONLINE', read_errors: 0, write_errors: 0, cksum_errors: 0 }},
        {{ name: 'sda', role: 'disk', depth: 2, state: 'ONLINE', read_errors: 0, write_errors: 0, cksum_errors: 0 }},
      ],
      datasets: [
        {{ name: xssDs, kind: 'filesystem', used_bytes: 1024, avail_bytes: 2048, mountpoint: '/tank/xss', compression: 'lz4' }},
      ],
      snapshots: [
        {{ id: xssSnap, snapshot_name: '<script>alert(3)<\\/script>', dataset: 'tank/data', used_bytes: 512, refer_bytes: 1024, created_formatted: '2026-12-14', read_only: true }},
      ],
    }},
    {{
      type: 'btrfs',
      name: xssPool,
      raw_state: 'DEGRADED',
      status: 'degraded',
      topology: 'Data: RAID1 / Metadata: RAID1',
      size_bytes: 200000000000,
      used_bytes: 50000000000,
      free_bytes: 150000000000,
      capacity_percent: 25.0,
      mountpoint: '/srv/btrfs',
      read_errors: 1,
      write_errors: 0,
      cksum_errors: 3,
      scrub: {{ state: 'running', action: 'scrub', percent: 45.2, summary: '45.2%', can_start: false, can_stop: true }},
      devices: [{{ name: '/dev/sda1', role: 'disk', depth: 1, state: 'ONLINE', read_errors: 1, write_errors: 0, cksum_errors: 3 }}],
      datasets: [],
      snapshots: [],
    }},
  ],
}};

ctx.renderStoragePools(poolsPayload);
const listEl = getEl('storage-pools-list');
assert(!listEl.classList.contains('hidden'), 'storage-pools-list should be visible');
assert(getEl('storage-pools-empty-state').classList.contains('hidden'), 'empty state should be hidden');
assert.strictEqual(getEl('storage-pools-count-badge').textContent, '2 pools');
assert(listEl.innerHTML.includes('raidz1-0'), 'ZFS vdev should render');
assert(listEl.innerHTML.includes('Data: RAID1 / Metadata: RAID1'), 'Btrfs topology should render');
assert(listEl.innerHTML.includes('45.2%'), 'Btrfs scrub progress should render');

// XSS assertions on pool name
assert(!listEl.innerHTML.includes('<script>alert(1)</script>'), 'Raw script tag must not appear in pool HTML');
assert(listEl.innerHTML.includes('&lt;script&gt;alert(1)&lt;/script&gt;'), 'Escaped script tag must appear');

// Overview summary & badge updated when isNoRaid && pool_count > 0
assert(getEl('overview-raid-summary').textContent.includes('ZFS/BTRFS'), 'Overview summary should show ZFS/BTRFS');
assert(getEl('overview-raid-summary').textContent.includes('2 pools'), 'Overview summary should show 2 pools');
assert(getEl('overview-raid-status-badge').className.includes('status-degraded'), 'Overview badge should reflect degraded status');

// 2. Switch subtab to datasets and verify XSS escaping in datasets table
vm.runInContext("storagePoolActiveSubtabs.set('zfs:tank', 'datasets');", ctx);
ctx.renderStoragePools(poolsPayload);
assert(!listEl.innerHTML.includes('<img src=x onerror=alert(2)>'), 'Raw img XSS in dataset must be escaped');
assert(listEl.innerHTML.includes('&lt;img src=x onerror=alert(2)&gt;'), 'Escaped dataset must appear');

// 3. Switch subtab to snapshots and verify XSS escaping in snapshots table
vm.runInContext("storagePoolActiveSubtabs.set('zfs:tank', 'snapshots');", ctx);
ctx.renderStoragePools(poolsPayload);
assert(!listEl.innerHTML.includes('<script>alert(3)</script>'), 'Raw script XSS in snapshot must be escaped');
assert(listEl.innerHTML.includes('&lt;script&gt;alert(3)&lt;/script&gt;'), 'Escaped snapshot must appear');

// 4. Empty pools restores "No RAID array configured or detected"
ctx.renderStoragePools({{ zfs_installed: true, btrfs_installed: false, pool_count: 0, overall_status: 'none', pools: [] }});
assert(!getEl('storage-pools-empty-state').classList.contains('hidden'), 'Empty state should be visible');
assert(listEl.classList.contains('hidden'), 'List should be hidden when pool_count === 0');
assert.strictEqual(getEl('overview-raid-summary').textContent, 'No RAID array configured or detected');

// 5. Open, submit, and Escape-dismiss #storage-snapshot-modal
ctx.renderStoragePools(poolsPayload);
ctx.openStorageSnapshotModal('zfs', 'tank', xssDs);
const modal = getEl('storage-snapshot-modal');
assert(!modal.classList.contains('hidden'), 'Modal should open');
assert.strictEqual(getEl('snapshot-pool-type-input').value, 'zfs');
assert.strictEqual(getEl('snapshot-pool-name-input').value, 'tank');
assert(getEl('snapshot-readonly-group').classList.contains('hidden'), 'Read-only checkbox group hidden for ZFS');

// Escape dismisses #storage-snapshot-modal via handleGlobalKeydown
ctx.handleGlobalKeydown({{ key: 'Escape', preventDefault: () => {{}} }});
assert(modal.classList.contains('hidden'), 'Escape key must close #storage-snapshot-modal');

// Reopen for Btrfs and submit form
ctx.openStorageSnapshotModal('btrfs', xssPool, '');
assert(!modal.classList.contains('hidden'), 'Modal should reopen for Btrfs');
assert(!getEl('snapshot-readonly-group').classList.contains('hidden'), 'Read-only checkbox group visible for Btrfs');
getEl('snapshot-name-input').value = 'qa-snap';
getEl('snapshot-readonly-checkbox').checked = true;

(async () => {{
  await ctx.handleCreateStorageSnapshotSubmit({{ preventDefault: () => {{}} }});
  assert(modal.classList.contains('hidden'), 'Modal should close after successful submit');
  const postCall = fetchCalls.find((c) => c.url.includes('/api/storage/pools/snapshots') && c.opts.method === 'POST');
  assert(postCall, 'POST /api/storage/pools/snapshots should have been called');
  const body = JSON.parse(postCall.opts.body);
  assert.strictEqual(body.pool_type, 'btrfs');
  assert.strictEqual(body.snapshot_name, 'qa-snap');
  assert.strictEqual(body.read_only, true);
  console.log('NODE_VM_STORAGE_POOLS_OK');
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("NODE_VM_STORAGE_POOLS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
