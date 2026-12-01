import collections
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_post


class PortainerStackViewBackendTests(unittest.TestCase):
    """Unit and API tests for Portainer-style hierarchical stacks, update flags, and stack redeploy."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_portainer_stacks.sqlite3"
        self.stacks_dir = Path(self.temp_dir.name) / "stacks"
        self.stacks_dir.mkdir(parents=True, exist_ok=True)
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.stacks_patcher = patch.object(main.docker_manager, "stacks_dir", self.stacks_dir)
        self.db_patcher.start()
        self.stacks_patcher.start()
        main.docker_manager.invalidate_cache()
        main.create_user("stackadmin", "stackpass123", email="stack@test.local")
        self.session_token = main.create_session("stackadmin")
        self.auth_cookies = {"session_token": self.session_token}

    def tearDown(self):
        main.docker_manager.invalidate_cache()
        self.stacks_patcher.stop()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_get_containers_socket_and_cli_include_stack_service_and_update_fields(self):
        mgr = main.DockerManager(stacks_dir=self.stacks_dir)
        mgr._updates_cache = (
            time.time(),
            {
                "updates": [
                    {
                        "container_id": "abc123456789",
                        "container_name": "media-plex-1",
                        "image": "ghcr.io/linuxserver/plex:latest",
                        "image_repo": "ghcr.io/linuxserver/plex",
                        "image_tag": "latest",
                        "update_available": True,
                        "latest_id": "deadbeef1234",
                    },
                    {
                        "container_id": "def987654321",
                        "container_name": "standalone-redis",
                        "image": "redis:7-alpine",
                        "image_repo": "redis",
                        "image_tag": "7-alpine",
                        "update_available": False,
                        "latest_id": "999999999999",
                    },
                ],
                "config": {"frequency": "daily"},
            },
        )

        socket_payload = json.dumps(
            [
                {
                    "Id": "abc123456789ffff",
                    "Names": ["/media-plex-1"],
                    "Image": "ghcr.io/linuxserver/plex:latest",
                    "State": "running",
                    "Status": "Up 3 hours",
                    "Ports": [{"IP": "0.0.0.0", "PublicPort": 32400, "PrivatePort": 32400, "Type": "tcp"}],
                    "Created": 1700000000,
                    "Labels": {
                        "com.docker.compose.project": "media",
                        "com.docker.compose.service": "plex",
                    },
                },
                {
                    "Id": "def987654321eeee",
                    "Names": ["/standalone-redis"],
                    "Image": "redis:7-alpine",
                    "State": "running",
                    "Status": "Up 1 day",
                    "Ports": [],
                    "Created": 1700000000,
                    "Labels": {},
                },
            ]
        ).encode("utf-8")

        with patch.object(mgr, "_socket_request", return_value=(200, socket_payload)):
            containers = mgr.get_containers(all=True)

        self.assertEqual(len(containers), 2)
        plex = containers[0]
        self.assertEqual(plex["stack"], "media")
        self.assertEqual(plex["stack_name"], "media")
        self.assertEqual(plex["service_name"], "plex")
        self.assertTrue(plex["update_available"])
        self.assertEqual(plex["new_digest"], "deadbeef1234")

        standalone = containers[1]
        self.assertEqual(standalone["stack"], "")
        self.assertEqual(standalone["stack_name"], "")
        self.assertEqual(standalone["service_name"], "")
        self.assertFalse(standalone["update_available"])
        self.assertEqual(standalone["new_digest"], "")

        cli_lines = "\n".join(
            [
                json.dumps(
                    {
                        "ID": "abc123456789",
                        "Names": "media-plex-1",
                        "Image": "ghcr.io/linuxserver/plex:latest",
                        "State": "running",
                        "Status": "Up 3 hours",
                        "Ports": "32400/tcp",
                        "Labels": "com.docker.compose.project=media,com.docker.compose.service=plex",
                    }
                ),
                json.dumps(
                    {
                        "ID": "111222333444",
                        "Names": "worker",
                        "Image": "nginx:alpine",
                        "State": "exited",
                        "Status": "Exited (0) 2 hours ago",
                        "Ports": "",
                        "Labels": "",
                    }
                ),
            ]
        )
        with (
            patch.object(mgr, "_socket_request", side_effect=FileNotFoundError("no socket")),
            patch.object(mgr, "_run_docker", return_value=cli_lines),
        ):
            cli_containers = mgr.get_containers(all=True)

        self.assertEqual(len(cli_containers), 2)
        self.assertEqual(cli_containers[0]["stack_name"], "media")
        self.assertEqual(cli_containers[0]["service_name"], "plex")
        self.assertTrue(cli_containers[0]["update_available"])
        self.assertEqual(cli_containers[0]["new_digest"], "deadbeef1234")
        self.assertEqual(cli_containers[1]["stack_name"], "")
        self.assertEqual(cli_containers[1]["service_name"], "")
        self.assertFalse(cli_containers[1]["update_available"])
        self.assertEqual(cli_containers[1]["new_digest"], "")

    def test_list_and_get_stacks_return_hierarchical_containers_and_update_counts(self):
        main.docker_manager.save_stack(
            "media",
            "services:\n  plex:\n    image: ghcr.io/linuxserver/plex:latest\n  sonarr:\n    image: lscr.io/linuxserver/sonarr:latest\n",
            env_content="TZ=UTC\n",
            deploy=False,
        )

        # Populate cached updates using image/name matching
        main.docker_manager._updates_cache = (
            time.time(),
            {
                "updates": [
                    {
                        "container_id": "c-plex",
                        "container_name": "media-plex-1",
                        "image": "ghcr.io/linuxserver/plex:latest",
                        "update_available": True,
                        "latest_id": "aaa111bbb222",
                    },
                    {
                        "container_id": "c-ext",
                        "container_name": "ext-web-1",
                        "image": "nginx:alpine",
                        "update_available": True,
                        "new_digest": "sha256:fedcba987654",
                    },
                ],
                "config": {"frequency": "disabled"},
            },
        )

        fake_containers = [
            {
                "id": "c-plex",
                "name": "media-plex-1",
                "service_name": "plex",
                "image": "ghcr.io/linuxserver/plex:latest",
                "status": "Up 4 hours",
                "state": "running",
                "ports": "0.0.0.0:32400->32400/tcp",
                "stack": "media",
                "stack_name": "media",
            },
            {
                "id": "c-sonarr",
                "name": "media-sonarr-1",
                "service_name": "sonarr",
                "image": "lscr.io/linuxserver/sonarr:latest",
                "status": "Exited (0) 1 hour ago",
                "state": "exited",
                "ports": "",
                "stack": "media",
                "stack_name": "media",
            },
            {
                "id": "c-ext-other",
                "name": "ext-web-copy",
                "service_name": "web",
                "image": "docker.io/library/nginx:alpine",
                "status": "Up 10 minutes",
                "state": "running",
                "ports": "80/tcp",
                "stack": "external_stack",
                "stack_name": "external_stack",
            },
        ]

        compose_ls = json.dumps(
            [{"Name": "external_stack", "Status": "running(1)", "ConfigFiles": "/opt/ext/docker-compose.yml"}]
        )

        with (
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(main.docker_manager, "_run_compose", return_value=compose_ls),
            patch.object(main.docker_manager, "list_containers", return_value=fake_containers),
        ):
            stacks = main.docker_manager.get_stacks()

        self.assertEqual(len(stacks), 2)
        by_name = {s["name"]: s for s in stacks}

        media = by_name["media"]
        self.assertTrue(media["managed"])
        self.assertEqual(media["status"], "running")
        self.assertEqual(media["services_count"], 2)
        self.assertEqual(media["containers_count"], 2)
        self.assertEqual(media["running_count"], 1)
        self.assertEqual(media["updates_available_count"], 1)
        self.assertTrue(media["has_updates"])
        self.assertEqual(media["env_content"], "TZ=UTC\n")
        self.assertEqual(len(media["containers"]), 2)

        plex_child = next(ch for ch in media["containers"] if ch["id"] == "c-plex")
        self.assertEqual(
            set(plex_child.keys()),
            {"id", "name", "service", "image", "status", "state", "ports", "update_available", "new_digest"},
        )
        self.assertEqual(plex_child["service"], "plex")
        self.assertTrue(plex_child["update_available"])
        self.assertEqual(plex_child["new_digest"], "aaa111bbb222")

        sonarr_child = next(ch for ch in media["containers"] if ch["id"] == "c-sonarr")
        self.assertEqual(sonarr_child["service"], "sonarr")
        self.assertFalse(sonarr_child["update_available"])
        self.assertEqual(sonarr_child["new_digest"], "")

        ext = by_name["external_stack"]
        self.assertFalse(ext["managed"])
        self.assertEqual(ext["services_count"], 1)
        self.assertEqual(ext["running_count"], 1)
        self.assertEqual(ext["updates_available_count"], 1)
        self.assertTrue(ext["has_updates"])
        self.assertEqual(ext["containers"][0]["new_digest"], "sha256:fedcba987654")

    def test_redeploy_stack_pulls_recreates_invalidates_and_audits(self):
        main.docker_manager.save_stack(
            "appstack",
            "services:\n  web:\n    image: nginx:alpine\n",
            deploy=False,
        )
        main.docker_manager._updates_cache = (
            time.time(),
            {"updates": [{"container_id": "c1", "update_available": True, "latest_id": "abc"}], "config": {}},
        )

        compose_calls = []

        def fake_run_compose(args, timeout=90, cwd=None, env=None):
            compose_calls.append(args)
            if "pull" in args:
                return "Pulled web"
            if "up" in args:
                return "Recreated web"
            return "ok"

        with (
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(main.docker_manager, "list_containers", return_value=[]),
            patch.object(main.docker_manager, "_run_compose", side_effect=fake_run_compose),
        ):
            res = main.docker_manager.redeploy_stack("appstack")

        self.assertTrue(res["success"])
        self.assertEqual(res["stack"], "appstack")
        self.assertIn("redeployed successfully", res["message"])
        self.assertEqual(res["pull_output"], "Pulled web")
        self.assertEqual(res["deploy_output"], "Recreated web")
        self.assertEqual(len(compose_calls), 2)
        self.assertIn("pull", compose_calls[0])
        self.assertIn("--force-recreate", compose_calls[1])
        self.assertIsNone(main.docker_manager._updates_cache)

        logs, total = main.get_audit_logs(limit=10)
        self.assertGreaterEqual(total, 1)
        self.assertTrue(
            any(
                entry["event_type"] == "docker.stack.redeploy"
                and (entry.get("metadata") or {}).get("stack") == "appstack"
                for entry in logs
            )
        )

    def test_redeploy_stack_validation_and_external_protection(self):
        with self.assertRaises(ValueError):
            main.docker_manager.redeploy_stack("bad stack!")

        with patch.object(main.docker_manager, "is_running", return_value=False):
            with self.assertRaises(RuntimeError):
                main.docker_manager.redeploy_stack("appstack")

        with (
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(main.docker_manager, "get_stack", return_value=None),
        ):
            with self.assertRaises(FileNotFoundError):
                main.docker_manager.redeploy_stack("missing_stack")

        with (
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(
                main.docker_manager,
                "get_stack",
                return_value={"name": "ext_stack", "managed": False},
            ),
        ):
            with self.assertRaises(PermissionError):
                main.docker_manager.redeploy_stack("ext_stack")

    def test_api_redeploy_stack_auth_success_and_error_mapping(self):
        unauth = asgi_post(api.app, "/api/docker/stacks/mystack/redeploy")
        self.assertEqual(unauth.status_code, 401)

        with patch.object(
            main.docker_manager,
            "redeploy_stack",
            return_value={
                "success": True,
                "stack": "mystack",
                "message": "Stack 'mystack' updated and redeployed successfully.",
                "pull_output": "pulled",
                "deploy_output": "started",
            },
        ) as mock_redeploy:
            ok_resp = asgi_post(
                api.app,
                "/api/docker/stacks/mystack/redeploy",
                cookies=self.auth_cookies,
            )
            self.assertEqual(ok_resp.status_code, 200)
            self.assertTrue(ok_resp.json()["success"])
            self.assertEqual(ok_resp.json()["stack"], "mystack")
            mock_redeploy.assert_called_once_with("mystack")

        for exc, expected_code in [
            (FileNotFoundError("not found"), 404),
            (KeyError("missing"), 404),
            (PermissionError("external stack"), 403),
            (ValueError("bad name"), 400),
            (RuntimeError("docker down"), 500),
        ]:
            with patch.object(main.docker_manager, "redeploy_stack", side_effect=exc):
                err_resp = asgi_post(
                    api.app,
                    "/api/docker/stacks/mystack/redeploy",
                    cookies=self.auth_cookies,
                )
                self.assertEqual(err_resp.status_code, expected_code)


class PortainerStackAndCronFrontendTests(unittest.TestCase):
    """Frontend DOM, CSS, and Node VM regression tests for Portainer stack view, hidden stats grid, and dedicated Cron view."""

    def test_zero_duplicate_html_ids_hidden_legacy_stats_and_dom_contracts(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        css = (root / "static" / "styles.css").read_text(encoding="utf-8")
        js = (root / "static" / "app.js").read_text(encoding="utf-8")

        # 1. Zero duplicate HTML IDs across static/index.html
        all_ids = re.findall(r'\bid=["\']([^"\']+)["\']', html)
        duplicates = {k: v for k, v in collections.Counter(all_ids).items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate HTML IDs found in static/index.html: {duplicates}",
        )

        # 2. Visible .docker-stats-grid removed while legacy stat IDs stay safely hidden
        self.assertNotIn('<div class="docker-stats-grid"', html)
        view_containers_start = html.find('id="view-containers"')
        view_notifications_start = html.find('id="view-notifications"')
        self.assertGreater(view_containers_start, -1)
        self.assertGreater(view_notifications_start, view_containers_start)
        containers_html = html[view_containers_start:view_notifications_start]
        self.assertIn('<div class="sr-only hidden" aria-hidden="true">', containers_html)
        for legacy_stat_id in [
            "docker-stat-stacks",
            "docker-stat-containers",
            "docker-stat-running",
            "docker-stat-stopped",
            "docker-stat-images",
            "docker-stat-volumes",
            "docker-stat-networks",
        ]:
            self.assertIn(f'id="{legacy_stat_id}"', containers_html)

        # 3. Portainer stack hierarchy & container filter contracts
        for dom_id in [
            "docker-stacks-filter-bar",
            "docker-stacks-updates-banner",
            "docker-stacks-updates-banner-msg",
            "docker-stacks-show-updates-btn",
            "docker-stacks-table",
            "docker-stacks-tbody",
            "docker-containers-filter-bar",
            "docker-containers-table",
            "docker-containers-tbody",
        ]:
            self.assertIn(f'id="{dom_id}"', containers_html, f"Missing #{dom_id} in #view-containers")

        for col_header in ["<th>Container</th>", "<th>Image</th>", "<th>State</th>", "<th>Ports</th>", "<th>Stack</th>", '<th class="actions-col">Actions</th>']:
            self.assertIn(col_header, containers_html)

        # 4. Separate Backups (#view-backups) and Cron Scheduler (#view-cron) pages
        backups_start = html.find('id="view-backups"')
        cron_start = html.find('id="view-cron"')
        self.assertGreater(backups_start, -1)
        self.assertGreater(cron_start, backups_start)
        backups_html = html[backups_start:cron_start]
        cron_html = html[cron_start:html.find('id="settings-modal"')]

        self.assertIn('id="backups-manager-card"', backups_html)
        self.assertIn('id="backup-archives-card"', backups_html)
        self.assertNotIn('id="cron-scheduler-card"', backups_html)

        for cron_id in [
            "cron-last-updated",
            "cron-refresh-btn",
            "cron-summary-ribbon",
            "cron-active-jobs-count",
            "cron-scheduler-card",
            "cron-job-form",
            "cron-jobs-table",
            "cron-runs-table",
        ]:
            self.assertIn(f'id="{cron_id}"', cron_html, f"Missing #{cron_id} in #view-cron")

        self.assertIn('id="nav-tab-backups"', html)
        self.assertIn('id="nav-tab-cron"', html)
        self.assertIn('id="nav-badge-cron"', html)

        # 5. CSS contracts for Portainer stacks, forensic breakdown, and pre-wrap errors
        for selector in [
            ".docker-update-pill",
            ".docker-uptodate-pill",
            ".docker-stack-children-row",
            ".btn-stack-redeploy.has-updates",
            ".forensic-cpu-breakdown",
            ".forensic-proc-state.is-disk-sleep",
            ".alert-error-lead",
            ".alert-error-steps",
        ]:
            self.assertIn(selector, css, f"Missing CSS selector {selector}")
        self.assertIn("white-space: pre-wrap;", css)
        self.assertIn("handleRedeployStack", js)

    def test_portainer_stack_hierarchy_filters_badges_and_redeploy_in_node_vm(self):
        root = Path(__file__).resolve().parent.parent
        app_js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(app_js_path))}, 'utf8');

function extractFunc(source, name) {{
  let idx = source.indexOf('async function ' + name + '(');
  if (idx === -1) idx = source.indexOf('function ' + name + '(');
  if (idx === -1) throw new Error('Function not found: ' + name);
  let pDepth = 0, i = source.indexOf('(', idx);
  while (i < source.length) {{
    if (source[i] === '(') pDepth++;
    else if (source[i] === ')') {{
      pDepth--;
      if (pDepth === 0) {{ i++; break; }}
    }}
    i++;
  }}
  while (i < source.length && source[i] !== '{{') i++;
  let depth = 0, started = false;
  while (i < source.length) {{
    if (source[i] === '{{') {{ depth++; started = true; }}
    else if (source[i] === '}}') {{
      depth--;
      if (started && depth === 0) return source.slice(idx, i + 1);
    }}
    i++;
  }}
  throw new Error('Unbalanced braces in ' + name);
}}

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {{
      if (force === undefined) {{
        if (set.has(c)) {{ set.delete(c); return false; }}
        set.add(c); return true;
      }}
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
    contains: (c) => set.has(c),
  }};
}}

const elements = {{}};
const stackButtonsBySelector = {{}};

function makeEl(id) {{
  return {{
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    disabled: false,
    children: [],
    dataset: {{}},
    attrs: {{}},
    classList: makeClassList(id === 'docker-stacks-updates-banner' ? ['hidden'] : []),
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] !== undefined ? this.attrs[k] : null; }},
    querySelector() {{ return null; }},
    querySelectorAll(sel) {{ return stackButtonsBySelector[id + ':' + sel] || []; }},
  }};
}}

function getEl(id) {{
  if (!elements[id]) elements[id] = makeEl(id);
  return elements[id];
}}

// Filter pill mocks
const stackFilterPills = ['all', 'updates', 'running', 'stopped'].map((f) => ({{
  attrs: {{ 'data-stack-filter': f }},
  getAttribute(k) {{ return this.attrs[k] || null; }},
  classList: makeClassList(f === 'all' ? ['active'] : []),
}}));
stackButtonsBySelector['docker-stacks-filter-bar:[data-stack-filter]'] = stackFilterPills;

const containerFilterPills = ['all', 'updates', 'running', 'stopped'].map((f) => ({{
  attrs: {{ 'data-container-filter': f }},
  getAttribute(k) {{ return this.attrs[k] || null; }},
  classList: makeClassList(f === 'all' ? ['active'] : []),
}}));
stackButtonsBySelector['docker-containers-filter-bar:[data-container-filter]'] = containerFilterPills;

const apiCalls = [];
const toasts = [];
let nextApiResponse = {{ ok: true, status: 200, json: async () => ({{ success: true, message: 'Stack redeployed!' }}) }};

const context = vm.createContext({{
  console,
  Set,
  Array,
  Object,
  String,
  Number,
  Boolean,
  Math,
  JSON,
  URL,
  Promise,
  encodeURIComponent,
  document: {{ getElementById: getEl }},
  cachedDockerStacks: [],
  cachedDockerContainers: [],
  cachedDockerUpdates: [],
  currentStacksFilter: 'all',
  currentContainersQuickFilter: 'all',
  lastContainersRenderKey: '',
  lastStacksRenderKey: '',
  expandedDockerStacks: new Set(),
  redeployingDockerStacks: new Set(),
  containerRegistries: [
    {{ id: 'reg-ghcr', name: 'GitHub GHCR', url: 'https://ghcr.io', token_configured: true, is_default: false }},
  ],
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  closeAllActionsDropdowns: () => {{}},
  showToast: (t) => toasts.push(t),
  fetchDockerStacks: async () => {{}},
  fetchDockerContainers: async () => {{}},
  fetchDockerStatus: async () => {{}},
  fetchDockerUpdates: async () => {{}},
  apiFetch: async (url, opts) => {{
    apiCalls.push({{ url, opts }});
    return nextApiResponse;
  }},
}});

vm.runInContext(
  'const DOCKER_HUB_HOSTS = new Set(["docker.io", "registry-1.docker.io", "index.docker.io", "registry.hub.docker.com"]);',
  context
);

for (const fnName of [
  'extractImageRegistryHost',
  'registryMatchesImageHost',
  'resolveImageRegistryBadgeHtml',
  'isContainerUpdateAvailable',
  'getStackMemberContainers',
  'syncStacksFilterBarUI',
  'syncContainersFilterBarUI',
  'renderDockerStacks',
  'renderDockerContainers',
  'handleRedeployStack',
]) {{
  vm.runInContext(extractFunc(code, fnName), context);
}}

const sampleStacks = [
  {{
    name: 'media',
    status: 'partial',
    managed: true,
    services_count: 2,
    containers_count: 2,
    running_count: 1,
    updates_available_count: 1,
    has_updates: true,
    containers: [
      {{
        id: 'c-plex',
        name: 'media-plex-1',
        service: 'plex',
        image: 'ghcr.io/linuxserver/plex:latest',
        status: 'Up 3 hours',
        state: 'running',
        ports: '32400/tcp',
        update_available: true,
        new_digest: 'sha256:new',
      }},
      {{
        id: 'c-sonarr',
        name: 'media-sonarr-1',
        service: 'sonarr',
        image: 'nginx:alpine',
        status: 'Exited (0)',
        state: 'exited',
        ports: '',
        update_available: false,
        new_digest: '',
      }},
    ],
  }},
  {{
    name: 'monitoring',
    status: 'stopped',
    managed: true,
    services_count: 1,
    containers_count: 1,
    running_count: 0,
    updates_available_count: 0,
    has_updates: false,
    containers: [],
  }},
  {{
    name: 'ext-infra',
    status: 'running',
    managed: false,
    services_count: 1,
    containers_count: 1,
    running_count: 1,
    updates_available_count: 0,
    has_updates: false,
    containers: [],
  }},
];

// 1. Collapsed stack rendering + inline updates banner + >Edit</button> contract
context.renderDockerStacks(sampleStacks);
const banner = getEl('docker-stacks-updates-banner');
if (banner.classList.contains('hidden')) throw new Error('Updates banner should be visible');
if (!getEl('docker-stacks-updates-banner-msg').textContent.includes('1 stack (1 container)')) {{
  throw new Error('Unexpected banner message: ' + getEl('docker-stacks-updates-banner-msg').textContent);
}}
let html = getEl('docker-stacks-tbody').innerHTML;
if (!html.includes('data-stack-action="edit" data-stack="media">Edit</button>')) {{
  throw new Error('Missing >Edit</button> contract on media stack');
}}
if (!html.includes('data-stack-redeploy="media"')) throw new Error('Missing redeploy button for media');
if (!html.includes('⚡ 1 Update')) throw new Error('Missing stack update pill');
if (html.includes('docker-stack-children-row')) throw new Error('Children row should not render when collapsed');

// 2. Expanded stack rendering shows child container rows, registry pill & inline update badge
context.expandedDockerStacks.add('media');
context.renderDockerStacks(sampleStacks);
html = getEl('docker-stacks-tbody').innerHTML;
if (!html.includes('docker-stack-children-row')) throw new Error('Expected expanded child container row');
if (!html.includes('media-plex-1') || !html.includes('media-sonarr-1')) {{
  throw new Error('Missing child containers in expanded stack row');
}}
if (!html.includes('class="registry-pill authenticated"') || !html.includes('GitHub GHCR')) {{
  throw new Error('Missing authenticated GHCR registry pill in child row');
}}
if (!html.includes('⚡ Update Available') || !html.includes('✅ Up to date')) {{
  throw new Error('Missing inline update status pills in child rows');
}}
if (!html.includes('data-stack-child-action="logs" data-cid="c-plex"')) {{
  throw new Error('Missing quick child Logs action');
}}

// 3. Filter pills filter stacks accurately
context.currentStacksFilter = 'updates';
context.renderDockerStacks(sampleStacks);
const updatesOnlyHtml = getEl('docker-stacks-tbody').innerHTML;
if (!updatesOnlyHtml.includes('data-stack-row="media"') || updatesOnlyHtml.includes('data-stack-row="monitoring"')) {{
  throw new Error('Updates filter failed to isolate media stack');
}}
context.currentStacksFilter = 'stopped';
context.renderDockerStacks(sampleStacks);
const stoppedOnlyHtml = getEl('docker-stacks-tbody').innerHTML;
if (!stoppedOnlyHtml.includes('data-stack-row="monitoring"') || stoppedOnlyHtml.includes('data-stack-row="media"')) {{
  throw new Error('Stopped filter failed to isolate monitoring stack');
}}

// 4. Container table preserves 6 columns and inline update badge + filter
const sampleContainers = [
  {{ id: 'c-plex', name: 'media-plex-1', image: 'ghcr.io/linuxserver/plex:latest', state: 'running', status: 'Up 3 hours', ports: '32400/tcp', stack_name: 'media', update_available: true }},
  {{ id: 'c-redis', name: 'redis-cache', image: 'redis:7-alpine', state: 'running', status: 'Up 1 day', ports: '6379/tcp', stack_name: '', update_available: false }},
];
context.renderDockerContainers(null, sampleContainers);
const cHtml = getEl('docker-containers-tbody').innerHTML;
const firstRowTdCount = (cHtml.split('</tr>')[0].match(/<td/g) || []).length;
if (firstRowTdCount !== 6) throw new Error('Expected 6 columns per container row, got ' + firstRowTdCount);
if (!cHtml.includes('⚡ Update Available')) throw new Error('Container row missing inline update badge');

context.currentContainersQuickFilter = 'updates';
context.lastContainersRenderKey = '';
context.renderDockerContainers(null, sampleContainers);
const cFilteredHtml = getEl('docker-containers-tbody').innerHTML;
if (!cFilteredHtml.includes('media-plex-1') || cFilteredHtml.includes('redis-cache')) {{
  throw new Error('Container updates quick filter failed');
}}

// 5. handleRedeployStack dispatches POST /api/docker/stacks/media/redeploy
(async () => {{
  await context.handleRedeployStack('media', null);
  if (apiCalls.length !== 1) throw new Error('Expected 1 redeploy API call');
  if (apiCalls[0].url !== '/api/docker/stacks/media/redeploy' || apiCalls[0].opts.method !== 'POST') {{
    throw new Error('Unexpected redeploy API call: ' + JSON.stringify(apiCalls[0]));
  }}
  if (toasts.length !== 1 || toasts[0].type !== 'success') {{
    throw new Error('Expected success toast after redeploy');
  }}
  console.log('PORTAINER_STACK_VM_PASS');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("PORTAINER_STACK_VM_PASS", proc.stdout)

    def test_cron_and_backups_view_switching_and_hash_routing_in_node_vm(self):
        root = Path(__file__).resolve().parent.parent
        app_js_path = root / "static" / "app.js"

        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(app_js_path))}, 'utf8');

function extractFunc(source, name) {{
  let idx = source.indexOf('async function ' + name + '(');
  if (idx === -1) idx = source.indexOf('function ' + name + '(');
  if (idx === -1) throw new Error('Function not found: ' + name);
  let pDepth = 0, i = source.indexOf('(', idx);
  while (i < source.length) {{
    if (source[i] === '(') pDepth++;
    else if (source[i] === ')') {{
      pDepth--;
      if (pDepth === 0) {{ i++; break; }}
    }}
    i++;
  }}
  while (i < source.length && source[i] !== '{{') i++;
  let depth = 0, started = false;
  while (i < source.length) {{
    if (source[i] === '{{') {{ depth++; started = true; }}
    else if (source[i] === '}}') {{
      depth--;
      if (started && depth === 0) return source.slice(idx, i + 1);
    }}
    i++;
  }}
  throw new Error('Unbalanced braces in ' + name);
}}

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {{
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
    contains: (c) => set.has(c),
  }};
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    elements[id] = {{
      id,
      textContent: '',
      attrs: {{}},
      classList: makeClassList(id.startsWith('view-') ? ['hidden'] : []),
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k]; }},
    }};
  }}
  return elements[id];
}}

const historyUrls = [];
let fetchCronCount = 0;
let refreshBackupsCronCount = 0;
const winObj = {{ location: {{ hash: '#cron', pathname: '/' }} }};

const context = vm.createContext({{
  console,
  Set,
  Array,
  Number,
  String,
  Boolean,
  document: {{
    getElementById: getEl,
    querySelectorAll: () => [],
  }},
  window: winObj,
  history: {{
    replaceState: (_a, _b, url) => {{
      historyUrls.push(url);
      winObj.location.hash = url;
    }},
  }},
  currentViewTab: 'overview',
  currentDockerSubtab: 'stacks',
  currentUsersSubtab: 'users',
  currentAuditSubtab: 'security',
  isAuthenticated: true,
  cachedCronData: {{ jobs: [{{ id: 1, enabled: true }}, {{ id: 2, enabled: false }}] }},
  cachedBackupsData: {{ total_archives: 3 }},
  syncSidebarSubmenus: () => {{}},
  sendWsSubscription: () => {{}},
  fetchCronJobs: () => {{ fetchCronCount++; }},
  refreshBackupsAndCron: () => {{ refreshBackupsCronCount++; }},
}});

for (const fnName of ['switchViewTab', 'syncTabFromHash', 'updateBackupsNavBadge']) {{
  vm.runInContext(extractFunc(code, fnName), context);
}}

// 1. Initial hash #cron routes to dedicated #view-cron
context.syncTabFromHash();
if (context.currentViewTab !== 'cron') throw new Error('Expected cron tab from #cron, got ' + context.currentViewTab);
if (getEl('view-cron').classList.contains('hidden')) throw new Error('#view-cron should be visible');
if (!getEl('view-backups').classList.contains('hidden')) throw new Error('#view-backups should stay hidden');
if (getEl('nav-tab-cron').attrs['aria-selected'] !== 'true') throw new Error('#nav-tab-cron not selected');
if (getEl('page-title').textContent !== 'Cron Scheduler') throw new Error('Unexpected page-title: ' + getEl('page-title').textContent);
if (fetchCronCount !== 1) throw new Error('fetchCronJobs should be called on cron view switch');

// 2. Switch to Backups -> #view-backups visible, #view-cron hidden
context.switchViewTab('backups', true);
if (context.currentViewTab !== 'backups') throw new Error('Expected backups tab');
if (getEl('view-backups').classList.contains('hidden')) throw new Error('#view-backups should be visible');
if (!getEl('view-cron').classList.contains('hidden')) throw new Error('#view-cron should be hidden');
if (getEl('page-title').textContent !== 'Backups') throw new Error('Unexpected page-title: ' + getEl('page-title').textContent);
if (historyUrls[historyUrls.length - 1] !== '#backups') throw new Error('Hash not updated to #backups');
if (refreshBackupsCronCount !== 1) throw new Error('refreshBackupsAndCron should run on backups switch');

// 3. #scheduler alias routes to cron
winObj.location.hash = '#scheduler';
context.syncTabFromHash();
if (context.currentViewTab !== 'cron') throw new Error('#scheduler alias did not route to cron');

// 4. Separate sidebar badges for backups and cron
context.updateBackupsNavBadge();
if (getEl('nav-badge-backups').textContent !== '3' || getEl('nav-badge-backups').classList.contains('hidden')) {{
  throw new Error('Expected #nav-badge-backups=3 visible');
}}
if (getEl('nav-badge-cron').textContent !== '1' || getEl('nav-badge-cron').classList.contains('hidden')) {{
  throw new Error('Expected #nav-badge-cron=1 visible');
}}

console.log('CRON_BACKUPS_VM_PASS');
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("CRON_BACKUPS_VM_PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
