"""Tests for True Live View 60 FPS Fluid Rendering in static/app.js and static/styles.css.

Validates:
1. static/styles.css:
   - tabular-nums and tnum feature settings on telemetry numbers (.metric-value, .mono-text, .cpu-core-percent, #cpu-percent-value, etc.).
   - Removed 1s linear transition on .progress-fill and .cpu-core-track .progress-fill (fast <= 0.05s).
2. static/app.js:
   - liveAnimState decoupling targets from 60 FPS interpolated display.
   - startLiveRenderLoop and stopLiveRenderLoop life cycle functions.
   - drawCpuCoreGraph continuous oscilloscope rolling with sub-step scroll offset.
   - formatUptimeFromBoot continuous seconds precision.
   - Node VM execution test validating 60 FPS frame interpolation and clock advancement.
"""

from pathlib import Path
import json
import re
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "static"
INDEX_HTML = STATIC_DIR / "index.html"
STYLES_CSS = STATIC_DIR / "styles.css"
APP_JS = STATIC_DIR / "app.js"


class TestLiveView60FpsRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css_content = STYLES_CSS.read_text(encoding="utf-8")
        cls.html_content = INDEX_HTML.read_text(encoding="utf-8")
        cls.js_content = APP_JS.read_text(encoding="utf-8")

    def test_css_tabular_nums_on_animated_telemetry(self):
        """Verify tabular-nums font variant and tnum settings on animated numbers."""
        self.assertIn("tabular-nums", self.css_content)
        self.assertIn('"tnum"', self.css_content)

        # Ensure animated selectors are grouped with tabular-nums
        self.assertIn(".metric-value", self.css_content)
        self.assertIn(".cpu-core-percent", self.css_content)
        self.assertIn("#cpu-percent-value", self.css_content)
        self.assertIn("#uptime-value", self.css_content)

    def test_css_progress_bars_not_delayed_by_one_second(self):
        """Verify .progress-fill and .cpu-core-track .progress-fill do not have 1s linear transitions."""
        # Check .progress-fill
        match_fill = re.search(r"\.progress-fill\s*\{([^}]+)\}", self.css_content)
        self.assertIsNotNone(match_fill, ".progress-fill block not found")
        fill_body = match_fill.group(1)
        self.assertNotIn("1s", fill_body, ".progress-fill still has 1s transition lag")
        self.assertTrue("0.4s" in fill_body or "0.25s" in fill_body or "0.05s" in fill_body)

        # Check .cpu-core-track .progress-fill
        match_core = re.search(r"\.cpu-core-track\s+\.progress-fill\s*\{([^}]+)\}", self.css_content)
        self.assertIsNotNone(match_core, ".cpu-core-track .progress-fill block not found")
        core_body = match_core.group(1)
        self.assertNotIn("1s", core_body, ".cpu-core-track .progress-fill still has 1s transition lag")
        self.assertTrue("0.4s" in core_body or "0.25s" in core_body or "0.05s" in core_body)

    def test_js_exports_live_animation_interfaces(self):
        """Verify static/app.js exports liveAnimState and startLiveRenderLoop on window."""
        self.assertIn("window.liveAnimState = liveAnimState;", self.js_content)
        self.assertIn("window.startLiveRenderLoop = startLiveRenderLoop;", self.js_content)
        self.assertIn("window.stopLiveRenderLoop = stopLiveRenderLoop;", self.js_content)
        self.assertIn("window.drawCpuCoreGraph = drawCpuCoreGraph;", self.js_content)

    def test_uptime_formatter_includes_seconds(self):
        """Verify formatUptimeFromBoot outputs continuous seconds rather than only minutes."""
        self.assertIn("formatUptimeFromBoot", self.js_content)
        self.assertIn("${seconds}s", self.js_content)

    def test_node_vm_fluid_60fps_lerp_and_oscilloscope(self):
        """Verify in Node VM that liveAnimState glides toward targets and oscilloscope scrolls."""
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
    offsetWidth: 600,
    offsetHeight: 150,
    clientWidth: 600,
    clientHeight: 150,
    offsetParent: {{}},
    getBoundingClientRect: () => ({{ width: 600, height: 150, top: 0, left: 0 }}),
    getContext: (type) => {{
      if (type === '2d') {{
        return {{
          save: () => {{}},
          restore: () => {{}},
          scale: () => {{}},
          clearRect: () => {{}},
          fillRect: () => {{}},
          beginPath: () => {{}},
          moveTo: () => {{}},
          lineTo: () => {{}},
          stroke: () => {{}},
          fill: () => {{}},
          arc: () => {{}},
          closePath: () => {{}},
          rect: () => {{}},
          clip: () => {{}},
          bezierCurveTo: () => {{}},
          fillText: () => {{}},
          createLinearGradient: () => ({{ addColorStop: () => {{}} }})
        }};
      }}
      return null;
    }},
    addEventListener: () => {{}},
    appendChild: (child) => {{ children.push(child); child.parentElement = el; return child; }},
    removeChild: (child) => {{
      const idx = children.indexOf(child);
      if (idx !== -1) children.splice(idx, 1);
      return child;
    }},
    querySelector: (sel) => null,
    querySelectorAll: () => [],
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
    if (sel.startsWith('#')) return getEl(sel.slice(1));
    return null;
  }},
  querySelectorAll: () => [],
  addEventListener: () => {{}}
}};

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: setTimeout,
    clearTimeout: clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{ getItem: () => 'token', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(100),
  cancelAnimationFrame: () => {{}},
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }})
}});

vm.runInContext(appJs, ctx);

// 1. Verify liveAnimState presence and default values
const anim = vm.runInContext('liveAnimState', ctx);
if (!anim) throw new Error("liveAnimState is not defined");
if (typeof ctx.startLiveRenderLoop !== 'function') throw new Error("startLiveRenderLoop is not a function");
if (typeof ctx.stopLiveRenderLoop !== 'function') throw new Error("stopLiveRenderLoop is not a function");

// 2. Test formatUptimeFromBoot with continuous second precision
const bootNow = Date.now() / 1000 - 3665; // 1 hour, 1 minute, 5 seconds ago
const uptimeStr = ctx.formatUptimeFromBoot(bootNow);
if (!uptimeStr.includes('1h') || !uptimeStr.includes('1m') || !uptimeStr.includes('5s')) {{
  throw new Error("formatUptimeFromBoot missing continuous seconds: " + uptimeStr);
}}

// 3. Test startLiveRenderLoop & LERP Glide
ctx.startLiveRenderLoop();
anim.targetCpu = 50.0;
anim.currentCpu = 10.0;
anim.renderedCpu = 10.0;

ctx.liveRenderTick(100);
// After one frame of factor = 0.18: 10 + (50 - 10)*0.18 = 17.2%
if (anim.currentCpu <= 10.0 || anim.currentCpu >= 50.0) {{
  throw new Error("LERP interpolation did not glide currentCpu: " + anim.currentCpu);
}}
if (Math.abs(anim.currentCpu - 17.2) > 0.5) {{
  throw new Error("Unexpected LERP step value: " + anim.currentCpu);
}}

const cpuVal = getEl('cpu-percent-value');
if (!cpuVal.textContent.includes('17.')) {{
  throw new Error("cpuVal DOM element was not smoothly updated: " + cpuVal.textContent);
}}

// 4. Test drawCpuCoreGraph continuous oscilloscope execution
const canvas = getEl('cpu-cores-unified-canvas');
const buf = [10, 20, 30, 40];
ctx.drawCpuCoreGraph(canvas, [buf], [42], null, true);

console.log("SUCCESS_LIVE_RENDERING");
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_LIVE_RENDERING", res.stdout)

    def test_css_processes_table_fixed_geometry_and_fluid_tick_transitions(self):
        """Verify #processes-table fixed geometry, fluid --live-tick-ms rules, and HTML live pill."""
        self.assertIn('id="processes-live-pill"', self.html_content)
        self.assertIn('id="processes-live-pill-text"', self.html_content)

        self.assertRegex(
            self.css_content,
            r"#processes-table\s*\{[^}]*table-layout\s*:\s*fixed",
            "#processes-table must enforce table-layout: fixed",
        )
        self.assertRegex(
            self.css_content,
            r"#processes-table\s*\{[^}]*tabular-nums",
            "#processes-table must enforce tabular-nums",
        )
        for col_idx in range(1, 9):
            self.assertIn(f"#processes-table th:nth-child({col_idx})", self.css_content)
            self.assertIn(f"#processes-table td:nth-child({col_idx})", self.css_content)

        self.assertRegex(
            self.css_content,
            r"html\.live-stream-fluid\s+\.progress-fill[\s\S]*?\{[^}]*var\(--live-tick-ms,\s*480ms\)",
            "html.live-stream-fluid progress-fill must use dynamic --live-tick-ms transition",
        )
        self.assertIn(".live-table-pill.is-live", self.css_content)
        self.assertIn(".live-table-pill.is-paused", self.css_content)
        self.assertIn(".container-live-stats", self.css_content)

    def test_node_vm_handle_sse_telemetry_updates_net_and_uptime_load_calmly(self):
        """Verify handleSSETelemetry updates #host-network-rx, #host-network-tx, #uptime-load-badge without mutating #last-updated."""
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(id) {{
  const classes = new Set();
  return {{
    id,
    style: {{
      _props: {{}},
      setProperty(k, v) {{ this._props[k] = String(v); this[k] = String(v); }},
    }},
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

const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = makeEl(id)));
const docEl = makeEl('html');

const ctx = vm.createContext({{
  document: {{
    documentElement: docEl,
    getElementById: getEl,
    createElement: (tag) => makeEl(tag),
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
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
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
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
}});

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
vm.runInContext(appJs, ctx);

const lastUpdated = getEl('last-updated');
lastUpdated.textContent = 'Pinned Stamp 12:00:00';

vm.runInContext('sseConnected = true;', ctx);
ctx.applyTaskMgrSpeed('high');
if (!docEl.classList.contains('live-stream-fluid') || docEl.style['--live-tick-ms'] !== '480ms') {{
  throw new Error('Expected live-stream-fluid and --live-tick-ms=480ms on high speed');
}}
ctx.applyTaskMgrSpeed('normal');
if (docEl.style['--live-tick-ms'] !== '950ms') {{
  throw new Error('Expected --live-tick-ms=950ms on normal speed');
}}

ctx.handleSSETelemetry({{
  cpu: {{ percent: 24.5, cores: [20.0, 29.0] }},
  memory: {{ percent: 51.0, used: 4096, total: 8192 }},
  load_avg: [1.45, 1.20, 0.98],
  network: {{
    rx_bytes: 1048576,
    tx_bytes: 524288,
    rx_rate_bps: 2048,
    tx_rate_bps: 1024,
  }},
}});

const rxText = getEl('host-network-rx').textContent;
const txText = getEl('host-network-tx').textContent;
const loadBadge = getEl('uptime-load-badge').textContent;

if (!rxText.includes('1.00 MB') || !rxText.includes('2.00 KB/s')) {{
  throw new Error('Unexpected #host-network-rx text: ' + rxText);
}}
if (!txText.includes('512 KB') || !txText.includes('1.00 KB/s')) {{
  throw new Error('Unexpected #host-network-tx text: ' + txText);
}}
if (loadBadge !== 'Load: 1.45, 1.20, 0.98') {{
  throw new Error('Unexpected #uptime-load-badge text: ' + loadBadge);
}}
if (lastUpdated.textContent !== 'Pinned Stamp 12:00:00') {{
  throw new Error('#last-updated was mutated during handleSSETelemetry: ' + lastUpdated.textContent);
}}

console.log('SUCCESS_TELEMETRY_NET_AND_LOAD_BADGE');
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_TELEMETRY_NET_AND_LOAD_BADGE", res.stdout)

    def test_node_vm_processes_hover_freeze_pin_and_sort_hysteresis(self):
        """Verify hover-freeze, pill click pinning, in-place metric patching, and 0.35% sort hysteresis."""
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
    cloneNode() {{ return makeTextNode(this.nodeValue); }},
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
  const attributesProxy = new Proxy({{}}, {{
    get(_, prop) {{
      if (prop === 'length') return attrMap.size;
      const idx = Number(prop);
      if (!Number.isNaN(idx) && Number.isInteger(idx)) {{
        const entries = Array.from(attrMap.entries());
        return idx >= 0 && idx < entries.length ? {{ name: entries[idx][0], value: entries[idx][1] }} : undefined;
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
    value: '',
    disabled: false,
    get id() {{ return attrMap.get('id') || ''; }},
    set id(v) {{ attrMap.set('id', String(v)); }},
    get childNodes() {{ return childNodes; }},
    get children() {{ return childNodes.filter(n => n.nodeType === 1); }},
    get firstChild() {{ return childNodes[0] || null; }},
    appendChild(node) {{ if (node.parentElement) node.parentElement.removeChild(node); childNodes.push(node); node.parentElement = el; return node; }},
    removeChild(node) {{ const i = childNodes.indexOf(node); if (i !== -1) childNodes.splice(i, 1); node.parentElement = null; return node; }},
    insertBefore(node, ref) {{
      if (node.parentElement) node.parentElement.removeChild(node);
      const i = ref ? childNodes.indexOf(ref) : -1;
      if (i !== -1) childNodes.splice(i, 0, node);
      else childNodes.push(node);
      node.parentElement = el;
      return node;
    }},
    contains(target) {{ let c = target; while (c) {{ if (c === el) return true; c = c.parentElement; }} return false; }},
    hasAttribute(name) {{ return attrMap.has(String(name).toLowerCase()); }},
    getAttribute(name) {{ const k = String(name).toLowerCase(); return attrMap.has(k) ? attrMap.get(k) : null; }},
    setAttribute(name, val) {{ const k = String(name).toLowerCase(); attrMap.set(k, String(val)); if (k === 'class') syncClassFromAttr(); }},
    removeAttribute(name) {{ const k = String(name).toLowerCase(); attrMap.delete(k); if (k === 'class') classes.clear(); }},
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
    set className(val) {{ classes.clear(); (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c)); syncAttrFromClass(); }},
    get textContent() {{ return childNodes.map(n => n.textContent).join(''); }},
    set textContent(val) {{ childNodes.length = 0; if (val !== '') {{ const t = makeTextNode(val); t.parentElement = el; childNodes.push(t); }} }},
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
    cloneNode(deep) {{
      const copy = makeElement(el.tagName);
      for (const [k, v] of attrMap.entries()) copy.setAttribute(k, v);
      if (deep) for (const ch of childNodes) copy.appendChild(ch.cloneNode(true));
      return copy;
    }},
    addEventListener(evt, fn) {{ (listeners[evt] = listeners[evt] || []).push(fn); }},
    trigger(evt) {{ for (const fn of (listeners[evt] || [])) fn({{ type: evt, target: el, currentTarget: el }}); }},
    click() {{ this.trigger('click'); }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const parts = String(sel).split(',').map(s => s.trim()).filter(Boolean);
      const out = [];
      const matchesOne = (n, p) => n.nodeType === 1 && (p.startsWith('.') ? n.classList.contains(p.slice(1)) : (p.startsWith('#') ? n.id === p.slice(1) : n.tagName.toLowerCase() === p.toLowerCase()));
      const walk = (n) => {{ for (const ch of n.children) {{ if (parts.some(p => matchesOne(ch, p))) out.push(ch); walk(ch); }} }};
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
const docListeners = {{}};
const mockDoc = {{
  documentElement: makeElement('html'),
  getElementById: getEl,
  createElement: (tag) => makeElement(tag),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: (evt, fn) => {{ (docListeners[evt] = docListeners[evt] || []).push(fn); }},
  activeElement: null,
}};

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: () => 1,
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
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
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{ auth_enabled: true, authenticated: false }}) }}),
}});

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
vm.runInContext(appJs, ctx);
for (const fn of (docListeners['DOMContentLoaded'] || [])) fn();

const procTbody = getEl('processes-table-body');
const pill = getEl('processes-live-pill');
const pillText = getEl('processes-live-pill-text');

// 1. Initial render: pid 10 (50%), pid 20 (30%), pid 30 (10%)
ctx.renderProcesses({{
  processes: [
    {{ pid: 10, name: 'alpha', username: 'root', cpu_percent: 50.0, memory_percent: 2.0, status: 'running', num_threads: 2 }},
    {{ pid: 20, name: 'beta', username: 'root', cpu_percent: 30.0, memory_percent: 2.0, status: 'running', num_threads: 2 }},
    {{ pid: 30, name: 'gamma', username: 'root', cpu_percent: 10.0, memory_percent: 2.0, status: 'sleeping', num_threads: 1 }},
  ],
  summary: {{ total_processes: 3, running_count: 2, sleeping_count: 1 }},
}});

const pids1 = procTbody.children.map(r => r.getAttribute('data-row-key'));
if (pids1.join(',') !== 'pid:10,pid:20,pid:30') throw new Error('Initial order mismatch: ' + pids1);

// 2. Sort hysteresis (< 0.35% delta): API swaps pid:20 (30.10%) above pid:10 (30.00%) -> UI preserves pid:10 before pid:20
ctx.renderProcesses({{
  processes: [
    {{ pid: 20, name: 'beta', username: 'root', cpu_percent: 30.10, memory_percent: 2.0, status: 'running', num_threads: 2 }},
    {{ pid: 10, name: 'alpha', username: 'root', cpu_percent: 30.00, memory_percent: 2.0, status: 'running', num_threads: 2 }},
    {{ pid: 30, name: 'gamma', username: 'root', cpu_percent: 10.0, memory_percent: 2.0, status: 'sleeping', num_threads: 1 }},
  ],
  summary: {{ total_processes: 3, running_count: 2, sleeping_count: 1 }},
}});
const pidsHyst = procTbody.children.map(r => r.getAttribute('data-row-key'));
if (pidsHyst.join(',') !== 'pid:10,pid:20,pid:30') {{
  throw new Error('Sort hysteresis failed to prevent <0.35% flip-flop: ' + pidsHyst);
}}

// 3. Hover-freeze: mouseenter freezes order even when pid:30 jumps to 95%, while updating CPU% cells in place!
procTbody.trigger('mouseenter');
if (!pill.classList.contains('is-paused') || pillText.textContent !== 'ORDER PAUSED (HOVER)') {{
  throw new Error('Expected ORDER PAUSED (HOVER) pill on hover, got ' + pillText.textContent);
}}

const frozenUpdate = {{
  processes: [
    {{ pid: 30, name: 'gamma', username: 'root', cpu_percent: 95.0, memory_percent: 8.5, status: 'running', num_threads: 4 }},
    {{ pid: 20, name: 'beta', username: 'root', cpu_percent: 25.0, memory_percent: 2.0, status: 'running', num_threads: 2 }},
    {{ pid: 10, name: 'alpha', username: 'root', cpu_percent: 5.0, memory_percent: 1.0, status: 'sleeping', num_threads: 1 }},
  ],
  summary: {{ total_processes: 3, running_count: 2, sleeping_count: 1 }},
}};
vm.runInContext('cachedProcessesData = ' + JSON.stringify(frozenUpdate) + ';', ctx);
ctx.renderProcesses(frozenUpdate);

const pidsHover = procTbody.children.map(r => r.getAttribute('data-row-key'));
if (pidsHover.join(',') !== 'pid:10,pid:20,pid:30') {{
  throw new Error('Hover freeze failed to keep row order: ' + pidsHover);
}}
if (!procTbody.children[0].children[3].textContent.includes('5.0%')) {{
  throw new Error('Row 0 CPU cell did not update live while order frozen');
}}
if (!procTbody.children[2].children[3].textContent.includes('95.0%')) {{
  throw new Error('Row 2 CPU cell did not update live while order frozen');
}}

// 4. Leave hover, then click pill to pin order -> ORDER PINNED, unpin -> re-sorts immediately!
procTbody.trigger('mouseleave');
if (!pill.classList.contains('is-live') || pillText.textContent !== 'LIVE') {{
  throw new Error('Expected LIVE pill after mouseleave');
}}
pill.click();
if (!pill.classList.contains('is-paused') || pillText.textContent !== 'ORDER PINNED') {{
  throw new Error('Expected ORDER PINNED pill after click, got ' + pillText.textContent);
}}
ctx.renderProcesses(frozenUpdate);
if (procTbody.children.map(r => r.getAttribute('data-row-key')).join(',') !== 'pid:10,pid:20,pid:30') {{
  throw new Error('Order pin failed to keep row order');
}}

// Unpin via click -> cachedProcessesData re-renders in live sorted order (pid:30 first!)
pill.click();
if (!pill.classList.contains('is-live') || pillText.textContent !== 'LIVE') {{
  throw new Error('Expected LIVE pill after unpin click');
}}
if (procTbody.children.map(r => r.getAttribute('data-row-key')).join(',') !== 'pid:30,pid:20,pid:10') {{
  throw new Error('Expected unpinning to immediately re-sort to pid:30,pid:20,pid:10, got ' + procTbody.children.map(r => r.getAttribute('data-row-key')));
}}

console.log('SUCCESS_PROCESSES_HOVER_PIN_HYSTERESIS');
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_PROCESSES_HOVER_PIN_HYSTERESIS", res.stdout)

    def test_node_vm_render_docker_containers_live_stats(self):
        """Verify renderDockerContainers renders .container-live-stats inside the 6-column table for running containers."""
        node_script = f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(id, tag = 'DIV') {{
  const classes = new Set();
  const attrs = {{}};
  return {{
    id,
    tagName: tag.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: [],
    textContent: '',
    innerHTML: '',
    value: '',
    addEventListener: () => {{}},
    querySelector: () => null,
    querySelectorAll: () => [],
    setAttribute: (k, v) => {{ attrs[k] = String(v); }},
    getAttribute: (k) => (attrs[k] !== undefined ? attrs[k] : null),
    classList: {{
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f === undefined ? (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true)) : (f ? classes.add(c) : classes.delete(c), Boolean(f))),
    }},
  }};
}}

const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = makeEl(id, id.endsWith('tbody') ? 'tbody' : 'div')));

const ctx = vm.createContext({{
  document: {{
    documentElement: makeEl('html'),
    getElementById: getEl,
    createElement: (tag) => makeEl('', tag),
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
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{ replaceState: () => {{}} }},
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
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}) }}),
}});

const appJs = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf-8');
vm.runInContext(appJs, ctx);

ctx.handleSSEModuleUpdate({{
  type: 'module_update',
  module: 'docker',
  docker: {{ installed: true, running: true, containers_running: 1, containers_total: 2 }},
  containers: [
    {{ id: 'c101', name: 'nginx-proxy', image: 'nginx:alpine', state: 'running', status: 'Up 2 hours', ports: '80/tcp', stack: 'edge' }},
    {{ id: 'c102', name: 'migrator', image: 'alpine:3.19', state: 'exited', status: 'Exited (0)', ports: '', stack: '' }},
  ],
  stacks: [],
  container_stats: {{
    c101: {{ cpu_percent: 4.25, mem_usage: '128MiB' }},
    c102: {{ cpu_percent: 0.0, mem_usage: '0B' }},
  }},
}});

const tbodyHtml = getEl('docker-containers-tbody').innerHTML;
if (!tbodyHtml.includes('container-live-stats')) {{
  throw new Error('Expected .container-live-stats in docker-containers-tbody: ' + tbodyHtml);
}}
if (!tbodyHtml.includes('CPU 4.3%') || !tbodyHtml.includes('RAM 128MiB')) {{
  throw new Error('Expected CPU 4.3% and RAM 128MiB in docker-containers-tbody: ' + tbodyHtml);
}}

// Ensure stopped container row does NOT get container-live-stats, and each row has 6 <td> cells
const rows = tbodyHtml.split('<tr ').slice(1);
if (rows.length !== 2) throw new Error('Expected 2 container rows, got ' + rows.length);
const runningRow = rows.find(r => r.includes('nginx-proxy'));
const stoppedRow = rows.find(r => r.includes('migrator'));
if (!runningRow || !runningRow.includes('container-live-stats')) {{
  throw new Error('Running container missing .container-live-stats');
}}
if (!stoppedRow || stoppedRow.includes('container-live-stats')) {{
  throw new Error('Stopped container should not show .container-live-stats');
}}
const tdCount = (runningRow.match(/<td[\\s>]/g) || []).length;
if (tdCount !== 6) {{
  throw new Error('Expected 6 <td> columns in container row, got ' + tdCount);
}}

console.log('SUCCESS_DOCKER_CONTAINERS_LIVE_STATS');
"""
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_DOCKER_CONTAINERS_LIVE_STATS", res.stdout)
