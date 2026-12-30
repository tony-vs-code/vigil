import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import api
import main
from test_main import asgi_delete, asgi_post, asgi_put


class TestLiveZeroRefreshSSEBackend(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "live_zero_refresh.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_state_db()
        main.create_user("sseadmin", "pass12345", email="sseadmin@test.local")
        self.token = main.create_session("sseadmin")
        self.auth_cookies = {"session_token": self.token}

        api._sse_subscriptions.clear()
        api._sse_client_queues.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api._last_sse_service_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)
        api.reset_telemetry_stream_interval()

    def tearDown(self):
        api._sse_subscriptions.clear()
        api._sse_client_queues.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api._last_sse_service_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)
        api.reset_telemetry_stream_interval()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    # -------------------------------------------------------------------------
    # 1. Packages View Live SSE Streaming
    # -------------------------------------------------------------------------
    def test_packages_view_mapping_and_subtab_payload_building(self):
        for view_name in ("packages", "updates", "apt", "dpkg"):
            self.assertEqual(api._map_view_to_module(view_name), "packages")

        fake_summary = {"supported": True, "total": 2, "security_count": 1, "reboot_required": False}
        fake_reboot = {"reboot_required": False, "message": "No reboot required", "packages": []}
        fake_updates = {
            "updates": [{"package": "openssl", "is_security": True}],
            "total_updates": 1,
            "security_updates": 1,
            "standard_updates": 0,
        }
        fake_installed = {
            "supported": True,
            "packages": [{"name": "bash", "version": "5.2"}],
            "total": 1,
            "page": 1,
            "limit": 50,
            "pages": 1,
        }
        fake_python = {
            "python_version": "3.11.0",
            "packages": [{"name": "fastapi", "installed_version": "0.115.0"}],
            "summary": {"total": 1, "direct": 1, "transitive": 0, "updates_available": 0, "major_held": 0},
            "checked_at": "2026-12-30T00:00:00+00:00",
        }

        with (
            patch.object(main.package_manager, "get_updates_summary", return_value=fake_summary),
            patch.object(main.package_manager, "get_reboot_status", return_value=fake_reboot),
            patch.object(main.package_manager, "get_available_updates", return_value=fake_updates) as mock_upd,
            patch.object(main.package_manager, "get_installed_packages", return_value=fake_installed) as mock_inst,
            patch.object(main.package_manager, "get_python_packages", return_value=fake_python) as mock_py,
        ):
            default_payload = asyncio.run(api._build_module_update("packages"))
            self.assertEqual(default_payload["type"], "module_update")
            self.assertEqual(default_payload["module"], "packages")
            self.assertEqual(default_payload["packages_summary"], fake_summary)
            self.assertEqual(default_payload["updates"], fake_updates)
            self.assertEqual(default_payload["reboot"], fake_reboot)
            self.assertNotIn("installed", default_payload)
            self.assertNotIn("python", default_payload)
            mock_upd.assert_called_with(False)
            mock_inst.assert_not_called()
            mock_py.assert_not_called()

            inst_payload = asyncio.run(api._build_module_update("packages", subtab="installed"))
            self.assertEqual(inst_payload["installed"], fake_installed)
            self.assertNotIn("python", inst_payload)
            mock_inst.assert_called_once_with("", 50, 1)

            py_payload = asyncio.run(api._build_module_update("packages", subtab="python"))
            self.assertEqual(py_payload["python"], fake_python)
            self.assertNotIn("installed", py_payload)
            mock_py.assert_called_once_with(False)

        # Ensure volatile checked_at does not churn module payload hash
        p1 = {"module": "packages", "python": {"packages": [], "checked_at": "2026-12-30T00:00:01Z"}}
        p2 = {"module": "packages", "python": {"packages": [], "checked_at": "2026-12-30T00:00:09Z"}}
        self.assertEqual(api._compute_module_payload_hash(p1), api._compute_module_payload_hash(p2))

    def test_packages_sse_subtab_isolation_worker_cadence_and_mutation_broadcasts(self):
        q_inst = api.sse_manager.subscribe()
        q_py = api.sse_manager.subscribe()
        api._sse_client_queues["pkg-inst"] = q_inst
        api._sse_client_queues["pkg-py"] = q_py

        fake_summary = {"supported": True, "total": 1, "security_count": 0, "reboot_required": False}
        fake_reboot = {"reboot_required": False, "message": "No reboot required", "packages": []}
        fake_updates = {"updates": [{"package": "curl"}], "total_updates": 1, "security_updates": 0, "standard_updates": 1}
        fake_installed = {"supported": True, "packages": [{"name": "curl"}], "total": 1, "page": 1, "limit": 50, "pages": 1}
        fake_python_1 = {"packages": [{"name": "uvicorn", "installed_version": "0.30.0"}], "summary": {"total": 1}, "checked_at": "t1"}
        fake_python_2 = {"packages": [{"name": "uvicorn", "installed_version": "0.32.0"}], "summary": {"total": 1}, "checked_at": "t2"}

        with (
            patch.object(main.package_manager, "get_updates_summary", return_value=fake_summary),
            patch.object(main.package_manager, "get_reboot_status", return_value=fake_reboot),
            patch.object(main.package_manager, "get_available_updates", return_value=fake_updates),
            patch.object(main.package_manager, "get_installed_packages", return_value=fake_installed),
            patch.object(main.package_manager, "get_python_packages", return_value=fake_python_1),
        ):
            r1 = asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "pkg-inst", "view": "packages", "subtab": "installed"},
                cookies=self.auth_cookies,
            )
            r2 = asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "pkg-py", "view": "packages", "subtab": "python"},
                cookies=self.auth_cookies,
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

        _, init_inst = q_inst.get_nowait()
        _, init_py = q_py.get_nowait()
        self.assertIn("installed", init_inst)
        self.assertNotIn("python", init_inst)
        self.assertIn("python", init_py)
        self.assertNotIn("installed", init_py)

        # Worker ticks calmly at max(8.0, stream_interval * 8.0) -> 16 ticks * 0.5s = 8.0s
        async def _run_worker():
            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 17:
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                patch.object(main.package_manager, "get_updates_summary", return_value=fake_summary),
                patch.object(main.package_manager, "get_reboot_status", return_value=fake_reboot),
                patch.object(main.package_manager, "get_available_updates", return_value=fake_updates),
                patch.object(main.package_manager, "get_installed_packages", return_value=fake_installed),
                patch.object(main.package_manager, "get_python_packages", return_value=fake_python_2),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

        asyncio.run(_run_worker())
        # installed did not change -> suppressed; python changed -> emitted!
        self.assertTrue(q_inst.empty())
        self.assertEqual(q_py.qsize(), 1)
        _, py_upd = q_py.get_nowait()
        self.assertEqual(py_upd["python"]["packages"][0]["installed_version"], "0.32.0")

        # Mutation endpoints broadcast "packages"
        with (
            patch.object(main.package_manager, "refresh_repositories", return_value={"success": True}),
            patch.object(main.package_manager, "get_available_updates", return_value=fake_updates),
            patch.object(main.package_manager, "run_upgrade", return_value={"success": True}),
            patch.object(main.package_manager, "get_python_packages", return_value=fake_python_2),
            patch.object(main.package_manager, "upgrade_python_packages", return_value={"success": True}),
            patch.object(api, "_broadcast_module", new=AsyncMock()) as mock_bcast,
        ):
            self.assertEqual(asgi_post(api.app, "/api/packages/refresh", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(asgi_post(api.app, "/api/packages/check", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(
                asgi_post(api.app, "/api/packages/upgrade", json_body={"dry_run": False}, cookies=self.auth_cookies).status_code,
                200,
            )
            self.assertEqual(asgi_post(api.app, "/api/packages/python/check", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(
                asgi_post(api.app, "/api/packages/python/upgrade", json_body={"dry_run": False}, cookies=self.auth_cookies).status_code,
                200,
            )
            pkg_calls = [c.args[0] for c in mock_bcast.call_args_list]
            self.assertEqual(pkg_calls.count("packages"), 5)

        # Streaming upgrade endpoints also broadcast on completion when dry_run=False
        async def _fake_stream(**_kwargs):
            yield "upgrading...\n"
            yield "done\n"

        with (
            patch.object(main.package_manager, "run_upgrade_stream", side_effect=_fake_stream),
            patch.object(main.package_manager, "upgrade_python_packages_stream", side_effect=_fake_stream),
            patch.object(api, "_broadcast_module", new=AsyncMock()) as mock_bcast_stream,
        ):
            resp1 = asgi_post(
                api.app,
                "/api/packages/upgrade/stream",
                json_body={"dry_run": False},
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp1.status_code, 200)
            self.assertIn("done", resp1.text)
            resp2 = asgi_post(
                api.app,
                "/api/packages/python/upgrade/stream",
                json_body={"dry_run": False},
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp2.status_code, 200)
            self.assertIn("done", resp2.text)
            stream_calls = [c.args[0] for c in mock_bcast_stream.call_args_list]
            self.assertEqual(stream_calls.count("packages"), 2)

    # -------------------------------------------------------------------------
    # 2. Storage / RAID View Complete Live SSE Streaming
    # -------------------------------------------------------------------------
    def test_raid_storage_payload_and_active_view_faster_cadence(self):
        fake_disks = [{"device": "/dev/sda1", "mountpoint": "/", "percent": 42.0}]
        fake_hw_disks = [{"device": "/dev/sda", "model": "Samsung SSD", "temperature_c": 34}]
        fake_thermals = {"cpu_package_c": 48.5, "cores": [], "sensors": [], "fans": [{"rpm": 1200}]}
        fake_pools = {"pool_count": 1, "healthy_count": 1, "degraded_count": 0, "scrubbing_count": 0, "overall_status": "clean", "pools": []}

        with (
            patch.object(main, "check_raid_status", return_value=("clean", "active raid1")),
            patch.object(main, "get_duf_output", return_value=""),
            patch.object(main, "get_storage_pools_overview", return_value=fake_pools),
            patch.object(api, "get_storage_metrics", return_value=fake_disks),
            patch.object(main, "get_all_disks_smart_metrics", return_value=fake_hw_disks),
            patch.object(main, "get_hardware_thermal_metrics", return_value=fake_thermals),
            patch.object(main, "get_refresh_intervals", return_value={"raid": 30, "system": 2, "docker": 5, "notifications": 30}),
        ):
            payload = asyncio.run(api._build_module_update("raid"))
            self.assertEqual(payload["module"], "raid")
            self.assertEqual(payload["disks"], fake_disks)
            self.assertEqual(payload["hardware_disks"], fake_hw_disks)
            self.assertEqual(payload["thermals"], fake_thermals)
            self.assertEqual(payload["storage_pools"], fake_pools)

        # Clean fallback if hardware_disks / thermals raise
        with (
            patch.object(main, "check_raid_status", return_value=("clean", "ok")),
            patch.object(main, "get_duf_output", return_value=""),
            patch.object(main, "get_storage_pools_overview", return_value=fake_pools),
            patch.object(api, "get_storage_metrics", return_value=fake_disks),
            patch.object(main, "get_all_disks_smart_metrics", side_effect=RuntimeError("smartctl missing")),
            patch.object(main, "get_hardware_thermal_metrics", side_effect=RuntimeError("hwmon unreadable")),
            patch.object(main, "get_refresh_intervals", return_value={"raid": 30, "system": 2, "docker": 5, "notifications": 30}),
        ):
            fallback_payload = asyncio.run(api._build_module_update("storage"))
            self.assertEqual(fallback_payload["hardware_disks"], [])
            self.assertEqual(fallback_payload["thermals"]["sensors"], [])

        # Worker streams raid faster when a client is viewing "storage", vs normal 30s when on "overview"
        async def _check_cadence(view_name: str) -> int:
            q = api.sse_manager.subscribe()
            api._sse_client_queues["c-raid"] = q
            api._upsert_sse_subscription("c-raid", view=view_name)
            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 7:  # 6 * 0.5s = 3.0s elapsed
                    raise asyncio.CancelledError

            try:
                with (
                    patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 30, "notifications": 0, "docker": 0}),
                    patch.object(main, "check_raid_status", return_value=("clean", "ok")),
                    patch.object(main, "get_duf_output", return_value=""),
                    patch.object(main, "get_storage_pools_overview", return_value=fake_pools),
                    patch.object(api, "get_storage_metrics", return_value=fake_disks),
                    patch.object(main, "get_all_disks_smart_metrics", return_value=fake_hw_disks),
                    patch.object(main, "get_hardware_thermal_metrics", return_value=fake_thermals),
                    patch("asyncio.sleep", side_effect=fake_sleep),
                ):
                    await api.live_sse_views_worker()
                count = 0
                while not q.empty():
                    evt, data = q.get_nowait()
                    if evt == "module_update" and data.get("module") == "raid":
                        count += 1
                return count
            finally:
                api._sse_client_queues.pop("c-raid", None)
                api._sse_subscriptions.pop("c-raid", None)
                api._last_sse_module_hashes.clear()
                api.sse_manager.unsubscribe(q)

        self.assertEqual(asyncio.run(_check_cadence("storage")), 1)
        self.assertEqual(asyncio.run(_check_cadence("overview")), 0)

    # -------------------------------------------------------------------------
    # 3. Docker Subtab-Aware Live SSE Streaming & Mutation Broadcasts
    # -------------------------------------------------------------------------
    def test_docker_full_subtab_payloads_isolation_cached_updates_and_broadcasts(self):
        fake_status = {"installed": True, "running": True}
        fake_containers = [{"id": "c1", "name": "app"}]
        fake_stacks = [{"name": "core"}]
        fake_images = [{"id": "img1", "tags": ["nginx:latest"]}]
        fake_volumes = [{"name": "vol1"}]
        fake_networks = [{"id": "net1", "name": "bridge"}]
        fake_registries = [{"id": "reg1", "name": "GHCR", "url": "ghcr.io", "token_configured": True}]

        # Populate cached updates on docker_mgr to ensure no remote registry calls occur
        main.docker_mgr._updates_cache = (
            time.time(),
            {"updates": [{"container_name": "app", "update_available": True}], "config": {"frequency": "daily"}},
        )

        try:
            with (
                patch.object(main.docker_mgr, "get_status", return_value=fake_status),
                patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
                patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
                patch.object(main.docker_mgr, "get_live_stats_map", return_value={}),
                patch.object(main.docker_mgr, "list_images", return_value=fake_images),
                patch.object(main.docker_mgr, "list_volumes", return_value=fake_volumes),
                patch.object(main.docker_mgr, "list_networks", return_value=fake_networks),
                patch.object(main, "list_container_registries", return_value=fake_registries),
                patch.object(main.docker_mgr, "check_updates", side_effect=AssertionError("Must not call live check_updates!")),
            ):
                p_img = asyncio.run(api._build_module_update("docker_full", subtab="IMAGES"))
                self.assertEqual(p_img["images"], fake_images)
                self.assertNotIn("volumes", p_img)

                p_vol = asyncio.run(api._build_module_update("docker_full", subtab="volumes"))
                self.assertEqual(p_vol["volumes"], fake_volumes)

                p_net = asyncio.run(api._build_module_update("docker_full", subtab="networks"))
                self.assertEqual(p_net["networks"], fake_networks)

                p_reg = asyncio.run(api._build_module_update("docker_full", subtab="registries"))
                self.assertEqual(p_reg["registries"], fake_registries)

                p_upd = asyncio.run(api._build_module_update("docker_full", subtab="updates"))
                self.assertEqual(p_upd["updates"]["updates"][0]["container_name"], "app")
                self.assertTrue(p_upd["updates"]["cached"])
        finally:
            main.docker_mgr._updates_cache = None

        # Queue isolation + stale key cleanup across two subscribers on different Docker subtabs
        q_img = api.sse_manager.subscribe()
        q_vol = api.sse_manager.subscribe()
        api._sse_client_queues["d-img"] = q_img
        api._sse_client_queues["d-vol"] = q_vol

        with (
            patch.object(main.docker_mgr, "get_status", return_value=fake_status),
            patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
            patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
            patch.object(main.docker_mgr, "get_live_stats_map", return_value={}),
            patch.object(main.docker_mgr, "list_images", return_value=fake_images),
            patch.object(main.docker_mgr, "list_volumes", return_value=fake_volumes),
        ):
            asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "d-img", "view": "docker", "subtab": "images"},
                cookies=self.auth_cookies,
            )
            asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "d-vol", "view": "containers", "subtab": "volumes"},
                cookies=self.auth_cookies,
            )

        _, msg_img = q_img.get_nowait()
        _, msg_vol = q_vol.get_nowait()
        self.assertEqual(msg_img["images"], fake_images)
        self.assertNotIn("volumes", msg_img)
        self.assertEqual(msg_vol["volumes"], fake_volumes)
        self.assertNotIn("images", msg_vol)

        # Stale docker_full:* hash cleanup when subtab changes
        api._last_sse_module_hashes["docker_full:networks"] = "stalehash"

        async def _worker_docker():
            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 5:  # 4 * 0.5s = 2.0s >= docker_full_interval (2.0s)
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                patch.object(main.docker_mgr, "get_status", return_value=fake_status),
                patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
                patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
                patch.object(main.docker_mgr, "get_live_stats_map", return_value={}),
                patch.object(main.docker_mgr, "list_images", return_value=[{"id": "img2", "tags": ["alpine:3.20"]}]),
                patch.object(main.docker_mgr, "list_volumes", return_value=fake_volumes),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

        asyncio.run(_worker_docker())
        self.assertNotIn("docker_full:networks", api._last_sse_module_hashes)
        self.assertEqual(q_img.qsize(), 1)
        self.assertTrue(q_vol.empty())
        self.assertEqual(q_img.get_nowait()[1]["images"][0]["id"], "img2")

        # Mutation endpoints broadcast "docker_full"
        with (
            patch.object(main.docker_manager, "pull_image", return_value={"success": True}),
            patch.object(main.docker_manager, "remove_image", return_value={"success": True}),
            patch.object(main.docker_manager, "prune_images", return_value={"success": True}),
            patch.object(main.docker_manager, "prune_volumes", return_value={"success": True}),
            patch.object(main.docker_manager, "remove_volume", return_value={"success": True}),
            patch.object(main.docker_manager, "remove_network", return_value={"success": True}),
            patch.object(main.docker_manager, "apply_updates", return_value={"success": True}),
            patch.object(
                main,
                "create_container_registry",
                return_value={"id": "r1", "name": "Reg", "url": "ghcr.io", "token_configured": False},
            ),
            patch.object(
                main,
                "get_container_registry",
                return_value={"id": "r1", "name": "Reg", "url": "ghcr.io", "token_configured": False},
            ),
            patch.object(
                main,
                "update_container_registry",
                return_value={"id": "r1", "name": "Reg2", "url": "ghcr.io", "token_configured": False},
            ),
            patch.object(main, "delete_container_registry", return_value=True),
            patch.object(api, "_broadcast_module", new=AsyncMock()) as mock_bcast,
        ):
            self.assertEqual(
                asgi_post(api.app, "/api/docker/images/pull", json_body={"image": "alpine:latest"}, cookies=self.auth_cookies).status_code,
                200,
            )
            self.assertEqual(asgi_delete(api.app, "/api/docker/images/img1", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(asgi_post(api.app, "/api/docker/images/prune", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(asgi_post(api.app, "/api/docker/volumes/prune", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(asgi_delete(api.app, "/api/docker/volumes/vol1", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(asgi_delete(api.app, "/api/docker/networks/net1", cookies=self.auth_cookies).status_code, 200)
            self.assertEqual(
                asgi_post(api.app, "/api/docker/updates/apply", json_body={"containers": ["c1"]}, cookies=self.auth_cookies).status_code,
                200,
            )
            self.assertEqual(
                asgi_post(
                    api.app,
                    "/api/docker/registries",
                    json_body={"name": "Reg", "url": "https://ghcr.io"},
                    cookies=self.auth_cookies,
                ).status_code,
                201,
            )
            self.assertEqual(
                asgi_put(
                    api.app,
                    "/api/docker/registries/r1",
                    json_body={"name": "Reg2"},
                    cookies=self.auth_cookies,
                ).status_code,
                200,
            )
            self.assertEqual(asgi_delete(api.app, "/api/docker/registries/r1", cookies=self.auth_cookies).status_code, 200)

            bcast_mods = [c.args[0] for c in mock_bcast.call_args_list]
            self.assertEqual(bcast_mods.count("docker_full"), 10)

    # -------------------------------------------------------------------------
    # 4. Live Service Logs Streaming over SSE
    # -------------------------------------------------------------------------
    def test_service_logs_sse_subscription_diff_polling_and_clear(self):
        q_svc = api.sse_manager.subscribe()
        api._sse_client_queues["svc-client"] = q_svc

        with patch.object(main, "get_service_logs", return_value=["line 1", "line 2"]) as mock_logs:
            resp = asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "svc-client", "view": "services", "service_name": "nginx.service"},
                cookies=self.auth_cookies,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["service_name"], "nginx.service")
        mock_logs.assert_called_with("nginx.service", lines=100)

        # Drain immediate module_update + immediate service_logs push
        immediate = []
        while not q_svc.empty():
            immediate.append(q_svc.get_nowait())
        svc_evts = [d for e, d in immediate if e == "service_logs"]
        self.assertEqual(len(svc_evts), 1)
        self.assertEqual(svc_evts[0]["type"], "service_logs")
        self.assertEqual(svc_evts[0]["service_name"], "nginx.service")
        self.assertEqual(svc_evts[0]["logs"], "line 1\nline 2")

        # Worker polls every 2.0s and emits only on change
        async def _worker_svc_logs():
            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 9:  # 8 * 0.5s = 4.0s -> 2 polls at 2.0s and 4.0s
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                patch.object(main, "get_system_services", return_value={"services": [], "summary": {"total": 0}}),
                patch.object(main, "get_service_logs", side_effect=[["line 1", "line 2"], ["line 1", "line 2", "line 3"]]),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

        asyncio.run(_worker_svc_logs())
        polled_svc_logs = []
        while not q_svc.empty():
            evt, data = q_svc.get_nowait()
            if evt == "service_logs":
                polled_svc_logs.append(data)
        self.assertEqual(len(polled_svc_logs), 1)
        self.assertEqual(polled_svc_logs[0]["logs"], "line 1\nline 2\nline 3")

        # clear_service_logs unsubscribes and stale cache is pruned on next worker pass
        resp_clear = asgi_post(
            api.app,
            "/api/stream/subscribe",
            json_body={"client_id": "svc-client", "clear_service_logs": True},
            cookies=self.auth_cookies,
        )
        self.assertEqual(resp_clear.status_code, 200)
        self.assertIsNone(resp_clear.json()["service_name"])
        self.assertIsNone(api._sse_subscriptions["svc-client"]["service_name"])

        async def _worker_prune():
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 2:
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

        asyncio.run(_worker_prune())
        self.assertNotIn("nginx.service", api._last_sse_service_logs)

    # -------------------------------------------------------------------------
    # 5. Snapshot Enrichment & Live Telemetry Stream Metadata
    # -------------------------------------------------------------------------
    def test_snapshot_summary_enrichment_and_telemetry_stream_metadata(self):
        fake_svc_sum = {"running": 12, "failed": 1, "total": 20}
        fake_pkg_sum = {"supported": True, "total": 4, "security_count": 2, "reboot_required": True}

        api.set_telemetry_stream_interval(0.5)
        with (
            patch.object(main, "get_services_summary", return_value=fake_svc_sum),
            patch.object(main.package_manager, "get_updates_summary", return_value=fake_pkg_sum),
        ):
            snap = api._build_full_snapshot()

        self.assertEqual(snap["services_summary"], fake_svc_sum)
        self.assertEqual(snap["packages_summary"], fake_pkg_sum)
        self.assertEqual(snap["stream_meta"]["interval"], 0.5)
        self.assertEqual(snap["stream_meta"]["speed"], "high")
        self.assertIsInstance(snap["stream_meta"]["server_time"], float)

        # Telemetry worker payload includes stream_interval & stream_speed + original keys
        async def _test_telemetry_meta():
            q = api.sse_manager.subscribe()
            task = asyncio.create_task(api.live_telemetry_stream_worker(interval=0.5))
            try:
                evt, payload = await asyncio.wait_for(q.get(), timeout=1.5)
                self.assertEqual(evt, "telemetry")
                self.assertEqual(payload["type"], "telemetry")
                self.assertEqual(payload["stream_interval"], 0.5)
                self.assertEqual(payload["stream_speed"], "high")
                self.assertIn("cpu", payload)
                self.assertIn("memory", payload)
                self.assertIn("data", payload)
                self.assertIn("sample", payload)
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                api.sse_manager.unsubscribe(q)

        asyncio.run(_test_telemetry_meta())

    def test_edge_case_fallbacks_for_packages_docker_and_service_logs(self):
        # Packages non-blocking fallback when package_manager calls raise
        with (
            patch.object(main.package_manager, "get_updates_summary", side_effect=RuntimeError("apt locked")),
            patch.object(main.package_manager, "get_reboot_status", side_effect=RuntimeError("fs error")),
            patch.object(main.package_manager, "get_available_updates", side_effect=RuntimeError("dpkg busy")),
            patch.object(main.package_manager, "get_installed_packages", side_effect=RuntimeError("dpkg err")),
            patch.object(main.package_manager, "get_python_packages", side_effect=RuntimeError("pip err")),
        ):
            inst_fallback = asyncio.run(api._build_module_update("packages", subtab="installed"))
            self.assertEqual(inst_fallback["module"], "packages")
            self.assertFalse(inst_fallback["packages_summary"]["supported"])
            self.assertEqual(inst_fallback["updates"]["updates"], [])
            self.assertEqual(inst_fallback["installed"]["packages"], [])

            py_fallback = asyncio.run(api._build_module_update("packages", subtab="python"))
            self.assertEqual(py_fallback["python"]["packages"], [])
            self.assertEqual(py_fallback["python"]["summary"]["total"], 0)

        # Docker updates fallback when get_cached_updates raises (never calls live check_updates)
        with (
            patch.object(main.docker_mgr, "get_status", return_value={"installed": True, "running": True}),
            patch.object(main.docker_mgr, "list_containers", return_value=[]),
            patch.object(main.docker_mgr, "list_stacks", return_value=[]),
            patch.object(main.docker_mgr, "get_live_stats_map", return_value={}),
            patch.object(main.docker_mgr, "get_cached_updates", side_effect=RuntimeError("cache corrupt")),
            patch.object(main.docker_mgr, "check_updates", side_effect=AssertionError("Must not call live check_updates!")),
        ):
            upd_fallback = asyncio.run(api._build_module_update("docker_full", subtab="updates"))
            self.assertEqual(upd_fallback["updates"]["updates"], [])
            self.assertFalse(upd_fallback["updates"]["cached"])

        # Subscribe with blank/whitespace service_name clears to None
        resp = asgi_post(
            api.app,
            "/api/stream/subscribe",
            json_body={"client_id": "edge-1", "view": "services", "service_name": "   "},
            cookies=self.auth_cookies,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.json()["service_name"])
