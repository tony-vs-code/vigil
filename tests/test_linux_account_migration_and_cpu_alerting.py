import asyncio
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from subprocess import CalledProcessError
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import api
import main
from test_main import asgi_get, asgi_post


def _fake_passwd(entries):
    return [
        SimpleNamespace(
            pw_name=e["name"],
            pw_passwd="x",
            pw_uid=e["uid"],
            pw_gid=e["gid"],
            pw_gecos="",
            pw_dir=e.get("home", f"/home/{e['name']}"),
            pw_shell=e.get("shell", "/bin/bash"),
        )
        for e in entries
    ]


def _fake_groups(entries):
    return [
        SimpleNamespace(
            gr_name=e["name"],
            gr_passwd="x",
            gr_gid=e["gid"],
            gr_mem=list(e.get("members", [])),
        )
        for e in entries
    ]


class LinuxAccountAuthAndMigrationTests(unittest.TestCase):
    """Tests for host Linux user lookup, PAM auth, account migration, and PTY sudo elevation."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_linux_auth.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()

        self.pw_entries = _fake_passwd(
            [
                {"name": "root", "uid": 0, "gid": 0, "home": "/root", "shell": "/bin/bash"},
                {"name": "vigil", "uid": 998, "gid": 998, "home": "/var/lib/vigil", "shell": "/usr/sbin/nologin"},
                {"name": "anthony", "uid": 1000, "gid": 1000, "shell": "/bin/bash"},
                {"name": "viewer", "uid": 1001, "gid": 1001, "shell": "/bin/zsh"},
                {"name": "nobody", "uid": 65534, "gid": 65534, "shell": "/usr/sbin/nologin"},
            ]
        )
        self.gr_entries = _fake_groups(
            [
                {"name": "root", "gid": 0, "members": []},
                {"name": "vigil", "gid": 998, "members": []},
                {"name": "anthony", "gid": 1000, "members": []},
                {"name": "viewer", "gid": 1001, "members": []},
                {"name": "sudo", "gid": 27, "members": ["anthony"]},
                {"name": "docker", "gid": 999, "members": ["anthony", "vigil"]},
            ]
        )

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def _patch_pwd_grp(self):
        pw_by_name = {p.pw_name: p for p in self.pw_entries}
        gr_by_gid = {g.gr_gid: g for g in self.gr_entries}

        def fake_getpwnam(name):
            if name in pw_by_name:
                return pw_by_name[name]
            raise KeyError(name)

        def fake_getgrgid(gid):
            if gid in gr_by_gid:
                return gr_by_gid[gid]
            raise KeyError(gid)

        return (
            patch.object(main.pwd, "getpwnam", side_effect=fake_getpwnam),
            patch.object(main.pwd, "getpwall", return_value=self.pw_entries),
            patch.object(main.grp, "getgrgid", side_effect=fake_getgrgid),
            patch.object(main.grp, "getgrall", return_value=self.gr_entries),
        )

    def test_host_linux_user_info_and_eligible_users(self):
        p1, p2, g1, g2 = self._patch_pwd_grp()
        with p1, p2, g1, g2:
            anthony = main.get_host_linux_user_info("anthony")
            self.assertIsNotNone(anthony)
            self.assertTrue(anthony["is_sudoer"])
            self.assertTrue(anthony["is_login_allowed"])
            self.assertIn("sudo", anthony["groups"])
            self.assertIn("docker", anthony["groups"])

            viewer = main.get_host_linux_user_info("viewer")
            self.assertIsNotNone(viewer)
            self.assertFalse(viewer["is_sudoer"])
            self.assertTrue(viewer["is_login_allowed"])

            svc_vigil = main.get_host_linux_user_info("vigil")
            self.assertIsNotNone(svc_vigil)
            self.assertFalse(svc_vigil["is_login_allowed"])

            self.assertIsNone(main.get_host_linux_user_info("missing_user"))

            eligible = main.list_eligible_linux_login_users()
            self.assertEqual([u["username"] for u in eligible], ["anthony", "viewer"])
            self.assertTrue(eligible[0]["is_sudoer"])
            self.assertFalse(eligible[1]["is_sudoer"])

    def test_direct_linux_login_and_account_migration_api(self):
        # 1. Legacy local admin user exists
        main.create_user("admin", "localpass123")
        local_token = main.create_session("admin")
        local_cookies = {"session_token": local_token}

        p1, p2, g1, g2 = self._patch_pwd_grp()
        with p1, p2, g1, g2:
            # Auth status before migration
            st_before = asgi_get(api.app, "/api/auth/status", cookies=local_cookies).json()
            self.assertTrue(st_before["authenticated"])
            self.assertEqual(st_before["auth_source"], "local")
            self.assertTrue(st_before["can_migrate"])

            # Eligible Linux users endpoint
            self.assertEqual(asgi_get(api.app, "/api/auth/linux-users").status_code, 401)
            lu_resp = asgi_get(api.app, "/api/auth/linux-users", cookies=local_cookies)
            self.assertEqual(lu_resp.status_code, 200)
            self.assertEqual([u["username"] for u in lu_resp.json()["users"]], ["anthony", "viewer"])

            # Migration rejects ineligible/nonexistent Linux user -> 400
            bad_user = asgi_post(
                api.app,
                "/api/auth/migrate-linux-account",
                cookies=local_cookies,
                json_body={"linux_username": "vigil", "password": "pw"},
            )
            self.assertEqual(bad_user.status_code, 400)

            # Migration rejects wrong Linux password -> 403
            with patch.object(main, "_run_pty_su_command", return_value=(1, "su: Authentication failure")):
                bad_pw = asgi_post(
                    api.app,
                    "/api/auth/migrate-linux-account",
                    cookies=local_cookies,
                    json_body={"linux_username": "anthony", "password": "wrong-linux-password"},
                )
            self.assertEqual(bad_pw.status_code, 403)

            # Successful migration (with remove_local_password=True)
            secret_linux_pw = "AnthonyLinuxPass!42"
            with patch.object(main, "_run_pty_su_command", return_value=(0, "")) as mock_pty:
                ok_mig = asgi_post(
                    api.app,
                    "/api/auth/migrate-linux-account",
                    cookies=local_cookies,
                    json_body={
                        "linux_username": "anthony",
                        "password": secret_linux_pw,
                        "remove_local_password": True,
                    },
                )
            self.assertEqual(ok_mig.status_code, 200)
            mig_data = ok_mig.json()
            self.assertTrue(mig_data["migrated"])
            self.assertEqual(mig_data["linux_username"], "anthony")
            self.assertEqual(mig_data["auth_source"], "system")
            self.assertTrue(mig_data["is_sudoer"])
            mock_pty.assert_called_once()

            # Audit log recorded auth.account.migrated without password
            logs, _ = main.get_audit_logs(limit=10, event_type="auth.account.migrated")
            self.assertEqual(len(logs), 1)
            self.assertNotIn(secret_linux_pw, logs[0]["description"] or "")
            self.assertNotIn(secret_linux_pw, json.dumps(logs[0].get("metadata") or {}))

            # Old local password is no longer accepted for migrated user
            old_login = asgi_post(
                api.app,
                "/api/auth/login",
                json_body={"username": "admin", "password": "localpass123"},
            )
            self.assertEqual(old_login.status_code, 401)

            # Status after migration reflects system auth & sudoer permissions
            st_after = asgi_get(api.app, "/api/auth/status", cookies=local_cookies).json()
            self.assertEqual(st_after["auth_source"], "system")
            self.assertEqual(st_after["linux_username"], "anthony")
            self.assertTrue(st_after["is_sudoer"])
            self.assertFalse(st_after["can_migrate"])

            # Direct Linux login for user not yet in SQLite ('viewer', non-sudoer)
            with patch.object(main, "_run_pty_su_command", return_value=(0, "")):
                viewer_login = asgi_post(
                    api.app,
                    "/api/auth/login",
                    json_body={"username": "viewer", "password": "viewer-pw"},
                )
            self.assertEqual(viewer_login.status_code, 200)
            vdata = viewer_login.json()
            self.assertTrue(vdata["authenticated"])
            self.assertEqual(vdata["username"], "viewer")
            self.assertEqual(vdata["linux_username"], "viewer")
            self.assertEqual(vdata["auth_source"], "system")
            self.assertFalse(vdata["is_sudoer"])

    def test_privilege_manager_pty_sudo_elevation_and_non_sudoer_rejection(self):
        pm = main.PrivilegeManager()
        p1, p2, g1, g2 = self._patch_pwd_grp()
        with (
            p1,
            p2,
            g1,
            g2,
            patch.object(pm, "is_root", return_value=False),
            patch.object(pm, "current_user", return_value="vigil"),
            patch.object(pm, "sudo_available", return_value=True),
        ):
            # 1. Non-sudoer Linux user ('viewer') is denied elevation
            with self.assertRaises(PermissionError) as ctx:
                pm.verify_and_elevate("sess-viewer", "viewer-pw", linux_username="viewer", actor="viewer")
            self.assertIn("not a member of the 'sudo' group", str(ctx.exception))

            # 2. Sudoer Linux user ('anthony') elevates via PTY su + sudo
            with patch.object(main, "_run_pty_su_command", return_value=(0, "")) as mock_pty:
                status = pm.verify_and_elevate(
                    "sess-anthony",
                    "anthony-pw",
                    ttl_seconds=900,
                    linux_username="anthony",
                    actor="admin",
                )
            self.assertTrue(status["elevated"])
            self.assertEqual(status["mode"], "sudo")
            self.assertEqual(status["linux_username"], "anthony")
            self.assertTrue(status["is_sudoer"])
            self.assertTrue(status["can_elevate"])
            self.assertEqual(status["effective_admin_user"], "anthony")
            mock_pty.assert_called_once_with(
                "anthony",
                "anthony-pw",
                f"sudo -S -k -p '{main._SUDO_PTY_SENTINEL}' -v",
                second_password="anthony-pw",
                timeout=15,
                second_prompt_sentinel=main._SUDO_PTY_SENTINEL,
            )

            # 3. run_privileged executes via PTY su + sudo with shlex-escaped command
            with patch.object(main, "_run_pty_su_command", return_value=(0, "upgraded ok")) as mock_exec:
                proc = pm.run_privileged(["apt-get", "install", "-y", "smartmontools"], session_key="sess-anthony")
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "upgraded ok")
            mock_exec.assert_called_once_with(
                "anthony",
                "anthony-pw",
                f"sudo -S -p '{main._SUDO_PTY_SENTINEL}' -- apt-get install -y smartmontools",
                second_password="anthony-pw",
                timeout=60,
                second_prompt_sentinel=main._SUDO_PTY_SENTINEL,
            )

            # 4. API GET /api/system/privileges reflects non-sudoer session flags
            main.create_user("viewer", "x")
            main.ensure_linux_login_user("viewer")
            viewer_tok = main.create_session("viewer", linux_username="viewer", auth_source="system")
            priv_resp = asgi_get(
                api.app,
                "/api/system/privileges",
                cookies={"session_token": viewer_tok},
            )
            self.assertEqual(priv_resp.status_code, 200)
            pdata = priv_resp.json()
            self.assertEqual(pdata["linux_username"], "viewer")
            self.assertEqual(pdata["auth_source"], "system")
            self.assertFalse(pdata["is_sudoer"])
            self.assertFalse(pdata["can_elevate"])

            elev_resp = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies={"session_token": viewer_tok},
                json_body={"password": "pw"},
            )
            self.assertEqual(elev_resp.status_code, 403)


class SustainedCpuAlertAndReleaseFallbackTests(unittest.TestCase):
    """Tests for sustained CPU breach alerting, normalized CPU embeds, and GitHub release fallback."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_cpu_alerts.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.reset_cpu_breach_streak()

    def tearDown(self):
        main.reset_cpu_breach_streak()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_sustained_cpu_breach_streak_and_load_vs_cores_embed(self):
        t0 = time.time()
        main.update_notification_center_config(
            {
                "channels": {
                    "discord": {"enabled": True, "bot_token": "tok", "channel_id": "123"}
                },
                "thresholds": {
                    "enabled": True,
                    "cpu_percent": 85.0,
                    "cpu_sustained_samples": 3,
                    "ram_percent": 99.0,
                    "disk_percent": 99.0,
                    "raid_degraded": False,
                    "smart_failure": False,
                    "cooldown_minutes": 60,
                },
            }
        )

        # Verify default config has cpu_sustained_samples == 3
        self.assertEqual(
            main.DEFAULT_NOTIFICATION_CENTER_CONFIG["thresholds"]["cpu_sustained_samples"],
            3,
        )

        # Sample normalized-first formatting directly on multi-core Plex workload
        plex_field = main._format_forensic_processes_field(
            [
                {
                    "pid": 3080545,
                    "name": "Plex Media Serv",
                    "cpu_percent": 2019.1,
                    "status": "running",
                }
            ],
            "cpu",
            limit=3,
            system_metrics={"core_count": 24},
        )
        self.assertIsNotNone(plex_field)
        self.assertIn("1. `Plex Media Serv` [PID 3080545] — 84.1% (20.2 / 24 cores)", plex_field["value"])

        mock_vm = MagicMock(percent=30.0, used=3000, total=10000, available=7000)
        procs = [
            MagicMock(
                info={
                    "pid": 3080545,
                    "name": "Plex Media Serv",
                    "username": "plex",
                    "cpu_percent": 2019.1,
                    "memory_percent": 12.0,
                    "memory_info": MagicMock(rss=512 * 1024 * 1024),
                    "cmdline": ["/usr/lib/plexmediaserver/Plex Media Server"],
                    "status": "running",
                    "num_threads": 24,
                }
            )
        ]

        with (
            patch("psutil.virtual_memory", return_value=mock_vm),
            patch("psutil.process_iter", return_value=procs),
            patch("psutil.cpu_count", return_value=24),
            patch("os.getloadavg", return_value=(5.53, 4.1, 3.0), create=True),
            patch.object(main, "get_disk_usage_statvfs", return_value={"percent": 20.0}),
            patch.object(main, "send_message", new=AsyncMock(return_value=True)),
        ):
            # 1st spike -> suppressed
            with patch("psutil.cpu_percent", return_value=92.0):
                a1 = asyncio.run(main.evaluate_threshold_alerts(now=t0))
            self.assertEqual(a1, [])

            # 2nd spike -> suppressed
            with patch("psutil.cpu_percent", return_value=93.0):
                a2 = asyncio.run(main.evaluate_threshold_alerts(now=t0 + 10))
            self.assertEqual(a2, [])

            # Drop below threshold -> resets streak!
            with patch("psutil.cpu_percent", return_value=40.0):
                a_drop = asyncio.run(main.evaluate_threshold_alerts(now=t0 + 20))
            self.assertEqual(a_drop, [])

            # Next spike starts from 1 again -> suppressed (1, 2) then fires on 3rd!
            with patch("psutil.cpu_percent", return_value=91.0):
                self.assertEqual(asyncio.run(main.evaluate_threshold_alerts(now=t0 + 30)), [])
            with patch("psutil.cpu_percent", return_value=94.0):
                self.assertEqual(asyncio.run(main.evaluate_threshold_alerts(now=t0 + 40)), [])
            with patch("psutil.cpu_percent", return_value=96.0):
                a3 = asyncio.run(main.evaluate_threshold_alerts(now=t0 + 50))

        self.assertEqual(len(a3), 1)
        cpu_alert = a3[0]
        self.assertEqual(cpu_alert["metric"], "cpu")
        fields = {f["name"]: f["value"] for f in cpu_alert["embed"]["fields"]}
        self.assertIn("Load vs. Cores", fields)
        self.assertIn("5.53", fields["Load vs. Cores"])
        self.assertIn("24", fields["Load vs. Cores"])
        self.assertIn("23%", fields["Load vs. Cores"])
        self.assertIn("1. `Plex Media Serv` [PID 3080545] — 84.1% (20.2 / 24 cores)", fields["Top Contributing Processes"])

        snap = main.get_forensic_snapshot(cpu_alert["snapshot_id"])
        self.assertIsNotNone(snap)
        self.assertEqual(snap["context"]["load_1m"], 5.53)
        self.assertEqual(snap["context"]["core_count"], 24)
        self.assertEqual(snap["context"]["load_percent"], 23.0)

    def test_check_for_release_update_github_api_fallback_on_nonroot_git_error(self):
        gh_payload = json.dumps(
            {
                "tag_name": "v1.6.0",
                "target_commitish": "abcdef1234567890",
                "body": "### What's New 🚀\n- Linux PAM auth\n",
                "html_url": "https://github.com/tony-vs-code/vigil/releases/tag/v1.6.0",
            }
        ).encode("utf-8")

        fake_resp = MagicMock()
        fake_resp.read.return_value = gh_payload
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        def failing_git(cmd, *args, **kwargs):
            raise CalledProcessError(128, cmd, output=b"fatal: detected dubious ownership in repository")

        with (
            patch.object(
                main,
                "get_current_version_info",
                return_value={"version": "1.5.2", "commit": "1112223"},
            ),
            patch.object(main, "check_output", side_effect=failing_git),
            patch("urllib.request.urlopen", return_value=fake_resp) as mock_urlopen,
        ):
            res = main.check_for_release_update()

        mock_urlopen.assert_called_once()
        self.assertTrue(res["update_available"])
        self.assertEqual(res["current_version"], "1.5.2")
        self.assertEqual(res["latest_version"], "1.6.0")
        self.assertEqual(res["latest_commit"], "abcdef1")
        self.assertEqual(res["release_notes"], "### What's New\n- Linux PAM auth")

    def test_readonly_0555_repo_dir_get_current_version_and_check_release_update(self):
        """Verify ProtectSystem=strict / non-root read-only REPO_DIR (0555) update checks never write to REPO_DIR."""
        with tempfile.TemporaryDirectory() as tmp:
            ro_repo = Path(tmp) / "vigil_readonly_repo"
            ro_repo.mkdir(mode=0o755)
            pyproject = ro_repo / "pyproject.toml"
            pyproject.write_text('[project]\nname = "vigil"\nversion = "1.5.1"\n', encoding="utf-8")
            fake_git_dir = ro_repo / ".git"
            fake_git_dir.mkdir(mode=0o755)
            # Lock permissions down to read-only (0555 dirs, 0444 files)
            pyproject.chmod(0o444)
            fake_git_dir.chmod(0o555)
            ro_repo.chmod(0o555)

            try:
                with (
                    patch.object(main, "REPO_DIR", ro_repo),
                    patch.object(
                        main,
                        "_fetch_latest_github_release",
                        return_value={
                            "tag": "v1.5.2",
                            "version": "1.5.2",
                            "release_notes": "### Fix\n- Non-root uv venv fix",
                            "commit": "deadbee",
                            "html_url": "https://github.com/tony-vs-code/vigil/releases/tag/v1.5.2",
                        },
                    ) as mock_gh,
                ):
                    cur = main.get_current_version_info()
                    self.assertEqual(cur["version"], "1.5.1")
                    self.assertEqual(cur["current_version"], "1.5.1")

                    upd = main.check_for_release_update()
                    mock_gh.assert_called_once()
                    self.assertTrue(upd["update_available"])
                    self.assertEqual(upd["current_version"], "1.5.1")
                    self.assertEqual(upd["latest_version"], "1.5.2")
                    self.assertEqual(upd["latest_commit"], "deadbee")
                    self.assertIn("Non-root uv venv fix", upd["release_notes"])
            finally:
                # Restore write permission for TemporaryDirectory cleanup
                ro_repo.chmod(0o755)
                fake_git_dir.chmod(0o755)
                pyproject.chmod(0o644)


class LinuxAccountAndCpuFrontendContractTests(unittest.TestCase):
    """DOM integrity and Node VM behavioral tests for v1.6.0 UI features."""

    def test_zero_duplicate_html_ids_and_v160_dom_contracts(self):
        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "static" / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        seen = {}
        for el_id in ids:
            seen[el_id] = seen.get(el_id, 0) + 1
        duplicates = {k: v for k, v in seen.items() if v > 1}
        self.assertEqual(duplicates, {}, f"Duplicate HTML IDs found in index.html: {duplicates}")

        for required_id in (
            "login-linux-hint",
            "linux-account-linked-banner",
            "linux-account-linked-text",
            "linux-account-migration-card",
            "linux-account-migration-form",
            "migrate-linux-user-select",
            "migrate-linux-password",
            "migrate-remove-local-pw",
            "btn-migrate-linux-account",
            "migrate-linux-feedback",
            "sudo-username-group",
            "sudo-username-input",
            "snapshot-load-sub",
        ):
            self.assertIn(f'id="{required_id}"', html, f"Missing required v1.6.0 DOM ID: {required_id}")

    def test_v160_linux_migration_sudo_modal_and_cpu_forensics_in_node_vm(self):
        repo_root = Path(__file__).resolve().parent.parent
        app_js_path = repo_root / "static" / "app.js"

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
const privIconSvg = {{ innerHTML: '' }};
function getEl(id) {{
  if (!elements[id]) {{
    const initialHidden = [
      'linux-account-migration-card',
      'linux-account-linked-banner',
      'migrate-linux-feedback',
      'modal-sudo-elevate',
      'sudo-modal-reason',
      'btn-drop-sudo-privileges',
      'snapshot-load-sub',
      'snapshot-cpu-breakdown',
      'snapshot-metric-value',
    ].includes(id) ? ['hidden'] : [];
    elements[id] = {{
      id,
      value: id === 'sudo-ttl-select' ? '15' : '',
      checked: id === 'migrate-remove-local-pw',
      textContent: '',
      innerHTML: '',
      className: initialHidden.join(' '),
      disabled: false,
      focused: false,
      style: {{}},
      attrs: {{}},
      classList: makeClassList(initialHidden),
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k]; }},
      focus() {{ this.focused = true; }},
      querySelector(sel) {{ return sel === 'svg.priv-icon' ? privIconSvg : null; }},
      querySelectorAll() {{ return []; }},
    }};
  }}
  return elements[id];
}}

const apiCalls = [];
const toasts = [];
let clipboardText = '';
let nextApiHandler = null;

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
  Promise,
  currentAuthStatus: null,
  eligibleLinuxUsers: [],
  privilegeStatus: null,
  pendingPrivilegedRetry: null,
  privilegeCountdownTimer: null,
  activeForensicSnapshot: null,
  document: {{ getElementById: getEl }},
  window: {{
    setInterval: () => 1,
    clearInterval: () => {{}},
    setTimeout: (fn) => {{ fn(); return 1; }},
  }},
  navigator: {{
    clipboard: {{
      writeText: async (txt) => {{ clipboardText = txt; }},
    }},
  }},
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  formatBytes: (b) => b + ' B',
  formatTimestampLocal: (ts) => String(ts),
  showToast: (t) => toasts.push(t),
  apiFetch: async (url, opts = {{}}) => {{
    apiCalls.push({{ url, opts }});
    return nextApiHandler(url, opts);
  }},
}});

for (const fnName of [
  'setMigrateLinuxFeedback',
  'renderLinuxAccountMigrationCard',
  'fetchEligibleLinuxUsers',
  'handleMigrateLinuxAccount',
  'refreshAuthStatusMetadata',
  'formatPrivilegeRemaining',
  'stopPrivilegeCountdownTimer',
  'startPrivilegeCountdownTimer',
  'setSudoModalFeedback',
  'renderPrivilegeStatus',
  'fetchPrivilegeStatus',
  'openSudoElevateModal',
  'closeSudoElevateModal',
  'handleSubmitSudoElevate',
  'formatSnapshotTitle',
  'updateSnapshotGauge',
  'renderSnapshotSystemMetrics',
  'renderSnapshotProcesses',
  'formatContextKeyLabel',
  'renderSnapshotContext',
  'renderForensicSnapshotDetails',
  'copySnapshotSummaryToClipboard',
]) {{
  vm.runInContext(extractFunc(code, fnName), context);
}}

(async () => {{
  // 1. renderLinuxAccountMigrationCard() shows card when can_migrate is true
  context.currentAuthStatus = {{ authenticated: true, username: 'admin', auth_source: 'local', can_migrate: true }};
  context.renderLinuxAccountMigrationCard(context.currentAuthStatus);
  if (getEl('linux-account-migration-card').classList.contains('hidden')) {{
    throw new Error('Migration card should be visible for unmigrated local user');
  }}
  if (!getEl('linux-account-linked-banner').classList.contains('hidden')) {{
    throw new Error('Linked banner should be hidden before migration');
  }}

  // 2. fetchEligibleLinuxUsers() populates select dropdown
  nextApiHandler = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{
      users: [
        {{ username: 'anthony', is_sudoer: true }},
        {{ username: 'viewer', is_sudoer: false }},
      ],
    }}),
  }});
  await context.fetchEligibleLinuxUsers();
  if (!getEl('migrate-linux-user-select').innerHTML.includes('anthony (sudo)')) {{
    throw new Error('Expected anthony (sudo) option in dropdown');
  }}
  if (!getEl('migrate-linux-user-select').innerHTML.includes('viewer (read-only)')) {{
    throw new Error('Expected viewer (read-only) option in dropdown');
  }}

  // 3a. handleMigrateLinuxAccount() clears password on failure in finally
  getEl('migrate-linux-user-select').value = 'anthony';
  getEl('migrate-linux-password').value = 'bad-linux-pw';
  nextApiHandler = async () => ({{
    ok: false,
    status: 403,
    json: async () => ({{ detail: 'Invalid Linux password.' }}),
  }});
  await context.handleMigrateLinuxAccount({{ preventDefault: () => {{}} }});
  if (getEl('migrate-linux-password').value !== '') {{
    throw new Error('migrate-linux-password must be cleared in finally after failed migration');
  }}
  if (getEl('migrate-linux-feedback').classList.contains('hidden')) {{
    throw new Error('Expected feedback alert on migration error');
  }}

  // 3b. handleMigrateLinuxAccount() succeeds, shows linked banner, clears password
  getEl('migrate-linux-user-select').value = 'anthony';
  getEl('migrate-linux-password').value = 'good-linux-pw';
  nextApiHandler = async (url) => {{
    if (url === '/api/auth/migrate-linux-account') {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          migrated: true,
          username: 'admin',
          linux_username: 'anthony',
          auth_source: 'system',
          is_sudoer: true,
          groups: ['anthony', 'sudo', 'docker'],
        }}),
      }};
    }}
    if (url === '/api/auth/status') {{
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          authenticated: true,
          username: 'admin',
          linux_username: 'anthony',
          auth_source: 'system',
          is_sudoer: true,
          host_groups: ['anthony', 'sudo', 'docker'],
          can_migrate: false,
        }}),
      }};
    }}
    return {{
      ok: true,
      status: 200,
      json: async () => ({{
        mode: 'readonly',
        user: 'vigil',
        sudo_available: true,
        remaining_seconds: 0,
        linux_username: 'anthony',
        auth_source: 'system',
        is_sudoer: true,
        can_elevate: true,
        host_groups: ['anthony', 'sudo', 'docker'],
        effective_admin_user: 'anthony',
      }}),
    }};
  }};
  await context.handleMigrateLinuxAccount({{ preventDefault: () => {{}} }});
  if (getEl('migrate-linux-password').value !== '') {{
    throw new Error('migrate-linux-password must be cleared in finally after successful migration');
  }}
  if (!getEl('linux-account-migration-card').classList.contains('hidden')) {{
    throw new Error('Migration card should hide after migration');
  }}
  if (getEl('linux-account-linked-banner').classList.contains('hidden')) {{
    throw new Error('Linked banner should be visible after migration');
  }}
  if (!getEl('linux-account-linked-text').innerHTML.includes('anthony') || !getEl('linux-account-linked-text').innerHTML.includes('sudo access')) {{
    throw new Error('Linked banner text mismatch: ' + getEl('linux-account-linked-text').innerHTML);
  }}

  // 4. #sudo-username-input pre-fill + linux_username payload in handleSubmitSudoElevate
  context.openSudoElevateModal('Install tools');
  if (getEl('sudo-username-input').value !== 'anthony') {{
    throw new Error('Expected sudo-username-input pre-filled with anthony, got: ' + getEl('sudo-username-input').value);
  }}
  getEl('sudo-password-input').value = 'sudo-secret';
  nextApiHandler = async (url, opts) => {{
    if (url === '/api/system/privileges/elevate') {{
      const parsed = JSON.parse(opts.body);
      if (parsed.linux_username !== 'anthony') {{
        throw new Error('Expected linux_username=anthony in elevate POST, got: ' + opts.body);
      }}
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          mode: 'sudo',
          elevated: true,
          user: 'vigil',
          sudo_available: true,
          remaining_seconds: 900,
          linux_username: 'anthony',
          auth_source: 'system',
          is_sudoer: true,
          can_elevate: true,
          effective_admin_user: 'anthony',
        }}),
      }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}) }};
  }};
  await context.handleSubmitSudoElevate({{ preventDefault: () => {{}} }});
  if (getEl('sudo-password-input').value !== '') {{
    throw new Error('sudo-password-input must be cleared after elevation');
  }}

  // 5. Non-sudoer Linux user disables #btn-submit-sudo-elevate and shows read-only reason
  context.currentAuthStatus = {{ authenticated: true, username: 'viewer', linux_username: 'viewer', auth_source: 'system', is_sudoer: false }};
  context.privilegeStatus = {{
    mode: 'readonly',
    elevated: false,
    user: 'vigil',
    sudo_available: true,
    remaining_seconds: 0,
    linux_username: 'viewer',
    auth_source: 'system',
    is_sudoer: false,
    can_elevate: false,
    host_groups: ['viewer'],
  }};
  context.renderPrivilegeStatus(context.privilegeStatus);
  if (!getEl('btn-submit-sudo-elevate').disabled) {{
    throw new Error('btn-submit-sudo-elevate must be disabled for non-sudoer Linux user');
  }}
  context.openSudoElevateModal();
  if (getEl('sudo-modal-reason').classList.contains('hidden') || !getEl('sudo-modal-reason').textContent.includes('not in the sudo group')) {{
    throw new Error('Expected non-sudoer explanation in sudo-modal-reason');
  }}

  // 6. Normalized-first CPU% + Load vs. Cores in forensic snapshot drawer & clipboard
  const sampleSnapshot = {{
    id: 'snap-cpu-1',
    event_type: 'cpu',
    severity: 'CRITICAL',
    metric_value: '96.0%',
    created_at: 1700000000,
    system_metrics: {{
      cpu_percent: 96.0,
      core_count: 24,
      load_avg: [5.53, 4.10, 3.00],
      cpu_breakdown: {{ user: 80.1, system: 10.2, iowait: 1.5, idle: 8.2, steal: 0.0 }},
      memory: {{ percent: 30.0, used: 3000, total: 10000 }},
      swap: {{ percent: 0, used: 0, total: 0 }},
    }},
    top_processes: [
      {{
        pid: 3080545,
        name: 'Plex Media Serv',
        user: 'plex',
        cpu_percent: 2019.1,
        cpu_percent_normalized: 84.1,
        memory_mb: 512.0,
        memory_percent: 12.0,
        status: 'running',
        cmdline: '/usr/lib/plexmediaserver/Plex Media Server',
      }},
    ],
    context: {{ load_1m: 5.53, core_count: 24, load_percent: 23.0 }},
  }};
  context.renderForensicSnapshotDetails(sampleSnapshot);
  if (getEl('snapshot-load-sub').textContent !== '23% of 24 cores' || getEl('snapshot-load-sub').classList.contains('hidden')) {{
    throw new Error('Unexpected snapshot-load-sub: ' + getEl('snapshot-load-sub').textContent);
  }}
  const procHtml = getEl('snapshot-processes-tbody').innerHTML;
  if (!procHtml.includes('84.1%') || !procHtml.includes('20.2 / 24 cores')) {{
    throw new Error('Expected normalized-first 84.1% and (20.2 / 24 cores) in process table: ' + procHtml);
  }}
  await context.copySnapshotSummaryToClipboard();
  if (!clipboardText.includes('84.1%') || !clipboardText.includes('20.2 / 24 cores') || !clipboardText.includes('23% of 24 cores')) {{
    throw new Error('Clipboard summary missing normalized CPU or load vs. cores: ' + clipboardText);
  }}

  console.log('V160_NODE_VM_PASS');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(
            proc.returncode,
            0,
            f"v1.6.0 Node VM test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("V160_NODE_VM_PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
