"""Regression & QA verification suite for all 10 Polish & Hardening items.

Covers:
1. SQLite WAL mode, busy_timeout >= 5000, schema DDL cache & unlink() invalidation
2. Subprocess timeout & no-shell=True AST audit of main.py + GIT_TERMINAL_PROMPT=0 & TimeoutExpired handling
3. Async event-loop offloading in notifications_evaluator_loop and heavy backup/cron/service/probe endpoints
4. Multi-tab SSE isolation (client_a/client_b/client_c + unmapped queue compat) & orphan subscription pruning
5. SSE-safe GZip middleware & versioned vs unversioned static Cache-Control headers
6. Packaging GPU groups (video, render alongside docker systemd-journal adm disk) in postinst & install.sh
7. Frontend Node VM polish tests:
   - Out-of-order fetchHostLogs response discarding
   - onAuthenticatedSuccess with EventSource (no duplicate polling, staggered background warmups)
   - handleGlobalKeydown Escape modal closing & '/' search focus + INPUT guard
   - Zero 'SystemAlerts' branding leftovers in static/app.js
"""

import ast
import asyncio
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import api
import main
from test_main import asgi_get
from tests.test_sse_stream import asgi_sse_client


REPO_ROOT = Path(__file__).resolve().parent.parent
MAIN_PY = REPO_ROOT / "main.py"
STATIC_DIR = REPO_ROOT / "static"
APP_JS = STATIC_DIR / "app.js"
INDEX_HTML = STATIC_DIR / "index.html"
POSTINST_PATH = REPO_ROOT / "packaging" / "debian" / "postinst"
INSTALL_SH_PATH = REPO_ROOT / "install.sh"


class SQLiteWALAndSchemaCacheTests(unittest.TestCase):
    """Item 1: SQLite WAL mode, busy_timeout, schema DDL cache, and unlink() re-init."""

    def test_connect_state_db_wal_busy_timeout_and_schema_cache_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "state.sqlite3"
            resolved_prefix = str(db_path.resolve())

            with patch.object(
                main,
                "_initialize_state_db_schema",
                wraps=main._initialize_state_db_schema,
            ) as spy_init:
                conn1 = main._connect_state_db(db_path)
                try:
                    journal_mode = conn1.execute("PRAGMA journal_mode").fetchone()[0]
                    busy_timeout = conn1.execute("PRAGMA busy_timeout").fetchone()[0]
                    self.assertEqual(str(journal_mode).lower(), "wal")
                    self.assertGreaterEqual(int(busy_timeout), 5000)
                    self.assertEqual(spy_init.call_count, 1)
                finally:
                    conn1.close()

                # Second connection to the same inode skips redundant CREATE TABLE DDL
                conn2 = main._connect_state_db(db_path)
                try:
                    busy_timeout2 = conn2.execute("PRAGMA busy_timeout").fetchone()[0]
                    self.assertGreaterEqual(int(busy_timeout2), 5000)
                    self.assertEqual(spy_init.call_count, 1)
                    tbl = conn2.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='users'"
                    ).fetchone()
                    self.assertIsNotNone(tbl)
                finally:
                    conn2.close()

                # Deleting and recreating at the same path invalidates inode cache & re-runs DDL
                db_path.unlink()
                for sidecar in ("-wal", "-shm"):
                    sc = Path(f"{db_path}{sidecar}")
                    if sc.exists():
                        sc.unlink()

                conn3 = main._connect_state_db(db_path)
                try:
                    self.assertEqual(spy_init.call_count, 2)
                    journal_mode3 = conn3.execute("PRAGMA journal_mode").fetchone()[0]
                    self.assertEqual(str(journal_mode3).lower(), "wal")
                    tbl3 = conn3.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='users'"
                    ).fetchone()
                    self.assertIsNotNone(tbl3)
                finally:
                    conn3.close()

                # Cleanup cached key for temp file
                with main._DB_INIT_LOCK:
                    stale = [k for k in main._INITIALIZED_DB_KEYS if k[0] == resolved_prefix]
                    for k in stale:
                        main._INITIALIZED_DB_KEYS.discard(k)


class SubprocessTimeoutAndGitAuditTests(unittest.TestCase):
    """Item 2: AST audit of main.py subprocess calls and git fetch hardening."""

    def test_main_py_subprocess_calls_have_timeout_and_no_shell_true(self) -> None:
        source = MAIN_PY.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(MAIN_PY))

        missing_timeout: list[str] = []
        shell_true_calls: list[str] = []

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            call_name = None
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and func.attr in ("run", "check_output", "call")
            ):
                call_name = f"subprocess.{func.attr}"
            elif isinstance(func, ast.Name) and func.id in ("check_output", "run", "call"):
                call_name = func.id

            if not call_name:
                continue

            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            if "timeout" not in kw_map:
                missing_timeout.append(f"line {node.lineno}: {call_name}")

            if "shell" in kw_map:
                shell_val = kw_map["shell"]
                if not (isinstance(shell_val, ast.Constant) and shell_val.value is False):
                    shell_true_calls.append(f"line {node.lineno}: {call_name}")

        self.assertEqual(
            missing_timeout,
            [],
            f"Found subprocess calls in main.py missing timeout: {missing_timeout}",
        )
        self.assertEqual(
            shell_true_calls,
            [],
            f"Found subprocess calls in main.py with non-False shell=: {shell_true_calls}",
        )

    def test_git_fetch_origin_tags_uses_git_terminal_prompt_and_handles_timeout(self) -> None:
        fetch_calls: list[dict] = []

        def fake_check_output(cmd, **kwargs):
            if cmd[:4] == ["git", "fetch", "origin", "--tags"]:
                fetch_calls.append({"cmd": cmd, "kwargs": kwargs})
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 15))
            if cmd[:3] == ["git", "tag", "-l"]:
                return b"v2.1.0\n"
            if cmd[:3] == ["git", "rev-parse", "--short"]:
                return b"abc1234\n"
            return b""

        with (
            patch.object(main, "check_output", side_effect=fake_check_output),
            patch.object(main, "_fetch_latest_github_release", return_value=None),
            patch.object(
                main,
                "get_current_version_info",
                return_value={"version": "2.1.0", "commit": "abc1234"},
            ),
        ):
            res = main.check_for_release_update()

        self.assertEqual(len(fetch_calls), 1)
        call_kwargs = fetch_calls[0]["kwargs"]
        self.assertIn("env", call_kwargs)
        self.assertEqual(call_kwargs["env"].get("GIT_TERMINAL_PROMPT"), "0")
        self.assertIn("timeout", call_kwargs)
        self.assertGreater(call_kwargs["timeout"], 0)
        self.assertEqual(res["current_version"], "2.1.0")
        self.assertEqual(res["latest_version"], "2.1.0")
        self.assertFalse(res["update_available"])


class AsyncEventLoopOffloadingTests(unittest.TestCase):
    """Item 3: Async offloading via asyncio.to_thread without blocking concurrent coroutines."""

    def test_notifications_evaluator_loop_does_not_block_event_loop(self) -> None:
        async def _run() -> int:
            real_sleep = asyncio.sleep

            def slow_record_sample():
                time.sleep(0.08)
                return {"cpu": {"percent": 10.0}, "memory": {"percent": 20.0}}

            async def fake_sleep(delay, *args, **kwargs):
                if delay == 30:
                    raise asyncio.CancelledError()
                await real_sleep(delay)

            ticks = 0
            done = asyncio.Event()

            async def ticker():
                nonlocal ticks
                while not done.is_set():
                    ticks += 1
                    await real_sleep(0.01)

            with (
                patch.object(main, "record_telemetry_sample", side_effect=slow_record_sample),
                patch.object(main, "prune_telemetry_samples", return_value=0),
                patch.object(main, "evaluate_threshold_alerts", new=AsyncMock(return_value=None)),
                patch.object(main, "evaluate_scheduled_reports", new=AsyncMock(return_value=None)),
                patch.object(main, "evaluate_due_cron_jobs", return_value=[]),
                patch.object(api, "is_live_telemetry_streaming", return_value=True),
                patch.object(api.asyncio, "sleep", side_effect=fake_sleep),
            ):
                ticker_task = asyncio.create_task(ticker())
                try:
                    await api.notifications_evaluator_loop()
                finally:
                    done.set()
                    await ticker_task
            return ticks

        ticks = asyncio.run(_run())
        self.assertGreaterEqual(
            ticks,
            3,
            f"Event loop was stalled during notifications_evaluator_loop (ticks={ticks})",
        )

    def test_backup_cron_service_probe_endpoints_offload_to_thread(self) -> None:
        async def _run_with_ticker(coro_factory):
            real_sleep = asyncio.sleep
            ticks = 0
            done = asyncio.Event()

            async def ticker():
                nonlocal ticks
                while not done.is_set():
                    ticks += 1
                    await real_sleep(0.01)

            ticker_task = asyncio.create_task(ticker())
            try:
                result = await coro_factory()
            finally:
                done.set()
                await ticker_task
            return result, ticks

        # 1) Backup run endpoint
        def slow_backup(**kwargs):
            time.sleep(0.06)
            return {
                "filename": "test.tar.gz",
                "size_human": "1.0 KB",
                "file_count": 3,
            }

        async def _test_backup():
            with (
                patch.object(main, "create_backup_archive", side_effect=slow_backup),
                patch.object(api, "_broadcast_module", new=AsyncMock(return_value=None)),
            ):
                payload = api.BackupRunRequest(target_type="path", source_path="/srv/data")
                return await api.api_run_backup(payload=payload, _user="admin")

        res, ticks = asyncio.run(_run_with_ticker(_test_backup))
        self.assertTrue(res["success"])
        self.assertGreaterEqual(ticks, 3, f"api_run_backup blocked event loop (ticks={ticks})")

        # 2) Cron run endpoint
        def slow_cron(**kwargs):
            time.sleep(0.06)
            return {"job_name": "nightly", "status": "ok", "output": "done"}

        async def _test_cron():
            with (
                patch.object(main, "run_cron_job_now", side_effect=slow_cron),
                patch.object(api, "_broadcast_module", new=AsyncMock(return_value=None)),
            ):
                return await api.api_run_cron_job_now(job_id=1, _user="admin")

        res, ticks = asyncio.run(_run_with_ticker(_test_cron))
        self.assertTrue(res["success"])
        self.assertGreaterEqual(ticks, 3, f"api_run_cron_job_now blocked event loop (ticks={ticks})")

        # 3) Service action endpoint
        def slow_service(service_name, action, **kwargs):
            time.sleep(0.06)
            return {"service": service_name, "action": action, "status": "ok"}

        async def _test_service():
            fake_req = MagicMock()
            fake_req.cookies = {}
            fake_req.headers = {}
            fake_req.query_params = {}
            with (
                patch.object(main, "execute_service_action", side_effect=slow_service),
                patch.object(main, "record_audit_event", return_value=None),
                patch.object(api, "_broadcast_module", new=AsyncMock(return_value=None)),
            ):
                return await api.api_service_action(
                    service_name="nginx.service",
                    payload=api.ServiceActionRequest(action="restart"),
                    request=fake_req,
                    _user="admin",
                )

        res, ticks = asyncio.run(_run_with_ticker(_test_service))
        self.assertEqual(res["service"], "nginx.service")
        self.assertGreaterEqual(ticks, 3, f"api_service_action blocked event loop (ticks={ticks})")

        # 4) Probe create endpoint
        def slow_probe(**kwargs):
            time.sleep(0.06)
            return {
                "id": 7,
                "name": kwargs["name"],
                "type": kwargs["type"],
                "target": kwargs["target"],
            }

        async def _test_probe():
            with (
                patch.object(main, "create_sentinel_probe", side_effect=slow_probe),
                patch.object(main, "execute_probe", new=AsyncMock(return_value={"status": "up"})),
                patch.object(main, "record_probe_check", return_value=None),
                patch.object(main, "record_audit_event", return_value=None),
                patch.object(
                    main,
                    "get_sentinel_probe_enriched",
                    return_value={"id": 7, "name": "web", "status": "up"},
                ),
                patch.object(api, "_broadcast_module", new=AsyncMock(return_value=None)),
            ):
                payload = api.ProbeCreateRequest(
                    name="web", type="http", target="https://example.com"
                )
                return await api.api_create_probe(payload=payload, _user="admin")

        res, ticks = asyncio.run(_run_with_ticker(_test_probe))
        self.assertEqual(res["id"], 7)
        self.assertGreaterEqual(ticks, 3, f"api_create_probe blocked event loop (ticks={ticks})")


class MultiTabSSEIsolationTests(unittest.TestCase):
    """Item 4: Multi-tab SSE filter isolation, unmapped compatibility, and orphan pruning."""

    def test_live_sse_views_worker_isolates_logs_per_client_and_keeps_unmapped_compat(self) -> None:
        async def _run():
            q_a: asyncio.Queue = asyncio.Queue(maxsize=50)
            q_b: asyncio.Queue = asyncio.Queue(maxsize=50)
            q_c: asyncio.Queue = asyncio.Queue(maxsize=50)
            unmapped_q: asyncio.Queue = asyncio.Queue(maxsize=50)

            orig_subs = dict(api._sse_subscriptions)
            orig_queues = dict(api._sse_client_queues)
            orig_hashes = dict(api._last_sse_module_hashes)
            with api.sse_manager._lock:
                orig_subscribers = set(api.sse_manager._subscribers)

            queried_units: list[str] = []

            def fake_query_host_logs(**kwargs):
                unit = kwargs.get("unit", "")
                queried_units.append(unit)
                return {
                    "entries": [{"unit": unit, "message": f"line from {unit}"}],
                    "summary": {"total": 1, "matched_total": 1},
                    "filters": kwargs,
                    "source_meta": {"active_source": kwargs.get("source", "all")},
                }

            sleep_count = 0

            async def fake_sleep(_delay):
                nonlocal sleep_count
                sleep_count += 1
                if sleep_count > 4:
                    raise asyncio.CancelledError()

            try:
                api._sse_subscriptions.clear()
                api._sse_client_queues.clear()
                api._last_sse_module_hashes.clear()
                with api.sse_manager._lock:
                    api.sse_manager._subscribers = {q_a, q_b, q_c, unmapped_q}

                now = time.time()
                api._sse_subscriptions["client_a"] = {
                    "view": "logs",
                    "log_source": "unit",
                    "log_unit": "nginx.service",
                    "updated_at": now,
                }
                api._sse_subscriptions["client_b"] = {
                    "view": "logs",
                    "log_source": "unit",
                    "log_unit": "sshd.service",
                    "updated_at": now,
                }
                api._sse_subscriptions["client_c"] = {
                    "view": "overview",
                    "updated_at": now,
                }
                api._sse_client_queues["client_a"] = q_a
                api._sse_client_queues["client_b"] = q_b
                api._sse_client_queues["client_c"] = q_c

                with (
                    patch.object(api, "get_telemetry_stream_interval", return_value=0.5),
                    patch.object(
                        main,
                        "get_refresh_intervals",
                        return_value={"system": 0, "raid": 0, "docker": 0, "notifications": 0},
                    ),
                    patch.object(main, "query_host_logs", side_effect=fake_query_host_logs),
                    patch.object(api.asyncio, "sleep", side_effect=fake_sleep),
                ):
                    await api.live_sse_views_worker()

                def drain(q: asyncio.Queue) -> list[tuple[str, dict]]:
                    items = []
                    while not q.empty():
                        items.append(q.get_nowait())
                    return items

                return (
                    queried_units,
                    drain(q_a),
                    drain(q_b),
                    drain(q_c),
                    drain(unmapped_q),
                )
            finally:
                api._sse_subscriptions.clear()
                api._sse_subscriptions.update(orig_subs)
                api._sse_client_queues.clear()
                api._sse_client_queues.update(orig_queues)
                api._last_sse_module_hashes.clear()
                api._last_sse_module_hashes.update(orig_hashes)
                with api.sse_manager._lock:
                    api.sse_manager._subscribers = orig_subscribers

        queried_units, items_a, items_b, items_c, items_unmapped = asyncio.run(_run())

        self.assertIn("nginx.service", queried_units)
        self.assertIn("sshd.service", queried_units)

        logs_a = [p["logs_data"]["entries"][0]["unit"] for ev, p in items_a if ev == "module_update" and p.get("module") == "logs"]
        logs_b = [p["logs_data"]["entries"][0]["unit"] for ev, p in items_b if ev == "module_update" and p.get("module") == "logs"]
        logs_c = [p for ev, p in items_c if ev == "module_update" and p.get("module") == "logs"]
        logs_unmapped = [p["logs_data"]["entries"][0]["unit"] for ev, p in items_unmapped if ev == "module_update" and p.get("module") == "logs"]

        self.assertEqual(logs_a, ["nginx.service"])
        self.assertEqual(logs_b, ["sshd.service"])
        self.assertEqual(logs_c, [])
        self.assertEqual(set(logs_unmapped), {"nginx.service", "sshd.service"})

    def test_prune_orphan_sse_subscriptions_removes_only_stale_unmapped_entries(self) -> None:
        orig_subs = dict(api._sse_subscriptions)
        orig_queues = dict(api._sse_client_queues)
        try:
            now = time.time()
            api._sse_subscriptions.clear()
            api._sse_client_queues.clear()

            api._sse_subscriptions["orphan_stale"] = {"view": "logs", "updated_at": now - 350.0}
            api._sse_subscriptions["orphan_recent"] = {"view": "logs", "updated_at": now - 60.0}
            api._sse_subscriptions["active_old"] = {"view": "logs", "updated_at": now - 600.0}
            api._sse_client_queues["active_old"] = MagicMock()

            api._prune_orphan_sse_subscriptions(300.0)

            self.assertNotIn("orphan_stale", api._sse_subscriptions)
            self.assertIn("orphan_recent", api._sse_subscriptions)
            self.assertIn("active_old", api._sse_subscriptions)
        finally:
            api._sse_subscriptions.clear()
            api._sse_subscriptions.update(orig_subs)
            api._sse_client_queues.clear()
            api._sse_client_queues.update(orig_queues)


class SSESafeGZipAndStaticCachingTests(unittest.TestCase):
    """Item 5: Versioned static caching + GZip and SSE-safe GZip bypass."""

    def test_static_app_js_versioned_vs_unversioned_cache_and_gzip(self) -> None:
        versioned = asgi_get(
            api.app,
            "/static/app.js?v=2.1.0",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(versioned.status_code, 200)
        self.assertEqual(versioned.headers.get("content-encoding"), "gzip")
        self.assertEqual(
            versioned.headers.get("cache-control"),
            "public, max-age=31536000, immutable",
        )
        decompressed = gzip.decompress(versioned.content).decode("utf-8")
        self.assertIn("fetchHostLogs", decompressed)

        unversioned = asgi_get(
            api.app,
            "/static/app.js",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(unversioned.status_code, 200)
        self.assertEqual(
            unversioned.headers.get("cache-control"),
            "no-cache, must-revalidate",
        )

    def test_sse_safe_gzip_middleware_bypasses_stream_and_event_stream_requests(self) -> None:
        async def dummy_app(scope, receive, send):
            body = b'{"payload":"' + (b"x" * 2048) + b'"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})

        wrapped = api.SSESafeGZipMiddleware(dummy_app, minimum_size=1000)

        for path, extra_headers in [
            ("/api/stream", {"Accept-Encoding": "gzip"}),
            ("/api/events", {"Accept-Encoding": "gzip"}),
            ("/api/stream/events", {"Accept-Encoding": "gzip"}),
            ("/api/other", {"Accept-Encoding": "gzip", "Accept": "text/event-stream"}),
        ]:
            resp = asgi_get(wrapped, path, headers=extra_headers)
            self.assertEqual(resp.status_code, 200)
            self.assertNotEqual(
                resp.headers.get("content-encoding"),
                "gzip",
                f"Expected GZip bypass for path={path}, headers={extra_headers}",
            )

        # Control: non-SSE path > minimum_size IS gzipped
        normal_resp = asgi_get(wrapped, "/api/regular", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(normal_resp.status_code, 200)
        self.assertEqual(normal_resp.headers.get("content-encoding"), "gzip")

    def test_live_api_events_endpoint_does_not_apply_gzip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "sse_gzip.sqlite3"
            orig_db = main.RAID_STATE_DB
            main.RAID_STATE_DB = db_path
            try:
                main.init_state_db()
                main.create_user("sseuser", "password123", email="sse@test.local")
                token = main.create_session("sseuser")

                async def _run():
                    return await asgi_sse_client(
                        api.app,
                        "/api/events",
                        headers={
                            "Accept-Encoding": "gzip",
                            "Accept": "text/event-stream",
                        },
                        cookies={"session_token": token},
                        max_events=1,
                    )

                status, headers, events = asyncio.run(_run())
                self.assertEqual(status, 200)
                self.assertIn("text/event-stream", headers.get("content-type", ""))
                self.assertNotEqual(headers.get("content-encoding"), "gzip")
                self.assertGreaterEqual(len(events), 1)
            finally:
                main.RAID_STATE_DB = orig_db


class PackagingGpuGroupsTests(unittest.TestCase):
    """Item 6: Packaging GPU group memberships (video, render)."""

    def test_postinst_and_install_sh_include_video_and_render_groups(self) -> None:
        postinst_text = POSTINST_PATH.read_text(encoding="utf-8")
        install_text = INSTALL_SH_PATH.read_text(encoding="utf-8")

        expected_group_loop = "docker systemd-journal adm disk video render"
        self.assertIn(expected_group_loop, postinst_text)
        self.assertIn(expected_group_loop, install_text)

    def test_postinst_executes_usermod_for_gpu_groups_in_temp_sysroot(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sysroot = root / "sysroot"
            sysroot.mkdir()
            fake_bin = root / "bin"
            fake_bin.mkdir()
            log_file = root / "usermod.log"

            # Stub system tools so postinst runs hermetically inside VIGIL_SYSROOT
            for tool in ("addgroup", "adduser", "chown", "chmod", "chgrp", "systemctl", "python3"):
                p = fake_bin / tool
                p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                p.chmod(0o755)

            (fake_bin / "id").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (fake_bin / "id").chmod(0o755)
            (fake_bin / "getent").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (fake_bin / "getent").chmod(0o755)
            (fake_bin / "usermod").write_text(
                f'#!/bin/sh\necho "$@" >> "{log_file}"\nexit 0\n',
                encoding="utf-8",
            )
            (fake_bin / "usermod").chmod(0o755)

            env = {
                **os.environ,
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "VIGIL_SYSROOT": str(sysroot),
            }
            proc = subprocess.run(
                ["sh", str(POSTINST_PATH), "configure"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            usermod_calls = log_file.read_text(encoding="utf-8").splitlines()
            for grp in ("docker", "systemd-journal", "adm", "disk", "video", "render"):
                self.assertIn(f"-aG {grp} vigil", usermod_calls)


class FrontendPolishNodeVMTests(unittest.TestCase):
    """Items 7-10: Frontend Node VM polish tests & index.html / app.js assertions."""

    def test_no_systemalerts_leftovers_and_modal_ids_in_index_html(self) -> None:
        app_js = APP_JS.read_text(encoding="utf-8")
        index_html = INDEX_HTML.read_text(encoding="utf-8")

        self.assertNotIn("SystemAlerts", app_js)
        for required_id in (
            "service-logs-modal",
            "smart-modal",
            "firewall-modal",
            "logs-search-input",
        ):
            self.assertIn(f'id="{required_id}"', index_html)

    def test_frontend_polish_in_node_vm(self) -> None:
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {{
      if (force === undefined) {{
        if (set.has(c)) {{ set.delete(c); return false; }}
        set.add(c); return true;
      }}
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
  }};
}}

function makeElement(tag = 'div', id = '') {{
  const listeners = {{}};
  const attrs = {{}};
  const children = [];
  let _innerHTML = '';
  let _textContent = '';
  const el = {{
    tagName: tag.toUpperCase(),
    id,
    value: '',
    checked: false,
    disabled: false,
    style: {{}},
    dataset: {{}},
    classList: makeClassList(
      (id.includes('modal') || id.includes('drawer')) ? ['modal-overlay', 'hidden'] : []
    ),
    children,
    focused: false,
    selected: false,
    focus() {{ el.focused = true; documentObj.activeElement = el; }},
    select() {{ el.selected = true; }},
    setAttribute(k, v) {{ attrs[String(k)] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, String(k)) ? attrs[String(k)] : null; }},
    removeAttribute(k) {{ delete attrs[String(k)]; }},
    appendChild(ch) {{ children.push(ch); ch.parentNode = el; return ch; }},
    replaceChildren(...nodes) {{
      children.length = 0;
      for (const n of nodes) el.appendChild(n);
    }},
    insertBefore(newNode, refNode) {{
      const idx = children.indexOf(refNode);
      if (idx === -1) children.push(newNode);
      else children.splice(idx, 0, newNode);
      newNode.parentNode = el;
      return newNode;
    }},
    remove() {{
      if (el.parentNode && el.parentNode.children) {{
        const i = el.parentNode.children.indexOf(el);
        if (i !== -1) el.parentNode.children.splice(i, 1);
      }}
    }},
    addEventListener(t, fn) {{
      if (!listeners[t]) listeners[t] = [];
      listeners[t].push(fn);
    }},
    closest() {{ return null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    get textContent() {{ return _textContent; }},
    set textContent(v) {{ _textContent = String(v ?? ''); _innerHTML = _textContent; }},
    get innerHTML() {{
      if (_innerHTML) return _innerHTML;
      return children.map(c => c.outerHTML || c.innerHTML || c.textContent || '').join('');
    }},
    set innerHTML(v) {{
      _innerHTML = String(v ?? '');
      if (v === '') children.length = 0;
    }},
  }};
  return el;
}}

const elements = {{}};
const getEl = (id) => {{
  if (!elements[id]) {{
    const tag = id === 'logs-table-body' ? 'tbody' : (id.includes('input') ? 'input' : 'div');
    elements[id] = makeElement(tag, id);
  }}
  return elements[id];
}};

const documentObj = {{
  activeElement: null,
  documentElement: makeElement('html'),
  getElementById: getEl,
  createElement: (tag) => makeElement(tag),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {{}},
}};

const scheduledTimeouts = [];
const fetchCalls = [];
const deferredLogsResolvers = [];
let eventSourceInstances = [];

function FakeEventSource(url) {{
  this.url = url;
  this.listeners = {{}};
  this.close = () => {{ this.closed = true; }};
  this.addEventListener = (t, fn) => {{ this.listeners[t] = fn; }};
  eventSourceInstances.push(this);
}}

const windowObj = {{
  location: {{ protocol: 'http:', host: 'localhost:8000', hash: '#overview', pathname: '/' }},
  EventSource: FakeEventSource,
  addEventListener: () => {{}},
  setTimeout: (fn, ms) => {{
    const id = scheduledTimeouts.length + 1;
    scheduledTimeouts.push({{ id, fn, ms, cleared: false }});
    return id;
  }},
  clearTimeout: (id) => {{
    const entry = scheduledTimeouts.find(t => t.id === id);
    if (entry) entry.cleared = true;
  }},
  setInterval: () => 99,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(100),
  cancelAnimationFrame: () => {{}},
}};

const ctx = vm.createContext({{
  document: documentObj,
  window: windowObj,
  EventSource: FakeEventSource,
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: {{ log: () => {{}}, warn: () => {{}}, error: () => {{}}, debug: () => {{}} }},
  setTimeout: windowObj.setTimeout,
  clearTimeout: windowObj.clearTimeout,
  setInterval: windowObj.setInterval,
  clearInterval: windowObj.clearInterval,
  requestAnimationFrame: windowObj.requestAnimationFrame,
  cancelAnimationFrame: windowObj.cancelAnimationFrame,
  TextDecoder,
  TextEncoder,
  Headers,
  URLSearchParams,
  fetch: (url, opts) => {{
    const u = String(url);
    fetchCalls.push(u);
    if (u.startsWith('/api/logs?')) {{
      return new Promise((resolve) => {{
        deferredLogsResolvers.push({{ url: u, resolve }});
      }});
    }}
    return Promise.resolve({{
      ok: true,
      status: 200,
      json: async () => ({{}}),
    }});
  }},
}});

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
vm.runInContext(appJs, ctx);

(async () => {{
  // 1) Out-of-order fetchHostLogs response is discarded
  vm.runInContext('isAuthenticated = true; hostLogFilters.source = "all"; hostLogFilters.unit = "";', ctx);
  const p1 = ctx.fetchHostLogs();

  vm.runInContext('hostLogFilters.source = "unit"; hostLogFilters.unit = "nginx.service";', ctx);
  const p2 = ctx.fetchHostLogs();

  assert.strictEqual(deferredLogsResolvers.length, 2, 'Expected 2 pending /api/logs requests');

  // Resolve request #2 FIRST
  deferredLogsResolvers[1].resolve({{
    ok: true,
    status: 200,
    json: async () => ({{
      entries: [{{ cursor: 'c2', timestamp: '2026-12-10T10:00:02Z', ts: 2, source: 'journald', unit: 'nginx.service', severity: 'info', pid: 22, message: 'fresh-nginx-msg' }}],
      summary: {{ total: 1, matched_total: 1, emerg: 0, alert: 0, crit: 0, err: 0, warn: 0 }},
      source_meta: {{ active_source: 'unit', unreadable_count: 0 }},
    }}),
  }});
  await p2;

  // Now resolve stale request #1 AFTER request #2
  deferredLogsResolvers[0].resolve({{
    ok: true,
    status: 200,
    json: async () => ({{
      entries: [{{ cursor: 'c1', timestamp: '2026-12-10T10:00:01Z', ts: 1, source: 'journald', unit: 'sshd.service', severity: 'err', pid: 11, message: 'stale-sshd-msg' }}],
      summary: {{ total: 1, matched_total: 1, emerg: 0, alert: 0, crit: 0, err: 1, warn: 0 }},
      source_meta: {{ active_source: 'all', unreadable_count: 0 }},
    }}),
  }});
  const res1 = await p1;
  assert.strictEqual(res1, null, 'Expected stale fetchHostLogs request #1 to return null');

  const tbodyHtml = getEl('logs-table-body').innerHTML;
  assert.ok(tbodyHtml.includes('fresh-nginx-msg'), 'Expected request #2 rows to remain rendered');
  assert.ok(!tbodyHtml.includes('stale-sshd-msg'), 'Stale request #1 must not overwrite request #2 rows');
  const cachedMsg = vm.runInContext('cachedHostLogsData?.entries?.[0]?.message', ctx);
  assert.strictEqual(cachedMsg, 'fresh-nginx-msg');

  // 2) onAuthenticatedSuccess with EventSource: no duplicate polling + staggered warmups
  let startPollingCount = 0;
  let stopPollingCount = 0;
  let initSseCount = 0;
  vm.runInContext(`
    const _origStartPolling = startPolling;
    const _origStopPolling = stopPolling;
    const _origInitSSE = initSSEStream;
  `, ctx);
  ctx.startPolling = () => {{ startPollingCount += 1; }};
  ctx.stopPolling = () => {{ stopPollingCount += 1; }};
  ctx.initSSEStream = () => {{ initSseCount += 1; }};

  fetchCalls.length = 0;
  scheduledTimeouts.length = 0;
  ctx.onAuthenticatedSuccess('admin', {{ can_migrate: false }});

  assert.strictEqual(initSseCount, 1, 'Expected initSSEStream to be called once');
  assert.strictEqual(stopPollingCount, 1, 'Expected stopPolling to be called');
  assert.strictEqual(startPollingCount, 0, 'startPolling must NOT be called when EventSource is available');

  // Warmup endpoints (users, groups, probes, security, smart, packages, docker updates) must NOT all fire synchronously
  const warmupEndpoints = [
    '/api/notifications/config',
    '/api/docker/updates/config',
    '/api/docker/registries',
    '/api/system/thermals',
    '/api/users',
    '/api/groups',
    '/api/probes',
    '/api/security/network',
    '/api/storage/smart',
    '/api/packages/updates',
    '/api/packages/installed',
  ];
  const syncWarmupsFired = warmupEndpoints.filter(ep => fetchCalls.some(u => u.includes(ep)));
  assert.strictEqual(
    syncWarmupsFired.length,
    0,
    'Expected background warmups to be staggered via timer, not fired synchronously: ' + JSON.stringify(syncWarmupsFired)
  );
  const warmupTimer = scheduledTimeouts.find(t => !t.cleared && t.ms === 400);
  assert.ok(warmupTimer, 'Expected staggered background warmup timer (400ms)');

  // Execute first warmup batch and verify only BATCH_SIZE (2) tasks fire, not all 11+
  await warmupTimer.fn();
  const afterFirstBatch = warmupEndpoints.filter(ep => fetchCalls.some(u => u.includes(ep)));
  assert.ok(afterFirstBatch.length > 0 && afterFirstBatch.length <= 2, 'Expected batched warmup <= 2 per batch, got: ' + JSON.stringify(afterFirstBatch));

  // 3) handleGlobalKeydown: Escape closes newly wired modals & '/' focuses logs search unless inside INPUT
  for (const modalId of ['service-logs-modal', 'smart-modal', 'firewall-modal']) {{
    const modalEl = getEl(modalId);
    modalEl.classList.remove('hidden');
    ctx.handleGlobalKeydown({{ key: 'Escape' }});
    assert.ok(modalEl.classList.contains('hidden'), `Expected Escape to close #${{modalId}}`);
  }}

  vm.runInContext('isAuthenticated = true; currentViewTab = "logs";', ctx);
  const logsSearch = getEl('logs-search-input');
  logsSearch.focused = false;
  let prevented = false;
  ctx.handleGlobalKeydown({{
    key: '/',
    target: {{ tagName: 'BODY' }},
    preventDefault: () => {{ prevented = true; }},
  }});
  assert.ok(logsSearch.focused, "Expected '/' on logs tab to focus #logs-search-input");
  assert.ok(prevented, "Expected '/' shortcut to call preventDefault()");

  logsSearch.focused = false;
  ctx.handleGlobalKeydown({{
    key: '/',
    target: {{ tagName: 'INPUT' }},
    preventDefault: () => {{}},
  }});
  assert.ok(!logsSearch.focused, "Expected '/' inside an INPUT to be ignored");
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
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Frontend Polish Node VM test failed.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
