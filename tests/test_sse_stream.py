import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

import api
import main
from fastapi import WebSocketDisconnect
from test_main import asgi_get, asgi_post


def parse_sse_block(block: str) -> dict[str, str]:
    evt = {"event": "message", "data": ""}
    for line in block.split("\n"):
        if line.startswith("event:"):
            evt["event"] = line[6:].strip()
        elif line.startswith("data:"):
            evt["data"] = line[5:].strip()
    return evt


async def asgi_sse_client(
    app,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    max_events: int = 1,
    on_event: any = None,
    timeout: float = 3.0,
):
    parsed = urlsplit(path)
    req_headers = [(b"host", b"testserver")]
    if headers:
        for k, v in headers.items():
            req_headers.append((k.lower().encode("latin1"), v.encode("latin1")))
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        req_headers.append((b"cookie", cookie_str.encode("latin1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": parsed.path or "/api/events",
        "raw_path": (parsed.path or "/api/events").encode("ascii"),
        "query_string": parsed.query.encode("ascii"),
        "headers": req_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    status_code: int = 500
    resp_headers: dict[str, str] = {}
    events: list[dict[str, str]] = []
    disconnect_event = asyncio.Event()
    buffer = ""

    async def receive():
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code, buffer
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for k, v in message.get("headers", []):
                resp_headers[k.decode("latin1").lower()] = v.decode("latin1")
            if status_code != 200:
                disconnect_event.set()
        elif message["type"] == "http.response.body":
            chunk = message.get("body", b"").decode("utf-8")
            if chunk:
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    parsed_evt = parse_sse_block(block)
                    if parsed_evt and (parsed_evt["event"] or parsed_evt["data"]):
                        events.append(parsed_evt)
                        if on_event:
                            res = on_event(parsed_evt, len(events))
                            if asyncio.iscoroutine(res):
                                await res
                        if len(events) >= max_events:
                            disconnect_event.set()
                            break

    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        disconnect_event.set()

    return status_code, resp_headers, events


class TestSSEStreaming(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_sse.sqlite3"
        self._orig_db = main.RAID_STATE_DB
        main.RAID_STATE_DB = self.db_path
        main.init_state_db()
        main.create_user("sseuser", "password123", email="sse@test.local")
        self.token = main.create_session("sseuser")
        self.auth_cookies = {"session_token": self.token}
        self.auth_headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        main.RAID_STATE_DB = self._orig_db
        self.temp_dir.cleanup()

    # -------------------------------------------------------------------------
    # 1. SSEManager Core Unit Tests
    # -------------------------------------------------------------------------
    def test_sse_manager_subscribe_and_unsubscribe(self):
        mgr = api.SSEManager()
        self.assertEqual(mgr.subscriber_count, 0)
        self.assertEqual(len(mgr.subscribers), 0)

        q1 = mgr.subscribe()
        self.assertEqual(mgr.subscriber_count, 1)
        self.assertIn(q1, mgr.subscribers)

        q2 = mgr.subscribe()
        self.assertEqual(mgr.subscriber_count, 2)
        self.assertIn(q2, mgr.subscribers)

        mgr.unsubscribe(q1)
        self.assertEqual(mgr.subscriber_count, 1)
        self.assertNotIn(q1, mgr.subscribers)
        self.assertIn(q2, mgr.subscribers)

        mgr.unsubscribe(q2)
        self.assertEqual(mgr.subscriber_count, 0)

    def test_sse_manager_async_broadcast(self):
        async def _test():
            mgr = api.SSEManager()
            q1 = mgr.subscribe()
            q2 = mgr.subscribe()

            await mgr.broadcast("telemetry", {"cpu": 35.5, "memory": 60.0})

            evt1, data1 = await q1.get()
            self.assertEqual(evt1, "telemetry")
            self.assertEqual(data1, {"cpu": 35.5, "memory": 60.0})

            evt2, data2 = await q2.get()
            self.assertEqual(evt2, "telemetry")
            self.assertEqual(data2, {"cpu": 35.5, "memory": 60.0})

            mgr.unsubscribe(q1)
            mgr.unsubscribe(q2)

        asyncio.run(_test())

    def test_sse_manager_broadcast_sync(self):
        async def _test():
            mgr = api.SSEManager()
            loop = asyncio.get_running_loop()
            mgr.set_loop(loop)
            q = mgr.subscribe()

            mgr.broadcast_sync("docker_event", {"action": "start", "container": "web"})
            # Allow event loop turn
            await asyncio.sleep(0.01)

            evt, data = await q.get()
            self.assertEqual(evt, "docker_event")
            self.assertEqual(data, {"action": "start", "container": "web"})
            mgr.unsubscribe(q)

        asyncio.run(_test())

    def test_sse_manager_queue_full_drops_oldest(self):
        async def _test():
            mgr = api.SSEManager(max_queue_size=2)
            q = mgr.subscribe()

            await mgr.broadcast("evt1", {"idx": 1})
            await mgr.broadcast("evt2", {"idx": 2})
            # Third message causes queue full -> drops oldest
            await mgr.broadcast("evt3", {"idx": 3})

            item1 = await q.get()
            item2 = await q.get()
            self.assertEqual(item1[0], "evt2")
            self.assertEqual(item2[0], "evt3")
            mgr.unsubscribe(q)

        asyncio.run(_test())

    def test_format_sse_helper(self):
        msg1 = api.format_sse("ping", {})
        self.assertEqual(msg1, "event: ping\ndata: {}\n\n")

        msg2 = api.format_sse("telemetry", {"cpu": 10.0})
        self.assertEqual(msg2, 'event: telemetry\ndata: {"cpu": 10.0}\n\n')

        msg3 = api.format_sse("raw", "plain-text-payload")
        self.assertEqual(msg3, "event: raw\ndata: plain-text-payload\n\n")

    # -------------------------------------------------------------------------
    # 2. HTTP Endpoint Authentication & Headers Tests
    # -------------------------------------------------------------------------
    def test_get_events_unauthenticated_returns_401(self):
        resp = asgi_get(api.app, "/api/events")
        self.assertEqual(resp.status_code, 401)

        alias_resp = asgi_get(api.app, "/api/stream/events")
        self.assertEqual(alias_resp.status_code, 401)

    def test_get_events_headers_and_snapshot(self):
        async def _test():
            status, headers, events = await asgi_sse_client(
                api.app,
                "/api/events",
                cookies=self.auth_cookies,
                max_events=1,
            )
            self.assertEqual(status, 200)
            self.assertIn("text/event-stream", headers.get("content-type", ""))
            self.assertEqual(headers.get("cache-control"), "no-cache")
            self.assertEqual(headers.get("connection"), "keep-alive")
            self.assertEqual(headers.get("x-accel-buffering"), "no")

            self.assertGreaterEqual(len(events), 1)
            snapshot_event = events[0]
            self.assertEqual(snapshot_event["event"], "snapshot")
            data = json.loads(snapshot_event["data"])
            self.assertEqual(data["type"], "snapshot")
            self.assertIn("system", data)
            self.assertIn("raid", data)
            self.assertIn("notification_state", data)
            self.assertIn("services_summary", data)

        asyncio.run(_test())

    def test_get_stream_events_alias(self):
        async def _test():
            status, headers, events = await asgi_sse_client(
                api.app,
                "/api/stream/events",
                headers=self.auth_headers,
                max_events=1,
            )
            self.assertEqual(status, 200)
            self.assertEqual(events[0]["event"], "snapshot")

        asyncio.run(_test())

    def test_auth_via_query_param_token(self):
        async def _test():
            status, headers, events = await asgi_sse_client(
                api.app,
                f"/api/events?token={self.token}",
                max_events=1,
            )
            self.assertEqual(status, 200)
            self.assertEqual(events[0]["event"], "snapshot")

        asyncio.run(_test())

    # -------------------------------------------------------------------------
    # 3. Real-Time Event Dispatch & Keepalive Pings
    # -------------------------------------------------------------------------
    def test_get_events_receives_broadcasts(self):
        async def _test():
            async def on_event(evt, count):
                if count == 1:
                    # After receiving initial snapshot, broadcast telemetry
                    await api.sse_manager.broadcast("telemetry", {"cpu_percent": 12.3})
                elif count == 2:
                    # Broadcast docker event
                    await api.sse_manager.broadcast(
                        "docker_event",
                        {"event": {"action": "restart", "name": "monitored-service"}},
                    )
                elif count == 3:
                    # Broadcast module update
                    await api.sse_manager.broadcast(
                        "module_update",
                        {"module": "raid", "status": "clean"},
                    )

            status, _, events = await asgi_sse_client(
                api.app,
                "/api/events",
                cookies=self.auth_cookies,
                max_events=4,
                on_event=on_event,
                timeout=4.0,
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(events), 4)

            self.assertEqual(events[0]["event"], "snapshot")

            self.assertEqual(events[1]["event"], "telemetry")
            telemetry_data = json.loads(events[1]["data"])
            self.assertEqual(telemetry_data.get("cpu_percent"), 12.3)

            self.assertEqual(events[2]["event"], "docker_event")
            docker_data = json.loads(events[2]["data"])
            self.assertEqual(docker_data["event"]["action"], "restart")

            self.assertEqual(events[3]["event"], "module_update")
            mod_data = json.loads(events[3]["data"])
            self.assertEqual(mod_data.get("module"), "raid")

        asyncio.run(_test())

    def test_get_events_keepalive_ping(self):
        async def _test():
            status, _, events = await asgi_sse_client(
                api.app,
                "/api/events?ping_interval=0.05",
                cookies=self.auth_cookies,
                max_events=2,
                timeout=2.0,
            )
            self.assertEqual(status, 200)
            self.assertGreaterEqual(len(events), 2)
            self.assertEqual(events[0]["event"], "snapshot")
            self.assertEqual(events[1]["event"], "ping")
            self.assertEqual(json.loads(events[1]["data"]), {})

        asyncio.run(_test())

    def test_disconnect_unsubscribes_queue(self):
        async def _test():
            before_subscribers = api.sse_manager.subscriber_count
            status, _, events = await asgi_sse_client(
                api.app,
                "/api/events",
                cookies=self.auth_cookies,
                max_events=1,
            )
            self.assertEqual(status, 200)
            # After client completes and disconnects, subscriber count should return to previous
            await asyncio.sleep(0.05)
            self.assertEqual(api.sse_manager.subscriber_count, before_subscribers)

        asyncio.run(_test())

    def test_record_notification_triggers_sse_broadcast(self):
        async def _test():
            async def on_event(evt, count):
                if count == 1:
                    # snapshot received; trigger a notification in main
                    main.record_notification(
                        "alert_disk",
                        time.time(),
                        False,
                        title="Disk Alert",
                        details="Root filesystem > 90%",
                    )

            status, _, events = await asgi_sse_client(
                api.app,
                "/api/events",
                cookies=self.auth_cookies,
                max_events=2,
                on_event=on_event,
                timeout=3.0,
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0]["event"], "snapshot")
            self.assertEqual(events[1]["event"], "notification")
            notif_data = json.loads(events[1]["data"])
            self.assertEqual(notif_data["status"], "alert_disk")
            self.assertEqual(notif_data["title"], "Disk Alert")
            self.assertEqual(notif_data["details"], "Root filesystem > 90%")

        asyncio.run(_test())

    # -------------------------------------------------------------------------
    # 4. Live Telemetry Tick & Dedicated Streaming Worker Tests
    # -------------------------------------------------------------------------
    def test_get_live_telemetry_tick_schema(self):
        tick = main.get_live_telemetry_tick()
        self.assertIsInstance(tick, dict)
        self.assertIn("cpu", tick)
        self.assertIn("memory", tick)
        self.assertIn("load_avg", tick)
        self.assertIn("timestamp", tick)

        # CPU block
        self.assertIn("percent", tick["cpu"])
        self.assertIsInstance(tick["cpu"]["percent"], (int, float))
        self.assertIn("cores", tick["cpu"])
        self.assertIsInstance(tick["cpu"]["cores"], list)
        self.assertGreater(len(tick["cpu"]["cores"]), 0)
        for core_val in tick["cpu"]["cores"]:
            self.assertIsInstance(core_val, (int, float))

        # Memory block
        mem = tick["memory"]
        for key in ("percent", "used", "total", "available", "free", "cached"):
            self.assertIn(key, mem)
        self.assertIsInstance(mem["percent"], (int, float))
        self.assertIsInstance(mem["used"], int)
        self.assertIsInstance(mem["total"], int)
        self.assertIsInstance(mem["available"], int)
        self.assertIsInstance(mem["free"], int)
        self.assertIsInstance(mem["cached"], int)

        # Load avg and timestamp
        self.assertIsInstance(tick["load_avg"], list)
        self.assertIsInstance(tick["timestamp"], float)
        self.assertGreater(tick["timestamp"], 0.0)

    def test_get_live_telemetry_tick_non_blocking_performance(self):
        # Warmup
        main.get_live_telemetry_tick()

        iterations = 25
        pass_avgs: list[float] = []
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(iterations):
                tick = main.get_live_telemetry_tick()
                self.assertIn("cpu", tick)
            duration = time.perf_counter() - t0
            avg_ms = (duration / iterations) * 1000.0
            pass_avgs.append(avg_ms)
            if avg_ms < 5.0:
                break

        best_avg_ms = min(pass_avgs)
        # Must execute non-blocking, well below 5.0ms per tick (typically <0.5ms)
        self.assertLess(best_avg_ms, 5.0, f"Tick collection took too long: {best_avg_ms:.2f}ms")

    def test_get_live_telemetry_tick_error_fallbacks(self):
        from unittest.mock import patch
        with patch("psutil.cpu_percent", side_effect=RuntimeError("psutil cpu error")):
            with patch("psutil.virtual_memory", side_effect=RuntimeError("psutil mem error")):
                with patch("os.getloadavg", side_effect=OSError("loadavg unsupported")):
                    tick = main.get_live_telemetry_tick()
                    self.assertEqual(tick["cpu"]["percent"], 0.0)
                    self.assertEqual(tick["cpu"]["cores"], [0.0])
                    self.assertEqual(tick["memory"]["percent"], 0.0)
                    self.assertEqual(tick["memory"]["used"], 0)
                    self.assertEqual(tick["load_avg"], [])
                    self.assertGreater(tick["timestamp"], 0.0)

    def test_live_telemetry_stream_worker_broadcasts_when_subscribers_exist(self):
        async def _test():
            q = api.sse_manager.subscribe()
            task = asyncio.create_task(api.live_telemetry_stream_worker(interval=0.05))
            try:
                event, sample = await asyncio.wait_for(q.get(), timeout=1.5)
                self.assertEqual(event, "telemetry")
                self.assertIn("cpu", sample)
                self.assertIn("memory", sample)
                self.assertIn("timestamp", sample)
                self.assertIsInstance(sample["cpu"]["percent"], (int, float))
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                api.sse_manager.unsubscribe(q)

        asyncio.run(_test())

    def test_live_telemetry_stream_worker_idle_when_no_subscribers(self):
        async def _test():
            from unittest.mock import patch
            # Ensure subscribers set is clear
            for q in list(api.sse_manager.subscribers):
                api.sse_manager.unsubscribe(q)
            api.ws_manager.active_connections.clear()

            with patch.object(main, "get_live_telemetry_tick") as mock_tick:
                task = asyncio.create_task(api.live_telemetry_stream_worker(interval=0.03))
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                mock_tick.assert_not_called()

        asyncio.run(_test())

    def test_live_telemetry_stream_worker_default_interval(self):
        import inspect
        sig = inspect.signature(api.live_telemetry_stream_worker)
        self.assertEqual(sig.parameters["interval"].default, 1.0)

    def test_parse_telemetry_interval(self):
        self.assertEqual(api.parse_telemetry_interval(0.5), 0.5)
        self.assertEqual(api.parse_telemetry_interval(1.0), 1.0)
        self.assertEqual(api.parse_telemetry_interval(2.0), 2.0)
        self.assertEqual(api.parse_telemetry_interval("0.5"), 0.5)
        self.assertEqual(api.parse_telemetry_interval("1.0"), 1.0)
        self.assertEqual(api.parse_telemetry_interval("2.0"), 2.0)
        # Named speed presets
        self.assertEqual(api.parse_telemetry_interval("high"), 0.5)
        self.assertEqual(api.parse_telemetry_interval("normal"), 1.0)
        self.assertEqual(api.parse_telemetry_interval("low"), 2.0)
        self.assertEqual(api.parse_telemetry_interval("fast"), 0.5)
        self.assertEqual(api.parse_telemetry_interval("slow"), 2.0)
        # Clamping
        self.assertEqual(api.parse_telemetry_interval(0.01), 0.1)
        self.assertEqual(api.parse_telemetry_interval(50.0), 10.0)
        # Invalid
        self.assertIsNone(api.parse_telemetry_interval(None))
        self.assertIsNone(api.parse_telemetry_interval(""))
        self.assertIsNone(api.parse_telemetry_interval("invalid_cadence"))

    def test_telemetry_speed_presets_and_names(self):
        self.assertEqual(api.get_telemetry_speed_name(0.5), "high")
        self.assertEqual(api.get_telemetry_speed_name(1.0), "normal")
        self.assertEqual(api.get_telemetry_speed_name(2.0), "low")
        self.assertEqual(api.get_telemetry_speed_name(0.05), "custom")

    def test_dynamic_telemetry_interval_configuration(self):
        try:
            api.reset_telemetry_stream_interval()
            self.assertEqual(api.get_telemetry_stream_interval(), 1.0)

            api.set_telemetry_stream_interval(0.5)
            self.assertEqual(api.get_telemetry_stream_interval(), 0.5)

            api.set_telemetry_stream_interval(2.0)
            self.assertEqual(api.get_telemetry_stream_interval(), 2.0)
        finally:
            api.reset_telemetry_stream_interval()

    def test_stream_interval_endpoints(self):
        from test_main import asgi_post, asgi_put
        try:
            api.reset_telemetry_stream_interval()
            # 1. GET current interval
            resp = asgi_get(api.app, "/api/stream/interval", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["interval"], 1.0)
            self.assertEqual(data["speed"], "normal")
            self.assertIn("presets", data)

            # 2. POST new interval via JSON payload
            resp = asgi_post(
                api.app,
                "/api/stream/interval",
                json_body={"interval": 0.5},
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["interval"], 0.5)
            self.assertEqual(data["speed"], "high")
            self.assertEqual(api.get_telemetry_stream_interval(), 0.5)

            # 3. POST speed preset "low"
            resp = asgi_post(
                api.app,
                "/api/stream/interval",
                json_body={"speed": "low"},
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["interval"], 2.0)
            self.assertEqual(data["speed"], "low")
            self.assertEqual(api.get_telemetry_stream_interval(), 2.0)

            # 4. PUT via query parameter
            resp = asgi_put(
                api.app,
                "/api/stream/interval?interval=normal",
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["interval"], 1.0)
            self.assertEqual(data["speed"], "normal")
            self.assertEqual(api.get_telemetry_stream_interval(), 1.0)

            # 5. Invalid interval returns 400
            resp = asgi_post(
                api.app,
                "/api/stream/interval",
                json_body={"speed": "nonsense"},
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp.status_code, 400)

            # 6. Unauthenticated requests return 401
            resp = asgi_get(api.app, "/api/stream/interval")
            self.assertEqual(resp.status_code, 401)
        finally:
            api.reset_telemetry_stream_interval()

    def test_sse_stream_query_param_interval(self):
        async def _test():
            try:
                api.reset_telemetry_stream_interval()
                self.assertEqual(api.get_telemetry_stream_interval(), 1.0)

                # Connect with interval=0.5
                status_code, headers, events = await asgi_sse_client(
                    api.app,
                    "/api/stream/events?interval=0.5",
                    cookies=self.auth_cookies,
                    max_events=1,
                    timeout=2.0,
                )
                self.assertEqual(status_code, 200)
                self.assertGreaterEqual(len(events), 1)

                # After client disconnects, subscriber interval preference is removed
                self.assertEqual(len(api._subscriber_intervals), 0)
                self.assertEqual(api.get_telemetry_stream_interval(), 1.0)
            finally:
                api.reset_telemetry_stream_interval()

        asyncio.run(_test())

    def test_get_live_telemetry_tick_non_blocking_latency(self):
        # Warmup
        main.get_live_telemetry_tick()
        start = time.perf_counter()
        for _ in range(20):
            tick = main.get_live_telemetry_tick()
            self.assertIn("cpu", tick)
            self.assertIn("memory", tick)
        elapsed = time.perf_counter() - start
        avg_ms = (elapsed / 20) * 1000
        # Must be fast and non-blocking (<10ms per tick even on loaded CI)
        self.assertLess(avg_ms, 10.0, f"Average tick duration {avg_ms:.2f}ms exceeds threshold")

    def test_live_state_hub_coordination(self):
        # Test main.live_state_hub
        hub_tick = main.live_state_hub.tick()
        self.assertIsNotNone(hub_tick)
        self.assertEqual(main.live_state_hub.latest_tick, hub_tick)

        # Test api.live_state_hub
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)
        api.ws_manager.active_connections.clear()
        self.assertFalse(api.live_state_hub.has_active_subscribers)

        q = api.sse_manager.subscribe()
        try:
            self.assertTrue(api.live_state_hub.has_active_subscribers)
        finally:
            api.sse_manager.unsubscribe(q)

    def test_api_telemetry_live_endpoint(self):
        resp = asgi_get(api.app, "/api/telemetry/live", headers=self.auth_headers)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("cpu", data)
        self.assertIn("memory", data)
        self.assertIn("load_avg", data)
        self.assertIn("timestamp", data)

    def test_get_live_telemetry_tick_ewma_smoothing(self):
        main.reset_live_telemetry_ewma()
        try:
            # 1. First tick sets initial baseline without prior history
            with (
                patch("psutil.cpu_percent", side_effect=[100.0, [100.0, 80.0]]),
                patch("psutil.virtual_memory", return_value=MagicMock(percent=50.0, used=100, total=200, available=100, free=50, cached=50)),
                patch("os.getloadavg", return_value=[1.0, 1.0, 1.0]),
            ):
                tick1 = api.get_live_telemetry_tick()
                self.assertEqual(tick1["cpu"]["percent"], 100.0)
                self.assertEqual(tick1["cpu"]["cores"], [100.0, 80.0])

            # 2. Second tick raw values: 0.0% and [0.0, 0.0]
            # EWMA (alpha = 0.5):
            # cpu_percent: 0.5 * 0.0 + 0.5 * 100.0 = 50.0
            # cores: [0.5 * 0.0 + 0.5 * 100.0, 0.5 * 0.0 + 0.5 * 80.0] = [50.0, 40.0]
            with (
                patch("psutil.cpu_percent", side_effect=[0.0, [0.0, 0.0]]),
                patch("psutil.virtual_memory", return_value=MagicMock(percent=50.0, used=100, total=200, available=100, free=50, cached=50)),
                patch("os.getloadavg", return_value=[1.0, 1.0, 1.0]),
            ):
                tick2 = api.get_live_telemetry_tick()
                self.assertEqual(tick2["cpu"]["percent"], 50.0)
                self.assertEqual(tick2["cpu"]["cores"], [50.0, 40.0])

            # 3. Third tick raw values: 0.0% and [0.0, 0.0]
            # EWMA (alpha = 0.5):
            # cpu_percent: 0.5 * 0.0 + 0.5 * 50.0 = 25.0
            # cores: [0.5 * 0.0 + 0.5 * 50.0, 0.5 * 0.0 + 0.5 * 40.0] = [25.0, 20.0]
            with (
                patch("psutil.cpu_percent", side_effect=[0.0, [0.0, 0.0]]),
                patch("psutil.virtual_memory", return_value=MagicMock(percent=50.0, used=100, total=200, available=100, free=50, cached=50)),
                patch("os.getloadavg", return_value=[1.0, 1.0, 1.0]),
            ):
                tick3 = api.get_live_telemetry_tick()
                self.assertEqual(tick3["cpu"]["percent"], 25.0)
                self.assertEqual(tick3["cpu"]["cores"], [25.0, 20.0])
        finally:
            main.reset_live_telemetry_ewma()

    def test_live_telemetry_stream_worker_broadcasts_consistent_payload(self):
        async def _test():
            q = api.sse_manager.subscribe()
            mock_ws = AsyncMock()
            api.ws_manager.active_connections.append(mock_ws)
            task = asyncio.create_task(api.live_telemetry_stream_worker(interval=0.03))
            try:
                # 1. SSE received payload
                event, sse_payload = await asyncio.wait_for(q.get(), timeout=1.5)
                self.assertEqual(event, "telemetry")
                self.assertEqual(sse_payload["type"], "telemetry")
                self.assertIn("data", sse_payload)
                self.assertIn("sample", sse_payload)
                self.assertIn("cpu", sse_payload)
                self.assertIn("memory", sse_payload)

                # 2. WS received payload
                await asyncio.sleep(0.06)
                mock_ws.send_json.assert_called()
                ws_payload = mock_ws.send_json.call_args[0][0]
                self.assertEqual(ws_payload["type"], "telemetry")
                self.assertIn("data", ws_payload)
                self.assertIn("sample", ws_payload)
                self.assertEqual(ws_payload["data"], ws_payload["sample"])
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                api.sse_manager.unsubscribe(q)
                api.ws_manager.disconnect(mock_ws)

        asyncio.run(_test())

    def test_notifications_evaluator_loop_skips_telemetry_when_live_worker_streaming(self):
        async def _test():
            mock_ws = AsyncMock()
            api.ws_manager.active_connections.append(mock_ws)
            q = api.sse_manager.subscribe()

            fake_sample = {
                "timestamp": 123456789.0,
                "cpu_percent": 15.0,
                "memory_percent": 30.0,
            }

            try:
                # Case 1: When actively streaming, notifications_evaluator_loop should NOT broadcast telemetry
                with (
                    patch.object(main, "record_telemetry_sample", return_value=fake_sample),
                    patch.object(main, "evaluate_threshold_alerts", return_value=None),
                    patch.object(main, "evaluate_scheduled_reports", return_value=None),
                    patch.object(main, "evaluate_due_cron_jobs", return_value=[]),
                    patch.object(api, "is_live_telemetry_streaming", return_value=True),
                    patch("asyncio.sleep", side_effect=asyncio.CancelledError),
                ):
                    try:
                        await api.notifications_evaluator_loop()
                    except asyncio.CancelledError:
                        pass

                mock_ws.send_json.assert_not_called()
                self.assertTrue(q.empty())

                # Case 2: When NOT actively streaming, notifications_evaluator_loop DOES broadcast telemetry
                with (
                    patch.object(main, "record_telemetry_sample", return_value=fake_sample),
                    patch.object(main, "evaluate_threshold_alerts", return_value=None),
                    patch.object(main, "evaluate_scheduled_reports", return_value=None),
                    patch.object(main, "evaluate_due_cron_jobs", return_value=[]),
                    patch.object(api, "is_live_telemetry_streaming", return_value=False),
                    patch("asyncio.sleep", side_effect=asyncio.CancelledError),
                ):
                    try:
                        await api.notifications_evaluator_loop()
                    except asyncio.CancelledError:
                        pass

                mock_ws.send_json.assert_called()
                sent_msg = mock_ws.send_json.call_args[0][0]
                self.assertEqual(sent_msg["type"], "telemetry")
                self.assertIn("data", sent_msg)
                self.assertFalse(q.empty())
                event, data = q.get_nowait()
                self.assertEqual(event, "telemetry")
            finally:
                api.sse_manager.unsubscribe(q)
                api.ws_manager.disconnect(mock_ws)

        asyncio.run(_test())

    # -------------------------------------------------------------------------
    # 5. Frontend Node VM SSE Stream Execution & In-Place DOM Patching Tests
    # -------------------------------------------------------------------------
    def test_frontend_node_vm_sse_stream_initialization_and_handlers(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  const attributes = {{}};
  const children = [];
  let _text = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    addEventListener: () => {{}},
    appendChild: (child) => {{ children.push(child); child.parentElement = el; return child; }},
    removeChild: (child) => {{
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentElement = null;
      return child;
    }},
    remove: () => {{ if (el.parentElement) el.parentElement.removeChild(el); }},
    insertBefore: (child, ref) => {{
      const idx = children.indexOf(ref);
      if (idx !== -1) children.splice(idx, 0, child);
      else children.push(child);
      child.parentElement = el;
      return child;
    }},
    get firstChild() {{ return children[0] || null; }},
    querySelector: (sel) => findInTree(el, sel),
    querySelectorAll: (sel) => findAllInTree(el, sel),
    classList: {{
      add: (...cls) => cls.forEach(c => classes.add(c)),
      remove: (...cls) => cls.forEach(c => classes.delete(c)),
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
      (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => attributes[name] !== undefined ? attributes[name] : null,
    removeAttribute: (name) => {{ delete attributes[name]; }},
    value: '',
    disabled: false,
    parentElement: null,
    get textContent() {{
      if (children.length > 0) return children.map(c => c.textContent).join(' ');
      return _text;
    }},
    set textContent(val) {{
      _text = String(val);
      children.length = 0;
    }},
    get innerHTML() {{ return _text; }},
    set innerHTML(val) {{ _text = String(val); }}
  }};
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
  if (el.tagName && el.tagName.toLowerCase() === sel.toLowerCase()) return true;
  return false;
}}

function findInTree(root, sel) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) return ch;
    const found = findInTree(ch, sel);
    if (found) return found;
  }}
  return null;
}}

function findAllInTree(root, sel, out = []) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) out.push(ch);
    findAllInTree(ch, sel, out);
  }}
  return out;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    elements[id] = createMockElement(id);
  }}
  return elements[id];
}}

const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => {{
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) return elements[k];
      const found = findInTree(elements[k], sel);
      if (found) return found;
    }}
    return null;
  }},
  querySelectorAll: (sel) => {{
    const res = [];
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) res.push(elements[k]);
      findAllInTree(elements[k], sel, res);
    }}
    return res;
  }},
  addEventListener: () => {{}}
}};

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    MockEventSource.instances.push(this);
  }}
  addEventListener(evt, fn) {{
    if (!this.listeners[evt]) this.listeners[evt] = [];
    this.listeners[evt].push(fn);
  }}
  removeEventListener(evt, fn) {{
    if (this.listeners[evt]) {{
      this.listeners[evt] = this.listeners[evt].filter(f => f !== fn);
    }}
  }}
  close() {{
    this.closed = true;
  }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    if (evt === 'error' && this.onerror) this.onerror({{ type: 'error' }});
    const list = this.listeners[evt] || [];
    for (const fn of list) {{
      fn({{ type: evt, data: typeof data === 'string' ? data : JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');

let intervalCount = 0;
let lastIntervalMs = 0;

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
    setInterval: (fn, ms) => {{
      intervalCount++;
      lastIntervalMs = ms;
      return intervalCount;
    }},
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    EventSource: MockEventSource,
  }},
  localStorage: {{ getItem: () => 'sample_jwt_token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: (fn, ms) => {{
    intervalCount++;
    lastIntervalMs = ms;
    return intervalCount;
  }},
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }})
}});

vm.runInContext(appJs, ctx);

// Setup indicator DOM elements
const indicator = getEl('live-stream-indicator');
const streamText = getEl('live-stream-text');

// 1. Initially isAuthenticated = true & initialize SSE stream
vm.runInContext('isAuthenticated = true; initSSEStream();', ctx);

const instance = MockEventSource.instances[0];
if (!instance) throw new Error("MockEventSource not instantiated");
if (!instance.url.includes('/api/events')) throw new Error("URL missing /api/events: " + instance.url);
if (!instance.url.includes('token=sample_jwt_token')) throw new Error("URL missing token query: " + instance.url);

// Check event listeners registered
const reqEvents = ['snapshot', 'telemetry', 'docker_event', 'module_update', 'notification', 'ping'];
for (const ev of reqEvents) {{
  if (!instance.listeners[ev] || instance.listeners[ev].length === 0) {{
    throw new Error("Missing listener for event: " + ev);
  }}
}}

// 3. Trigger open event
instance.trigger('open');
if (!vm.runInContext('sseConnected', ctx)) throw new Error("Expected sseConnected to be true on open");
if (vm.runInContext('VigilLiveStore.getState("connection")', ctx) !== 'live') throw new Error("Expected live connection in VigilLiveStore");
if (!indicator.classList.contains('stream-active')) throw new Error("Expected stream-active on indicator");
if (streamText.textContent !== 'Live Stream') throw new Error("Expected 'Live Stream' text, got: " + streamText.textContent);
// Background polling completely eliminated when live
if (vm.runInContext('refreshTimerId', ctx) !== null) throw new Error("Expected refreshTimerId to be null when live stream connected, got: " + vm.runInContext('refreshTimerId', ctx));

// 4. Trigger error event
instance.trigger('error');
if (vm.runInContext('sseConnected', ctx)) throw new Error("Expected sseConnected to be false on error");
if (vm.runInContext('VigilLiveStore.getState("connection")', ctx) !== 'reconnecting') throw new Error("Expected reconnecting connection in VigilLiveStore");
if (!indicator.classList.contains('stream-reconnecting')) throw new Error("Expected stream-reconnecting on indicator");
if (!streamText.textContent.includes('Reconnecting')) throw new Error("Expected Reconnecting text, got: " + streamText.textContent);
if (lastIntervalMs !== 10000) throw new Error("Expected normal polling safety interval of 10000ms, got: " + lastIntervalMs);
if (vm.runInContext('refreshTimerId', ctx) === null) throw new Error("Expected refreshTimerId to be set on error for safety polling");

console.log("SUCCESS_INIT_AND_HANDLERS");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_INIT_AND_HANDLERS", res.stdout)

    def test_frontend_node_vm_sse_fine_grained_telemetry_patching(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  const attributes = {{}};
  const children = [];
  let _text = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    addEventListener: () => {{}},
    appendChild: (child) => {{ children.push(child); child.parentElement = el; return child; }},
    removeChild: (child) => {{
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentElement = null;
      return child;
    }},
    remove: () => {{ if (el.parentElement) el.parentElement.removeChild(el); }},
    insertBefore: (child, ref) => {{
      const idx = children.indexOf(ref);
      if (idx !== -1) children.splice(idx, 0, child);
      else children.push(child);
      child.parentElement = el;
      return child;
    }},
    get firstChild() {{ return children[0] || null; }},
    querySelector: (sel) => findInTree(el, sel),
    querySelectorAll: (sel) => findAllInTree(el, sel),
    classList: {{
      add: (...cls) => cls.forEach(c => classes.add(c)),
      remove: (...cls) => cls.forEach(c => classes.delete(c)),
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
      (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => attributes[name] !== undefined ? attributes[name] : null,
    removeAttribute: (name) => {{ delete attributes[name]; }},
    value: '',
    disabled: false,
    parentElement: null,
    get textContent() {{
      if (children.length > 0) return children.map(c => c.textContent).join(' ');
      return _text;
    }},
    set textContent(val) {{
      _text = String(val);
      children.length = 0;
    }},
    get innerHTML() {{ return _text; }},
    set innerHTML(val) {{ _text = String(val); }}
  }};
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
  if (el.tagName && el.tagName.toLowerCase() === sel.toLowerCase()) return true;
  return false;
}}

function findInTree(root, sel) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) return ch;
    const found = findInTree(ch, sel);
    if (found) return found;
  }}
  return null;
}}

function findAllInTree(root, sel, out = []) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) out.push(ch);
    findAllInTree(ch, sel, out);
  }}
  return out;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    elements[id] = createMockElement(id);
  }}
  return elements[id];
}}

const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => {{
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) return elements[k];
      const found = findInTree(elements[k], sel);
      if (found) return found;
    }}
    return null;
  }},
  querySelectorAll: (sel) => {{
    const res = [];
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) res.push(elements[k]);
      findAllInTree(elements[k], sel, res);
    }}
    return res;
  }},
  addEventListener: () => {{}}
}};

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    MockEventSource.instances.push(this);
  }}
  addEventListener(evt, fn) {{
    if (!this.listeners[evt]) this.listeners[evt] = [];
    this.listeners[evt].push(fn);
  }}
  removeEventListener() {{}}
  close() {{ this.closed = true; }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    const list = this.listeners[evt] || [];
    for (const fn of list) {{
      fn({{ type: evt, data: typeof data === 'string' ? data : JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    EventSource: MockEventSource,
  }},
  localStorage: {{ getItem: () => 'token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }})
}});

vm.runInContext(appJs, ctx);

vm.runInContext('isAuthenticated = true; initSSEStream();', ctx);
const sse = MockEventSource.instances[0];
sse.trigger('open');

// Setup telemetry DOM elements
const cpuVal = getEl('cpu-percent-value');
const cpuBar = getEl('cpu-progress-bar');
const cpuCores = getEl('cpu-cores-badge');
const cpuLoad = getEl('cpu-load-detail');
const cpuTemp = getEl('cpu-temp-badge');

const memVal = getEl('memory-percent-value');
const memBar = getEl('memory-progress-bar');
const memDetail = getEl('memory-detail');
const memTotal = getEl('memory-total-badge');

const diskVal = getEl('disk-percent-value');
const diskBar = getEl('disk-progress-bar');
const diskDetail = getEl('disk-detail');

// Trigger telemetry event
sse.trigger('telemetry', {{
  cpu: {{ percent: 45.2, cores: [42.1, 48.3] }},
  memory: {{ percent: 62.4, used_gb: 10.0, total_gb: 16.0 }},
  disk: {{ percent: 78.9, used_gb: 394.5, total_gb: 500.0 }},
  load_avg: [1.25, 1.10, 0.95],
  thermal: 54
}});

// Validate in-place DOM patching
if (cpuVal.textContent !== '45.2%') throw new Error("cpuVal mismatch: " + cpuVal.textContent);
if (cpuBar.style.width !== '45.2%') throw new Error("cpuBar mismatch: " + cpuBar.style.width);
if (cpuCores.textContent !== '2 Cores') throw new Error("cpuCores mismatch: " + cpuCores.textContent);
if (!cpuLoad.textContent.includes('1.25, 1.10, 0.95')) throw new Error("cpuLoad mismatch: " + cpuLoad.textContent);
if (cpuTemp.textContent !== '54°C') throw new Error("cpuTemp mismatch: " + cpuTemp.textContent);

if (memVal.textContent !== '62.4%') throw new Error("memVal mismatch: " + memVal.textContent);
if (memBar.style.width !== '62.4%') throw new Error("memBar mismatch: " + memBar.style.width);
if (!memDetail.textContent.includes('10.0 GB') || !memDetail.textContent.includes('16.0 GB')) {{
  throw new Error("memDetail mismatch: " + memDetail.textContent);
}}

if (diskVal.textContent !== '78.9%') throw new Error("diskVal mismatch: " + diskVal.textContent);
if (diskBar.style.width !== '78.9%') throw new Error("diskBar mismatch: " + diskBar.style.width);
if (!diskDetail.textContent.includes('394.5 GB') || !diskDetail.textContent.includes('500.0 GB')) {{
  throw new Error("diskDetail mismatch: " + diskDetail.textContent);
}}

// Validate VigilLiveStore and telemetry rolling buffers
const storeTelem = vm.runInContext('VigilLiveStore.getState("telemetry")', ctx);
if (!storeTelem || storeTelem.cpu.percent !== 45.2) {{
  throw new Error("VigilLiveStore telemetry state mismatch");
}}

const coreBuffers = vm.runInContext('cpuCoresHistoryBuffers', ctx);
if (!Array.isArray(coreBuffers) || coreBuffers.length !== 2) {{
  throw new Error("Expected 2 core buffers, got: " + JSON.stringify(coreBuffers));
}}
if (coreBuffers[0][coreBuffers[0].length - 1] !== 42.1 || coreBuffers[1][coreBuffers[1].length - 1] !== 48.3) {{
  throw new Error("Core buffer values mismatch: " + JSON.stringify(coreBuffers));
}}

const memBuffer = vm.runInContext('memoryHistoryBuffer', ctx);
if (!Array.isArray(memBuffer) || memBuffer[memBuffer.length - 1] !== 62.4) {{
  throw new Error("Memory history buffer mismatch: " + JSON.stringify(memBuffer));
}}

console.log("SUCCESS_TELEMETRY_PATCHING");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_TELEMETRY_PATCHING", res.stdout)

    def test_frontend_node_vm_sse_docker_event_and_notification_patching(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  const attributes = {{}};
  const children = [];
  let _text = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    addEventListener: () => {{}},
    appendChild: (child) => {{ children.push(child); child.parentElement = el; return child; }},
    removeChild: (child) => {{
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentElement = null;
      return child;
    }},
    remove: () => {{ if (el.parentElement) el.parentElement.removeChild(el); }},
    insertBefore: (child, ref) => {{
      const idx = children.indexOf(ref);
      if (idx !== -1) children.splice(idx, 0, child);
      else children.push(child);
      child.parentElement = el;
      return child;
    }},
    get firstChild() {{ return children[0] || null; }},
    querySelector: (sel) => findInTree(el, sel),
    querySelectorAll: (sel) => findAllInTree(el, sel),
    classList: {{
      add: (...cls) => cls.forEach(c => classes.add(c)),
      remove: (...cls) => cls.forEach(c => classes.delete(c)),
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
      (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => attributes[name] !== undefined ? attributes[name] : null,
    removeAttribute: (name) => {{ delete attributes[name]; }},
    value: '',
    disabled: false,
    parentElement: null,
    get textContent() {{
      if (children.length > 0) return children.map(c => c.textContent).join(' ');
      return _text;
    }},
    set textContent(val) {{
      _text = String(val);
      children.length = 0;
    }},
    get innerHTML() {{ return _text; }},
    set innerHTML(val) {{ _text = String(val); }}
  }};
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
  if (el.tagName && el.tagName.toLowerCase() === sel.toLowerCase()) return true;
  return false;
}}

function findInTree(root, sel) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) return ch;
    const found = findInTree(ch, sel);
    if (found) return found;
  }}
  return null;
}}

function findAllInTree(root, sel, out = []) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) out.push(ch);
    findAllInTree(ch, sel, out);
  }}
  return out;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    elements[id] = createMockElement(id);
  }}
  return elements[id];
}}

const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => {{
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) return elements[k];
      const found = findInTree(elements[k], sel);
      if (found) return found;
    }}
    return null;
  }},
  querySelectorAll: (sel) => {{
    const res = [];
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) res.push(elements[k]);
      findAllInTree(elements[k], sel, res);
    }}
    return res;
  }},
  addEventListener: () => {{}}
}};

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    MockEventSource.instances.push(this);
  }}
  addEventListener(evt, fn) {{
    if (!this.listeners[evt]) this.listeners[evt] = [];
    this.listeners[evt].push(fn);
  }}
  removeEventListener() {{}}
  close() {{ this.closed = true; }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    const list = this.listeners[evt] || [];
    for (const fn of list) {{
      fn({{ type: evt, data: typeof data === 'string' ? data : JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');

let toasts = [];
const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    EventSource: MockEventSource,
  }},
  showToast: (t) => toasts.push(t),
  localStorage: {{ getItem: () => 'token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }})
}});

vm.runInContext(appJs, ctx);

vm.runInContext('isAuthenticated = true; initSSEStream();', ctx);
const sse = MockEventSource.instances[0];
sse.trigger('open');

// 1. Setup Docker Containers Table and Toasts
const toastContainer = getEl('toast-container');
const dockerTbody = getEl('docker-containers-tbody');
const containerRow = mockDoc.createElement('tr');
const tdName = mockDoc.createElement('td');
tdName.textContent = 'nginx-web';
const tdId = mockDoc.createElement('td');
tdId.textContent = 'c12345678901';
const tdStatus = mockDoc.createElement('td');
const badge = mockDoc.createElement('span');
badge.classList.add('status-badge', 'status-clean');
badge.textContent = 'running';
tdStatus.appendChild(badge);

containerRow.appendChild(tdName);
containerRow.appendChild(tdId);
containerRow.appendChild(tdStatus);
dockerTbody.appendChild(containerRow);

// Trigger docker_event: container died
sse.trigger('docker_event', {{
  type: 'docker_event',
  event: {{
    action: 'die',
    id: 'c12345678901',
    name: 'nginx-web'
  }}
}});

if (!badge.classList.contains('status-failed')) {{
  throw new Error("Expected status-failed on container badge, got: " + badge.className);
}}
if (toastContainer.children.length === 0 || !toastContainer.children[0].className.includes('toast-danger')) {{
  throw new Error("Expected danger toast for stopped container");
}}

// 2. Setup Notification History Table
const notifTbody = getEl('notification-history-tbody');
const emptyTr = mockDoc.createElement('tr');
const emptyTd = mockDoc.createElement('td');
emptyTd.classList.add('empty-state');
emptyTd.textContent = 'Loading...';
emptyTr.appendChild(emptyTd);
notifTbody.appendChild(emptyTr);

const drawerBadge = getEl('notif-drawer-badge');
drawerBadge.textContent = '0';

// Trigger notification event
sse.trigger('notification', {{
  trigger: 'alert_disk',
  title: 'Disk Warning: /dev/sda1 > 90%',
  channel: 'Discord',
  success: true
}});

if (notifTbody.children.length !== 1) {{
  throw new Error("Expected 1 row in notification history, got: " + notifTbody.children.length);
}}
const firstRowText = notifTbody.children[0].textContent;
if (!firstRowText.includes('ALERT_DISK') || !firstRowText.includes('Disk Warning')) {{
  throw new Error("Notification row missing alert content: " + firstRowText);
}}
if (drawerBadge.textContent !== '1') {{
  throw new Error("Expected drawerBadge to be 1, got: " + drawerBadge.textContent);
}}

// 3. Trigger ping event
sse.trigger('ping', {{}});

console.log("SUCCESS_DOCKER_AND_NOTIFICATION");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_DOCKER_AND_NOTIFICATION", res.stdout)

    def test_frontend_node_vm_vigil_live_store_pubsub_and_graph_rolling(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  const attributes = {{}};
  const children = [];
  let _text = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    addEventListener: () => {{}},
    appendChild: (child) => {{ children.push(child); child.parentElement = el; return child; }},
    removeChild: (child) => {{
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      child.parentElement = null;
      return child;
    }},
    remove: () => {{ if (el.parentElement) el.parentElement.removeChild(el); }},
    insertBefore: (child, ref) => {{
      const idx = children.indexOf(ref);
      if (idx !== -1) children.splice(idx, 0, child);
      else children.push(child);
      child.parentElement = el;
      return child;
    }},
    get firstChild() {{ return children[0] || null; }},
    querySelector: (sel) => findInTree(el, sel),
    querySelectorAll: (sel) => findAllInTree(el, sel),
    classList: {{
      add: (...cls) => cls.forEach(c => classes.add(c)),
      remove: (...cls) => cls.forEach(c => classes.delete(c)),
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
      (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => attributes[name] !== undefined ? attributes[name] : null,
    removeAttribute: (name) => {{ delete attributes[name]; }},
    value: '',
    disabled: false,
    parentElement: null,
    get textContent() {{
      if (children.length > 0) return children.map(c => c.textContent).join(' ');
      return _text;
    }},
    set textContent(val) {{
      _text = String(val);
      children.length = 0;
    }},
    get innerHTML() {{ return _text; }},
    set innerHTML(val) {{ _text = String(val); }}
  }};
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
  if (el.tagName && el.tagName.toLowerCase() === sel.toLowerCase()) return true;
  return false;
}}

function findInTree(root, sel) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) return ch;
    const found = findInTree(ch, sel);
    if (found) return found;
  }}
  return null;
}}

function findAllInTree(root, sel, out = []) {{
  for (const ch of root.children) {{
    if (matchesSel(ch, sel)) out.push(ch);
    findAllInTree(ch, sel, out);
  }}
  return out;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    elements[id] = createMockElement(id);
  }}
  return elements[id];
}}

const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => {{
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) return elements[k];
      const found = findInTree(elements[k], sel);
      if (found) return found;
    }}
    return null;
  }},
  querySelectorAll: (sel) => {{
    const res = [];
    for (const k of Object.keys(elements)) {{
      if (matchesSel(elements[k], sel)) res.push(elements[k]);
      findAllInTree(elements[k], sel, res);
    }}
    return res;
  }},
  addEventListener: () => {{}}
}};

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    MockEventSource.instances.push(this);
  }}
  addEventListener(evt, fn) {{
    if (!this.listeners[evt]) this.listeners[evt] = [];
    this.listeners[evt].push(fn);
  }}
  removeEventListener(evt, fn) {{
    if (this.listeners[evt]) {{
      this.listeners[evt] = this.listeners[evt].filter(f => f !== fn);
    }}
  }}
  close() {{
    this.closed = true;
  }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    if (evt === 'error' && this.onerror) this.onerror({{ type: 'error' }});
    const list = this.listeners[evt] || [];
    for (const fn of list) {{
      fn({{ type: evt, data: typeof data === 'string' ? data : JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

let fetchCalls = 0;
const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    EventSource: MockEventSource,
  }},
  localStorage: {{ getItem: () => 'token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async (url) => {{
    fetchCalls++;
    return {{
      ok: true,
      status: 200,
      json: async () => ({{ raid: {{ status: 'clean' }}, system: {{ cpu_percent: 10 }} }})
    }};
  }}
}});

vm.runInContext(appJs, ctx);

(async () => {{
  // 1. Verify VigilLiveStore global interface
  const store = vm.runInContext('VigilLiveStore', ctx);
  if (!store || typeof store.subscribe !== 'function' || typeof store.getState !== 'function' || typeof store.dispatch !== 'function') {{
    throw new Error("VigilLiveStore interface is incomplete");
  }}

  if (store.getState('connection') !== 'disconnected') {{
    throw new Error("Initial connection state should be disconnected, got: " + store.getState('connection'));
  }}

  // 2. Test Pub/Sub & Replay & Wildcard
  let directReceived = null;
  const unsub = store.subscribe('custom_slice', (data) => {{
    directReceived = data;
  }});

  let wildcardReceived = null;
  store.subscribe('*', (slice, data) => {{
    wildcardReceived = {{ slice, data }};
  }});

  store.dispatch('custom_slice', {{ count: 42 }});
  if (!directReceived || directReceived.count !== 42) {{
    throw new Error("Direct subscriber failed to receive dispatched value");
  }}
  if (!wildcardReceived || wildcardReceived.slice !== 'custom_slice' || wildcardReceived.data.count !== 42) {{
    throw new Error("Wildcard subscriber failed to receive dispatched value");
  }}

  // Immediate replay for new subscriber
  let replayReceived = null;
  store.subscribe('custom_slice', (data) => {{
    replayReceived = data;
  }});
  if (!replayReceived || replayReceived.count !== 42) {{
    throw new Error("Immediate replay failed on existing state");
  }}

  // Unsubscribe test
  unsub();
  directReceived = null;
  store.dispatch('custom_slice', {{ count: 99 }});
  if (directReceived !== null) {{
    throw new Error("Unsubscribed listener still received event");
  }}

  // 3. Test Continuous Telemetry Waveform Rolling
  store.dispatch('telemetry', {{
    cpu: {{ percent: 20.0, cores: [10.0, 30.0] }},
    memory: {{ percent: 40.0, used: 4000, total: 10000 }},
    disk: {{ percent: 50.0 }}
  }});
  store.dispatch('telemetry', {{
    cpu: {{ percent: 25.0, cores: [15.0, 35.0] }},
    memory: {{ percent: 45.0, used: 4500, total: 10000 }},
    disk: {{ percent: 50.0 }}
  }});
  store.dispatch('telemetry', {{
    cpu: {{ percent: 30.0, cores: [20.0, 40.0] }},
    memory: {{ percent: 50.0, used: 5000, total: 10000 }},
    disk: {{ percent: 50.0 }}
  }});

  const coreBufs = vm.runInContext('cpuCoresHistoryBuffers', ctx);
  if (coreBufs.length !== 2) throw new Error("Expected 2 core buffers, got: " + coreBufs.length);
  if (coreBufs[0].slice(-3).join(',') !== '10,15,20') {{
    throw new Error("Core 0 buffer waveform mismatch: " + coreBufs[0]);
  }}
  if (coreBufs[1].slice(-3).join(',') !== '30,35,40') {{
    throw new Error("Core 1 buffer waveform mismatch: " + coreBufs[1]);
  }}

  const memBuf = vm.runInContext('memoryHistoryBuffer', ctx);
  if (memBuf.slice(-3).join(',') !== '40,45,50') {{
    throw new Error("Memory history buffer waveform mismatch: " + memBuf);
  }}

  // 4. Test Background Polling Elimination when Connection is Live
  store.dispatch('connection', 'live');
  const initialFetchCount = fetchCalls;
  await vm.runInContext('isAuthenticated = true; refreshDashboard({{ manual: false }});', ctx);
  if (fetchCalls !== initialFetchCount) {{
    throw new Error("Background polling refreshDashboard executed fetch even though live stream connected!");
  }}

  // But manual refresh STILL works:
  await vm.runInContext('refreshDashboard({{ manual: true }});', ctx);
  if (fetchCalls <= initialFetchCount) {{
    throw new Error("Manual refresh failed to execute fetch");
  }}

  // 5. Test Instant Tab Switching (Zero Spinners)
  store.dispatch('docker', {{
    containers: [
      {{ id: 'cont1', name: 'app_prod', status: 'running', state: 'running' }}
    ],
    stacks: []
  }});
  store.dispatch('raid', {{
    status: 'clean',
    level: 'raid1'
  }});

  vm.runInContext('switchViewTab("containers", false);', ctx);
  const contTbody = getEl('docker-containers-tbody');
  if (!contTbody || !contTbody.innerHTML.includes('app_prod')) {{
    throw new Error("Containers view was not instantly rendered from VigilLiveStore cache");
  }}

  vm.runInContext('switchViewTab("storage", false);', ctx);
  const raidStatusText = getEl('raid-status-text') || getEl('raid-status-badge');
  if (!raidStatusText || !raidStatusText.textContent.toUpperCase().includes('CLEAN')) {{
    throw new Error("Storage view was not instantly rendered from VigilLiveStore cache: " + raidStatusText.textContent);
  }}

  console.log("SUCCESS_VIGIL_LIVE_STORE_AND_GRAPH_ROLLING");
}})().catch(err => {{
  console.error(err);
  process.exit(1);
}});
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_VIGIL_LIVE_STORE_AND_GRAPH_ROLLING", res.stdout)

    def test_app_js_syntax_validity(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"
        res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"node --check failed: {res.stderr}")


class TestSSEViewSubscriptionsAndReconciliation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_sse_views.sqlite3"
        self._orig_db = main.RAID_STATE_DB
        main.RAID_STATE_DB = self.db_path
        main.init_state_db()
        main.create_user("sseadmin", "password123", email="sseadmin@test.local")
        self.token = main.create_session("sseadmin")
        self.auth_cookies = {"session_token": self.token}
        self.auth_headers = {"Authorization": f"Bearer {self.token}"}
        api._sse_subscriptions.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)

    def tearDown(self):
        api._sse_subscriptions.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)
        main.RAID_STATE_DB = self._orig_db
        self.temp_dir.cleanup()

    # -------------------------------------------------------------------------
    # Backend: POST /api/stream/subscribe, Hash Deduplication, WS Interval
    # -------------------------------------------------------------------------
    def test_stream_subscribe_auth_and_broadcast_and_clear_logs(self):
        # 1. Unauthenticated returns 401
        unauth = asgi_post(
            api.app,
            "/api/stream/subscribe",
            json_body={"client_id": "cli-unauth", "view": "processes"},
        )
        self.assertEqual(unauth.status_code, 401)

        fake_processes = {
            "processes": [{"pid": 101, "name": "python3", "cpu_percent": 4.2, "memory_percent": 1.1}],
            "summary": {"total_processes": 1, "running_count": 1, "sleeping_count": 0},
        }
        fake_docker_status = {"installed": True, "running": True, "containers_running": 1}
        fake_containers = [{"id": "c999", "name": "web-999", "image": "nginx:alpine", "state": "running"}]
        fake_stacks = [{"name": "stack999", "status": "running", "running_count": 1, "containers_count": 1}]

        q = api.sse_manager.subscribe()
        try:
            # 2. Authenticated subscribe to 'processes' updates _sse_subscriptions and broadcasts module_update
            with patch.object(main, "get_process_list", return_value=fake_processes):
                resp = asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={"client_id": "cli-1", "view": "processes"},
                    cookies=self.auth_cookies,
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["client_id"], "cli-1")
            self.assertEqual(body["view"], "processes")
            self.assertEqual(body["module"], "processes")
            self.assertIsNone(body["container_id"])
            self.assertEqual(api._sse_subscriptions["cli-1"]["view"], "processes")
            self.assertIsNone(api._sse_subscriptions["cli-1"]["container_id"])

            self.assertFalse(q.empty())
            evt_name, evt_data = q.get_nowait()
            self.assertEqual(evt_name, "module_update")
            self.assertEqual(evt_data["module"], "processes")
            self.assertEqual(evt_data["processes"], fake_processes)

            # 3. Subscribe to containers + container_id immediately broadcasts module_update AND container_logs
            with (
                patch.object(main.docker_mgr, "get_status", return_value=fake_docker_status),
                patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
                patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
                patch.object(main.docker_mgr, "get_container_logs", return_value="ready on port 80\n"),
            ):
                resp2 = asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={
                        "client_id": "cli-1",
                        "view": "containers",
                        "subtab": "containers",
                        "container_id": "c999",
                    },
                    cookies=self.auth_cookies,
                )
            self.assertEqual(resp2.status_code, 200)
            self.assertEqual(resp2.json()["container_id"], "c999")
            self.assertEqual(api._sse_subscriptions["cli-1"]["container_id"], "c999")

            emitted = []
            while not q.empty():
                emitted.append(q.get_nowait())
            emitted_by_evt = {name: data for name, data in emitted}
            self.assertIn("module_update", emitted_by_evt)
            self.assertEqual(emitted_by_evt["module_update"]["module"], "docker")
            self.assertIn("container_logs", emitted_by_evt)
            self.assertEqual(emitted_by_evt["container_logs"]["container_id"], "c999")
            self.assertIn("ready on port 80", emitted_by_evt["container_logs"]["logs"])

            # 4. Empty container_id clears container_id cleanly
            with (
                patch.object(main.docker_mgr, "get_status", return_value=fake_docker_status),
                patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
                patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
            ):
                resp3 = asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={"client_id": "cli-1", "view": "containers", "container_id": ""},
                    cookies=self.auth_cookies,
                )
            self.assertEqual(resp3.status_code, 200)
            self.assertIsNone(resp3.json()["container_id"])
            self.assertIsNone(api._sse_subscriptions["cli-1"]["container_id"])

            # Drain queue
            while not q.empty():
                q.get_nowait()

            # 5. Re-attach container_id, then clear with clear_logs=True
            with (
                patch.object(main.docker_mgr, "get_status", return_value=fake_docker_status),
                patch.object(main.docker_mgr, "list_containers", return_value=fake_containers),
                patch.object(main.docker_mgr, "list_stacks", return_value=fake_stacks),
                patch.object(main.docker_mgr, "get_container_logs", return_value="logs\n"),
            ):
                asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={"client_id": "cli-1", "view": "containers", "container_id": "c999"},
                    cookies=self.auth_cookies,
                )
            while not q.empty():
                q.get_nowait()

            with patch.object(main, "get_process_list", return_value=fake_processes):
                resp4 = asgi_post(
                    api.app,
                    "/api/stream/subscribe",
                    json_body={"client_id": "cli-1", "view": "processes", "clear_logs": True},
                    cookies=self.auth_cookies,
                )
            self.assertEqual(resp4.status_code, 200)
            self.assertIsNone(resp4.json()["container_id"])
            self.assertIsNone(api._sse_subscriptions["cli-1"]["container_id"])
            emitted_after_clear = []
            while not q.empty():
                emitted_after_clear.append(q.get_nowait()[0])
            self.assertEqual(emitted_after_clear, ["module_update"])
        finally:
            api.sse_manager.unsubscribe(q)

    def test_compute_module_payload_hash_and_emit_if_changed_dedup(self):
        payload_1 = {
            "type": "module_update",
            "module": "system",
            "timestamp": 1000.0,
            "system": {
                "timestamp": 1000.5,
                "cpu_percent": 22.5,
                "nested": [{"timestamp": 999.0, "val": "ok"}],
            },
        }
        payload_2 = {
            "type": "module_update",
            "module": "system",
            "timestamp": 2000.0,
            "system": {
                "timestamp": 2000.5,
                "cpu_percent": 22.5,
                "nested": [{"timestamp": 1999.0, "val": "ok"}],
            },
        }
        payload_3 = {
            "type": "module_update",
            "module": "system",
            "timestamp": 2000.0,
            "system": {
                "timestamp": 2000.5,
                "cpu_percent": 48.0,
                "nested": [{"timestamp": 1999.0, "val": "ok"}],
            },
        }

        h1 = api._compute_module_payload_hash(payload_1)
        h2 = api._compute_module_payload_hash(payload_2)
        h3 = api._compute_module_payload_hash(payload_3)
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)

        async def _test():
            q = api.sse_manager.subscribe()
            try:
                with patch.object(
                    api,
                    "_build_module_update",
                    new=AsyncMock(side_effect=[payload_1, payload_2, payload_3]),
                ):
                    await api._emit_sse_module_if_changed("system")
                    self.assertEqual(q.qsize(), 1)
                    evt, first_sent = q.get_nowait()
                    self.assertEqual(evt, "module_update")
                    self.assertEqual(first_sent["system"]["cpu_percent"], 22.5)

                    # Only volatile timestamps changed -> suppressed!
                    await api._emit_sse_module_if_changed("system")
                    self.assertTrue(q.empty())

                    # Non-timestamp metric changed -> emitted immediately!
                    await api._emit_sse_module_if_changed("system")
                    self.assertEqual(q.qsize(), 1)
                    evt2, second_sent = q.get_nowait()
                    self.assertEqual(evt2, "module_update")
                    self.assertEqual(second_sent["system"]["cpu_percent"], 48.0)
            finally:
                api.sse_manager.unsubscribe(q)

        asyncio.run(_test())

    def test_api_websocket_respects_system_interval(self):
        async def _test():
            fake_snapshot = {
                "type": "snapshot",
                "raid": {"status": "clean"},
                "system": {"timestamp": 1.0, "cpu_percent": 10.0},
            }
            fake_sys_update = {
                "type": "module_update",
                "module": "system",
                "system": {"timestamp": 2.0, "cpu_percent": 15.0},
            }

            mock_ws = MagicMock()
            mock_ws.query_params = {"token": self.token}
            mock_ws.headers = {}
            mock_ws.cookies = {}
            mock_ws.accept = AsyncMock()
            mock_ws.close = AsyncMock()
            mock_ws.send_json = AsyncMock()
            mock_ws.receive_text = MagicMock(return_value=None)

            # 5 timeouts of 0.5s (= 2.5s elapsed total) with system interval = 2s:
            # tick 1 (0.5s), tick 2 (1.0s), tick 3 (1.5s) -> NO system update
            # tick 4 (2.0s >= 2s) -> 1 system update, elapsed resets to 0.0
            # tick 5 (0.5s) -> NO system update
            # call 6 -> WebSocketDisconnect
            wait_side_effects = [
                asyncio.TimeoutError(),
                asyncio.TimeoutError(),
                asyncio.TimeoutError(),
                asyncio.TimeoutError(),
                asyncio.TimeoutError(),
                WebSocketDisconnect(code=1000),
            ]

            with (
                patch.object(
                    main,
                    "get_refresh_intervals",
                    return_value={"system": 2, "raid": 0, "notifications": 0, "docker": 0},
                ),
                patch.object(api, "_build_full_snapshot", return_value=fake_snapshot),
                patch.object(api, "_build_module_update", new=AsyncMock(return_value=fake_sys_update)),
                patch("asyncio.wait_for", side_effect=wait_side_effects),
            ):
                await api.api_websocket(mock_ws)

            sent_payloads = [call.args[0] for call in mock_ws.send_json.call_args_list]
            snapshot_msgs = [p for p in sent_payloads if p.get("type") == "snapshot"]
            system_msgs = [
                p for p in sent_payloads
                if p.get("type") == "module_update" and p.get("module") == "system"
            ]
            self.assertEqual(len(snapshot_msgs), 1)
            self.assertEqual(
                len(system_msgs),
                1,
                f"Expected exactly 1 system update across 5x0.5s ticks when interval=2s, got {len(system_msgs)}",
            )

        asyncio.run(_test())

    def test_live_sse_views_worker_subsecond_high_speed_cadence_and_proc_query_forwarding(self):
        proc_tick1 = {
            "processes": [{"pid": 11, "name": "uvicorn", "cpu_percent": 15.0, "memory_percent": 3.0}],
            "summary": {"total_processes": 1, "running_count": 1, "sleeping_count": 0},
        }
        proc_tick2 = {
            "processes": [{"pid": 11, "name": "uvicorn", "cpu_percent": 25.0, "memory_percent": 3.0}],
            "summary": {"total_processes": 1, "running_count": 1, "sleeping_count": 0},
        }

        with patch.object(main, "get_process_list", return_value=proc_tick1):
            sub_resp = asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={
                    "client_id": "fast-proc-client",
                    "view": "processes",
                    "proc_sort": "memory",
                    "proc_limit": 25,
                    "proc_q": "uvicorn",
                },
                cookies=self.auth_cookies,
            )
        self.assertEqual(sub_resp.status_code, 200)

        async def _test():
            api.reset_telemetry_stream_interval()
            api.set_telemetry_stream_interval(0.5)
            q = api.sse_manager.subscribe()
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 4:
                    raise asyncio.CancelledError

            try:
                with (
                    patch.object(
                        main,
                        "get_refresh_intervals",
                        return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0},
                    ),
                    patch.object(
                        main,
                        "get_process_list",
                        side_effect=[proc_tick1, proc_tick1, proc_tick2],
                    ) as mock_proc,
                    patch("asyncio.sleep", side_effect=fake_sleep),
                ):
                    await api.live_sse_views_worker()

                self.assertGreaterEqual(len(sleep_calls), 3)
                self.assertEqual(sleep_calls[:3], [0.5, 0.5, 0.5])

                # Forwarded proc_sort / proc_limit / proc_q to get_process_list on every 0.5s tick
                self.assertEqual(mock_proc.call_count, 3)
                for call in mock_proc.call_args_list:
                    self.assertEqual(call.kwargs, {"sort": "memory", "limit": 25, "q": "uvicorn"})

                # Tick 1 emits proc_tick1; Tick 2 suppresses identical proc_tick1; Tick 3 emits proc_tick2
                emitted = []
                while not q.empty():
                    emitted.append(q.get_nowait())
                self.assertEqual(len(emitted), 2)
                self.assertEqual(emitted[0][0], "module_update")
                self.assertEqual(emitted[0][1]["processes"]["processes"][0]["cpu_percent"], 15.0)
                self.assertEqual(emitted[1][0], "module_update")
                self.assertEqual(emitted[1][1]["processes"]["processes"][0]["cpu_percent"], 25.0)
            finally:
                api.sse_manager.unsubscribe(q)
                api.reset_telemetry_stream_interval()

        asyncio.run(_test())

    def test_live_sse_views_worker_logs_cadence_filters_and_hash_dedup(self):
        self.assertEqual(api._map_view_to_module("logs"), "logs")

        logs_tick1 = {
            "entries": [{"timestamp": "2026-12-09T12:00:00Z", "ts": 1765281600.0, "message": "boot ok"}],
            "summary": {"total": 1, "crit": 0, "err": 0, "warn": 0},
        }
        logs_tick2 = {
            "entries": [
                {"timestamp": "2026-12-09T12:00:00Z", "ts": 1765281600.0, "message": "boot ok"},
                {"timestamp": "2026-12-09T12:00:05Z", "ts": 1765281605.0, "message": "warn disk"},
            ],
            "summary": {"total": 2, "crit": 0, "err": 0, "warn": 1},
        }

        with patch.object(main, "query_host_logs", return_value=logs_tick1):
            sub_resp = asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={
                    "client_id": "logs-client",
                    "view": "logs",
                    "log_source": "unit",
                    "log_unit": "nginx.service",
                    "log_file": "",
                    "log_severity": "warn",
                    "log_since": "6h",
                    "log_q": "disk",
                    "log_limit": 150,
                },
                cookies=self.auth_cookies,
            )
        self.assertEqual(sub_resp.status_code, 200)

        async def _test():
            api.reset_telemetry_stream_interval()
            api.set_telemetry_stream_interval(1.0)
            q = api.sse_manager.subscribe()
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                # 9 ticks * 0.5s = 4.5s -> triggers at 1.5s, 3.0s, 4.5s (3 times)
                if len(sleep_calls) >= 10:
                    raise asyncio.CancelledError

            try:
                with (
                    patch.object(
                        main,
                        "get_refresh_intervals",
                        return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0},
                    ),
                    patch.object(
                        main,
                        "query_host_logs",
                        side_effect=[logs_tick1, logs_tick1, logs_tick2],
                    ) as mock_logs,
                    patch("asyncio.sleep", side_effect=fake_sleep),
                ):
                    await api.live_sse_views_worker()

                # At stream_interval=1.0, tick_step=0.5, host_logs cadence = max(1.5, 1.0*1.5) = 1.5s
                self.assertEqual(mock_logs.call_count, 3)
                for call in mock_logs.call_args_list:
                    self.assertEqual(
                        call.kwargs,
                        {
                            "source": "unit",
                            "unit": "nginx.service",
                            "file_name": "",
                            "severity": "warn",
                            "since": "6h",
                            "q": "disk",
                            "limit": 150,
                        },
                    )

                emitted = []
                while not q.empty():
                    emitted.append(q.get_nowait())
                # Tick 1 emits logs_tick1; Tick 2 suppresses identical logs_tick1; Tick 3 emits logs_tick2
                self.assertEqual(len(emitted), 2)
                self.assertEqual(emitted[0][0], "module_update")
                self.assertEqual(emitted[0][1]["module"], "logs")
                self.assertEqual(emitted[0][1]["logs_data"], logs_tick1)
                self.assertEqual(emitted[1][0], "module_update")
                self.assertEqual(emitted[1][1]["module"], "logs")
                self.assertEqual(emitted[1][1]["logs_data"], logs_tick2)
            finally:
                api.sse_manager.unsubscribe(q)
                api.reset_telemetry_stream_interval()

        asyncio.run(_test())

    # -------------------------------------------------------------------------
    # Frontend Node VM: Auth Transport Selection, All-Module SSE Rendering,
    #                   and Keyed DOM Reconciliation Identity & Listener Safety
    # -------------------------------------------------------------------------
    def test_frontend_node_vm_on_authenticated_success_prefers_sse_no_duplicate_ws(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockEl(id) {{
  const classes = new Set();
  return {{
    id,
    style: {{}},
    dataset: {{}},
    children: [],
    textContent: '',
    innerHTML: '',
    value: '',
    addEventListener: () => {{}},
    querySelector: () => null,
    querySelectorAll: () => [],
    setAttribute: () => {{}},
    getAttribute: () => null,
    classList: {{
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f === undefined ? (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true)) : (f ? classes.add(c) : classes.delete(c), Boolean(f))),
    }},
  }};
}}

function runAuthCase(withEventSource) {{
  const elements = {{}};
  const getEl = (id) => (elements[id] || (elements[id] = createMockEl(id)));

  class MockEventSource {{
    constructor(url) {{
      this.url = url;
      this.listeners = {{}};
      MockEventSource.instances.push(this);
    }}
    addEventListener(e, fn) {{ (this.listeners[e] = this.listeners[e] || []).push(fn); }}
    removeEventListener() {{}}
    close() {{ this.closed = true; }}
  }}
  MockEventSource.instances = [];

  class MockWebSocket {{
    constructor(url) {{
      this.url = url;
      this.readyState = 1;
      MockWebSocket.instances.push(this);
    }}
    send() {{}}
    close() {{ this.readyState = 3; }}
  }}
  MockWebSocket.OPEN = 1;
  MockWebSocket.CLOSED = 3;
  MockWebSocket.instances = [];

  const winObj = {{
    WebSocket: MockWebSocket,
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
  }};
  if (withEventSource) {{
    winObj.EventSource = MockEventSource;
  }}

  const ctx = vm.createContext({{
    document: {{
      getElementById: getEl,
      createElement: (tag) => createMockEl(tag),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {{}},
    }},
    window: winObj,
    WebSocket: MockWebSocket,
    localStorage: {{ getItem: () => 'jwt_tok', setItem: () => {{}}, removeItem: () => {{}} }},
    history: {{ replaceState: () => {{}} }},
    console: console,
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    TextDecoder,
    TextEncoder,
    URLSearchParams,
    Headers,
    fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
  }});

  const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');
  vm.runInContext(appJs, ctx);
  vm.runInContext('onAuthenticatedSuccess("admin");', ctx);

  return {{
    sseCount: MockEventSource.instances.length,
    wsCount: MockWebSocket.instances.length,
    wsConnection: vm.runInContext('wsConnection', ctx),
    sseSourceNonNull: vm.runInContext('sseSource !== null', ctx),
    wsUrl: MockWebSocket.instances[0] ? MockWebSocket.instances[0].url : null,
  }};
}}

const sseCase = runAuthCase(true);
if (sseCase.sseCount !== 1) throw new Error("Expected 1 EventSource when EventSource supported, got " + sseCase.sseCount);
if (sseCase.wsCount !== 0 || sseCase.wsConnection !== null) {{
  throw new Error("Expected zero WebSockets when SSE supported, got wsCount=" + sseCase.wsCount);
}}

const wsFallbackCase = runAuthCase(false);
if (wsFallbackCase.sseCount !== 0 || wsFallbackCase.sseSourceNonNull) {{
  throw new Error("Expected no EventSource when undefined");
}}
if (wsFallbackCase.wsCount !== 1 || !wsFallbackCase.wsUrl.includes('/api/ws')) {{
  throw new Error("Expected fallback WebSocket to /api/ws, got: " + JSON.stringify(wsFallbackCase));
}}

console.log("SUCCESS_AUTH_TRANSPORT_SELECTION");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_AUTH_TRANSPORT_SELECTION", res.stdout)

    def test_frontend_node_vm_sse_module_update_all_views_update_store_and_dom(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  const attributes = {{}};
  const children = [];
  let _text = '';
  const el = {{
    id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children,
    addEventListener: () => {{}},
    appendChild: (c) => {{ children.push(c); c.parentElement = el; return c; }},
    removeChild: (c) => {{ const i = children.indexOf(c); if (i !== -1) children.splice(i, 1); return c; }},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {{
      add: (...cls) => cls.forEach(c => classes.add(c)),
      remove: (...cls) => cls.forEach(c => classes.delete(c)),
      contains: (cls) => classes.has(cls),
      toggle: (cls, force) => (force === undefined ? (classes.has(cls) ? (classes.delete(cls), false) : (classes.add(cls), true)) : (force ? classes.add(cls) : classes.delete(cls), Boolean(force))),
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(val) {{ classes.clear(); (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c)); }},
    setAttribute: (n, v) => {{ attributes[n] = String(v); }},
    getAttribute: (n) => (attributes[n] !== undefined ? attributes[n] : null),
    removeAttribute: (n) => {{ delete attributes[n]; }},
    value: '',
    disabled: false,
    get textContent() {{ return _text; }},
    set textContent(v) {{ _text = String(v); }},
    get innerHTML() {{ return _text; }},
    set innerHTML(v) {{ _text = String(v); }},
  }};
  return el;
}}

const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = createMockElement(id)));

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    MockEventSource.instances.push(this);
  }}
  addEventListener(e, fn) {{ (this.listeners[e] = this.listeners[e] || []).push(fn); }}
  removeEventListener() {{}}
  close() {{ this.closed = true; }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    for (const fn of (this.listeners[evt] || [])) {{
      fn({{ type: evt, data: JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

let fetchUrls = [];
const ctx = vm.createContext({{
  document: {{
    getElementById: getEl,
    createElement: (tag) => createMockElement('', tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
    EventSource: MockEventSource,
  }},
  localStorage: {{ getItem: () => 'tok', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder,
  TextEncoder,
  Headers,
  URLSearchParams,
  fetch: async (url) => {{ fetchUrls.push(String(url)); return {{ ok: true, status: 200, json: async () => ({{}}) }}; }},
}});

const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');
vm.runInContext(appJs, ctx);
vm.runInContext('isAuthenticated = true; initSSEStream();', ctx);
const sse = MockEventSource.instances[0];
sse.trigger('open', {{}});
const store = vm.runInContext('VigilLiveStore', ctx);
const afterOpenFetchCount = fetchUrls.length;

// 1. processes
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'processes',
  processes: {{
    processes: [{{ pid: 555, name: 'vigil-worker', username: 'vigil', cpu_percent: 18.4, memory_percent: 2.5, status: 'running', num_threads: 3 }}],
    summary: {{ total_processes: 42, running_count: 2, sleeping_count: 40 }},
  }},
}});
if (!store.getState('processes') || !getEl('processes-table-body').innerHTML.includes('vigil-worker')) {{
  throw new Error('processes SSE module_update failed to update store/DOM');
}}

// 2. services
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'services',
  services: {{
    services: [{{ unit: 'caddy.service', name: 'caddy', active_state: 'active', sub_state: 'running', description: 'Caddy Web Server' }}],
    summary: {{ total: 10, running: 9, failed: 0, inactive: 1 }},
  }},
}});
if (!store.getState('services') || !getEl('services-table-body').innerHTML.includes('caddy.service')) {{
  throw new Error('services SSE module_update failed to update store/DOM');
}}

// 3. docker
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'docker',
  docker: {{ installed: true, running: true, containers_running: 1, containers_total: 1, stacks_total: 1, images_total: 2, volumes_total: 1 }},
  containers: [{{ id: 'd111', name: 'grafana-live', image: 'grafana/grafana:latest', state: 'running', status: 'Up 10m', ports: '3000/tcp', stack: 'monitoring' }}],
  stacks: [{{ name: 'monitoring', status: 'running', running_count: 1, containers_count: 1, managed: true }}],
}});
if (!store.getState('docker') || !getEl('docker-containers-tbody').innerHTML.includes('grafana-live') || !getEl('docker-stacks-tbody').innerHTML.includes('monitoring')) {{
  throw new Error('docker SSE module_update failed to update store/DOM');
}}

// 4. security
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'security',
  security: {{
    ports: [{{ proto: 'tcp', ip: '0.0.0.0', port: 8443, is_public: true, process_name: 'caddy' }}],
    summary: {{ total: 1, public: 1, local: 0 }},
    firewall: {{ available: true, enabled: true, rules: [] }},
    ssh_security: {{ active_sessions: [], banned_ips: [], top_offenders: [], failed_attempts_total: 0 }},
  }},
}});
if (!store.getState('security') || !getEl('sec-ports-tbody').innerHTML.includes('8443')) {{
  throw new Error('security SSE module_update failed to update store/DOM');
}}

// 5. backups (includes backups + cron_jobs)
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'backups',
  backups: {{
    backup_dir: '/var/lib/vigil/backups',
    saved_targets: [{{ id: 1, name: 'appdata-cfg', source_path: '/srv/appdata', retain_count: 7 }}],
    archives: [{{ filename: 'appdata-cfg-2026.tar.gz', size_bytes: 2048, created_at: 1700000000 }}],
  }},
  cron_jobs: {{ jobs: [{{ id: 2, name: 'Nightly Appdata', task_type: 'directory_backup', cron_expression: '0 3 * * *', enabled: true }}] }},
  cron_runs: [{{ id: 12, job_id: 2, job_name: 'Nightly Appdata', status: 'success' }}],
}});
if (!store.getState('backups') || !store.getState('cron') || !getEl('backup-targets-tbody').innerHTML.includes('appdata-cfg') || !getEl('backup-archives-tbody').innerHTML.includes('appdata-cfg-2026.tar.gz') || !getEl('cron-jobs-tbody').innerHTML.includes('Nightly Appdata')) {{
  throw new Error('backups SSE module_update failed to update store/DOM');
}}

// 6. probes
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'probes',
  probes: [{{ id: 3, name: 'Edge Gateway', type: 'https', target: 'https://status.example.com', last_status: 'up', last_latency_ms: 14.2 }}],
}});
if (!store.getState('probes') || !getEl('probes-cards-grid').innerHTML.includes('Edge Gateway')) {{
  throw new Error('probes SSE module_update failed to update store/DOM');
}}

// 7. users
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'users',
  users: {{
    users: [{{ username: 'sysadmin', uid: 1000, gid: 1000, name: 'System Admin', home: '/home/sysadmin', shell: '/bin/bash', is_system: false, groups: ['sudo'] }}],
    summary: {{ total_users: 2, regular_users_count: 1, system_users_count: 1 }},
  }},
  groups: {{
    groups: [{{ name: 'sysadmin', gid: 1000, members: ['sysadmin'], is_system: false }}],
    summary: {{ total_groups: 2, regular_groups_count: 1 }},
  }},
}});
if (!store.getState('users') || !store.getState('groups') || !getEl('users-table-body').innerHTML.includes('sysadmin')) {{
  throw new Error('users SSE module_update failed to update store/DOM');
}}

// 8. audit
sse.trigger('module_update', {{
  type: 'module_update',
  module: 'audit',
  logs: [{{ id: 88, timestamp: 1700000100, event_type: 'firewall.ban', actor: 'sysadmin', severity: 'warning', ip_address: '198.51.100.9', description: 'Banned brute-force IP' }}],
  total: 1,
}});
if (!store.getState('audit') || !getEl('audit-table-body').innerHTML.includes('Banned brute-force IP')) {{
  throw new Error('audit SSE module_update failed to update store/DOM');
}}

if (fetchUrls.length !== afterOpenFetchCount) {{
  throw new Error('Expected 0 fetch reloads during SSE module updates, got: ' + JSON.stringify(fetchUrls.slice(afterOpenFetchCount)));
}}

console.log("SUCCESS_ALL_SSE_MODULES_STORE_AND_DOM");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_ALL_SSE_MODULES_STORE_AND_DOM", res.stdout)

    def test_frontend_node_vm_reconcile_keyed_tbody_preserves_identity_and_listeners(self):
        root = Path(__file__).resolve().parent.parent
        js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');

// DOM-tree-capable mock with real HTML child parsing, NamedNodeMap-like attributes,
// Text nodes (nodeType=3), Element nodes (nodeType=1), querySelectorAll, and click events.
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
    cloneNode() {{ return makeTextNode(this.nodeValue); }},
  }};
}}

function makeElement(tagName, id = '') {{
  const attrMap = new Map();
  if (id) attrMap.set('id', id);
  const childNodes = [];
  const listeners = {{}};

  function syncClassFromAttr() {{
    const raw = attrMap.get('class') || '';
    classes.clear();
    raw.split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
  }}
  function syncAttrFromClass() {{
    const joined = Array.from(classes).join(' ');
    if (joined) attrMap.set('class', joined);
    else attrMap.delete('class');
  }}
  const classes = new Set();

  const attributesProxy = new Proxy({{}}, {{
    get(_, prop) {{
      if (prop === 'length') return attrMap.size;
      const idx = Number(prop);
      if (!Number.isNaN(idx) && Number.isInteger(idx)) {{
        const entries = Array.from(attrMap.entries());
        if (idx >= 0 && idx < entries.length) {{
          return {{ name: entries[idx][0], value: entries[idx][1] }};
        }}
        return undefined;
      }}
      return undefined;
    }},
  }});

  function serializeChildren() {{
    return childNodes.map(n => {{
      if (n.nodeType === 3) return n.nodeValue;
      const attrs = Array.from(n._attrMap.entries()).map(([k, v]) => ` ${{k}}="${{v}}"`).join('');
      return `<${{n.tagName.toLowerCase()}}${{attrs}}>${{n.innerHTML}}</${{n.tagName.toLowerCase()}}>`;
    }}).join('');
  }}

  const el = {{
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    _attrMap: attrMap,
    attributes: attributesProxy,
    style: {{}},
    dataset: {{}},
    parentElement: null,
    disabled: false,
    value: '',
    get id() {{ return attrMap.get('id') || ''; }},
    set id(v) {{ attrMap.set('id', String(v)); }},
    get childNodes() {{ return childNodes; }},
    get children() {{ return childNodes.filter(n => n.nodeType === 1); }},
    get firstChild() {{ return childNodes[0] || null; }},
    appendChild(node) {{
      if (node.parentElement) node.parentElement.removeChild(node);
      childNodes.push(node);
      node.parentElement = el;
      return node;
    }},
    removeChild(node) {{
      const idx = childNodes.indexOf(node);
      if (idx !== -1) childNodes.splice(idx, 1);
      node.parentElement = null;
      return node;
    }},
    insertBefore(node, ref) {{
      if (node.parentElement) node.parentElement.removeChild(node);
      const idx = ref ? childNodes.indexOf(ref) : -1;
      if (idx !== -1) childNodes.splice(idx, 0, node);
      else childNodes.push(node);
      node.parentElement = el;
      return node;
    }},
    contains(target) {{
      let cur = target;
      while (cur) {{
        if (cur === el) return true;
        cur = cur.parentElement;
      }}
      return false;
    }},
    hasAttribute(name) {{ return attrMap.has(String(name).toLowerCase()); }},
    getAttribute(name) {{
      const k = String(name).toLowerCase();
      return attrMap.has(k) ? attrMap.get(k) : null;
    }},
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
    get textContent() {{
      return childNodes.map(n => n.textContent).join('');
    }},
    set textContent(val) {{
      childNodes.length = 0;
      if (val !== '') {{
        const tn = makeTextNode(val);
        tn.parentElement = el;
        childNodes.push(tn);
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
          const tn = makeTextNode(m[3]);
          parent.appendChild(tn);
        }} else {{
          const full = m[0];
          const tag = m[1].toLowerCase();
          if (full.startsWith('</')) {{
            for (let s = stack.length - 1; s >= 1; s--) {{
              if (stack[s].tagName.toLowerCase() === tag) {{
                stack.length = s;
                break;
              }}
            }}
          }} else {{
            const child = makeElement(tag);
            const attrs = parseAttrs(m[2] || '');
            for (const [k, v] of attrs.entries()) child.setAttribute(k, v);
            parent.appendChild(child);
            const selfClose = full.endsWith('/>') || voidTags.has(tag);
            if (!selfClose) stack.push(child);
          }}
        }}
      }}
    }},
    cloneNode(deep) {{
      const copy = makeElement(el.tagName);
      for (const [k, v] of attrMap.entries()) copy.setAttribute(k, v);
      if (deep) {{
        for (const ch of childNodes) copy.appendChild(ch.cloneNode(true));
      }}
      return copy;
    }},
    addEventListener(evt, fn) {{
      (listeners[evt] = listeners[evt] || []).push(fn);
    }},
    click() {{
      for (const fn of (listeners.click || [])) fn({{ type: 'click', target: el, currentTarget: el }});
    }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const parts = String(sel).split(',').map(s => s.trim()).filter(Boolean);
      const out = [];
      function matchesOne(node, part) {{
        if (node.nodeType !== 1) return false;
        if (part.startsWith('.')) return node.classList.contains(part.slice(1));
        if (part.startsWith('#')) return node.id === part.slice(1);
        return node.tagName.toLowerCase() === part.toLowerCase();
      }}
      function walk(node) {{
        for (const ch of node.children) {{
          if (parts.some(p => matchesOne(ch, p))) out.push(ch);
          walk(ch);
        }}
      }}
      walk(el);
      return out;
    }},
  }};
  return el;
}}

const elements = {{}};
const getEl = (id) => {{
  if (!elements[id]) {{
    const tag = id.endsWith('tbody') || id.endsWith('-body') ? 'tbody' : 'div';
    elements[id] = makeElement(tag, id);
  }}
  return elements[id];
}};

const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => makeElement(tag),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {{}},
  activeElement: null,
}};

let killModalOpens = 0;
let serviceActions = 0;

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(),
  }},
  localStorage: {{ getItem: () => 'tok', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(),
  TextDecoder,
  TextEncoder,
  Headers,
  URLSearchParams,
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
}});

const appJs = fs.readFileSync({json.dumps(str(js_path))}, 'utf-8');
vm.runInContext(appJs, ctx);

if (!ctx.canUseNativeTableDomPatching()) {{
  throw new Error('Expected canUseNativeTableDomPatching() to return true for DOM-tree mock');
}}

// Wrap action handlers to count click fires
vm.runInContext(`
  openProcessKillModal = (proc) => {{ globalThis.__killCalls = (globalThis.__killCalls || 0) + 1; }};
  handleServiceAction = (svc, act) => {{ globalThis.__svcCalls = (globalThis.__svcCalls || 0) + 1; }};
`, ctx);

// --- Part A: Live Process Updates via renderProcesses -> reconcileKeyedTbody ---
const procTbody = getEl('processes-table-body');
ctx.renderProcesses({{
  processes: [
    {{ pid: 101, name: 'python3', username: 'vigil', cpu_percent: 12.0, memory_percent: 2.0, status: 'running', num_threads: 4 }},
    {{ pid: 102, name: 'old-job', username: 'root', cpu_percent: 3.0, memory_percent: 1.0, status: 'sleeping', num_threads: 1 }},
  ],
  summary: {{ total_processes: 2, running_count: 1, sleeping_count: 1 }},
}});

const rowBefore = procTbody.children[0];
const btnBefore = rowBefore.querySelector('.btn-kill-proc');
if (!rowBefore || rowBefore.getAttribute('data-row-key') !== 'pid:101') {{
  throw new Error('Expected first row data-row-key=pid:101');
}}
if (!btnBefore) throw new Error('Expected kill button on pid:101');

// Perform 3 live updates: pid:101 changes CPU/RAM, pid:102 exits, pid:103 & pid:104 enter
ctx.renderProcesses({{
  processes: [
    {{ pid: 101, name: 'python3', username: 'vigil', cpu_percent: 65.5, memory_percent: 4.5, status: 'running', num_threads: 4 }},
    {{ pid: 103, name: 'caddy', username: 'caddy', cpu_percent: 8.1, memory_percent: 1.5, status: 'running', num_threads: 8 }},
  ],
  summary: {{ total_processes: 2, running_count: 2, sleeping_count: 0 }},
}});
ctx.renderProcesses({{
  processes: [
    {{ pid: 101, name: 'python3', username: 'vigil', cpu_percent: 82.1, memory_percent: 6.0, status: 'running', num_threads: 5 }},
    {{ pid: 103, name: 'caddy', username: 'caddy', cpu_percent: 7.0, memory_percent: 1.5, status: 'running', num_threads: 8 }},
  ],
  summary: {{ total_processes: 2, running_count: 2, sleeping_count: 0 }},
}});
ctx.renderProcesses({{
  processes: [
    {{ pid: 101, name: 'python3', username: 'vigil', cpu_percent: 5.0, memory_percent: 2.2, status: 'running', num_threads: 4 }},
    {{ pid: 103, name: 'caddy', username: 'caddy', cpu_percent: 7.0, memory_percent: 1.5, status: 'running', num_threads: 8 }},
    {{ pid: 104, name: 'sqlite', username: 'vigil', cpu_percent: 1.2, memory_percent: 0.8, status: 'sleeping', num_threads: 2 }},
  ],
  summary: {{ total_processes: 3, running_count: 2, sleeping_count: 1 }},
}});

const keysAfter = procTbody.children.map(r => r.getAttribute('data-row-key'));
if (keysAfter.join(',') !== 'pid:101,pid:103,pid:104') {{
  throw new Error('Unexpected row keys after reconciliation: ' + keysAfter.join(','));
}}

const rowAfter = procTbody.children[0];
const btnAfter = rowAfter.querySelector('.btn-kill-proc');
if (rowBefore !== rowAfter) {{
  throw new Error('Surviving <tr> object identity was NOT preserved across live process updates');
}}
if (btnBefore !== btnAfter) {{
  throw new Error('Surviving <button> object identity was NOT preserved across live process updates');
}}
if (!rowAfter.children[3].textContent.includes('5.0%')) {{
  throw new Error('Metric cell was not updated in place: ' + rowAfter.children[3].textContent);
}}

// Click preserved button once after 3 live re-renders -> must fire exactly once!
btnAfter.click();
const procClickCount = vm.runInContext('globalThis.__killCalls || 0', ctx);
if (procClickCount !== 1) {{
  throw new Error('Expected clickCount === 1 after 3 live re-renders, got ' + procClickCount);
}}

// --- Part B: Live Service Updates via renderSystemServices -> reconcileKeyedTbody ---
const svcTbody = getEl('services-table-body');
ctx.renderSystemServices({{
  services: [
    {{ unit: 'nginx.service', name: 'nginx', active_state: 'active', sub_state: 'running', description: 'Nginx Web' }},
    {{ unit: 'ssh.service', name: 'ssh', active_state: 'active', sub_state: 'running', description: 'OpenSSH' }},
  ],
  summary: {{ total: 2, running: 2, failed: 0, inactive: 0 }},
}});
const svcRowBefore = svcTbody.children[0];
const svcBtnBefore = svcRowBefore.querySelector('.btn-service-restart');

for (let i = 0; i < 3; i++) {{
  ctx.renderSystemServices({{
    services: [
      {{ unit: 'nginx.service', name: 'nginx', active_state: i === 1 ? 'reloading' : 'active', sub_state: 'running', description: 'Nginx Web v' + i }},
      {{ unit: 'cron.service', name: 'cron', active_state: 'active', sub_state: 'running', description: 'Cron Daemon' }},
    ],
    summary: {{ total: 2, running: 2, failed: 0, inactive: 0 }},
  }});
}}

const svcKeysAfter = svcTbody.children.map(r => r.getAttribute('data-row-key'));
if (svcKeysAfter.join(',') !== 'svc:nginx.service,svc:cron.service') {{
  throw new Error('Unexpected service keys after reconciliation: ' + svcKeysAfter.join(','));
}}
const svcRowAfter = svcTbody.children[0];
const svcBtnAfter = svcRowAfter.querySelector('.btn-service-restart');
if (svcRowBefore !== svcRowAfter || svcBtnBefore !== svcBtnAfter) {{
  throw new Error('Service <tr> or <button> identity was not preserved');
}}
if (!svcRowAfter.children[3].textContent.includes('Nginx Web v2')) {{
  throw new Error('Service description cell did not update in place');
}}
svcBtnAfter.click();
const svcClickCount = vm.runInContext('globalThis.__svcCalls || 0', ctx);
if (svcClickCount !== 1) {{
  throw new Error('Expected service clickCount === 1 after 3 live re-renders, got ' + svcClickCount);
}}

console.log("SUCCESS_RECONCILE_KEYED_TBODY_IDENTITY_AND_LISTENERS");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_RECONCILE_KEYED_TBODY_IDENTITY_AND_LISTENERS", res.stdout)


class TestStep1SSEIsolationGZipAndStaticCache(unittest.TestCase):
    """Tests for Step 1.4 per-subscriber SSE isolation + orphan cleanup and Step 1.5 GZip/static cache."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_step1_sse.sqlite3"
        self._orig_db = main.RAID_STATE_DB
        main.RAID_STATE_DB = self.db_path
        main.init_state_db()
        main.create_user("sseiso", "password123", email="iso@test.local")
        self.token = main.create_session("sseiso")
        self.auth_cookies = {"session_token": self.token}
        api._sse_subscriptions.clear()
        api._sse_client_queues.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)

    def tearDown(self):
        api._sse_subscriptions.clear()
        api._sse_client_queues.clear()
        api._last_sse_module_hashes.clear()
        api._last_sse_container_logs.clear()
        api.ws_manager.active_connections.clear()
        for q in list(api.sse_manager.subscribers):
            api.sse_manager.unsubscribe(q)
        api.reset_telemetry_stream_interval()
        main.RAID_STATE_DB = self._orig_db
        self.temp_dir.cleanup()

    def test_sse_per_subscriber_processes_and_logs_filter_isolation(self):
        q_a = api.sse_manager.subscribe()
        q_b = api.sse_manager.subscribe()
        api._sse_client_queues["tab-a"] = q_a
        api._sse_client_queues["tab-b"] = q_b

        with patch.object(main, "get_process_list", return_value={"processes": [{"pid": 1, "name": "memproc"}], "summary": {}}):
            asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "tab-a", "view": "processes", "proc_sort": "memory", "proc_limit": 10, "proc_q": "mem"},
                cookies=self.auth_cookies,
            )
        with patch.object(main, "get_process_list", return_value={"processes": [{"pid": 2, "name": "cpuproc"}], "summary": {}}):
            asgi_post(
                api.app,
                "/api/stream/subscribe",
                json_body={"client_id": "tab-b", "view": "processes", "proc_sort": "cpu", "proc_limit": 25, "proc_q": "cpu"},
                cookies=self.auth_cookies,
            )

        # Immediate subscribe snapshot isolation
        evt_a, data_a = q_a.get_nowait()
        self.assertEqual(evt_a, "module_update")
        self.assertEqual(data_a["processes"]["processes"][0]["name"], "memproc")
        self.assertTrue(q_a.empty())

        evt_b, data_b = q_b.get_nowait()
        self.assertEqual(evt_b, "module_update")
        self.assertEqual(data_b["processes"]["processes"][0]["name"], "cpuproc")
        self.assertTrue(q_b.empty())

        async def _test():
            # Now test worker tick isolation for logs with two different filters
            api._upsert_sse_subscription("tab-a", view="logs", log_source="unit", log_unit="nginx.service")
            api._upsert_sse_subscription("tab-b", view="logs", log_source="file", log_file="syslog")

            def fake_logs(**kwargs):
                if kwargs.get("unit") == "nginx.service":
                    return {"entries": [{"message": "nginx line"}], "summary": {"total": 1}}
                return {"entries": [{"message": "syslog line"}], "summary": {"total": 1}}

            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 4:
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 0, "raid": 0, "notifications": 0, "docker": 0}),
                patch.object(main, "query_host_logs", side_effect=fake_logs),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

            qa_msgs = []
            while not q_a.empty():
                qa_msgs.append(q_a.get_nowait())
            qb_msgs = []
            while not q_b.empty():
                qb_msgs.append(q_b.get_nowait())

            self.assertEqual(len(qa_msgs), 1)
            self.assertEqual(qa_msgs[0][1]["logs_data"]["entries"][0]["message"], "nginx line")
            self.assertEqual(len(qb_msgs), 1)
            self.assertEqual(qb_msgs[0][1]["logs_data"]["entries"][0]["message"], "syslog line")

        asyncio.run(_test())

    def test_sse_view_module_container_logs_isolation_and_orphan_cleanup(self):
        async def _test():
            q_svc = api.sse_manager.subscribe()
            q_ovw = api.sse_manager.subscribe()
            api._sse_client_queues["tab-svc"] = q_svc
            api._sse_client_queues["tab-ovw"] = q_ovw

            api._upsert_sse_subscription("tab-svc", view="services")
            api._sse_subscriptions["tab-svc"]["container_id"] = "c1"
            api._upsert_sse_subscription("tab-ovw", view="overview")
            api._sse_subscriptions["tab-ovw"]["container_id"] = "c2"

            # Orphan subscriptions: one older than 300s (pruned), one recent (kept), and mapped old (kept)
            api._sse_subscriptions["orphan-stale"] = {"view": "audit", "updated_at": time.time() - 350.0}
            api._sse_subscriptions["orphan-fresh"] = {"view": "audit", "updated_at": time.time() - 20.0}
            api._sse_subscriptions["tab-ovw"]["updated_at"] = time.time() - 400.0

            api.set_telemetry_stream_interval(1.0)
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)
                if len(sleep_calls) >= 6:  # 5 * 0.5s = 2.5s -> triggers view_modules + container_logs + system
                    raise asyncio.CancelledError

            with (
                patch.object(main, "get_refresh_intervals", return_value={"system": 1, "raid": 0, "notifications": 0, "docker": 0}),
                patch.object(api, "get_system_metrics", return_value={"cpu_percent": 12.0}),
                patch.object(main, "get_system_services", return_value={"services": [{"name": "ssh"}], "summary": {"total": 1}}),
                patch.object(main, "get_audit_logs", return_value=([], 0)),
                patch.object(main.docker_mgr, "get_container_logs", side_effect=lambda cid, _n=200: f"logs-for-{cid}"),
                patch("asyncio.sleep", side_effect=fake_sleep),
            ):
                await api.live_sse_views_worker()

            # Orphan > 300s without queue was pruned; fresh orphan and active mapped client remain
            self.assertNotIn("orphan-stale", api._sse_subscriptions)
            self.assertIn("orphan-fresh", api._sse_subscriptions)
            self.assertIn("tab-ovw", api._sse_subscriptions)

            svc_events = []
            while not q_svc.empty():
                svc_events.append(q_svc.get_nowait())
            ovw_events = []
            while not q_ovw.empty():
                ovw_events.append(q_ovw.get_nowait())

            svc_mods = [d.get("module") for e, d in svc_events if e == "module_update"]
            ovw_mods = [d.get("module") for e, d in ovw_events if e == "module_update"]
            self.assertIn("services", svc_mods)
            self.assertIn("system", svc_mods)
            self.assertNotIn("services", ovw_mods)
            self.assertIn("system", ovw_mods)

            svc_clogs = [d["container_id"] for e, d in svc_events if e == "container_logs"]
            ovw_clogs = [d["container_id"] for e, d in ovw_events if e == "container_logs"]
            self.assertEqual(svc_clogs, ["c1"])
            self.assertEqual(ovw_clogs, ["c2"])

        asyncio.run(_test())

    def test_sse_safe_gzip_middleware_and_versioned_static_cache(self):
        # 1. Versioned static asset gets immutable 1-year cache; unversioned gets no-cache
        ver_resp = asgi_get(api.app, "/static/styles.css?v=2.14.0")
        self.assertEqual(ver_resp.status_code, 200)
        self.assertEqual(ver_resp.headers.get("cache-control"), "public, max-age=31536000, immutable")

        unver_resp = asgi_get(api.app, "/static/styles.css")
        self.assertEqual(unver_resp.status_code, 200)
        self.assertEqual(unver_resp.headers.get("cache-control"), "no-cache, must-revalidate")

        # 2. GZip compresses large non-SSE responses when Accept-Encoding: gzip is sent
        gzip_resp = asgi_get(
            api.app,
            "/static/styles.css?v=2.14.0",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(gzip_resp.status_code, 200)
        self.assertEqual(gzip_resp.headers.get("content-encoding"), "gzip")

        # 3. SSE endpoints bypass GZip even with Accept-Encoding: gzip
        async def _check_sse_no_gzip():
            for path in ("/api/events", "/api/stream/events"):
                status, headers, events = await asgi_sse_client(
                    api.app,
                    path,
                    cookies=self.auth_cookies,
                    headers={"Accept-Encoding": "gzip", "Accept": "text/event-stream"},
                    max_events=1,
                )
                self.assertEqual(status, 200)
                self.assertNotEqual(headers.get("content-encoding"), "gzip")
                self.assertEqual(events[0]["event"], "snapshot")

        asyncio.run(_check_sse_no_gzip())



