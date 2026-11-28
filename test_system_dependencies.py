import collections
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import api
import main
from test_main import asgi_get, asgi_post


def _completed(returncode: int = 0, stdout: str = "", stderr: str = ""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


class SystemDependencyAuditorTests(unittest.TestCase):
    def test_audit_all_healthy(self):
        which_map = {
            "docker": "/usr/bin/docker",
            "smartctl": "/usr/sbin/smartctl",
            "mdadm": "/sbin/mdadm",
            "ufw": "/usr/sbin/ufw",
            "iptables": "/usr/sbin/iptables",
            "tar": "/usr/bin/tar",
            "gzip": "/usr/bin/gzip",
        }

        with (
            patch("shutil.which", side_effect=lambda name: which_map.get(name)),
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(
                main.docker_manager,
                "_get_compose_cmd",
                return_value=["/usr/bin/docker", "compose"],
            ),
            patch(
                "os.path.exists",
                side_effect=lambda p: p == main.DOCKER_SOCKET_PATH,
            ),
            patch("os.access", return_value=True),
            patch(
                "subprocess.run",
                return_value=_completed(0, stdout="Status: active\n"),
            ),
        ):
            res = main.audit_system_dependencies()

        self.assertTrue(res["healthy"])
        self.assertEqual(res["summary"]["installed"], 5)
        self.assertEqual(res["summary"]["missing"], 0)
        self.assertEqual(res["summary"]["inactive"], 0)
        self.assertEqual(res["summary"]["permission_denied"], 0)
        self.assertEqual(res["summary"]["total"], 5)

        subs = res["subsystems"]
        self.assertEqual(subs["docker"]["status"], "installed")
        self.assertTrue(subs["docker"]["daemon_running"])
        self.assertTrue(subs["docker"]["compose_available"])
        self.assertEqual(subs["docker"]["compose_command"], "/usr/bin/docker compose")
        self.assertTrue(subs["docker"]["socket_accessible"])
        self.assertEqual(subs["docker"]["install_action"], "docker")
        self.assertTrue(subs["docker"]["can_auto_install"])

        self.assertEqual(subs["smart"]["status"], "installed")
        self.assertEqual(subs["smart"]["binary_path"], "/usr/sbin/smartctl")
        self.assertEqual(subs["raid"]["status"], "installed")
        self.assertEqual(subs["raid"]["binary_path"], "/sbin/mdadm")
        self.assertEqual(subs["firewall"]["status"], "installed")
        self.assertEqual(subs["firewall"]["backend"], "ufw")
        self.assertEqual(subs["backups"]["status"], "installed")
        self.assertEqual(subs["backups"]["tar_path"], "/usr/bin/tar")
        self.assertEqual(subs["backups"]["gzip_path"], "/usr/bin/gzip")

    def test_audit_all_missing_binaries_and_remediations(self):
        with (
            patch("shutil.which", return_value=None),
            patch.object(main.docker_manager, "is_running", return_value=False),
            patch.object(
                main.docker_manager,
                "_get_compose_cmd",
                return_value=["docker", "compose"],
            ),
            patch("os.path.exists", return_value=False),
        ):
            res = main.audit_system_dependencies()

        self.assertFalse(res["healthy"])
        self.assertEqual(res["summary"]["installed"], 0)
        self.assertEqual(res["summary"]["missing"], 5)
        self.assertEqual(res["summary"]["inactive"], 0)
        self.assertEqual(res["summary"]["total"], 5)

        subs = res["subsystems"]
        for key in ("docker", "smart", "raid", "firewall", "backups"):
            self.assertEqual(subs[key]["status"], "missing")
            self.assertFalse(subs[key]["installed"])

        self.assertIn(
            "curl -fsSL https://get.docker.com | sh",
            subs["docker"]["remediation"]["commands"],
        )
        self.assertTrue(subs["docker"]["remediation"]["can_auto_install"])
        self.assertEqual(subs["docker"]["remediation"]["install_action"], "docker")
        self.assertFalse(subs["docker"]["compose_available"])

        self.assertEqual(
            subs["smart"]["remediation"]["command"],
            "apt-get install -y smartmontools",
        )
        self.assertEqual(subs["smart"]["remediation"]["install_action"], "smartmontools")
        self.assertEqual(
            subs["raid"]["remediation"]["command"],
            "apt-get install -y mdadm",
        )
        self.assertEqual(subs["raid"]["remediation"]["install_action"], "mdadm")
        self.assertEqual(
            subs["firewall"]["remediation"]["command"],
            "apt-get install -y ufw",
        )
        self.assertEqual(subs["firewall"]["remediation"]["install_action"], "ufw")
        self.assertFalse(subs["backups"]["can_auto_install"])
        self.assertIsNone(subs["backups"]["install_action"])

    def test_audit_inactive_docker_and_inactive_ufw(self):
        which_map = {
            "docker": "/usr/bin/docker",
            "smartctl": "/usr/sbin/smartctl",
            "mdadm": "/sbin/mdadm",
            "ufw": "/usr/sbin/ufw",
            "tar": "/usr/bin/tar",
            "gzip": "/usr/bin/gzip",
        }

        with (
            patch("shutil.which", side_effect=lambda name: which_map.get(name)),
            patch.object(main.docker_manager, "is_running", return_value=False),
            patch.object(
                main.docker_manager,
                "_get_compose_cmd",
                return_value=["docker", "compose"],
            ),
            patch("os.path.exists", return_value=False),
            patch(
                "subprocess.run",
                return_value=_completed(0, stdout="Status: inactive\n"),
            ),
        ):
            res = main.audit_system_dependencies()

        self.assertFalse(res["healthy"])
        self.assertEqual(res["summary"]["installed"], 3)
        self.assertEqual(res["summary"]["inactive"], 2)
        self.assertEqual(res["summary"]["missing"], 0)
        self.assertEqual(res["subsystems"]["docker"]["status"], "inactive")
        self.assertEqual(res["subsystems"]["firewall"]["status"], "inactive")

    def test_audit_docker_socket_permission_denied(self):
        which_map = {
            "docker": "/usr/bin/docker",
            "smartctl": "/usr/sbin/smartctl",
            "mdadm": "/sbin/mdadm",
            "ufw": "/usr/sbin/ufw",
            "tar": "/usr/bin/tar",
            "gzip": "/usr/bin/gzip",
        }

        with (
            patch("shutil.which", side_effect=lambda name: which_map.get(name)),
            patch.object(main.docker_manager, "is_running", return_value=False),
            patch.object(
                main.docker_manager,
                "_get_compose_cmd",
                return_value=["docker", "compose"],
            ),
            patch(
                "os.path.exists",
                side_effect=lambda p: p == main.DOCKER_SOCKET_PATH,
            ),
            patch("os.access", return_value=False),
            patch(
                "subprocess.run",
                return_value=_completed(0, stdout="Status: active\n"),
            ),
        ):
            res = main.audit_system_dependencies()

        self.assertFalse(res["healthy"])
        self.assertEqual(res["subsystems"]["docker"]["status"], "permission_denied")
        self.assertTrue(res["subsystems"]["docker"]["socket_exists"])
        self.assertFalse(res["subsystems"]["docker"]["socket_accessible"])
        self.assertEqual(res["summary"]["permission_denied"], 1)

    def test_audit_firewall_iptables_fallback_and_backups_partial_missing(self):
        which_map = {
            "docker": "/usr/bin/docker",
            "smartctl": "/usr/sbin/smartctl",
            "mdadm": "/sbin/mdadm",
            "ufw": None,
            "iptables": "/usr/sbin/iptables",
            "tar": "/usr/bin/tar",
            "gzip": None,
        }

        with (
            patch("shutil.which", side_effect=lambda name: which_map.get(name)),
            patch.object(main.docker_manager, "is_running", return_value=True),
            patch.object(
                main.docker_manager,
                "_get_compose_cmd",
                return_value=["/usr/bin/docker", "compose"],
            ),
            patch("os.path.exists", return_value=False),
        ):
            res = main.audit_system_dependencies()

        self.assertEqual(res["subsystems"]["firewall"]["status"], "installed")
        self.assertEqual(res["subsystems"]["firewall"]["backend"], "iptables")
        self.assertEqual(res["subsystems"]["backups"]["status"], "missing")
        self.assertEqual(res["subsystems"]["backups"]["tar_path"], "/usr/bin/tar")
        self.assertIsNone(res["subsystems"]["backups"]["gzip_path"])


class SystemDependencyInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_deps_install.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def _get_audit_logs(self) -> list[sqlite3.Row]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC"
            ).fetchall()
        finally:
            conn.close()

    def test_install_apt_whitelisted_subsystems(self):
        for pkg in ("smartmontools", "mdadm", "ufw"):
            with self.subTest(pkg=pkg):
                with patch(
                    "subprocess.run",
                    return_value=_completed(0, stdout=f"installed {pkg}\n"),
                ) as mock_run:
                    res = main.install_system_dependency(pkg, actor="admin")

                self.assertTrue(res["success"])
                self.assertEqual(res["subsystem"], pkg)
                self.assertIn(f"installed {pkg}", res["output"])
                self.assertEqual(mock_run.call_count, 2)
                self.assertEqual(
                    mock_run.call_args_list[0].args[0],
                    ["apt-get", "update", "-qq"],
                )
                self.assertEqual(
                    mock_run.call_args_list[1].args[0],
                    ["apt-get", "install", "-y", pkg],
                )
                self.assertGreater(
                    mock_run.call_args_list[1].kwargs.get("timeout", 0), 0
                )
                self.assertEqual(
                    mock_run.call_args_list[1].kwargs["env"].get("DEBIAN_FRONTEND"),
                    "noninteractive",
                )

        logs = self._get_audit_logs()
        self.assertEqual(len(logs), 3)
        self.assertTrue(
            all(row["event_type"] == "system.dependency.install" for row in logs)
        )
        self.assertTrue(all(row["actor"] == "admin" for row in logs))

    def test_install_docker_whitelisted_and_invalidates_cache(self):
        with (
            patch(
                "subprocess.run",
                return_value=_completed(0, stdout="Docker installed\n"),
            ) as mock_run,
            patch.object(main.docker_manager, "invalidate_cache") as mock_inv,
        ):
            res = main.install_system_dependency("docker", actor="root")

        self.assertTrue(res["success"])
        self.assertEqual(res["subsystem"], "docker")
        mock_inv.assert_called_once()
        self.assertEqual(mock_run.call_count, 2)
        self.assertEqual(
            mock_run.call_args_list[0].args[0],
            ["curl", "-fsSL", "https://get.docker.com", "-o", "/tmp/get-docker.sh"],
        )
        self.assertEqual(
            mock_run.call_args_list[1].args[0],
            ["sh", "/tmp/get-docker.sh"],
        )

    def test_install_rejects_unknown_subsystems(self):
        for bad in ("unknown", "", "backups", "tar", "ufw; rm -rf /"):
            with self.subTest(bad=bad):
                with patch("subprocess.run") as mock_run:
                    with self.assertRaises(ValueError):
                        main.install_system_dependency(bad)
                mock_run.assert_not_called()

    def test_install_handles_nonzero_exit_timeout_and_oserror(self):
        with patch(
            "subprocess.run",
            side_effect=[
                _completed(0, stdout="update ok\n"),
                _completed(100, stderr="E: Unable to locate package\n"),
            ],
        ):
            res_fail = main.install_system_dependency("smartmontools")

        self.assertFalse(res_fail["success"])
        self.assertEqual(res_fail["subsystem"], "smartmontools")
        self.assertIn("Unable to locate package", res_fail["output"])
        self.assertIn("exit code 100", res_fail["message"])

        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["apt-get"], timeout=180),
        ):
            res_timeout = main.install_system_dependency("mdadm")

        self.assertFalse(res_timeout["success"])
        self.assertIn("timed out", res_timeout["message"].lower())

        with patch(
            "subprocess.run",
            side_effect=FileNotFoundError("apt-get not found"),
        ):
            res_oserr = main.install_system_dependency("ufw")

        self.assertFalse(res_oserr["success"])
        self.assertIn("apt-get not found", res_oserr["message"])

        logs = self._get_audit_logs()
        self.assertEqual(len(logs), 3)
        self.assertTrue(all(row["severity"] == "error" for row in logs))


class SystemDependencyApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_deps_api.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.create_user("admin", "adminpass", email="admin@example.com")
        self.session_token = main.create_session("admin")
        self.auth_cookies = {"session_token": self.session_token}

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_get_dependencies_requires_auth_and_returns_audit(self):
        unauth = asgi_get(api.app, "/api/system/dependencies")
        self.assertEqual(unauth.status_code, 401)

        sample_audit = {
            "healthy": False,
            "summary": {
                "installed": 4,
                "missing": 1,
                "inactive": 0,
                "permission_denied": 0,
                "total": 5,
            },
            "subsystems": {
                "docker": {"status": "installed"},
                "smart": {"status": "missing"},
                "raid": {"status": "installed"},
                "firewall": {"status": "installed"},
                "backups": {"status": "installed"},
            },
        }
        with patch.object(main, "audit_system_dependencies", return_value=sample_audit):
            resp = asgi_get(
                api.app, "/api/system/dependencies", cookies=self.auth_cookies
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["healthy"])
        self.assertEqual(data["summary"]["missing"], 1)
        self.assertEqual(data["subsystems"]["smart"]["status"], "missing")

    def test_install_dependency_requires_auth_validates_and_records_audit_log(self):
        unauth = asgi_post(
            api.app,
            "/api/system/dependencies/install",
            json_body={"subsystem": "smartmontools"},
        )
        self.assertEqual(unauth.status_code, 401)

        bad_resp = asgi_post(
            api.app,
            "/api/system/dependencies/install",
            json_body={"subsystem": "invalid_pkg"},
            cookies=self.auth_cookies,
        )
        self.assertEqual(bad_resp.status_code, 400)

        empty_resp = asgi_post(
            api.app,
            "/api/system/dependencies/install",
            json_body={"subsystem": ""},
            cookies=self.auth_cookies,
        )
        self.assertEqual(empty_resp.status_code, 400)

        refreshed_audit = {
            "healthy": True,
            "summary": {
                "installed": 5,
                "missing": 0,
                "inactive": 0,
                "permission_denied": 0,
                "total": 5,
            },
            "subsystems": {
                "docker": {"status": "installed"},
                "smart": {"status": "installed"},
                "raid": {"status": "installed"},
                "firewall": {"status": "installed"},
                "backups": {"status": "installed"},
            },
        }

        with (
            patch("subprocess.run", return_value=_completed(0, stdout="ok\n")),
            patch.object(
                main, "audit_system_dependencies", return_value=refreshed_audit
            ),
        ):
            ok_resp = asgi_post(
                api.app,
                "/api/system/dependencies/install",
                json_body={"subsystem": "smartmontools"},
                cookies=self.auth_cookies,
            )

        self.assertEqual(ok_resp.status_code, 200)
        payload = ok_resp.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["result"]["subsystem"], "smartmontools")
        self.assertTrue(payload["dependencies"]["healthy"])

        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            logs = conn.execute(
                "SELECT * FROM audit_logs WHERE event_type = 'system.dependency.install'"
            ).fetchall()
        finally:
            conn.close()

        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["actor"], "admin")
        self.assertEqual(logs[0]["severity"], "info")

    def test_install_dependency_endpoint_surfaces_command_failure(self):
        with (
            patch(
                "subprocess.run",
                return_value=_completed(1, stderr="dpkg interrupted\n"),
            ),
            patch.object(
                main,
                "audit_system_dependencies",
                return_value={"healthy": False, "summary": {}, "subsystems": {}},
            ),
        ):
            resp = asgi_post(
                api.app,
                "/api/system/dependencies/install",
                json_body={"subsystem": "mdadm"},
                cookies=self.auth_cookies,
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["success"])
        self.assertFalse(data["result"]["success"])
        self.assertIn("dpkg interrupted", data["result"]["output"])
        self.assertIn("dependencies", data)


class SystemDependencyFrontendContractsTests(unittest.TestCase):
    def test_zero_duplicate_html_ids_and_dependency_dom_css_js_contracts(self):
        root = Path(__file__).parent
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        css = (root / "static" / "styles.css").read_text(encoding="utf-8")

        all_ids = re.findall(r'\bid=["\']([^"\']+)["\']', html)
        duplicates = {k: v for k, v in collections.Counter(all_ids).items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate HTML IDs found in static/index.html: {duplicates}",
        )

        required_dom_ids = [
            "nav-dependencies-indicator",
            "btn-open-dependencies-modal",
            "nav-dependencies-label",
            "docker-dependency-card",
            "docker-dependency-title",
            "docker-dependency-desc",
            "docker-dependency-cmd",
            "btn-copy-docker-dep-cmd",
            "btn-install-docker-dep",
            "smart-dependency-banner",
            "smart-dependency-desc",
            "smart-dependency-cmd",
            "btn-copy-smart-dep-cmd",
            "btn-install-smart-dep",
            "raid-dependency-banner",
            "raid-dependency-desc",
            "raid-dependency-cmd",
            "btn-copy-raid-dep-cmd",
            "btn-install-raid-dep",
            "firewall-dependency-banner",
            "firewall-dependency-desc",
            "firewall-dependency-cmd",
            "btn-copy-firewall-dep-cmd",
            "btn-install-firewall-dep",
            "modal-system-dependencies",
            "dependencies-modal-title",
            "dependencies-overall-badge",
            "btn-refresh-dependencies",
            "btn-close-dependencies-modal",
            "dependencies-modal-feedback",
            "dependencies-subsystems-list",
            "btn-dismiss-dependencies-modal",
        ]
        for dom_id in required_dom_ids:
            self.assertIn(
                f'id="{dom_id}"',
                html,
                f"Missing #{dom_id} in static/index.html",
            )

        for css_sel in [
            ".nav-dependencies-indicator",
            ".btn-dependencies-pill.dep-healthy",
            ".btn-dependencies-pill.dep-warning",
            ".dependency-banner",
            ".dependencies-modal-card",
            ".dependency-subsystem-card",
            ".btn-copy-dep-cmd",
        ]:
            self.assertIn(css_sel, css, f"Missing CSS selector {css_sel} in static/styles.css")

        for fn_sig in [
            "function getDependencyStatusMeta(",
            "function getSubsystemInstallAction(",
            "function getSubsystemCommands(",
            "function getSubsystemDescription(",
            "async function copyDependencyCommand(",
            "function setDependencyModalFeedback(",
            "function renderContextualDependencyBanner(",
            "function renderSystemDependencies(",
            "async function fetchSystemDependencies(",
            "function openSystemDependenciesModal(",
            "function closeSystemDependenciesModal(",
            "async function handleInstallDependency(",
        ]:
            self.assertIn(fn_sig, js, f"Missing JS function '{fn_sig}' in static/app.js")

    def test_dependencies_indicator_banners_modal_copy_and_install_in_node_vm(self):
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('static/app.js', 'utf8');

function extractFunc(source, name) {
  let idx = source.indexOf('async function ' + name + '(');
  if (idx === -1) idx = source.indexOf('function ' + name + '(');
  if (idx === -1) throw new Error('Function not found: ' + name);
  let pIdx = source.indexOf('(', idx);
  let pDepth = 0;
  while (pIdx < source.length) {
    if (source[pIdx] === '(') pDepth++;
    else if (source[pIdx] === ')') {
      pDepth--;
      if (pDepth === 0) break;
    }
    pIdx++;
  }
  let bodyStart = source.indexOf('{', pIdx);
  let depth = 0, started = false, i = bodyStart;
  while (i < source.length) {
    if (source[i] === '{') { depth++; started = true; }
    else if (source[i] === '}') {
      depth--;
      if (started && depth === 0) return source.slice(idx, i + 1);
    }
    i++;
  }
  throw new Error('Unbalanced braces in ' + name);
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
  };
}

const elements = {};
function getEl(id) {
  if (!elements[id]) {
    elements[id] = {
      id,
      textContent: '',
      innerHTML: '',
      className: '',
      title: '',
      disabled: false,
      classList: makeClassList(['hidden']),
      querySelectorAll: () => [],
    };
  }
  return elements[id];
}

const apiCalls = [];
const copied = [];
const toasts = [];
let smartRefreshCount = 0;
let nextResponses = {};

const context = vm.createContext({
  console,
  Set,
  Array,
  Object,
  String,
  Number,
  Boolean,
  JSON,
  setTimeout: () => {},
  systemDependencies: null,
  isAuditingDependencies: false,
  installingDependencyKeys: new Set(),
  document: { getElementById: getEl },
  navigator: {
    clipboard: {
      writeText: async (txt) => { copied.push(txt); },
    },
  },
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  showToast: (t) => toasts.push(t),
  fetchDockerStatus: () => {},
  fetchSmartDisks: () => { smartRefreshCount++; },
  fetchNetworkSecurity: () => {},
  apiFetch: async (url, opts = {}) => {
    apiCalls.push({ url, opts });
    return nextResponses[url];
  },
});

for (const fnName of [
  'getDependencyStatusMeta',
  'getSubsystemInstallAction',
  'getSubsystemCommands',
  'getSubsystemDescription',
  'copyDependencyCommand',
  'setDependencyModalFeedback',
  'renderContextualDependencyBanner',
  'renderSystemDependencies',
  'fetchSystemDependencies',
  'openSystemDependenciesModal',
  'closeSystemDependenciesModal',
  'handleInstallDependency',
]) {
  vm.runInContext(extractFunc(code, fnName), context);
}

const issuePayload = {
  healthy: false,
  summary: { installed: 1, missing: 2, inactive: 1, permission_denied: 1, total: 5 },
  subsystems: {
    docker: {
      name: 'Docker Engine',
      status: 'permission_denied',
      remediation: {
        description: 'Add user to docker group',
        commands: ['sudo usermod -aG docker $USER'],
        can_auto_install: false,
        install_action: 'docker',
      },
    },
    smart: {
      name: 'SMART Monitoring',
      status: 'missing',
      remediation: {
        description: 'Install smartmontools for drive health',
        command: 'apt-get install -y smartmontools',
        can_auto_install: true,
        install_action: 'smartmontools',
      },
    },
    raid: {
      name: 'Software RAID',
      status: 'installed',
      binary_path: '/sbin/mdadm',
      remediation: { description: 'Ready', commands: [], can_auto_install: true, install_action: 'mdadm' },
    },
    firewall: {
      name: 'UFW Firewall',
      status: 'inactive',
      remediation: {
        description: 'Enable UFW service',
        command: 'ufw enable',
        can_auto_install: true,
        install_action: 'ufw',
      },
    },
    backups: {
      name: 'Backup Tools',
      status: 'missing',
      remediation: {
        description: 'Install tar and gzip',
        command: 'apt-get install -y tar gzip',
        can_auto_install: false,
        install_action: null,
      },
    },
  },
};

const healthyPayload = {
  healthy: true,
  summary: { installed: 5, missing: 0, inactive: 0, permission_denied: 0, total: 5 },
  subsystems: {
    docker: { name: 'Docker Engine', status: 'installed', remediation: { can_auto_install: true, install_action: 'docker' } },
    smart: { name: 'SMART Monitoring', status: 'installed', remediation: { can_auto_install: true, install_action: 'smartmontools' } },
    raid: { name: 'Software RAID', status: 'installed', remediation: { can_auto_install: true, install_action: 'mdadm' } },
    firewall: { name: 'UFW Firewall', status: 'installed', remediation: { can_auto_install: true, install_action: 'ufw' } },
    backups: { name: 'Backup Tools', status: 'installed', remediation: { can_auto_install: false, install_action: null } },
  },
};

(async () => {
  // 1. Fetch & render issues state
  nextResponses['/api/system/dependencies'] = { ok: true, status: 200, json: async () => issuePayload };
  await context.fetchSystemDependencies({ silent: true });

  const pillBtn = getEl('btn-open-dependencies-modal');
  if (!pillBtn.classList.contains('dep-warning') || getEl('nav-dependencies-label').textContent !== '⚠️ Dependencies (4)') {
    throw new Error('Header pill warning state mismatch: ' + getEl('nav-dependencies-label').textContent);
  }
  if (getEl('docker-dependency-card').classList.contains('hidden')) throw new Error('Docker card should be visible');
  if (getEl('docker-dependency-title').textContent !== 'Docker Socket Permission Denied') {
    throw new Error('Docker card title mismatch: ' + getEl('docker-dependency-title').textContent);
  }
  if (!getEl('btn-install-docker-dep').classList.contains('hidden')) {
    throw new Error('Docker install button should be hidden when can_auto_install=false');
  }
  if (getEl('smart-dependency-banner').classList.contains('hidden')) throw new Error('SMART banner should be visible');
  if (!getEl('raid-dependency-banner').classList.contains('hidden')) throw new Error('RAID banner should be hidden when installed');
  if (getEl('firewall-dependency-banner').classList.contains('hidden')) throw new Error('Firewall banner should be visible');
  if (getEl('dependencies-overall-badge').textContent !== '1/5 READY') {
    throw new Error('Overall badge mismatch: ' + getEl('dependencies-overall-badge').textContent);
  }

  const listHtml = getEl('dependencies-subsystems-list').innerHTML;
  if (!listHtml.includes('data-install-dep="smartmontools"') || !listHtml.includes('data-copy-dep-cmd="apt-get install -y smartmontools"')) {
    throw new Error('Modal list missing install/copy buttons');
  }
  if (listHtml.includes('data-install-dep="backups"')) {
    throw new Error('Backups should not have auto-install button');
  }

  // 2. Open & close modal
  context.openSystemDependenciesModal();
  if (getEl('modal-system-dependencies').classList.contains('hidden')) throw new Error('Modal did not open');
  context.closeSystemDependenciesModal();
  if (!getEl('modal-system-dependencies').classList.contains('hidden')) throw new Error('Modal did not close');

  // 3. Copy command button
  const copyBtn = { textContent: 'Copy' };
  await context.copyDependencyCommand('apt-get install -y smartmontools', copyBtn);
  if (copied[0] !== 'apt-get install -y smartmontools' || copyBtn.textContent !== 'Copied!') {
    throw new Error('Copy command failed');
  }

  // 4. 1-Click install dispatch + healthy state transition
  nextResponses['/api/system/dependencies/install'] = {
    ok: true,
    status: 200,
    json: async () => ({
      success: true,
      result: { subsystem: 'smartmontools', success: true, message: 'Installed smartmontools' },
      dependencies: healthyPayload,
    }),
  };
  const installBtn = { disabled: false, innerHTML: '1-Click Install' };
  await context.handleInstallDependency('smartmontools', installBtn);

  const installReq = apiCalls.find((c) => c.url === '/api/system/dependencies/install');
  if (!installReq || installReq.opts.method !== 'POST' || JSON.parse(installReq.opts.body).subsystem !== 'smartmontools') {
    throw new Error('Unexpected install API call: ' + JSON.stringify(installReq));
  }
  if (smartRefreshCount !== 1) throw new Error('Expected fetchSmartDisks refresh after smartmontools install');
  if (installBtn.disabled !== false) throw new Error('Install button not re-enabled');
  if (!pillBtn.classList.contains('dep-healthy') || getEl('nav-dependencies-label').textContent !== 'Subsystems OK') {
    throw new Error('Header pill did not transition to healthy');
  }
  if (!getEl('smart-dependency-banner').classList.contains('hidden')) throw new Error('SMART banner should hide after install');
  if (getEl('dependencies-overall-badge').textContent !== 'ALL HEALTHY (5/5)') {
    throw new Error('Overall badge did not transition to ALL HEALTHY');
  }
  if (!getEl('dependencies-modal-feedback').className.includes('feedback-success')) {
    throw new Error('Missing success feedback alert');
  }

  // 5. Install failure path surfaces error feedback and re-enables button
  nextResponses['/api/system/dependencies/install'] = {
    ok: true,
    status: 200,
    json: async () => ({
      success: false,
      result: { subsystem: 'mdadm', success: false, message: 'apt-get failed with exit code 100' },
      dependencies: issuePayload,
    }),
  };
  await context.handleInstallDependency('mdadm', installBtn);
  if (!getEl('dependencies-modal-feedback').className.includes('feedback-error') ||
      getEl('dependencies-modal-feedback').textContent !== 'apt-get failed with exit code 100') {
    throw new Error('Install failure not surfaced in modal feedback');
  }
  if (installBtn.disabled !== false) throw new Error('Install button not re-enabled after failure');

  console.log('DEPS_VM_PASS');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM dependencies test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("DEPS_VM_PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
