"""Cross-tier QA test suite for the Centralized Host Log Explorer.

Covers:
1. Backend Engine (`main.py`):
   - `list_host_log_sources()` with mocked `journalctl` / `get_system_services()` and temp `_VAR_LOG_ROOT`
   - `query_host_logs()` with journalctl JSON (string & UTF-8 byte-array `MESSAGE`), ISO-8601 & RFC 3164
     `/var/log` files, merged chronological sorting, severity filtering, search `q`, `limit`, `summary`,
     and `permission_hint` presence ONLY when empty + unreadable sources + no active filters.
2. Security & Negative Cases (`main.py` & `api.py`):
   - Path traversal (`../etc/passwd`), symlink escape outside `_VAR_LOG_ROOT`, compressed/binary files
     (`.gz`, `.xz`, `.zst`, `wtmp`, `btmp`, `lastlog`, NUL bytes), invalid systemd units (`nginx;id`),
     invalid `limit` / `source` / `severity` / `since`, unauthenticated `401` on `/api/logs/sources`
     and `/api/logs`, and HTTP `400` on invalid query params.
3. SSE Multiplexer (`api.py`):
   - `POST /api/stream/subscribe` with `view="logs"` and `log_source`/`log_unit`/`log_file`/`log_severity`/
     `log_since`/`log_q`/`log_limit`
   - `_build_module_update("logs")` (both success and `ValueError` handling) and `live_sse_views_worker()`
     emitting `module="logs"` with `logs_data`.
4. Frontend Node VM (`static/app.js` + `static/index.html`):
   - DOM ID contracts (`#view-logs`, `#nav-tab-logs`, `#refresh-host-logs-btn`, `#btn-logs-pause`, etc.)
   - `switchViewTab("logs")` and `#logs` / `#log-explorer` hash routing
   - `renderHostLogs` keyed reconciliation (DOM node identity preserved across updates) & XSS escaping
     (`<script>alert(1)</script>` escaped while `<mark class="log-highlight">` highlights search query)
   - `toggleLogsLivePause`, `.log-unit-chip` click filtering, and `openHostLogExplorerForUnit`.
"""

import asyncio
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_get, asgi_post


REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "static"
INDEX_HTML = STATIC_DIR / "index.html"
APP_JS = STATIC_DIR / "app.js"


class _HtmlIdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict] = {}
        self.duplicate_ids: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        el_id = attr_dict.get("id")
        if el_id:
            if el_id in self.by_id:
                self.duplicate_ids.append(el_id)
            self.by_id[el_id] = {"tag": tag, "attrs": attr_dict}


class HostLogExplorerBackendTests(unittest.TestCase):
    """Backend engine tests for list_host_log_sources() and query_host_logs()."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name)
        self.var_log_dir = self.base_path / "var_log"
        self.var_log_dir.mkdir(parents=True)
        self.outside_dir = self.base_path / "outside"
        self.outside_dir.mkdir(parents=True)
        self._orig_var_log_root = main._VAR_LOG_ROOT
        main._VAR_LOG_ROOT = self.var_log_dir

    def tearDown(self) -> None:
        main._VAR_LOG_ROOT = self._orig_var_log_root
        self.temp_dir.cleanup()

    def test_list_host_log_sources_filters_excluded_and_discovers_units_and_files(self) -> None:
        # Valid readable text logs (nested & top-level)
        (self.var_log_dir / "syslog").write_text("2026-12-09T10:00:00Z host app: hello\n", encoding="utf-8")
        nginx_dir = self.var_log_dir / "nginx"
        nginx_dir.mkdir()
        (nginx_dir / "error.log").write_text("2026-12-09T10:01:00Z [error] upstream failed\n", encoding="utf-8")

        # Excluded compressed / binary / accounting files
        (self.var_log_dir / "syslog.1.gz").write_bytes(b"\x1f\x8b\x08\x00fakegz")
        (self.var_log_dir / "kern.log.xz").write_bytes(b"\xfd7zXZ\x00")
        (self.var_log_dir / "boot.log.zst").write_bytes(b"(\xb5/\xfdfake")
        (self.var_log_dir / "wtmp").write_bytes(b"binary-wtmp-data")
        (self.var_log_dir / "btmp").write_bytes(b"binary-btmp-data")
        (self.var_log_dir / "lastlog").write_bytes(b"binary-lastlog-data")
        (self.var_log_dir / "nul_binary.log").write_bytes(b"prefix\x00suffix")

        # Symlink escaping _VAR_LOG_ROOT must NOT be listed
        secret_outside = self.outside_dir / "secret.log"
        secret_outside.write_text("secret outside var log\n", encoding="utf-8")
        (self.var_log_dir / "escape.log").symlink_to(secret_outside)

        fake_journalctl = subprocess.CompletedProcess(
            args=["journalctl", "--no-pager", "-F", "_SYSTEMD_UNIT"],
            returncode=0,
            stdout="nginx.service\nvigil.service\nbad;unit\n",
            stderr="",
        )
        fake_services = {
            "systemctl_available": True,
            "services": [{"unit": "postgresql.service"}, {"unit": "vigil.service"}],
        }

        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=fake_journalctl),
            patch.object(main, "get_system_services", return_value=fake_services),
        ):
            sources = main.list_host_log_sources()

        self.assertEqual(sources["sources"], ["all", "journald", "kernel", "unit", "file"])
        self.assertTrue(sources["journald"]["available"])
        self.assertTrue(sources["journald"]["readable"])
        self.assertIsNone(sources["journald"]["error"])
        self.assertEqual(sources["units"], ["nginx.service", "postgresql.service", "vigil.service"])
        file_names = [f["name"] for f in sources["files"]]
        self.assertEqual(file_names, ["nginx/error.log", "syslog"])
        self.assertEqual(sources["unreadable_count"], 0)

    def test_list_host_log_sources_records_journald_permission_denied(self) -> None:
        fake_journalctl = subprocess.CompletedProcess(
            args=["journalctl"],
            returncode=0,
            stdout="",
            stderr="Hint: You are currently not seeing messages from other users and the system.\nInsufficient permissions to access system journal.\n",
        )
        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=fake_journalctl),
            patch.object(main, "get_system_services", return_value={"systemctl_available": False, "services": []}),
        ):
            sources = main.list_host_log_sources()

        self.assertTrue(sources["journald"]["available"])
        self.assertFalse(sources["journald"]["readable"])
        self.assertIn("Insufficient permissions", sources["journald"]["error"])
        self.assertEqual(sources["unreadable_count"], 1)
        self.assertEqual(sources["unreadable_sources"][0]["source"], "journald")

    def test_query_host_logs_merges_journald_string_and_bytes_with_iso_and_rfc3164_files(self) -> None:
        iso_file = self.var_log_dir / "app.log"
        iso_file.write_text(
            "2026-12-09T12:00:02Z app01 worker[42]: ERROR connection refused to db\n",
            encoding="utf-8",
        )
        rfc_file = self.var_log_dir / "auth.log"
        rfc_file.write_text(
            "Dec  9 12:00:04 app01 sshd[900]: Failed password for invalid user admin\n",
            encoding="utf-8",
        )
        # Set mtime to Dec 9 2026 UTC so RFC 3164 resolves year 2026 deterministically
        dec_2026_ts = 1796817610.0  # 2026-12-09T12:00:10Z
        os.utime(iso_file, (dec_2026_ts, dec_2026_ts))
        os.utime(rfc_file, (dec_2026_ts, dec_2026_ts))

        # Journald JSON lines: one string MESSAGE (ts 12:00:01Z), one byte-array MESSAGE [72, 105] -> "Hi" (ts 12:00:03Z)
        j_line_1 = json.dumps({
            "__REALTIME_TIMESTAMP": "1796817601000000",  # 2026-12-09T12:00:01Z
            "PRIORITY": "4",
            "_SYSTEMD_UNIT": "nginx.service",
            "_PID": "111",
            "__CURSOR": "s=cur1",
            "MESSAGE": "upstream timeout warning",
        })
        j_line_2 = json.dumps({
            "__REALTIME_TIMESTAMP": "1796817603000000",  # 2026-12-09T12:00:03Z
            "PRIORITY": "6",
            "_SYSTEMD_UNIT": "vigil.service",
            "_PID": "222",
            "__CURSOR": "s=cur2",
            "MESSAGE": [72, 105],
        })
        fake_journal = subprocess.CompletedProcess(
            args=["journalctl"],
            returncode=0,
            stdout=f"{j_line_1}\n{j_line_2}\n",
            stderr="",
        )

        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=fake_journal),
        ):
            res = main.query_host_logs(source="all", since="all", limit=50)

        self.assertNotIn("permission_hint", res)
        entries = res["entries"]
        self.assertEqual(len(entries), 4)
        # Merged chronological order (oldest -> newest)
        timestamps = [e["ts"] for e in entries]
        self.assertEqual(timestamps, sorted(timestamps))
        self.assertEqual(entries[0]["message"], "upstream timeout warning")
        self.assertEqual(entries[0]["severity"], "warn")
        self.assertEqual(entries[1]["source"], "file")
        self.assertEqual(entries[1]["file"], "app.log")
        self.assertEqual(entries[1]["severity"], "err")
        self.assertEqual(entries[2]["message"], "Hi")
        self.assertEqual(entries[2]["unit"], "vigil.service")
        self.assertEqual(entries[3]["file"], "auth.log")
        self.assertEqual(entries[3]["unit"], "sshd")
        self.assertEqual(entries[3]["pid"], 900)
        self.assertEqual(entries[3]["severity"], "err")

        self.assertEqual(res["summary"]["total"], 4)
        self.assertEqual(res["summary"]["matched_total"], 4)
        self.assertFalse(res["summary"]["truncated"])
        self.assertEqual(res["summary"]["err"], 2)
        self.assertEqual(res["summary"]["warn"], 1)
        self.assertEqual(res["summary"]["info"], 1)

        # Severity filtering (err includes priority <= 3), search q, and limit
        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=fake_journal),
        ):
            err_res = main.query_host_logs(source="all", severity="err", since="all", limit=1)
        self.assertEqual(err_res["summary"]["matched_total"], 2)
        self.assertEqual(err_res["summary"]["total"], 1)
        self.assertTrue(err_res["summary"]["truncated"])
        self.assertEqual(err_res["entries"][0]["unit"], "sshd")

        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=fake_journal),
        ):
            q_res = main.query_host_logs(source="all", since="all", q="Hi", limit=50)
        self.assertEqual(len(q_res["entries"]), 1)
        self.assertEqual(q_res["entries"][0]["message"], "Hi")

    def test_permission_hint_only_shown_when_empty_unreadable_and_no_active_filters(self) -> None:
        denied_journal = subprocess.CompletedProcess(
            args=["journalctl"],
            returncode=1,
            stdout="",
            stderr="Insufficient permissions to access system journal.",
        )

        # Case 1: Empty + unreadable journald + no active filters -> permission_hint present
        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=denied_journal),
        ):
            res_hint = main.query_host_logs(source="all", since="all")
        self.assertEqual(res_hint["entries"], [])
        self.assertGreater(res_hint["source_meta"]["unreadable_count"], 0)
        self.assertIn("permission_hint", res_hint)
        self.assertIn("systemd-journal", res_hint["permission_hint"])

        # Case 2: Empty + unreadable + active filter (q or unit or severity) -> NO permission_hint
        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=denied_journal),
        ):
            res_filtered_q = main.query_host_logs(source="all", since="all", q="missing-needle")
            res_filtered_sev = main.query_host_logs(source="all", since="all", severity="err")
            res_filtered_unit = main.query_host_logs(source="unit", unit="nginx.service", since="all")
        self.assertNotIn("permission_hint", res_filtered_q)
        self.assertNotIn("permission_hint", res_filtered_sev)
        self.assertNotIn("permission_hint", res_filtered_unit)

        # Case 3: Non-empty entries (from /var/log) + unreadable journald + no active filters -> NO permission_hint
        (self.var_log_dir / "syslog").write_text(
            "2026-12-09T12:00:00Z host app: entry present\n", encoding="utf-8"
        )
        with (
            patch.object(main.shutil, "which", return_value="/usr/bin/journalctl"),
            patch.object(main.subprocess, "run", return_value=denied_journal),
        ):
            res_nonempty = main.query_host_logs(source="all", since="all")
        self.assertEqual(len(res_nonempty["entries"]), 1)
        self.assertGreater(res_nonempty["source_meta"]["unreadable_count"], 0)
        self.assertNotIn("permission_hint", res_nonempty)


class HostLogExplorerSecurityAndApiTests(unittest.TestCase):
    """Security validation and HTTP API contract tests for /api/logs*."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name)
        self.db_path = self.base_path / "test_logs_api.sqlite3"
        self.var_log_dir = self.base_path / "var_log"
        self.var_log_dir.mkdir(parents=True)
        self.outside_dir = self.base_path / "outside"
        self.outside_dir.mkdir(parents=True)

        self._orig_db = main.RAID_STATE_DB
        self._orig_var_log_root = main._VAR_LOG_ROOT
        main.RAID_STATE_DB = self.db_path
        main._VAR_LOG_ROOT = self.var_log_dir
        main.init_state_db()
        main.create_user("loguser", "password123", email="logs@test.local")
        self.token = main.create_session("loguser")
        self.auth_cookies = {"session_token": self.token}

    def tearDown(self) -> None:
        main.RAID_STATE_DB = self._orig_db
        main._VAR_LOG_ROOT = self._orig_var_log_root
        self.temp_dir.cleanup()

    def test_unauthenticated_requests_return_401(self) -> None:
        r_sources = asgi_get(api.app, "/api/logs/sources")
        r_logs = asgi_get(api.app, "/api/logs")
        self.assertEqual(r_sources.status_code, 401)
        self.assertEqual(r_logs.status_code, 401)

    def test_file_security_blocks_traversal_symlink_escape_and_binary_files(self) -> None:
        secret_file = self.outside_dir / "passwd"
        secret_file.write_text("root:x:0:0:root:/root:/bin/bash\n", encoding="utf-8")
        (self.var_log_dir / "escape_link").symlink_to(secret_file)
        (self.var_log_dir / "archive.gz").write_bytes(b"gzip")
        (self.var_log_dir / "archive.xz").write_bytes(b"xz")
        (self.var_log_dir / "archive.zst").write_bytes(b"zst")
        (self.var_log_dir / "wtmp").write_bytes(b"wtmp")
        (self.var_log_dir / "btmp").write_bytes(b"btmp")
        (self.var_log_dir / "lastlog").write_bytes(b"lastlog")
        (self.var_log_dir / "nul.log").write_bytes(b"hello\x00world")

        bad_files = [
            "../etc/passwd",
            "../../outside/passwd",
            "/etc/passwd",
            "escape_link",
            "archive.gz",
            "archive.xz",
            "archive.zst",
            "wtmp",
            "btmp",
            "lastlog",
            "nul.log",
            "a\\b.log",
        ]
        for fname in bad_files:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for file_name={fname!r}"):
                main.query_host_logs(source="file", file_name=fname)

            resp = asgi_get(
                api.app,
                f"/api/logs?source=file&file_name={fname}",
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp.status_code, 400, msg=f"Expected 400 for file_name={fname!r}, got {resp.status_code}")

    def test_invalid_unit_source_severity_since_and_limit_return_400(self) -> None:
        bad_queries = [
            "source=unit&unit=nginx;id",
            "source=unit&unit=$(whoami)",
            "source=unit",  # missing unit
            "source=file",  # missing file_name
            "source=bogus",
            "severity=fatal_unknown",
            "since=not_a_duration",
            "limit=0",
            "limit=-5",
        ]
        for qs in bad_queries:
            resp = asgi_get(api.app, f"/api/logs?{qs}", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 400, msg=f"Expected 400 for query {qs!r}, got {resp.status_code}")

        non_int_limit = asgi_get(api.app, "/api/logs?limit=abc", cookies=self.auth_cookies)
        self.assertEqual(non_int_limit.status_code, 422)

        with self.assertRaises(ValueError):
            main.query_host_logs(unit="nginx;id")
        with self.assertRaises(ValueError):
            main.query_host_logs(limit=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            main.query_host_logs(source="invalid")
        with self.assertRaises(ValueError):
            main.query_host_logs(severity="invalid")

    def test_authenticated_api_logs_and_sources_happy_path(self) -> None:
        (self.var_log_dir / "syslog").write_text(
            "2026-12-09T12:00:00Z host app[10]: WARN disk latency high\n",
            encoding="utf-8",
        )
        with (
            patch.object(main.shutil, "which", return_value=None),
            patch.object(main, "get_system_services", return_value={"systemctl_available": False, "services": []}),
        ):
            src_resp = asgi_get(api.app, "/api/logs/sources", cookies=self.auth_cookies)
            log_resp = asgi_get(
                api.app,
                "/api/logs?source=file&file_name=syslog&since=all&q=latency",
                cookies=self.auth_cookies,
            )

        self.assertEqual(src_resp.status_code, 200)
        src_data = src_resp.json()
        self.assertEqual([f["name"] for f in src_data["files"]], ["syslog"])

        self.assertEqual(log_resp.status_code, 200)
        log_data = log_resp.json()
        self.assertEqual(len(log_data["entries"]), 1)
        self.assertEqual(log_data["entries"][0]["severity"], "warn")
        self.assertIn("latency", log_data["entries"][0]["message"])


class HostLogExplorerSSEMultiplexerTests(unittest.TestCase):
    """SSE multiplexer & live_sse_views_worker tests for module='logs'."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_logs_sse.sqlite3"
        self._orig_db = main.RAID_STATE_DB
        main.RAID_STATE_DB = self.db_path
        main.init_state_db()
        main.create_user("sseuser", "password123", email="sse@test.local")
        self.token = main.create_session("sseuser")
        self.auth_cookies = {"session_token": self.token}
        api._sse_subscriptions.clear()
        api._last_sse_module_hashes.clear()

    def tearDown(self) -> None:
        api._sse_subscriptions.clear()
        api._last_sse_module_hashes.clear()
        main.RAID_STATE_DB = self._orig_db
        self.temp_dir.cleanup()

    def test_stream_subscribe_and_build_module_update_for_logs(self) -> None:
        fake_logs_payload = {
            "entries": [{"timestamp": "2026-12-09T12:00:00Z", "ts": 1796817600.0, "message": "sse log ok", "severity": "info"}],
            "summary": {"total": 1, "matched_total": 1, "truncated": False, "emerg": 0, "alert": 0, "crit": 0, "err": 0, "warn": 0, "notice": 0, "info": 1, "debug": 0},
            "filters": {"source": "file", "unit": "", "file_name": "syslog", "severity": "warn", "since": "6h", "q": "ok", "limit": 50},
            "source_meta": {"active_source": "file", "unreadable_sources": [], "unreadable_count": 0},
        }

        q = api.sse_manager.subscribe()
        try:
            with patch.object(main, "query_host_logs", return_value=fake_logs_payload) as mock_q:
                resp = asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={
                        "client_id": "logs-mux-1",
                        "view": "logs",
                        "log_source": "file",
                        "log_unit": "",
                        "log_file": "syslog",
                        "log_severity": "warn",
                        "log_since": "6h",
                        "log_q": "ok",
                        "log_limit": 50,
                    },
                    cookies=self.auth_cookies,
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["view"], "logs")
            self.assertEqual(body["module"], "logs")
            mock_q.assert_called_once_with(
                source="file",
                unit="",
                file_name="syslog",
                severity="warn",
                since="6h",
                q="ok",
                limit=50,
            )

            self.assertFalse(q.empty())
            evt_name, evt_payload = q.get_nowait()
            self.assertEqual(evt_name, "module_update")
            self.assertEqual(evt_payload["module"], "logs")
            self.assertEqual(evt_payload["logs_data"], fake_logs_payload)

            updated_logs_payload = {
                "entries": [
                    *fake_logs_payload["entries"],
                    {"timestamp": "2026-12-09T12:00:05Z", "ts": 1796817605.0, "message": "new sse line", "severity": "warn"},
                ],
                "summary": {"total": 2, "matched_total": 2, "truncated": False, "emerg": 0, "alert": 0, "crit": 0, "err": 0, "warn": 1, "notice": 0, "info": 1, "debug": 0},
                "filters": fake_logs_payload["filters"],
                "source_meta": fake_logs_payload["source_meta"],
            }

            # _build_module_update("logs") handles ValueError cleanly without crashing worker
            async def _test_error_and_worker() -> None:
                with patch.object(main, "query_host_logs", side_effect=ValueError("invalid unit")):
                    err_mod = await api._build_module_update("logs")
                self.assertEqual(err_mod["module"], "logs")
                self.assertEqual(err_mod["logs_data"]["entries"], [])
                self.assertEqual(err_mod["logs_data"]["error"], "invalid unit")

                api.reset_telemetry_stream_interval()
                api.set_telemetry_stream_interval(1.0)
                sleep_calls: list[float] = []

                async def fake_sleep(delay: float) -> None:
                    sleep_calls.append(delay)
                    if len(sleep_calls) >= 7:  # 6 * 0.5s = 3.0s triggers host_logs twice (at 1.5s and 3.0s)
                        raise asyncio.CancelledError

                with (
                    patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                    patch.object(main, "query_host_logs", side_effect=[fake_logs_payload, updated_logs_payload]),
                    patch("asyncio.sleep", side_effect=fake_sleep),
                ):
                    await api.live_sse_views_worker()

            asyncio.run(_test_error_and_worker())
            # First worker poll (same hash as subscribe broadcast) is deduped; second poll emits updated_logs_payload
            self.assertFalse(q.empty())
            worker_evt, worker_payload = q.get_nowait()
            self.assertEqual(worker_evt, "module_update")
            self.assertEqual(worker_payload["module"], "logs")
            self.assertEqual(worker_payload["logs_data"], updated_logs_payload)
            self.assertTrue(q.empty())
        finally:
            api.sse_manager.unsubscribe(q)
            api.reset_telemetry_stream_interval()


class HostLogExplorerFrontendNodeVMTests(unittest.TestCase):
    """Frontend HTML contract and Node VM behavior tests for #view-logs."""

    def test_html_dom_contracts_and_no_duplicate_ids(self) -> None:
        html_text = INDEX_HTML.read_text(encoding="utf-8")
        parser = _HtmlIdParser()
        parser.feed(html_text)
        self.assertEqual(parser.duplicate_ids, [], f"Duplicate HTML IDs found: {parser.duplicate_ids}")

        required_ids = [
            "nav-tab-logs",
            "nav-tab-logs-badge",
            "view-logs",
            "logs-live-pill",
            "logs-live-pill-text",
            "btn-logs-pause",
            "refresh-host-logs-btn",
            "logs-total-count",
            "logs-crit-count",
            "logs-err-count",
            "logs-warn-count",
            "logs-active-source-label",
            "logs-permission-banner",
            "logs-permission-hint",
            "logs-search-input",
            "logs-source-select",
            "logs-unit-select",
            "logs-file-select",
            "logs-severity-select",
            "logs-since-select",
            "logs-limit-select",
            "btn-logs-autoscroll",
            "btn-logs-clear-filters",
            "btn-logs-copy",
            "btn-logs-download",
            "logs-console-viewport",
            "logs-explorer-table",
            "logs-table-body",
        ]
        for req_id in required_ids:
            self.assertIn(req_id, parser.by_id, f"Missing required DOM ID #{req_id}")

    def test_node_vm_log_explorer_routing_keyed_rendering_xss_pause_and_unit_chips(self) -> None:
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function decodeAttr(s) {{
  return s.replace(/&quot;/g, '"').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>');
}}
function parseAttrs(attrStr) {{
  const map = new Map();
  const re = /([a-zA-Z0-9_:-]+)(?:\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+)))?/g;
  let m;
  while ((m = re.exec(attrStr)) !== null) {{
    const name = m[1].toLowerCase();
    const val = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] !== undefined ? m[4] : ''));
    map.set(name, decodeAttr(val));
  }}
  return map;
}}
function makeTextNode(val) {{
  return {{
    nodeType: 3,
    nodeValue: String(val),
    parentElement: null,
    get textContent() {{ return this.nodeValue; }},
    set textContent(v) {{ this.nodeValue = String(v); }},
  }};
}}
function makeElement(tagName, id = '') {{
  const attrMap = new Map();
  if (id) attrMap.set('id', id);
  const childNodes = [];
  const listeners = {{}};
  const classes = new Set();
  function syncClassFromAttr() {{
    classes.clear();
    (attrMap.get('class') || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
  }}
  function syncAttrFromClass() {{
    const joined = Array.from(classes).join(' ');
    if (joined) attrMap.set('class', joined);
    else attrMap.delete('class');
  }}
  function serializeChildren() {{
    return childNodes.map(n => {{
      if (n.nodeType === 3) return n.nodeValue;
      const attrs = Array.from(n._attrMap.entries()).map(([k, v]) => ` ${{k}}="${{v}}"`).join('');
      return `<${{n.tagName.toLowerCase()}}${{attrs}}>${{n.innerHTML}}</${{n.tagName.toLowerCase()}}>`;
    }}).join('');
  }}
  function matchesSelector(node, sel) {{
    if (!node || node.nodeType !== 1) return false;
    if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
    return node.tagName.toLowerCase() === sel.toLowerCase();
  }}
  const el = {{
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    _attrMap: attrMap,
    style: {{}},
    dataset: {{}},
    value: '',
    options: [],
    scrollTop: 0,
    scrollHeight: 500,
    parentElement: null,
    get attributes() {{
      return Array.from(attrMap.entries()).map(([name, value]) => ({{ name, value }}));
    }},
    get id() {{ return attrMap.get('id') || ''; }},
    set id(v) {{ attrMap.set('id', String(v)); }},
    get childNodes() {{ return childNodes; }},
    get children() {{ return childNodes.filter(n => n.nodeType === 1); }},
    appendChild(node) {{
      if (node.parentElement) node.parentElement.removeChild(node);
      childNodes.push(node);
      node.parentElement = el;
      return node;
    }},
    insertBefore(node, refNode) {{
      if (node.parentElement) node.parentElement.removeChild(node);
      if (!refNode) {{
        childNodes.push(node);
      }} else {{
        const idx = childNodes.indexOf(refNode);
        if (idx === -1) childNodes.push(node);
        else childNodes.splice(idx, 0, node);
      }}
      node.parentElement = el;
      return node;
    }},
    removeChild(node) {{
      const i = childNodes.indexOf(node);
      if (i !== -1) childNodes.splice(i, 1);
      node.parentElement = null;
      return node;
    }},
    cloneNode(deep) {{
      const copy = makeElement(el.tagName);
      for (const [k, v] of attrMap.entries()) copy.setAttribute(k, v);
      if (deep) copy.innerHTML = el.innerHTML;
      return copy;
    }},
    contains(other) {{
      let cur = other;
      while (cur) {{
        if (cur === el) return true;
        cur = cur.parentElement;
      }}
      return false;
    }},
    closest(sel) {{
      let cur = el;
      while (cur) {{
        if (matchesSelector(cur, sel)) return cur;
        cur = cur.parentElement;
      }}
      return null;
    }},
    hasAttribute(name) {{ return attrMap.has(String(name).toLowerCase()); }},
    getAttribute(name) {{ const k = String(name).toLowerCase(); return attrMap.has(k) ? attrMap.get(k) : null; }},
    setAttribute(name, val) {{
      const k = String(name).toLowerCase();
      attrMap.set(k, String(val));
      if (k === 'class') syncClassFromAttr();
    }},
    removeAttribute(name) {{
      const k = String(name).toLowerCase();
      attrMap.delete(k);
      if (k === 'class') classes.clear();
    }},
    classList: {{
      add: (...cls) => {{ cls.forEach(c => classes.add(c)); syncAttrFromClass(); }},
      remove: (...cls) => {{ cls.forEach(c => classes.delete(c)); syncAttrFromClass(); }},
      contains: (c) => classes.has(c),
      toggle: (c, force) => {{
        const res = force === undefined ? (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true)) : (force ? (classes.add(c), true) : (classes.delete(c), false));
        syncAttrFromClass();
        return res;
      }},
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(val) {{
      classes.clear();
      (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
      syncAttrFromClass();
    }},
    get textContent() {{ return childNodes.map(n => n.textContent).join(''); }},
    set textContent(val) {{
      childNodes.length = 0;
      if (val !== '') {{
        const t = makeTextNode(val);
        t.parentElement = el;
        childNodes.push(t);
      }}
    }},
    get innerHTML() {{ return serializeChildren(); }},
    set innerHTML(html) {{
      childNodes.length = 0;
      const str = String(html || '');
      const stack = [el];
      const tokenRe = /<\\/?([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
      const voidTags = new Set(['br', 'hr', 'img', 'input', 'meta', 'link']);
      let m;
      while ((m = tokenRe.exec(str)) !== null) {{
        const parent = stack[stack.length - 1];
        if (m[3] !== undefined) {{
          if (m[3].trim() === '' && parent === el) continue;
          parent.appendChild(makeTextNode(m[3]));
        }} else {{
          const full = m[0];
          const tag = m[1].toLowerCase();
          if (full.startsWith('</')) {{
            for (let s = stack.length - 1; s >= 1; s--) {{
              if (stack[s].tagName.toLowerCase() === tag) {{ stack.length = s; break; }}
            }}
          }} else {{
            const child = makeElement(tag);
            for (const [k, v] of parseAttrs(m[2] || '').entries()) child.setAttribute(k, v);
            parent.appendChild(child);
            if (!full.endsWith('/>') && !voidTags.has(tag)) stack.push(child);
          }}
        }}
      }}
    }},
    addEventListener(evt, fn) {{ (listeners[evt] = listeners[evt] || []).push(fn); }},
    dispatchEvent(evtObj) {{
      for (const fn of (listeners[evtObj.type] || [])) fn(evtObj);
    }},
    querySelector(sel) {{
      const list = el.querySelectorAll(sel);
      return list.length > 0 ? list[0] : null;
    }},
    querySelectorAll(sel) {{
      const parts = String(sel).split(',').map(s => s.trim()).filter(Boolean);
      const out = [];
      const walk = (n) => {{
        for (const ch of n.children) {{
          for (const p of parts) {{
            if (matchesSelector(ch, p)) {{ out.push(ch); break; }}
          }}
          walk(ch);
        }}
      }};
      walk(el);
      return out;
    }},
  }};
  return el;
}}

const elements = {{}};
const getEl = (id) => {{
  if (!elements[id]) {{
    const tag = id === 'logs-table-body' ? 'tbody' : (id.endsWith('-select') ? 'select' : 'div');
    elements[id] = makeElement(tag, id);
  }}
  return elements[id];
}};

const fetchCalls = [];
const windowLocation = {{ protocol: 'http:', host: 'localhost:8000', hash: '#log-explorer', pathname: '/' }};

const ctx = vm.createContext({{
  document: {{
    documentElement: makeElement('html'),
    getElementById: getEl,
    createElement: (tag) => makeElement(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    location: windowLocation,
    addEventListener: () => {{}},
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{
    replaceState: (_s, _t, url) => {{
      if (typeof url === 'string' && url.startsWith('#')) windowLocation.hash = url;
    }},
  }},
  console,
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(100),
  cancelAnimationFrame: () => {{}},
  TextDecoder,
  TextEncoder,
  Headers,
  URLSearchParams,
  fetch: async (url, opts) => {{
    fetchCalls.push({{ url: String(url), method: opts?.method || 'GET', body: opts?.body || null }});
    if (String(url).startsWith('/api/logs/sources')) {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{ units: ['nginx.service'], files: [{{ name: 'syslog' }}], unreadable_count: 0 }}),
      }};
    }}
    return {{
      ok: true,
      status: 200,
      json: async () => ({{
        entries: [],
        summary: {{ total: 0, matched_total: 0, crit: 0, err: 0, warn: 0 }},
        source_meta: {{ active_source: 'unit', unreadable_count: 0 }},
      }}),
    }};
  }},
}});

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
vm.runInContext(appJs, ctx);

// 1. Hash routing (#log-explorer and #logs) & switchViewTab("logs")
ctx.syncTabFromHash();
if (vm.runInContext('currentViewTab', ctx) !== 'logs') {{
  throw new Error('Expected #log-explorer hash to route to logs tab');
}}
if (getEl('view-logs').classList.contains('hidden')) {{
  throw new Error('Expected #view-logs to become visible');
}}
if (!getEl('nav-tab-logs').classList.contains('active')) {{
  throw new Error('Expected #nav-tab-logs to become active');
}}

ctx.switchViewTab('overview');
if (!getEl('view-logs').classList.contains('hidden')) {{
  throw new Error('Expected #view-logs to hide when switching away');
}}
windowLocation.hash = '#logs';
ctx.syncTabFromHash();
if (vm.runInContext('currentViewTab', ctx) !== 'logs') {{
  throw new Error('Expected #logs hash to route to logs tab');
}}

// 2. XSS escaping + <mark class="log-highlight"> highlighting + keyed DOM node preservation
vm.runInContext('hostLogFilters.q = "alert"; isAuthenticated = true;', ctx);
getEl('logs-search-input').value = 'alert';

const payload1 = {{
  entries: [
    {{
      cursor: 'c-1',
      timestamp: '2026-12-09T12:00:00Z',
      ts: 1796817600,
      source: 'journald',
      unit: 'nginx.service',
      severity: 'err',
      pid: 101,
      message: '<script>alert(1)</script> failed',
    }},
  ],
  summary: {{ total: 1, matched_total: 1, emerg: 0, alert: 0, crit: 0, err: 1, warn: 0 }},
  source_meta: {{ active_source: 'all', unreadable_count: 0 }},
}};
ctx.renderHostLogs(payload1);

const tbody = getEl('logs-table-body');
if (tbody.children.length !== 1) {{
  throw new Error('Expected 1 rendered row in logs-table-body');
}}
const row1Ref = tbody.children[0];
const renderedHtml = tbody.innerHTML;
if (renderedHtml.includes('<script>')) {{
  throw new Error('XSS failure: raw <script> tag present in rendered HTML');
}}
if (!renderedHtml.includes('&lt;script&gt;') || !renderedHtml.includes('<mark class="log-highlight">alert</mark>')) {{
  throw new Error('Expected escaped script tag and highlighted <mark class="log-highlight">alert</mark>: ' + renderedHtml);
}}
if (getEl('logs-err-count').textContent !== '1' || getEl('nav-tab-logs-badge').textContent !== '1') {{
  throw new Error('Expected error counter and nav-tab-logs-badge to show 1');
}}

// Second render keeps cursor c-1 and appends c-2 -> c-1 DOM <tr> must be preserved in place
const payload2 = {{
  entries: [
    payload1.entries[0],
    {{
      cursor: 'c-2',
      timestamp: '2026-12-09T12:00:05Z',
      ts: 1796817605,
      source: 'journald',
      unit: 'vigil.service',
      severity: 'warn',
      pid: 202,
      message: 'alert threshold warning',
    }},
  ],
  summary: {{ total: 2, matched_total: 2, emerg: 0, alert: 0, crit: 0, err: 1, warn: 1 }},
  source_meta: {{ active_source: 'all', unreadable_count: 0 }},
}};
ctx.renderHostLogs(payload2);
if (tbody.children.length !== 2) {{
  throw new Error('Expected 2 rows after second render');
}}
if (tbody.children[0] !== row1Ref) {{
  throw new Error('Expected keyed DOM reconciliation to preserve surviving <tr> node for cursor c-1');
}}

// 3. Live pause toggle updates pill, button label, and suppresses SSE module render while paused
ctx.toggleLogsLivePause();
if (!vm.runInContext('isLogsLivePaused', ctx)) {{
  throw new Error('Expected isLogsLivePaused === true after toggle');
}}
if (getEl('logs-live-pill-text').textContent !== 'PAUSED' || getEl('btn-logs-pause').textContent !== 'Resume') {{
  throw new Error('Expected PAUSED pill and Resume button text');
}}
if (getEl('btn-logs-pause').getAttribute('aria-pressed') !== 'true') {{
  throw new Error('Expected btn-logs-pause aria-pressed=true');
}}

// Resume restores LIVE / Pause
ctx.toggleLogsLivePause();
if (vm.runInContext('isLogsLivePaused', ctx)) {{
  throw new Error('Expected isLogsLivePaused === false after second toggle');
}}
if (getEl('logs-live-pill-text').textContent !== 'LIVE' || getEl('btn-logs-pause').textContent !== 'Pause') {{
  throw new Error('Expected LIVE pill and Pause button text');
}}

// 4. Clicking .log-unit-chip delegates to openHostLogExplorerForUnit and updates filters + fetches
const chips = tbody.querySelectorAll('.log-unit-chip');
if (chips.length < 2) {{
  throw new Error('Expected .log-unit-chip buttons in rendered table');
}}
const secondChip = chips[1];
tbody.dispatchEvent({{ type: 'click', target: secondChip }});
if (vm.runInContext('hostLogFilters.source', ctx) !== 'unit' || vm.runInContext('hostLogFilters.unit', ctx) !== 'vigil.service') {{
  throw new Error('Expected clicking .log-unit-chip to filter by unit vigil.service');
}}
if (!fetchCalls.some(c => c.url.includes('/api/logs?') && c.url.includes('source=unit') && c.url.includes('unit=vigil.service'))) {{
  throw new Error('Expected /api/logs?source=unit&unit=vigil.service fetch call: ' + JSON.stringify(fetchCalls));
}}

// 5. Direct openHostLogExplorerForUnit('nginx.service')
ctx.openHostLogExplorerForUnit('nginx.service');
if (vm.runInContext('hostLogFilters.unit', ctx) !== 'nginx.service' || getEl('logs-unit-select').value !== 'nginx.service') {{
  throw new Error('Expected openHostLogExplorerForUnit to sync hostLogFilters and #logs-unit-select');
}}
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
            msg=f"Node VM Host Log Explorer test failed.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
