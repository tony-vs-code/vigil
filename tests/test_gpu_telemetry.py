"""Frontend HTML, CSS, and Node VM tests for conditional Multi-Vendor GPU Usage Graphing (v1.10.0)."""

from html.parser import HTMLParser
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


class _HtmlIdParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        el_id = attr_dict.get("id")
        if el_id:
            self.by_id[el_id] = {"tag": tag, "attrs": attr_dict}


_SHARED_DOM_PREAMBLE = """
function decodeAttr(s) {
  return s.replace(/&quot;/g, '"').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>');
}
function parseAttrs(attrStr) {
  const map = new Map();
  const re = /([a-zA-Z0-9_:-]+)(?:\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+)))?/g;
  let m;
  while ((m = re.exec(attrStr)) !== null) {
    const name = m[1].toLowerCase();
    const val = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] !== undefined ? m[4] : ''));
    map.set(name, decodeAttr(val));
  }
  return map;
}
function makeTextNode(val) {
  return {
    nodeType: 3,
    nodeValue: String(val),
    parentElement: null,
    get textContent() { return this.nodeValue; },
    set textContent(v) { this.nodeValue = String(v); },
  };
}
function makeElement(tagName, id = '') {
  const attrMap = new Map();
  if (id) attrMap.set('id', id);
  const childNodes = [];
  const listeners = {};
  const classes = new Set();
  const drawnTexts = [];
  const strokeColors = [];
  let ctx2d = null;
  function syncClassFromAttr() {
    classes.clear();
    (attrMap.get('class') || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c));
  }
  function syncAttrFromClass() {
    const joined = Array.from(classes).join(' ');
    if (joined) attrMap.set('class', joined);
    else attrMap.delete('class');
  }
  function serializeChildren() {
    return childNodes.map(n => {
      if (n.nodeType === 3) return n.nodeValue;
      const attrs = Array.from(n._attrMap.entries()).map(([k, v]) => ` ${k}="${v}"`).join('');
      return `<${n.tagName.toLowerCase()}${attrs}>${n.innerHTML}</${n.tagName.toLowerCase()}>`;
    }).join('');
  }
  const el = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    _attrMap: attrMap,
    style: {},
    dataset: {},
    parentElement: null,
    offsetWidth: 600,
    offsetHeight: 150,
    clientWidth: 600,
    clientHeight: 150,
    width: 600,
    height: 150,
    getBoundingClientRect: () => ({ width: 600, height: 150, top: 0, left: 0 }),
    getContext(type) {
      if (type !== '2d') return null;
      if (!ctx2d) {
        let currentStroke = '';
        ctx2d = {
          save: () => {},
          restore: () => {},
          scale: () => {},
          clearRect: () => {},
          fillRect: () => {},
          strokeRect: () => {},
          beginPath: () => {},
          moveTo: () => {},
          lineTo: () => {},
          stroke: () => { if (currentStroke) strokeColors.push(currentStroke); },
          fill: () => {},
          arc: () => {},
          closePath: () => {},
          rect: () => {},
          clip: () => {},
          setLineDash: () => {},
          fillText: (txt) => { drawnTexts.push(String(txt)); },
          createLinearGradient: () => ({ addColorStop: () => {} }),
          set strokeStyle(v) { currentStroke = String(v); },
          get strokeStyle() { return currentStroke; },
          _getDrawnTexts: () => drawnTexts,
          _getStrokeColors: () => strokeColors,
        };
      }
      return ctx2d;
    },
    get id() { return attrMap.get('id') || ''; },
    set id(v) { attrMap.set('id', String(v)); },
    get childNodes() { return childNodes; },
    get children() { return childNodes.filter(n => n.nodeType === 1); },
    appendChild(node) { if (node.parentElement) node.parentElement.removeChild(node); childNodes.push(node); node.parentElement = el; return node; },
    removeChild(node) { const i = childNodes.indexOf(node); if (i !== -1) childNodes.splice(i, 1); node.parentElement = null; return node; },
    hasAttribute(name) { return attrMap.has(String(name).toLowerCase()); },
    getAttribute(name) { const k = String(name).toLowerCase(); return attrMap.has(k) ? attrMap.get(k) : null; },
    setAttribute(name, val) { const k = String(name).toLowerCase(); attrMap.set(k, String(val)); if (k === 'class') syncClassFromAttr(); },
    removeAttribute(name) { const k = String(name).toLowerCase(); attrMap.delete(k); if (k === 'class') classes.clear(); },
    classList: {
      add: (...cls) => { cls.forEach(c => classes.add(c)); syncAttrFromClass(); },
      remove: (...cls) => { cls.forEach(c => classes.delete(c)); syncAttrFromClass(); },
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const res = force === undefined ? (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true)) : (force ? (classes.add(c), true) : (classes.delete(c), false));
        syncAttrFromClass();
        return res;
      },
    },
    get className() { return Array.from(classes).join(' '); },
    set className(val) { classes.clear(); (val || '').split(/\\s+/).filter(Boolean).forEach(c => classes.add(c)); syncAttrFromAttr(); },
    get textContent() { return childNodes.map(n => n.textContent).join(''); },
    set textContent(val) { childNodes.length = 0; if (val !== '') { const t = makeTextNode(val); t.parentElement = el; childNodes.push(t); } },
    get innerHTML() { return serializeChildren(); },
    set innerHTML(html) {
      childNodes.length = 0;
      const str = String(html || '');
      const stack = [el];
      const tokenRe = /<\\/?([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
      const voidTags = new Set(['br', 'hr', 'img', 'input', 'meta', 'link']);
      let m;
      while ((m = tokenRe.exec(str)) !== null) {
        const parent = stack[stack.length - 1];
        if (m[3] !== undefined) {
          if (m[3].trim() === '' && parent === el) continue;
          parent.appendChild(makeTextNode(m[3]));
        } else {
          const full = m[0];
          const tag = m[1].toLowerCase();
          if (full.startsWith('</')) {
            for (let s = stack.length - 1; s >= 1; s--) {
              if (stack[s].tagName.toLowerCase() === tag) { stack.length = s; break; }
            }
          } else {
            const child = makeElement(tag);
            for (const [k, v] of parseAttrs(m[2] || '').entries()) child.setAttribute(k, v);
            parent.appendChild(child);
            if (!full.endsWith('/>') && !voidTags.has(tag)) stack.push(child);
          }
        }
      }
    },
    addEventListener(evt, fn) { (listeners[evt] = listeners[evt] || []).push(fn); },
    click() { for (const fn of (listeners.click || [])) fn({ type: 'click', target: el, currentTarget: el }); },
    querySelectorAll(sel) {
      const tagMatch = String(sel).match(/^([a-zA-Z0-9-]+)\\[([a-zA-Z0-9_-]+)\\]$/);
      const out = [];
      const walk = (n) => {
        for (const ch of n.children) {
          if (tagMatch) {
            if (ch.tagName.toLowerCase() === tagMatch[1].toLowerCase() && ch.hasAttribute(tagMatch[2])) out.push(ch);
          } else if (sel.startsWith('.')) {
            if (ch.classList.contains(sel.slice(1))) out.push(ch);
          } else if (ch.tagName.toLowerCase() === sel.toLowerCase()) {
            out.push(ch);
          }
          walk(ch);
        }
      };
      walk(el);
      return out;
    },
  };
  return el;
}
"""


class TestGpuTelemetryFrontend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_content = INDEX_HTML.read_text(encoding="utf-8")
        cls.css_content = STYLES_CSS.read_text(encoding="utf-8")
        cls.parser = _HtmlIdParser()
        cls.parser.feed(cls.html_content)

    def test_html_and_css_gpu_contracts_and_zero_clutter_defaults(self):
        # 1. Hidden-by-default elements on GPU-less hosts
        for hidden_id in (
            "gpu-metric-card",
            "gpu-flow-divider",
            "telemetry-stat-gpu-card",
            "telemetry-legend-gpu",
        ):
            self.assertIn(hidden_id, self.parser.by_id, f"Missing #{hidden_id} in static/index.html")
            classes = self.parser.by_id[hidden_id]["attrs"].get("class", "").split()
            self.assertIn("hidden", classes, f"#{hidden_id} must start with class 'hidden'")

        # 2. Required GPU card & history DOM IDs
        for req_id in (
            "gpu-chart-container",
            "gpu-model-badge",
            "gpu-device-selector",
            "gpu-unified-canvas",
            "gpu-vendor-badge",
            "gpu-temp-badge",
            "gpu-power-badge",
            "gpu-clock-badge",
            "gpu-percent-value",
            "gpu-progress-bar",
            "gpu-vram-block",
            "gpu-vram-detail",
            "gpu-vram-progress-bar",
            "telemetry-stat-gpu",
        ):
            self.assertIn(req_id, self.parser.by_id, f"Missing #{req_id} in static/index.html")

        # 3. CSS rules
        self.assertIn(".gpu-progress-fill", self.css_content)
        self.assertIn(".gpu-vram-fill", self.css_content)
        self.assertIn("#gpu-percent-value", self.css_content)
        self.assertIn(".overview-flow-grid > #gpu-metric-card", self.css_content)
        self.assertIn(".gpu-unified-chart-container", self.css_content)

    def test_node_vm_gpu_hidden_on_gpuless_host_and_unhides_when_available(self):
        node_script = (
            _SHARED_DOM_PREAMBLE
            + f"""
const fs = require('fs');
const vm = require('vm');
const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = makeElement(id.endsWith('canvas') ? 'canvas' : 'div', id)));
// Seed initial .hidden class like static/index.html
['gpu-metric-card', 'gpu-flow-divider', 'gpu-temp-badge', 'gpu-power-badge', 'gpu-clock-badge', 'gpu-device-selector'].forEach(id => getEl(id).classList.add('hidden'));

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

// 1. GPU-less host keeps GPU card & divider hidden
ctx.handleSSETelemetry({{
  cpu: {{ percent: 12.0, cores: [12.0] }},
  memory: {{ percent: 30.0, used: 1000, total: 3333 }},
  gpu: {{ available: false, count: 0, gpus: [] }},
}});
if (!getEl('gpu-metric-card').classList.contains('hidden') || !getEl('gpu-flow-divider').classList.contains('hidden')) {{
  throw new Error('GPU card/divider must stay hidden when gpu.available === false');
}}

// 2. Host with NVIDIA GPU unhides card & divider, populates badges, rolls history, draws canvas
const nvidiaPayload = (util) => ({{
  cpu: {{ percent: 25.0, cores: [25.0] }},
  memory: {{ percent: 40.0, used: 2000, total: 5000 }},
  gpu: {{
    available: true,
    count: 1,
    percent: util,
    primary_name: 'NVIDIA GeForce RTX 4090',
    primary_vendor: 'NVIDIA',
    temp_c: 64.2,
    power_watts: 210.4,
    power_limit_watts: 450.0,
    clock_mhz: 2520.0,
    memory_used_bytes: 8589934592,
    memory_total_bytes: 25769803776,
    memory_percent: 33.3,
    gpus: [{{
      id: 'nvidia_0',
      index: 0,
      name: 'NVIDIA GeForce RTX 4090',
      vendor: 'NVIDIA',
      utilization_percent: util,
      memory_used_bytes: 8589934592,
      memory_total_bytes: 25769803776,
      memory_percent: 33.3,
      temp_c: 64.2,
      power_watts: 210.4,
      power_limit_watts: 450.0,
      clock_mhz: 2520.0,
    }}],
  }},
}});

ctx.handleSSETelemetry(nvidiaPayload(45.0));
ctx.handleSSETelemetry(nvidiaPayload(55.0));
ctx.handleSSETelemetry(nvidiaPayload(62.4));

if (getEl('gpu-metric-card').classList.contains('hidden') || getEl('gpu-flow-divider').classList.contains('hidden')) {{
  throw new Error('GPU card/divider did not unhide when gpu.available === true');
}}
if (getEl('gpu-percent-value').textContent !== '62.4%') {{
  throw new Error('gpu-percent-value mismatch: ' + getEl('gpu-percent-value').textContent);
}}
if (getEl('gpu-model-badge').textContent !== 'NVIDIA GeForce RTX 4090') {{
  throw new Error('gpu-model-badge mismatch: ' + getEl('gpu-model-badge').textContent);
}}
if (getEl('gpu-vendor-badge').textContent !== 'NVIDIA') {{
  throw new Error('gpu-vendor-badge mismatch: ' + getEl('gpu-vendor-badge').textContent);
}}
if (getEl('gpu-temp-badge').textContent !== '64°C' || getEl('gpu-temp-badge').classList.contains('hidden')) {{
  throw new Error('gpu-temp-badge mismatch: ' + getEl('gpu-temp-badge').textContent);
}}
if (getEl('gpu-power-badge').textContent !== '210W / 450W' || getEl('gpu-power-badge').classList.contains('hidden')) {{
  throw new Error('gpu-power-badge mismatch: ' + getEl('gpu-power-badge').textContent);
}}
if (getEl('gpu-clock-badge').textContent !== '2520 MHz' || getEl('gpu-clock-badge').classList.contains('hidden')) {{
  throw new Error('gpu-clock-badge mismatch: ' + getEl('gpu-clock-badge').textContent);
}}
const vramText = getEl('gpu-vram-detail').textContent;
if (!vramText.includes('8.00 GB') || !vramText.includes('24.0 GB') || !vramText.includes('33.3%')) {{
  throw new Error('gpu-vram-detail mismatch: ' + vramText);
}}
if (!getEl('gpu-device-selector').classList.contains('hidden')) {{
  throw new Error('gpu-device-selector must remain hidden for single GPU');
}}
const gpuBuf = vm.runInContext('gpuOverallHistoryBuffer', ctx);
if (gpuBuf.slice(-3).join(',') !== '45,55,62.4') {{
  throw new Error('gpuOverallHistoryBuffer did not roll samples: ' + JSON.stringify(gpuBuf));
}}
const drawnTexts = getEl('gpu-unified-canvas').getContext('2d')._getDrawnTexts();
if (!drawnTexts.includes('% utilization') || !drawnTexts.includes('60 seconds')) {{
  throw new Error('drawGpuGraph did not render canvas grid labels: ' + JSON.stringify(drawnTexts));
}}

// 3. Optional badges hide cleanly and Shared System Memory displays when memory_total_bytes=0 (e.g., Intel/WSL2)
ctx.handleSSETelemetry({{
  gpu: {{
    available: true,
    count: 1,
    percent: 30.0,
    primary_name: 'Intel Iris Xe',
    primary_vendor: 'Intel',
    temp_c: null,
    power_watts: null,
    power_limit_watts: null,
    clock_mhz: null,
    memory_used_bytes: 0,
    memory_total_bytes: 0,
    memory_percent: 0,
    gpus: [{{ id: 'intel_card0', index: 0, name: 'Intel Iris Xe', vendor: 'Intel', utilization_percent: 30.0, memory_total_bytes: 0 }}],
  }},
}});
if (!getEl('gpu-temp-badge').classList.contains('hidden') || !getEl('gpu-power-badge').classList.contains('hidden') || !getEl('gpu-clock-badge').classList.contains('hidden')) {{
  throw new Error('Optional GPU badges should hide when null');
}}
if (getEl('gpu-vram-detail').textContent !== 'Shared System Memory') {{
  throw new Error('Expected Shared System Memory, got: ' + getEl('gpu-vram-detail').textContent);
}}

console.log('SUCCESS_GPU_CONDITIONAL_AND_SINGLE_RENDER');
"""
        )
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_GPU_CONDITIONAL_AND_SINGLE_RENDER", res.stdout)

    def test_node_vm_multi_gpu_selector_isolates_selected_device(self):
        node_script = (
            _SHARED_DOM_PREAMBLE
            + f"""
const fs = require('fs');
const vm = require('vm');
const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = makeElement(id.endsWith('canvas') ? 'canvas' : 'div', id)));
getEl('gpu-device-selector').classList.add('hidden');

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

ctx.renderGpuTelemetry({{
  available: true,
  count: 2,
  percent: 52.5,
  primary_name: 'RTX 4090',
  primary_vendor: 'NVIDIA',
  temp_c: 70.0,
  memory_used_bytes: 10 * 1024 * 1024 * 1024,
  memory_total_bytes: 36 * 1024 * 1024 * 1024,
  memory_percent: 27.8,
  gpus: [
    {{ id: 'nvidia_0', index: 0, name: 'RTX 4090', vendor: 'NVIDIA', utilization_percent: 80.0, temp_c: 70.0, power_watts: 300, power_limit_watts: 450, clock_mhz: 2550, memory_used_bytes: 8 * 1024**3, memory_total_bytes: 24 * 1024**3, memory_percent: 33.3 }},
    {{ id: 'nvidia_1', index: 1, name: 'RTX 3060', vendor: 'NVIDIA', utilization_percent: 25.0, temp_c: 48.0, power_watts: 85, power_limit_watts: 170, clock_mhz: 1777, memory_used_bytes: 2 * 1024**3, memory_total_bytes: 12 * 1024**3, memory_percent: 16.7 }},
  ],
}}, {{ fromTick: true }});

const selector = getEl('gpu-device-selector');
if (selector.classList.contains('hidden')) {{
  throw new Error('gpu-device-selector should unhide for 2 GPUs');
}}
const buttons = selector.querySelectorAll('button[data-gpu-mode]');
if (buttons.length !== 3 || buttons[0].textContent !== 'All (2)' || buttons[1].textContent !== 'GPU 0' || buttons[2].textContent !== 'GPU 1') {{
  throw new Error('Unexpected multi-GPU buttons: ' + buttons.map(b => b.textContent).join(','));
}}
if (getEl('gpu-model-badge').textContent !== 'RTX 4090 (+1)' || getEl('gpu-percent-value').textContent !== '52.5%') {{
  throw new Error('Unexpected All-GPU display: ' + getEl('gpu-model-badge').textContent + ' ' + getEl('gpu-percent-value').textContent);
}}

// Click GPU 1 pill -> isolates GPU 1 metrics
buttons[2].click();
if (vm.runInContext('selectedGpuDeviceMode', ctx) !== 1) {{
  throw new Error('Expected selectedGpuDeviceMode === 1 after clicking GPU 1');
}}
if (getEl('gpu-percent-value').textContent !== '25.0%' || getEl('gpu-model-badge').textContent !== 'RTX 3060' || getEl('gpu-temp-badge').textContent !== '48°C') {{
  throw new Error('Clicking GPU 1 did not isolate device metrics: ' + getEl('gpu-model-badge').textContent + ' ' + getEl('gpu-percent-value').textContent);
}}

// Click All (2) pill -> returns to aggregate
selector.querySelectorAll('button[data-gpu-mode]')[0].click();
if (vm.runInContext('selectedGpuDeviceMode', ctx) !== 'all' || getEl('gpu-percent-value').textContent !== '52.5%') {{
  throw new Error('Clicking All did not restore aggregate view');
}}

console.log('SUCCESS_MULTI_GPU_SELECTOR');
"""
        )
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_MULTI_GPU_SELECTOR", res.stdout)

    def test_node_vm_telemetry_history_summary_and_chart_gpu_series_and_tooltip(self):
        node_script = (
            _SHARED_DOM_PREAMBLE
            + f"""
const fs = require('fs');
const vm = require('vm');
const elements = {{}};
const getEl = (id) => (elements[id] || (elements[id] = makeElement(id.endsWith('canvas') ? 'canvas' : 'div', id)));
getEl('telemetry-stat-gpu-card').classList.add('hidden');
getEl('telemetry-legend-gpu').classList.add('hidden');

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

const histCanvas = getEl('telemetry-historical-canvas');
const histCtx = histCanvas.getContext('2d');

// 1. Absent GPU (has_gpu=false): stat card and legend stay hidden, no #f43f5e series stroked
const noGpuHist = {{
  has_gpu: false,
  total_samples: 2,
  summary: {{
    cpu: {{ avg: 20.0, min: 15.0, max: 25.0 }},
    memory: {{ avg: 40.0, min: 38.0, max: 42.0 }},
    net_rx_rate_bps: {{ avg: 100, max: 200 }},
    net_tx_rate_bps: {{ avg: 50, max: 100 }},
    cpu_temp: {{ avg: 45.0, min: 44.0, max: 46.0 }},
    gpu: {{ min: null, max: null, avg: null }},
    gpu_temp: {{ min: null, max: null, avg: null }},
  }},
  points: [
    {{ timestamp: 1700000000, cpu_percent: 15.0, memory_percent: 38.0, net_rx_rate_bps: 100, net_tx_rate_bps: 50, cpu_temp: 44.0, gpu_percent: null, gpu_temp: null }},
    {{ timestamp: 1700000060, cpu_percent: 25.0, memory_percent: 42.0, net_rx_rate_bps: 200, net_tx_rate_bps: 100, cpu_temp: 46.0, gpu_percent: null, gpu_temp: null }},
  ],
}};
ctx.renderTelemetryHistorySummary(noGpuHist);
ctx.renderTelemetryHistoricalChart(noGpuHist);
if (!getEl('telemetry-stat-gpu-card').classList.contains('hidden') || !getEl('telemetry-legend-gpu').classList.contains('hidden')) {{
  throw new Error('History GPU stat/legend should remain hidden when has_gpu=false');
}}
if (histCtx._getStrokeColors().includes('#f43f5e')) {{
  throw new Error('Historical chart should not stroke #f43f5e when points have null gpu_percent');
}}

// 2. Present GPU (has_gpu=true): stat card & legend unhide, chart strokes #f43f5e, tooltip shows GPU & GPU Temp
const withGpuHist = {{
  has_gpu: true,
  total_samples: 2,
  summary: {{
    cpu: {{ avg: 20.0, min: 15.0, max: 25.0 }},
    memory: {{ avg: 40.0, min: 38.0, max: 42.0 }},
    net_rx_rate_bps: {{ avg: 100, max: 200 }},
    net_tx_rate_bps: {{ avg: 50, max: 100 }},
    cpu_temp: {{ avg: 45.0, min: 44.0, max: 46.0 }},
    gpu: {{ avg: 45.2, min: 12.0, max: 88.0 }},
  }},
  points: [
    {{ timestamp: 1700000000, cpu_percent: 15.0, memory_percent: 38.0, net_rx_rate_bps: 100, net_tx_rate_bps: 50, cpu_temp: 44.0, gpu_percent: 12.0, gpu_temp: 51.0 }},
    {{ timestamp: 1700000060, cpu_percent: 25.0, memory_percent: 42.0, net_rx_rate_bps: 200, net_tx_rate_bps: 100, cpu_temp: 46.0, gpu_percent: 88.0, gpu_temp: 68.5 }},
  ],
}};
ctx.renderTelemetryHistorySummary(withGpuHist);
ctx.renderTelemetryHistoricalChart(withGpuHist);

if (getEl('telemetry-stat-gpu-card').classList.contains('hidden') || getEl('telemetry-legend-gpu').classList.contains('hidden')) {{
  throw new Error('History GPU stat/legend did not unhide when has_gpu=true');
}}
if (getEl('telemetry-stat-gpu').textContent !== 'Avg: 45.2% (Min: 12.0% / Max: 88.0%)') {{
  throw new Error('Unexpected #telemetry-stat-gpu text: ' + getEl('telemetry-stat-gpu').textContent);
}}
if (!histCtx._getStrokeColors().includes('#f43f5e')) {{
  throw new Error('Expected #f43f5e GPU line stroke on historical chart');
}}

ctx.positionTelemetryTooltip(histCanvas, 120, 80, withGpuHist.points[1]);
const ttHtml = getEl('telemetry-historical-tooltip').innerHTML;
if (!ttHtml.includes('GPU:') || !ttHtml.includes('88.0%') || !ttHtml.includes('#f43f5e') || !ttHtml.includes('GPU Temp:') || !ttHtml.includes('68.5°C')) {{
  throw new Error('Tooltip missing GPU or GPU Temp rows: ' + ttHtml);
}}

console.log('SUCCESS_GPU_HISTORY_AND_TOOLTIP');
"""
        )
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node script failed: {res.stderr}\nOutput: {res.stdout}")
        self.assertIn("SUCCESS_GPU_HISTORY_AND_TOOLTIP", res.stdout)


if __name__ == "__main__":
    unittest.main()
