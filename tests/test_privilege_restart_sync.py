import asyncio
from collections import Counter
import json
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_get, asgi_post
from tests.test_sse_stream import asgi_sse_client


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class PrivilegeRestartBootIdSyncTests(unittest.TestCase):
    """Tests for SERVER_BOOT_ID, Cache-Control: no-store, and post-restart privilege reset."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_boot_id_sync.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.create_user("bootadmin", "DashPass!123", email="boot@example.com")
        self.session_token = main.create_session("bootadmin")
        self.auth_cookies = {"session_token": self.session_token}
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()

    def tearDown(self):
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_auth_status_returns_boot_id_and_no_store_header(self):
        self.assertTrue(isinstance(api.SERVER_BOOT_ID, str) and len(api.SERVER_BOOT_ID) >= 16)

        resp_unauth = asgi_get(api.app, "/api/auth/status")
        self.assertEqual(resp_unauth.status_code, 200)
        self.assertEqual(resp_unauth.headers.get("cache-control"), "no-store")
        body_unauth = resp_unauth.json()
        self.assertFalse(body_unauth["authenticated"])
        self.assertEqual(body_unauth["boot_id"], api.SERVER_BOOT_ID)

        resp_auth = asgi_get(api.app, "/api/auth/status", cookies=self.auth_cookies)
        self.assertEqual(resp_auth.status_code, 200)
        self.assertEqual(resp_auth.headers.get("cache-control"), "no-store")
        body_auth = resp_auth.json()
        self.assertTrue(body_auth["authenticated"])
        self.assertEqual(body_auth["boot_id"], api.SERVER_BOOT_ID)

    def test_privilege_endpoints_return_boot_id_and_no_store_header(self):
        # 1. GET /api/system/privileges (even with mocked get_status)
        mocked_status = {
            "is_root": False,
            "elevated": False,
            "mode": "readonly",
            "user": "vigil",
            "groups": ["vigil"],
            "sudo_available": True,
            "remaining_seconds": 0,
            "expires_at": 0.0,
            "ttl_default_minutes": 15,
        }
        with patch.object(main.privilege_manager, "get_status", return_value=mocked_status):
            resp_get = asgi_get(api.app, "/api/system/privileges", cookies=self.auth_cookies)
        self.assertEqual(resp_get.status_code, 200)
        self.assertEqual(resp_get.headers.get("cache-control"), "no-store")
        self.assertEqual(resp_get.json()["boot_id"], api.SERVER_BOOT_ID)
        self.assertEqual(resp_get.json()["mode"], "readonly")

        # 2. POST /api/system/privileges/elevate & POST /api/system/privileges/drop
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(0)),
        ):
            resp_elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "good-sudo-password", "ttl_minutes": 15},
            )
            self.assertEqual(resp_elev.status_code, 200)
            self.assertEqual(resp_elev.headers.get("cache-control"), "no-store")
            elev_body = resp_elev.json()
            self.assertTrue(elev_body["elevated"])
            self.assertEqual(elev_body["mode"], "sudo")
            self.assertEqual(elev_body["boot_id"], api.SERVER_BOOT_ID)

            resp_drop = asgi_post(
                api.app,
                "/api/system/privileges/drop",
                cookies=self.auth_cookies,
            )
            self.assertEqual(resp_drop.status_code, 200)
            self.assertEqual(resp_drop.headers.get("cache-control"), "no-store")
            drop_body = resp_drop.json()
            self.assertFalse(drop_body["elevated"])
            self.assertEqual(drop_body["mode"], "readonly")
            self.assertEqual(drop_body["boot_id"], api.SERVER_BOOT_ID)

    def test_sse_events_snapshot_includes_boot_id(self):
        async def _check_sse():
            status, _headers, events = await asgi_sse_client(
                api.app,
                "/api/events",
                cookies=self.auth_cookies,
                max_events=1,
            )
            self.assertEqual(status, 200)
            self.assertEqual(events[0]["event"], "snapshot")
            payload = json.loads(events[0]["data"])
            self.assertEqual(payload["type"], "snapshot")
            self.assertEqual(payload["boot_id"], api.SERVER_BOOT_ID)

        asyncio.run(_check_sse())

        # Also verify sse_event_generator attaches SERVER_BOOT_ID even when _build_full_snapshot is mocked
        async def _check_sse_mocked_snapshot():
            with patch.object(api, "_build_full_snapshot", return_value={"type": "snapshot", "system": {}}):
                status, _headers, events = await asgi_sse_client(
                    api.app,
                    "/api/events",
                    cookies=self.auth_cookies,
                    max_events=1,
                )
            self.assertEqual(status, 200)
            payload = json.loads(events[0]["data"])
            self.assertEqual(payload["boot_id"], api.SERVER_BOOT_ID)

        asyncio.run(_check_sse_mocked_snapshot())

    def test_simulated_server_restart_resets_privileges_and_rotates_boot_id(self):
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(0)),
        ):
            elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "good-sudo-password", "ttl_minutes": 15},
            )
            self.assertEqual(elev.status_code, 200)
            self.assertEqual(elev.json()["mode"], "sudo")
            self.assertGreater(elev.json()["remaining_seconds"], 0)
            old_boot_id = elev.json()["boot_id"]

        # Simulate server restart / host reboot: in-memory sessions cleared & SERVER_BOOT_ID rotated
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()

        new_boot_id = "restarted99887766"
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(api, "SERVER_BOOT_ID", new_boot_id),
        ):
            resp_priv = asgi_get(
                api.app, "/api/system/privileges", cookies=self.auth_cookies
            )
            self.assertEqual(resp_priv.status_code, 200)
            self.assertEqual(resp_priv.headers.get("cache-control"), "no-store")
            priv_body = resp_priv.json()
            self.assertEqual(priv_body["mode"], "readonly")
            self.assertFalse(priv_body["elevated"])
            self.assertEqual(priv_body["remaining_seconds"], 0)
            self.assertEqual(priv_body["boot_id"], new_boot_id)
            self.assertNotEqual(priv_body["boot_id"], old_boot_id)

            resp_auth = asgi_get(
                api.app, "/api/auth/status", cookies=self.auth_cookies
            )
            self.assertEqual(resp_auth.status_code, 200)
            self.assertEqual(resp_auth.json()["boot_id"], new_boot_id)

            async def _check_reconnected_sse():
                status, _headers, events = await asgi_sse_client(
                    api.app,
                    "/api/events",
                    cookies=self.auth_cookies,
                    max_events=1,
                )
                self.assertEqual(status, 200)
                snap = json.loads(events[0]["data"])
                self.assertEqual(snap["boot_id"], new_boot_id)

            asyncio.run(_check_reconnected_sse())


class HostPlatformHostnameContractTests(unittest.TestCase):
    """Verify #host-hostname-detail HTML uniqueness, placement, and backend metric parity."""

    def test_index_html_has_unique_host_hostname_detail_inside_host_platform_card(self):
        repo_root = Path(__file__).resolve().parent.parent
        html_text = (repo_root / "static" / "index.html").read_text(encoding="utf-8")

        all_ids = re.findall(r"""\bid=["']([^"']+)["']""", html_text)
        duplicates = {elem_id: cnt for elem_id, cnt in Counter(all_ids).items() if cnt > 1}
        self.assertEqual(duplicates, {}, f"Duplicate HTML IDs detected: {duplicates}")
        self.assertIn("host-hostname-detail", all_ids)

        card_match = re.search(
            r'<article[^>]*id="host-platform-card"[^>]*>(.*?)</article>',
            html_text,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(card_match, "#host-platform-card missing from static/index.html")
        card_html = card_match.group(1)
        self.assertIn('class="host-telemetry-grid"', card_html)
        self.assertIn('id="host-hostname-detail"', card_html)

    def test_backend_system_metrics_includes_hostname(self):
        with (
            patch.object(main.psutil, "cpu_percent", return_value=5.0),
            patch.object(main, "get_storage_metrics", return_value=[]),
            patch.object(main, "get_services_summary", return_value={"total": 0, "active": 0, "failed": 0}),
            patch.object(main, "get_network_metrics", return_value={}),
            patch.object(main, "get_all_disks_smart_metrics", return_value=[]),
            patch.object(main, "get_hardware_thermal_metrics", return_value={}),
        ):
            metrics = main.get_system_metrics_data()
        expected_hostname = platform.node() or "localhost"
        self.assertEqual(metrics.get("hostname"), expected_hostname)


class PrivilegeRestartFrontendNodeVMTests(unittest.TestCase):
    """Execute static/app.js in Node VM to verify boot_id sync, reconnect/visibility/online resync,
    60s countdown reconciliation, 403 immediate reset, pollUntilServerRestarts, and hostname rendering."""

    def test_frontend_privilege_restart_sync_and_hostname_in_node_vm(self):
        repo_root = Path(__file__).resolve().parent.parent
        app_js_path = repo_root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const appJsCode = fs.readFileSync({json.dumps(str(app_js_path))}, 'utf8');

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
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

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    const isHidden = ['modal-sudo-elevate', 'sudo-modal-reason', 'sudo-auth-mode-note', 'btn-drop-sudo-privileges', 'sudo-modal-feedback'].includes(id);
    const privSvg = {{ innerHTML: '' }};
    const el = {{
      id,
      value: id === 'sudo-ttl-select' ? '15' : '',
      textContent: '',
      innerHTML: '',
      disabled: false,
      style: {{}},
      dataset: {{}},
      attrs: {{}},
      classList: makeClassList(isHidden ? ['hidden'] : []),
      get className() {{ return ''; }},
      set className(v) {{}},
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k] ?? null; }},
      removeAttribute(k) {{ delete this.attrs[k]; }},
      focus() {{}},
      addEventListener() {{}},
      querySelector(sel) {{ return sel === 'svg.priv-icon' ? privSvg : null; }},
      querySelectorAll() {{ return []; }},
      appendChild() {{}},
    }};
    elements[id] = el;
  }}
  return elements[id];
}}

const docListeners = {{}};
const winListeners = {{}};
const intervals = [];
const clearedIntervals = [];
let nextTimerId = 1;
let reloadCount = 0;
const fetchCalls = [];
let fetchImpl = async () => ({{ ok: true, status: 200, json: async () => ({{}}) }});

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.listeners = {{}};
    this.closed = false;
    MockEventSource.instances.push(this);
  }}
  addEventListener(evt, fn) {{
    if (!this.listeners[evt]) this.listeners[evt] = [];
    this.listeners[evt].push(fn);
  }}
  close() {{ this.closed = true; }}
  trigger(evt, data) {{
    if (evt === 'open' && this.onopen) this.onopen({{ type: 'open' }});
    if (evt === 'error' && this.onerror) this.onerror({{ type: 'error' }});
    for (const fn of this.listeners[evt] || []) {{
      fn({{ type: evt, data: typeof data === 'string' ? data : JSON.stringify(data) }});
    }}
  }}
}}
MockEventSource.instances = [];

class MockHeaders {{
  constructor(init = {{}}) {{
    this.map = {{}};
    if (init) {{
      for (const [k, v] of Object.entries(init)) this.map[String(k).toLowerCase()] = String(v);
    }}
  }}
  has(k) {{ return Object.prototype.hasOwnProperty.call(this.map, String(k).toLowerCase()); }}
  set(k, v) {{ this.map[String(k).toLowerCase()] = String(v); }}
  get(k) {{ return this.map[String(k).toLowerCase()]; }}
}}

const mockDocument = {{
  visibilityState: 'visible',
  getElementById: getEl,
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener(evt, fn) {{
    if (!docListeners[evt]) docListeners[evt] = [];
    docListeners[evt].push(fn);
  }},
}};

const mockWindow = {{
  location: {{
    protocol: 'http:',
    host: 'localhost:8000',
    hash: '',
    pathname: '/',
    reload() {{ reloadCount += 1; }},
  }},
  addEventListener(evt, fn) {{
    if (!winListeners[evt]) winListeners[evt] = [];
    winListeners[evt].push(fn);
  }},
  setTimeout: (fn) => {{ return nextTimerId++; }},
  clearTimeout: () => {{}},
  setInterval: (fn, ms) => {{
    const id = nextTimerId++;
    intervals.push({{ id, fn, ms, cleared: false }});
    return id;
  }},
  clearInterval: (id) => {{
    clearedIntervals.push(id);
    const entry = intervals.find((x) => x.id === id);
    if (entry) entry.cleared = true;
  }},
  requestAnimationFrame: (cb) => cb(),
  EventSource: MockEventSource,
}};

const ctx = vm.createContext({{
  console,
  Set,
  Map,
  Array,
  Object,
  String,
  Number,
  Boolean,
  Math,
  Date,
  JSON,
  Promise,
  Error,
  Headers: MockHeaders,
  URLSearchParams,
  TextDecoder,
  TextEncoder,
  document: mockDocument,
  window: mockWindow,
  setTimeout: mockWindow.setTimeout,
  clearTimeout: mockWindow.clearTimeout,
  setInterval: mockWindow.setInterval,
  clearInterval: mockWindow.clearInterval,
  requestAnimationFrame: mockWindow.requestAnimationFrame,
  localStorage: {{ getItem: () => 'tok-test', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  fetch: async (url, opts = {{}}) => {{
    fetchCalls.push({{ url, opts }});
    return fetchImpl(url, opts);
  }},
}});

vm.runInContext(appJsCode, ctx);

const toasts = [];
ctx.showToast = (t) => toasts.push(t);
const win = ctx.window;

function makeJsonResp(status, body) {{
  const raw = JSON.stringify(body);
  return {{
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(raw),
    text: async () => raw,
    clone() {{ return makeJsonResp(status, body); }},
  }};
}}

async function runAll() {{
  // -------------------------------------------------------------------------
  // 1. boot_id rotation via SSE snapshot clears active sudo badge & timer
  // -------------------------------------------------------------------------
  win.setIsAuthenticated(true);
  win.setLastKnownServerBootId('boot-1');
  const activeSudo = {{ mode: 'sudo', elevated: true, remaining_seconds: 600, boot_id: 'boot-1', user: 'vigil' }};
  win.setPrivilegeStatus(activeSudo);
  win.renderPrivilegeStatus(activeSudo);
  win.startPrivilegeCountdownTimer();
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Admin · 10m');
  const firstTimerCount = intervals.length;

  fetchCalls.length = 0;
  toasts.length = 0;
  fetchImpl = async (url) => {{
    if (url === '/api/system/privileges') {{
      return makeJsonResp(200, {{ mode: 'readonly', elevated: false, remaining_seconds: 0, boot_id: 'boot-2', user: 'vigil' }});
    }}
    return makeJsonResp(200, {{}});
  }};

  win.handleSSESnapshot({{ type: 'snapshot', boot_id: 'boot-2', system: {{ hostname: 'edge-host-01' }} }});
  await new Promise((r) => setTimeout(r, 20));

  assert.strictEqual(win.getLastKnownServerBootId(), 'boot-2');
  assert.strictEqual(intervals[firstTimerCount - 1].cleared, true, 'countdown timer must stop on boot_id rotation');
  assert(fetchCalls.some((c) => c.url === '/api/system/privileges' && c.opts.cache === 'no-store'));
  assert.strictEqual(win.getPrivilegeStatus().mode, 'readonly');
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Read-Only');
  assert.strictEqual(getEl('host-hostname-detail').textContent, 'edge-host-01');
  assert(toasts.some((t) => t.title === 'Admin Session Cleared'));

  // -------------------------------------------------------------------------
  // 2. Hostname fallback ("--") and live telemetry patching
  // -------------------------------------------------------------------------
  vm.runInContext('renderSystemMetrics({{ cpu_percent: 10, memory: {{}}, disk: {{}}, network: {{}} }});', ctx);
  assert.strictEqual(getEl('host-hostname-detail').textContent, '--');
  win.handleSSETelemetry({{ hostname: 'edge-host-02', cpu_percent: 25 }});
  assert.strictEqual(getEl('host-hostname-detail').textContent, 'edge-host-02');

  // -------------------------------------------------------------------------
  // 3. SSE disconnect -> reconnect triggers fetchPrivilegeStatus('reconnect')
  // -------------------------------------------------------------------------
  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 300, boot_id: 'boot-2', user: 'vigil' }});
  win.renderPrivilegeStatus(win.getPrivilegeStatus());
  fetchCalls.length = 0;
  toasts.length = 0;
  fetchImpl = async (url) => {{
    if (url === '/api/system/privileges') {{
      return makeJsonResp(200, {{ mode: 'readonly', elevated: false, remaining_seconds: 0, boot_id: 'boot-2', user: 'vigil' }});
    }}
    return makeJsonResp(200, {{}});
  }};

  vm.runInContext('initSSEStream();', ctx);
  const sseInst = MockEventSource.instances[MockEventSource.instances.length - 1];
  sseInst.trigger('open');
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges').length, 0, 'initial SSE open should not duplicate fetch');

  sseInst.trigger('error');
  sseInst.trigger('open');
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges' && c.opts.cache === 'no-store').length, 1);
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Read-Only');
  assert(toasts.some((t) => t.title === 'Admin Session Ended'));

  // -------------------------------------------------------------------------
  // 4. visibilitychange (visible) & window online triggers reconcile when sudo
  // -------------------------------------------------------------------------
  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 300, boot_id: 'boot-2', user: 'vigil' }});
  fetchCalls.length = 0;
  mockDocument.visibilityState = 'hidden';
  for (const fn of docListeners['visibilitychange'] || []) fn();
  assert.strictEqual(fetchCalls.length, 0);

  mockDocument.visibilityState = 'visible';
  for (const fn of docListeners['visibilitychange'] || []) fn();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges').length, 1);

  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 300, boot_id: 'boot-2', user: 'vigil' }});
  fetchCalls.length = 0;
  for (const fn of winListeners['online'] || []) fn();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges').length, 1);

  // -------------------------------------------------------------------------
  // 5. 60s periodic reconciliation (2nd 30s tick) & single expiry toast
  // -------------------------------------------------------------------------
  fetchCalls.length = 0;
  toasts.length = 0;
  fetchImpl = async (url) => {{
    if (url === '/api/system/privileges') {{
      return makeJsonResp(200, {{ mode: 'sudo', elevated: true, remaining_seconds: 30, boot_id: 'boot-2', user: 'vigil' }});
    }}
    return makeJsonResp(200, {{}});
  }};
  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 90, boot_id: 'boot-2', user: 'vigil' }});
  win.startPrivilegeCountdownTimer();
  const countdownEntry = intervals[intervals.length - 1];

  // Tick 1 (30s): remaining -> 60, no reconcile yet
  countdownEntry.fn();
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges').length, 0);

  // Tick 2 (60s): remaining -> 30, triggers periodic reconcile
  countdownEntry.fn();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.filter((c) => c.url === '/api/system/privileges').length, 1);

  // Tick 3 (90s): remaining -> 0, switches to readonly, suppresses duplicate toast from fetchPrivilegeStatus
  fetchImpl = async (url) => {{
    if (url === '/api/system/privileges') {{
      return makeJsonResp(200, {{ mode: 'readonly', elevated: false, remaining_seconds: 0, boot_id: 'boot-2', user: 'vigil' }});
    }}
    return makeJsonResp(200, {{}});
  }};
  countdownEntry.fn();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(countdownEntry.cleared, true);
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Read-Only');
  assert.strictEqual(toasts.filter((t) => t.title === 'Sudo Session Expired').length, 1, 'must emit exactly one expiry toast');

  // -------------------------------------------------------------------------
  // 6. apiFetch() 403 PRIVILEGE_REQUIRED resets UI BEFORE modal & stays Read-Only on cancel
  // -------------------------------------------------------------------------
  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 400, boot_id: 'boot-2', user: 'vigil' }});
  win.renderPrivilegeStatus(win.getPrivilegeStatus());
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Admin · 7m');

  let labelWhenModalOpened = null;
  const origOpenModal = ctx.openSudoElevateModal;
  ctx.openSudoElevateModal = (...args) => {{
    labelWhenModalOpened = getEl('nav-privilege-label').textContent;
    return origOpenModal(...args);
  }};

  fetchImpl = async () => makeJsonResp(403, {{ code: 'PRIVILEGE_REQUIRED', reason: 'expired', action: 'docker.prune' }});
  const apiPromise = ctx.apiFetch('/api/docker/prune', {{ method: 'POST' }});
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(labelWhenModalOpened, 'Read-Only', 'label must reset BEFORE sudo modal opens');

  // Cancel the sudo modal
  ctx.closeSudoElevateModal(false);
  const resp403 = await apiPromise;
  assert.strictEqual(resp403.status, 403);
  assert.strictEqual(win.getPrivilegeStatus().mode, 'readonly');
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Read-Only');

  // -------------------------------------------------------------------------
  // 7. pollUntilServerRestarts waits for NEW boot_id (never premature reload on same boot_id)
  // -------------------------------------------------------------------------
  reloadCount = 0;
  let pollStep = 0;
  fetchImpl = async (url) => {{
    pollStep += 1;
    if (pollStep <= 3) return makeJsonResp(200, {{ authenticated: true, boot_id: 'boot-old' }});
    if (pollStep === 4) throw new Error('ECONNREFUSED');
    if (pollStep === 5) return makeJsonResp(200, {{ authenticated: true, boot_id: 'boot-old' }});
    return makeJsonResp(200, {{ authenticated: true, boot_id: 'boot-new' }});
  }};

  const restartTimerId = win.pollUntilServerRestarts('boot-old');
  const restartEntry = intervals.find((x) => x.id === restartTimerId);
  for (let i = 0; i < 5; i++) {{
    await restartEntry.fn();
    assert.strictEqual(reloadCount, 0, 'must NOT reload while boot_id matches previousBootId (step ' + (i + 1) + ')');
  }}
  await restartEntry.fn();
  assert.strictEqual(reloadCount, 1, 'must reload once new boot_id is observed');
  assert.strictEqual(restartEntry.cleared, true);

  // Legacy fallback: previousBootId absent -> must wait for sawServerDown before reloading
  reloadCount = 0;
  let legacyStep = 0;
  fetchImpl = async () => {{
    legacyStep += 1;
    if (legacyStep <= 2) return makeJsonResp(200, {{ authenticated: true }});
    if (legacyStep === 3) return makeJsonResp(502, {{ detail: 'restarting' }});
    return makeJsonResp(200, {{ authenticated: true }});
  }};
  const legacyTimerId = win.pollUntilServerRestarts(null);
  const legacyEntry = intervals.find((x) => x.id === legacyTimerId);
  await legacyEntry.fn();
  await legacyEntry.fn();
  assert.strictEqual(reloadCount, 0, 'legacy poll must not reload before server goes down');
  await legacyEntry.fn(); // 502 -> sawServerDown = true
  assert.strictEqual(reloadCount, 0);
  await legacyEntry.fn(); // 200 after down -> reload
  assert.strictEqual(reloadCount, 1);
  assert.strictEqual(legacyEntry.cleared, true);

  // -------------------------------------------------------------------------
  // 8. applyReleaseUpdate clears local sudo state immediately & polls with previous boot_id
  // -------------------------------------------------------------------------
  win.setLastKnownServerBootId('boot-pre-update');
  win.setPrivilegeStatus({{ mode: 'sudo', elevated: true, remaining_seconds: 300, boot_id: 'boot-pre-update', user: 'vigil' }});
  win.renderPrivilegeStatus(win.getPrivilegeStatus());
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Admin · 5m');

  fetchImpl = async (url) => {{
    if (url === '/api/update/apply') return makeJsonResp(200, {{ status: 'updating' }});
    return makeJsonResp(200, {{ authenticated: true, boot_id: 'boot-pre-update' }});
  }};
  const preIntervals = intervals.length;
  await ctx.applyReleaseUpdate();
  assert.strictEqual(win.getPrivilegeStatus().mode, 'readonly');
  assert.strictEqual(getEl('nav-privilege-label').textContent, 'Read-Only');
  assert.strictEqual(intervals.length, preIntervals + 1, 'applyReleaseUpdate should start pollUntilServerRestarts');
  // Cleanup timer created by applyReleaseUpdate
  intervals[intervals.length - 1].cleared = true;
}}

runAll().then(() => {{
  console.log('NODE_VM_PRIVILEGE_RESTART_SYNC_OK');
}}).catch((err) => {{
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
            msg=f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("NODE_VM_PRIVILEGE_RESTART_SYNC_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
