"""Frontend tests for Zero-Refresh SSE Live Streaming, Carbon Obsidian Multi-Theme,
Bento Overview Layout, Topbar Live Stream Pill, Zero-Flicker Guards, and SSE Watchdog.
"""

import json
from pathlib import Path
import re
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "static"
INDEX_HTML = STATIC_DIR / "index.html"
STYLES_CSS = STATIC_DIR / "styles.css"
APP_JS = STATIC_DIR / "app.js"


class TestUIRedesignAndZeroRefreshLive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_content = INDEX_HTML.read_text(encoding="utf-8")
        cls.css_content = STYLES_CSS.read_text(encoding="utf-8")
        cls.js_content = APP_JS.read_text(encoding="utf-8")

    def test_html_contains_live_pill_theme_toggle_and_clickable_health_cards(self):
        # Topbar Live Stream Status Pill & Theme Switcher
        self.assertIn('id="topbar-live-pill"', self.html_content)
        self.assertIn('id="topbar-live-pill-text"', self.html_content)
        self.assertIn('id="topbar-live-cadence"', self.html_content)
        self.assertIn('id="btn-theme-toggle"', self.html_content)
        self.assertIn('id="theme-toggle-label"', self.html_content)

        # Clickable 5-card Overview Health Status Ribbon
        for target in ("raid", "containers", "notifications", "services", "packages"):
            self.assertRegex(
                self.html_content,
                rf'class="status-ribbon-item is-interactive"[^>]*data-nav-target="{target}"[^>]*role="button"[^>]*tabindex="0"',
            )

        # Container Logs modal label changed from Auto-refresh (3s) to Live stream
        self.assertIn("<span>Live stream</span>", self.html_content)
        self.assertNotIn("Auto-refresh (3s)", self.html_content)

    def test_css_multi_theme_bento_grid_and_zero_clutter_rules(self):
        # Balanced CSS braces (no unclosed or extra braces)
        depth = 0
        min_depth = 0
        for ch in self.css_content:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < min_depth:
                    min_depth = depth
        self.assertEqual(min_depth, 0, "styles.css has stray closing brace")
        self.assertEqual(depth, 0, "styles.css has unclosed opening brace")

        # Themes
        self.assertIn("--bg-body: #090b10;", self.css_content)
        self.assertIn('[data-theme="slate"]', self.css_content)
        self.assertIn('[data-theme="light"]', self.css_content)
        self.assertIn("--bg-body: #f5f7fb;", self.css_content)

        # Topbar (56px / 32px controls), Sidebar (248px), and Mobile <= 768px Bento collapse
        self.assertIn("width: 248px;", self.css_content)
        self.assertIn("min-height: 56px;", self.css_content)
        self.assertIn("height: 32px;", self.css_content)
        self.assertIn("@media (max-width: 768px)", self.css_content)
        self.assertIn("grid-template-columns: 1fr !important;", self.css_content)

        # Bento Overview 12-column Grid
        bento_match = re.search(r"\.metrics-grid\.overview-flow-grid\s*\{([^}]+)\}", self.css_content)
        self.assertIsNotNone(bento_match)
        self.assertIn("grid-template-columns: repeat(12, minmax(0, 1fr))", bento_match.group(1))
        self.assertIn("grid-column: span 12;", self.css_content)
        self.assertIn("grid-column: span 6;", self.css_content)

        # Expanded Zero-Clutter Live Stream UI hidden selectors
        zero_idx = self.css_content.find("Zero-Clutter Live Stream UI")
        self.assertNotEqual(zero_idx, -1)
        zero_section = self.css_content[zero_idx : zero_idx + 1200]
        for sel in (
            "#btn-refresh-storage-pools",
            "#refresh-host-logs-btn",
            "#refresh-logs-btn",
            "#btn-refresh-service-logs",
            "#last-updated",
            ".module-last-updated",
            ".overview-inline-toolbar",
        ):
            self.assertIn(sel, zero_section)

    def test_node_vm_theme_switcher_and_live_pill_transitions(self):
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockEl(id, tagName = 'DIV') {{
  const classes = new Set();
  const attrs = {{}};
  const children = [];
  let _text = '';
  let _html = '';
  const el = {{
    id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children,
    value: '',
    clientWidth: 600,
    clientHeight: 150,
    getBoundingClientRect: () => ({{ width: 600, height: 150 }}),
    getContext: () => ({{
      save: () => {{}}, restore: () => {{}}, scale: () => {{}}, clearRect: () => {{}},
      fillRect: () => {{}}, strokeRect: () => {{}}, beginPath: () => {{}}, moveTo: () => {{}},
      lineTo: () => {{}}, stroke: () => {{}}, fill: () => {{}}, closePath: () => {{}},
      rect: () => {{}}, clip: () => {{}}, fillText: () => {{}},
      createLinearGradient: () => ({{ addColorStop: () => {{}} }}),
    }}),
    addEventListener: () => {{}},
    appendChild: (c) => {{ children.push(c); return c; }},
    insertBefore: (c, ref) => {{ const idx = ref ? children.indexOf(ref) : -1; if (idx === -1) children.push(c); else children.splice(idx, 0, c); return c; }},
    removeChild: (c) => {{ const idx = children.indexOf(c); if (idx !== -1) children.splice(idx, 1); return c; }},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {{
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      contains: (x) => classes.has(x),
      toggle: (x, f) => {{ if (f === undefined) {{ f = !classes.has(x); }} if (f) classes.add(x); else classes.delete(x); return f; }},
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(v) {{ classes.clear(); String(v || '').split(/\\s+/).filter(Boolean).forEach(x => classes.add(x)); }},
    setAttribute: (k, v) => {{ attrs[k] = String(v); }},
    getAttribute: (k) => attrs[k] !== undefined ? attrs[k] : null,
    get textContent() {{ return _text; }},
    set textContent(v) {{ _text = String(v); }},
    get innerHTML() {{ return _html; }},
    set innerHTML(v) {{ _html = String(v); }},
  }};
  return el;
}}

const els = {{}};
const getEl = (id) => (els[id] || (els[id] = createMockEl(id)));
const storage = {{}};
const docAttrs = {{}};
const sandbox = {{
  document: {{
    documentElement: {{
      setAttribute: (k, v) => {{ docAttrs[k] = String(v); }},
      getAttribute: (k) => docAttrs[k] || null,
    }},
    getElementById: getEl,
    createElement: (t) => createMockEl('', t),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout, clearTimeout,
    setInterval: () => 1, clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(0), cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{
    getItem: (k) => storage[k] || null,
    setItem: (k, v) => {{ storage[k] = String(v); }},
    removeItem: (k) => {{ delete storage[k]; }},
  }},
  TextDecoder, TextEncoder, Headers, URLSearchParams, console,
  setTimeout, clearTimeout,
  setInterval: () => 1, clearInterval: () => {{}},
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8'), sandbox);

// 1. Theme switcher cycles obsidian -> slate -> light -> obsidian and persists
if (sandbox.applyVigilTheme('slate') !== 'slate') throw new Error('Expected slate theme');
if (docAttrs['data-theme'] !== 'slate' || storage['vigil_theme'] !== 'slate') {{
  throw new Error('Slate theme did not persist');
}}
if (getEl('theme-toggle-label').textContent !== 'Slate') {{
  throw new Error('Theme label not updated to Slate');
}}
if (sandbox.cycleVigilTheme() !== 'light') throw new Error('Expected cycle to light');
if (docAttrs['data-theme'] !== 'light' || storage['vigil_theme'] !== 'light') {{
  throw new Error('Light theme did not persist');
}}
if (sandbox.cycleVigilTheme() !== 'obsidian') throw new Error('Expected cycle back to obsidian');

// Invalid theme names safely fall back to obsidian
if (sandbox.applyVigilTheme('invalid-theme') !== 'obsidian') {{
  throw new Error('Expected invalid theme name to fall back to obsidian');
}}
if (docAttrs['data-theme'] !== 'obsidian' || storage['vigil_theme'] !== 'obsidian') {{
  throw new Error('Invalid theme fallback did not persist obsidian');
}}
if (sandbox.applyVigilTheme('') !== 'obsidian' || sandbox.applyVigilTheme(null) !== 'obsidian') {{
  throw new Error('Empty/null theme did not fall back to obsidian');
}}

// 2. Topbar Live Pill transitions (is-live, is-paused, is-reconnecting) + telemetry cadence update without mutating #last-updated
const pill = getEl('topbar-live-pill');
const pillText = getEl('topbar-live-pill-text');
const pillCadence = getEl('topbar-live-cadence');
const lastUpdated = getEl('last-updated');
lastUpdated.textContent = 'Pinned';

sandbox.updateTopbarLivePill('live', 0.5, 'high');
if (!pill.classList.contains('is-live') || pillText.textContent !== 'LIVE' || pillCadence.textContent !== '0.5s') {{
  throw new Error('Expected live pill 0.5s: ' + pill.className + ' ' + pillCadence.textContent);
}}

sandbox.handleSSETelemetry({{
  cpu: {{ percent: 41.2 }},
  stream_interval: 2.0,
  stream_speed: 'low',
}});
if (pillCadence.textContent !== '2.0s') {{
  throw new Error('Telemetry did not update live cadence to 2.0s: ' + pillCadence.textContent);
}}
if (lastUpdated.textContent !== 'Pinned') {{
  throw new Error('handleSSETelemetry mutated #last-updated!');
}}

sandbox.applyTaskMgrSpeed('paused');
if (!pill.classList.contains('is-paused') || pillText.textContent !== 'PAUSED' || pillCadence.textContent !== '--') {{
  throw new Error('Paused state failed: ' + pill.className + ' ' + pillText.textContent + ' ' + pillCadence.textContent);
}}

sandbox.applyTaskMgrSpeed('normal');
sandbox.updateTopbarLivePill('reconnecting');
if (!pill.classList.contains('is-reconnecting') || pillText.textContent !== 'RECONNECTING' || pillCadence.textContent !== '--') {{
  throw new Error('Reconnecting state failed: ' + pill.className + ' ' + pillText.textContent);
}}

console.log('THEME_AND_PILL_OK');
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"STDERR: {res.stderr}\nSTDOUT: {res.stdout}")
        self.assertIn("THEME_AND_PILL_OK", res.stdout)

    def test_node_vm_zero_refresh_sse_handlers_subtabs_flicker_guard_and_watchdog(self):
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function createMockEl(id, tagName = 'DIV') {{
  const classes = new Set();
  const attrs = {{}};
  const children = [];
  let _text = '';
  let _html = '';
  let _htmlWrites = 0;
  const el = {{
    id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children,
    value: '',
    disabled: false,
    scrollTop: 0,
    scrollHeight: 200,
    clientHeight: 200,
    addEventListener: () => {{}},
    appendChild: (c) => {{ children.push(c); return c; }},
    insertBefore: (c, ref) => {{ const idx = ref ? children.indexOf(ref) : -1; if (idx === -1) children.push(c); else children.splice(idx, 0, c); return c; }},
    removeChild: (c) => {{ const idx = children.indexOf(c); if (idx !== -1) children.splice(idx, 1); return c; }},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {{
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      contains: (x) => classes.has(x),
      toggle: (x, f) => {{ if (f === undefined) {{ f = !classes.has(x); }} if (f) classes.add(x); else classes.delete(x); return f; }},
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(v) {{ classes.clear(); String(v || '').split(/\\s+/).filter(Boolean).forEach(x => classes.add(x)); }},
    setAttribute: (k, v) => {{ attrs[k] = String(v); }},
    getAttribute: (k) => attrs[k] !== undefined ? attrs[k] : null,
    get textContent() {{ return _text; }},
    set textContent(v) {{ _text = String(v); }},
    get innerHTML() {{ return _html; }},
    set innerHTML(v) {{ _html = String(v); _htmlWrites += 1; }},
    getHtmlWrites: () => _htmlWrites,
  }};
  return el;
}}

const els = {{}};
const getEl = (id) => (els[id] || (els[id] = createMockEl(id)));
const subscribeCalls = [];
const timeoutScheduled = [];
const eventSources = [];

class MockEventSource {{
  constructor(url) {{
    this.url = url;
    this.readyState = 1;
    this.listeners = {{}};
    eventSources.push(this);
  }}
  addEventListener(type, cb) {{
    this.listeners[type] = this.listeners[type] || [];
    this.listeners[type].push(cb);
  }}
  emit(type, payload) {{
    (this.listeners[type] || []).forEach(cb => cb({{ data: JSON.stringify(payload) }}));
  }}
  close() {{ this.readyState = 2; }}
}}
MockEventSource.CONNECTING = 0;
MockEventSource.OPEN = 1;
MockEventSource.CLOSED = 2;

const sandbox = {{
  document: {{
    activeElement: null,
    documentElement: {{ setAttribute: () => {{}}, getAttribute: () => 'obsidian' }},
    getElementById: getEl,
    createElement: (t) => createMockEl('', t),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    EventSource: MockEventSource,
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    history: {{ replaceState: () => {{}} }},
    addEventListener: () => {{}},
    setTimeout: (fn, ms) => {{ timeoutScheduled.push({{ fn, ms }}); return timeoutScheduled.length; }},
    clearTimeout: () => {{}},
    setInterval: () => 1, clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(0), cancelAnimationFrame: () => {{}},
  }},
  history: {{ replaceState: () => {{}} }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  TextDecoder, TextEncoder, Headers, URLSearchParams, console,
  setTimeout: (fn, ms) => {{ timeoutScheduled.push({{ fn, ms }}); return timeoutScheduled.length; }},
  clearTimeout: () => {{}},
  setInterval: () => 1, clearInterval: () => {{}},
  fetch: async (url, opts) => {{
    if (String(url).includes('/api/stream/subscribe')) {{
      subscribeCalls.push(JSON.parse(opts.body));
    }}
    return {{ ok: true, status: 200, json: async () => ({{ logs: [] }}) }};
  }},
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8'), sandbox);

sandbox.window.setIsAuthenticated(true);
sandbox.initSSEStream();
const es = eventSources[0];
if (!es) throw new Error('EventSource was not instantiated');
es.onopen();

// 1. Snapshot enriches services_summary, packages_summary, stream_meta
es.emit('snapshot', {{
  services_summary: {{ running: 14, failed: 1, total: 22 }},
  packages_summary: {{ supported: true, total: 5, security_count: 2, reboot_required: true }},
  stream_meta: {{ interval: 0.5, speed: 'high', server_time: 1234.5 }},
}});
if (getEl('overview-services-summary').textContent !== '14 Running, 1 Failed') {{
  throw new Error('Snapshot did not hydrate services summary: ' + getEl('overview-services-summary').textContent);
}}
if (getEl('overview-packages-badge').textContent !== 'REBOOT REQ') {{
  throw new Error('Snapshot did not hydrate packages badge: ' + getEl('overview-packages-badge').textContent);
}}
if (getEl('topbar-live-cadence').textContent !== '0.5s') {{
  throw new Error('Snapshot did not hydrate live cadence: ' + getEl('topbar-live-cadence').textContent);
}}

// 2. RAID module_update updates storage mounts, hardware_disks SMART cache, and thermals
es.emit('module_update', {{
  module: 'raid',
  raid: {{ status: 'clean', devices: [{{ device: '/dev/sda', state: 'active' }}] }},
  disks: [{{ device: '/dev/sda1', mountpoint: '/', fstype: 'ext4', percent: 45, used: 100, total: 200, free: 100 }}],
  hardware_disks: [{{ device: '/dev/sda', model: 'NVMe Pro', temperature_c: 36, passed: true }}],
  thermals: {{ cpu_package_c: 47.2 }},
}});
if (!getEl('storage-mounts-tbody').innerHTML.includes('/dev/sda1')) {{
  throw new Error('RAID module_update did not render storage mounts');
}}
if (getEl('cpu-temp-badge').textContent !== '47.2°C') {{
  throw new Error('RAID module_update did not update thermals badge: ' + getEl('cpu-temp-badge').textContent);
}}

// Zero-flicker guard skips duplicate storage mounts render
const writesBeforeMountDup = getEl('storage-mounts-tbody').getHtmlWrites();
sandbox.renderStorageMounts([{{ device: '/dev/sda1', mountpoint: '/', fstype: 'ext4', percent: 45, used: 100, total: 200, free: 100 }}]);
if (getEl('storage-mounts-tbody').getHtmlWrites() !== writesBeforeMountDup) {{
  throw new Error('Zero-flicker guard did not skip redundant storage mounts render');
}}

// 3. Docker module_update renders images, volumes, networks, registries, and updates
es.emit('module_update', {{
  module: 'docker',
  docker: {{ installed: true, running: true }},
  images: [{{ id: 'sha256:abc', repository: 'nginx', tag: 'alpine', size: '40MB', created: 'today' }}],
  volumes: [{{ name: 'pg_data', driver: 'local', scope: 'local', mountpoint: '/var/lib/docker/volumes/pg_data' }}],
  networks: [{{ id: 'net123', name: 'app_net', driver: 'bridge', scope: 'local', internal: false }}],
  registries: [{{ id: 'reg1', name: 'GHCR', url: 'ghcr.io', token_configured: true }}],
  updates: {{ updates: [{{ container_id: 'c1', container_name: 'web', image: 'nginx', update_available: true, can_update: true }}], config: {{ frequency: 'daily' }} }},
}});
if (!getEl('docker-images-tbody').innerHTML.includes('nginx')) throw new Error('Docker images not rendered');
if (!getEl('docker-volumes-tbody').innerHTML.includes('pg_data')) throw new Error('Docker volumes not rendered');
if (!getEl('docker-networks-tbody').innerHTML.includes('app_net')) throw new Error('Docker networks not rendered');
const updTbody = getEl('docker-updates-tbody');
const updContent = updTbody.innerHTML + updTbody.children.map(c => c.innerHTML || '').join('');
if (!updContent.includes('web')) throw new Error('Docker updates not rendered');

// 4. Packages module_update renders updates, installed, python, and instant switchViewTab('packages') skips HTTP refetch
es.emit('module_update', {{
  module: 'packages',
  packages_summary: {{ supported: true, total: 1, security_count: 1, reboot_required: false }},
  reboot: {{ reboot_required: false, packages: [] }},
  updates: {{ total_updates: 1, security_updates: 1, standard_updates: 0, updates: [{{ package: 'openssl', is_security: true, current_version: '3.0.1', candidate_version: '3.0.2', origin: 'Debian-Security' }}] }},
  installed: {{ total: 1, page: 1, limit: 50, packages: [{{ name: 'bash', version: '5.2', architecture: 'amd64', status: 'installed' }}] }},
  python: {{ python_version: '3.11.9', summary: {{ total: 1, direct: 1, updates_available: 0, major_held: 0 }}, packages: [{{ name: 'fastapi', installed_version: '0.115.0', is_direct: true }}] }},
}});
if (!getEl('pkg-updates-tbody').innerHTML.includes('openssl')) throw new Error('Packages updates not rendered');
if (!getEl('pkg-installed-tbody').innerHTML.includes('bash')) throw new Error('Installed packages not rendered');
if (!getEl('pkg-python-tbody').innerHTML.includes('fastapi')) throw new Error('Python packages not rendered');

// Subtab-aware subscribe on switching packages subtab
sandbox.switchViewTab('packages', false);
sandbox.switchPackagesSubtab('python');
const lastSub = subscribeCalls[subscribeCalls.length - 1];
if (!lastSub || lastSub.view !== 'packages' || lastSub.subtab !== 'python') {{
  throw new Error('Expected packages/python subscription, got: ' + JSON.stringify(lastSub));
}}

// 5. Service Logs SSE subscription, live streaming into #service-logs-content, and clear on close
(async () => {{
  await sandbox.openServiceLogsModal('nginx.service');
  const openSub = subscribeCalls[subscribeCalls.length - 1];
  if (!openSub || openSub.service_name !== 'nginx.service' || openSub.clear_service_logs !== false) {{
    throw new Error('openServiceLogsModal did not subscribe to service_logs: ' + JSON.stringify(openSub));
  }}
  es.emit('service_logs', {{ type: 'service_logs', service_name: 'nginx.service', logs: 'journal line 1\\njournal line 2' }});
  if (getEl('service-logs-content').textContent !== 'journal line 1\\njournal line 2') {{
    throw new Error('service_logs SSE event did not update #service-logs-content');
  }}
  sandbox.closeServiceLogsModal();
  const closeSub = subscribeCalls[subscribeCalls.length - 1];
  if (!closeSub || closeSub.clear_service_logs !== true || closeSub.service_name !== null) {{
    throw new Error('closeServiceLogsModal did not clear service_logs subscription: ' + JSON.stringify(closeSub));
  }}

  // 6. SSE Watchdog schedules reconnect on CLOSED
  es.readyState = MockEventSource.CLOSED;
  es.onerror();
  if (timeoutScheduled.length === 0) {{
    throw new Error('SSE reconnect watchdog did not schedule reconnect on EventSource.CLOSED');
  }}

  // 7. Edge cases: null/empty payloads and service_logs mismatch/empty fallback
  sandbox.handleSSESnapshot(null);
  sandbox.handleSSEModuleUpdate(null);
  es.emit('module_update', {{
    module: 'raid',
    raid: {{ status: 'none', devices: [] }},
    disks: [],
    hardware_disks: [],
    thermals: {{}},
  }});
  es.emit('module_update', {{
    module: 'packages',
    packages_summary: {{ supported: true, total: 0, security_count: 0, reboot_required: false }},
    reboot: {{ reboot_required: false, packages: [] }},
    updates: {{ total_updates: 0, security_updates: 0, standard_updates: 0, updates: [] }},
    installed: {{ total: 0, page: 1, limit: 50, packages: [] }},
    python: {{ python_version: '3.11.9', summary: {{ total: 0, direct: 0, updates_available: 0, major_held: 0 }}, packages: [] }},
  }});
  if (!getEl('pkg-updates-tbody').innerHTML.includes('All packages are up to date')) {{
    throw new Error('Empty packages updates state did not render cleanly');
  }}

  await sandbox.openServiceLogsModal('postgres.service');
  // Mismatched service_name must be ignored
  es.emit('service_logs', {{ type: 'service_logs', service_name: 'other.service', logs: 'WRONG' }});
  if (getEl('service-logs-content').textContent === 'WRONG') {{
    throw new Error('Mismatched service_logs event overwrote active modal!');
  }}
  // Empty logs string falls back cleanly
  es.emit('service_logs', {{ type: 'service_logs', service_name: 'postgres.service', logs: '' }});
  if (getEl('service-logs-content').textContent !== 'No recent journal entries recorded for this service unit.') {{
    throw new Error('Empty service_logs fallback text incorrect: ' + getEl('service-logs-content').textContent);
  }}
  sandbox.closeServiceLogsModal();

  console.log('ZERO_REFRESH_SSE_OK');
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"STDERR: {res.stderr}\nSTDOUT: {res.stdout}")
        self.assertIn("ZERO_REFRESH_SSE_OK", res.stdout)

    def test_node_vm_overview_kpi_strip_keyboard_and_click_navigation(self):
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

const ribbonHandlers = {{}};
const ribbonEl = {{
  addEventListener: (evt, cb) => {{ ribbonHandlers[evt] = cb; }},
}};
const navTargets = [];
const sandbox = {{
  document: {{
    documentElement: {{ setAttribute: () => {{}}, getAttribute: () => 'obsidian' }},
    getElementById: (id) => ({{
      id, style: {{}}, dataset: {{}}, children: [], value: '',
      addEventListener: () => {{}},
      classList: {{ add: () => {{}}, remove: () => {{}}, contains: () => false, toggle: () => false }},
      setAttribute: () => {{}}, getAttribute: () => null,
    }}),
    createElement: () => ({{ style: {{}}, classList: {{ add: () => {{}}, remove: () => {{}} }}, addEventListener: () => {{}} }}),
    querySelector: (sel) => (sel === '.overview-status-ribbon' ? ribbonEl : null),
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    history: {{ replaceState: () => {{}} }},
    addEventListener: () => {{}},
    setTimeout, clearTimeout,
    setInterval: () => 1, clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(0), cancelAnimationFrame: () => {{}},
  }},
  history: {{ replaceState: () => {{}} }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  TextDecoder, TextEncoder, Headers, URLSearchParams, console,
  setTimeout, clearTimeout,
  setInterval: () => 1, clearInterval: () => {{}},
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8'), sandbox);

// Override switchViewTab after load to record navigation targets
sandbox.switchViewTab = (target) => {{ navTargets.push(target); }};
sandbox.initDashboard();
navTargets.length = 0;

if (!ribbonHandlers.click || !ribbonHandlers.keydown) {{
  throw new Error('Overview KPI ribbon listeners not attached by initDashboard');
}}

function makeCardTarget(navTarget, isButton = false) {{
  const card = {{ getAttribute: (k) => (k === 'data-nav-target' ? navTarget : null) }};
  return {{
    closest: (sel) => {{
      if (sel === 'button') return isButton ? {{}} : null;
      if (sel === '.status-ribbon-item[data-nav-target]') return card;
      return null;
    }},
  }};
}}

// Click on KPI card navigates
ribbonHandlers.click({{ target: makeCardTarget('raid', false) }});
// Click on inner button does not double-trigger ribbon card handler
ribbonHandlers.click({{ target: makeCardTarget('raid', true) }});
// Enter and Space keys navigate and preventDefault
let prevented = 0;
ribbonHandlers.keydown({{ key: 'Enter', target: makeCardTarget('services'), preventDefault: () => {{ prevented += 1; }} }});
ribbonHandlers.keydown({{ key: ' ', target: makeCardTarget('packages'), preventDefault: () => {{ prevented += 1; }} }});
// Unrelated key is ignored
ribbonHandlers.keydown({{ key: 'Tab', target: makeCardTarget('notifications'), preventDefault: () => {{ prevented += 1; }} }});

if (JSON.stringify(navTargets) !== JSON.stringify(['raid', 'services', 'packages'])) {{
  throw new Error('Unexpected KPI nav targets: ' + JSON.stringify(navTargets));
}}
if (prevented !== 2) {{
  throw new Error('Expected preventDefault on Enter & Space, got ' + prevented);
}}
console.log('KPI_STRIP_NAV_OK');
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"STDERR: {res.stderr}\nSTDOUT: {res.stdout}")
        self.assertIn("KPI_STRIP_NAV_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
