import collections
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_get, asgi_post


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class PrivilegeManagerTests(unittest.TestCase):
    """Unit tests for Principle-of-Least-Privilege JIT sudo PrivilegeManager."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_privileges.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        self.pm = main.PrivilegeManager()

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def _get_audit_logs(self) -> list[sqlite3.Row]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute("SELECT * FROM audit_logs ORDER BY id DESC").fetchall()
        finally:
            conn.close()

    def test_get_status_root_readonly_and_elevated_modes(self):
        with patch.object(self.pm, "is_root", return_value=True):
            st_root = self.pm.get_status("sess-1")
        self.assertTrue(st_root["is_root"])
        self.assertTrue(st_root["elevated"])
        self.assertEqual(st_root["mode"], "root")
        self.assertEqual(st_root["remaining_seconds"], 0)
        self.assertEqual(st_root["ttl_default_minutes"], 15)

        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
        ):
            st_ro = self.pm.get_status("sess-1")
        self.assertFalse(st_ro["is_root"])
        self.assertFalse(st_ro["elevated"])
        self.assertEqual(st_ro["mode"], "readonly")
        self.assertTrue(st_ro["sudo_available"])
        self.assertIsInstance(st_ro["groups"], list)

    def test_verify_and_elevate_success_clamping_expiry_and_no_password_leak(self):
        secret_pw = "SuperSecretSudo!99"
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch("subprocess.run", return_value=_completed(0)) as mock_run,
        ):
            status = self.pm.verify_and_elevate(
                "sess-elev",
                secret_pw,
                ttl_seconds=99999,  # should clamp to 3600
                actor="admin",
                ip_address="127.0.0.1",
            )

        mock_run.assert_called_once()
        self.assertEqual(mock_run.call_args.args[0], ["sudo", "-S", "-k", "-p", "", "-v"])
        self.assertEqual(mock_run.call_args.kwargs.get("input"), f"{secret_pw}\n")

        self.assertTrue(status["elevated"])
        self.assertEqual(status["mode"], "sudo")
        self.assertGreater(status["remaining_seconds"], 3500)
        self.assertLessEqual(status["remaining_seconds"], 3600)

        # Plaintext password must not appear in in-memory session dict or audit logs
        raw_entry = self.pm._sessions["sess-elev"]
        self.assertNotIn(secret_pw, repr(raw_entry))

        logs = self._get_audit_logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["event_type"], "security.privilege.elevated")
        self.assertNotIn(secret_pw, logs[0]["description"] or "")
        self.assertNotIn(secret_pw, logs[0]["metadata"] or "")

        # Simulate TTL expiry: status reverts to readonly and session is wiped
        with self.pm._lock:
            self.pm._sessions["sess-elev"]["expires_at"] = time.time() - 5.0
        with patch.object(self.pm, "is_root", return_value=False):
            expired_status = self.pm.get_status("sess-elev")
        self.assertFalse(expired_status["elevated"])
        self.assertEqual(expired_status["mode"], "readonly")
        self.assertNotIn("sess-elev", self.pm._sessions)

    def test_verify_and_elevate_validation_and_invalid_password(self):
        with patch.object(self.pm, "is_root", return_value=False):
            with self.assertRaises(ValueError):
                self.pm.verify_and_elevate("sess-bad", "")

            with patch.object(self.pm, "sudo_available", return_value=False):
                with self.assertRaises(RuntimeError):
                    self.pm.verify_and_elevate("sess-bad", "pw")

            with (
                patch.object(self.pm, "sudo_available", return_value=True),
                patch("subprocess.run", return_value=_completed(1, stderr="Sorry, try again.")),
            ):
                with self.assertRaises(PermissionError):
                    self.pm.verify_and_elevate("sess-bad", "wrong-pw", actor="admin")

        logs = self._get_audit_logs()
        self.assertEqual(logs[0]["event_type"], "security.privilege.denied")
        self.assertNotIn("wrong-pw", logs[0]["description"] or "")
        self.assertNotIn("wrong-pw", logs[0]["metadata"] or "")

    def test_drop_elevation_clears_session_and_records_audit(self):
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch("subprocess.run", return_value=_completed(0)) as mock_run,
        ):
            self.pm.verify_and_elevate("sess-drop", "pw123", actor="admin")
            self.assertTrue(self.pm.has_active_session("sess-drop"))
            dropped = self.pm.drop_elevation("sess-drop", actor="admin")

        self.assertFalse(dropped["elevated"])
        self.assertEqual(dropped["mode"], "readonly")
        self.assertFalse(self.pm.has_active_session("sess-drop"))
        self.assertEqual(mock_run.call_args_list[-1].args[0], ["sudo", "-k"])

        logs = self._get_audit_logs()
        self.assertEqual(logs[0]["event_type"], "security.privilege.dropped")

    def test_run_privileged_root_elevated_passwordless_and_privilege_required(self):
        # 1. Root runs direct command
        with (
            patch.object(self.pm, "is_root", return_value=True),
            patch("subprocess.run", return_value=_completed(0, stdout="root ok")) as mock_run,
        ):
            res = self.pm.run_privileged(["apt-get", "update"])
        self.assertEqual(res.stdout, "root ok")
        self.assertEqual(mock_run.call_args.args[0], ["apt-get", "update"])

        # 2. Active elevated session runs sudo -S with sealed password
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch("subprocess.run", return_value=_completed(0, stdout="elevated ok")) as mock_run,
        ):
            self.pm.verify_and_elevate("sess-cmd", "my-pass", actor="admin")
            res_elev = self.pm.run_privileged(["apt-get", "update"], session_key="sess-cmd")
        self.assertEqual(res_elev.stdout, "elevated ok")
        self.assertEqual(
            mock_run.call_args_list[-1].args[0],
            ["sudo", "-S", "-p", "", "--", "apt-get", "update"],
        )
        self.assertEqual(mock_run.call_args_list[-1].kwargs.get("input"), "my-pass\n")

        # 3. Passwordless sudo -n succeeds if configured in sudoers
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch("subprocess.run", return_value=_completed(0, stdout="nopasswd ok")) as mock_run,
        ):
            res_nopw = self.pm.run_privileged(["smartctl", "-a", "/dev/sda"], session_key="no-sess")
        self.assertEqual(res_nopw.stdout, "nopasswd ok")
        self.assertEqual(
            mock_run.call_args.args[0],
            ["sudo", "-n", "--", "smartctl", "-a", "/dev/sda"],
        )

        # 4. sudo -n failure requiring password raises PrivilegeRequiredError
        for err_msg in (
            "sudo: a password is required",
            "user is not in the sudoers file",
            "sudo: no tty present and no askpass program specified",
        ):
            with (
                patch.object(self.pm, "is_root", return_value=False),
                patch("subprocess.run", return_value=_completed(1, stderr=err_msg)),
            ):
                with self.assertRaises(main.PrivilegeRequiredError) as ctx:
                    self.pm.run_privileged(["apt-get", "install", "-y", "mdadm"], session_key="no-sess")
                self.assertEqual(ctx.exception.action, "apt-get")


class PrivilegeApiTests(unittest.TestCase):
    """API integration tests for /api/system/privileges* and PrivilegeRequiredError handler."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_privileges_api.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.create_user("privadmin", "privpass123", email="priv@test.local")
        self.session_token = main.create_session("privadmin")
        self.auth_cookies = {"session_token": self.session_token}

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_privilege_endpoints_auth_elevate_drop_and_error_mapping(self):
        # Unauthenticated requests rejected with 401
        self.assertEqual(asgi_get(api.app, "/api/system/privileges").status_code, 401)
        self.assertEqual(
            asgi_post(api.app, "/api/system/privileges/elevate", json_body={"password": "x"}).status_code,
            401,
        )
        self.assertEqual(asgi_post(api.app, "/api/system/privileges/drop").status_code, 401)

        with patch.object(
            main.privilege_manager,
            "get_status",
            return_value={
                "is_root": False,
                "elevated": False,
                "mode": "readonly",
                "user": "vigil",
                "groups": ["vigil", "docker"],
                "sudo_available": True,
                "remaining_seconds": 0,
                "expires_at": 0.0,
                "ttl_default_minutes": 15,
            },
        ) as mock_status:
            resp = asgi_get(api.app, "/api/system/privileges", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["mode"], "readonly")
            mock_status.assert_called_once_with(self.session_token)

        with patch.object(
            main.privilege_manager,
            "verify_and_elevate",
            return_value={
                "is_root": False,
                "elevated": True,
                "mode": "sudo",
                "user": "vigil",
                "groups": ["vigil"],
                "sudo_available": True,
                "remaining_seconds": 900,
                "expires_at": time.time() + 900,
                "ttl_default_minutes": 15,
            },
        ):
            ok_elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "good", "ttl_minutes": 15},
            )
            self.assertEqual(ok_elev.status_code, 200)
            self.assertEqual(ok_elev.json()["mode"], "sudo")

        with patch.object(
            main.privilege_manager,
            "verify_and_elevate",
            side_effect=PermissionError("invalid password"),
        ):
            bad_elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "wrong"},
            )
            self.assertEqual(bad_elev.status_code, 403)

        with patch.object(
            main.privilege_manager,
            "verify_and_elevate",
            side_effect=ValueError("password required"),
        ):
            empty_elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": ""},
            )
            self.assertEqual(empty_elev.status_code, 400)

        with patch.object(
            main.privilege_manager,
            "drop_elevation",
            return_value={
                "is_root": False,
                "elevated": False,
                "mode": "readonly",
                "user": "vigil",
                "groups": ["vigil"],
                "sudo_available": True,
                "remaining_seconds": 0,
                "expires_at": 0.0,
                "ttl_default_minutes": 15,
            },
        ) as mock_drop:
            drop_resp = asgi_post(
                api.app, "/api/system/privileges/drop", cookies=self.auth_cookies
            )
            self.assertEqual(drop_resp.status_code, 200)
            self.assertFalse(drop_resp.json()["elevated"])
            mock_drop.assert_called_once()

    def test_dependency_install_privilege_required_returns_structured_403(self):
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch("subprocess.run", return_value=_completed(1, stderr="sudo: a password is required\n")),
        ):
            resp = asgi_post(
                api.app,
                "/api/system/dependencies/install",
                cookies=self.auth_cookies,
                json_body={"subsystem": "smartmontools"},
            )

        self.assertEqual(resp.status_code, 403)
        body = resp.json()
        self.assertEqual(body["code"], "PRIVILEGE_REQUIRED")
        self.assertTrue(body["privilege_required"])
        self.assertIn(body["action"], ("dependencies.install", "apt-get"))


class HardenedSystemdAndDebianPackagingTests(unittest.TestCase):
    """Contract and build verification tests for hardened systemd service and .deb packaging."""

    def test_systemd_service_hardening_directives(self):
        repo_root = Path(__file__).resolve().parent.parent
        service_text = (repo_root / "systemd" / "vigil.service").read_text(encoding="utf-8")
        install_text = (repo_root / "install.sh").read_text(encoding="utf-8")
        for expected in (
            "User=vigil",
            "Group=vigil",
            "SupplementaryGroups=systemd-journal adm",
            "ProtectSystem=strict",
            "ProtectHome=read-only",
            "PrivateTmp=true",
            "ProtectControlGroups=yes",
            "ReadWritePaths=/var/lib/vigil /var/lib/raidcheck /var/log/vigil /opt/vigil/stacks",
            "NoNewPrivileges=no",
            "main.py web",
            "WantedBy=multi-user.target",
        ):
            self.assertIn(expected, service_text)

        # Directives that implicitly force kernel NoNewPrivileges=yes break su/sudo JIT elevation
        for forbidden in (
            "ProtectKernelTunables=yes",
            "ProtectKernelModules=yes",
            "ProtectClock=yes",
            "ProtectKernelLogs=yes",
        ):
            self.assertNotIn(forbidden, service_text)
            self.assertNotIn(forbidden, install_text)

    def test_install_sh_and_postinst_upgrade_hardening_and_db_migration(self):
        repo_root = Path(__file__).resolve().parent.parent
        install_sh = repo_root / "install.sh"
        postinst = repo_root / "packaging" / "debian" / "postinst"

        self.assertEqual(subprocess.run(["bash", "-n", str(install_sh)], check=False).returncode, 0)
        self.assertEqual(subprocess.run(["sh", "-n", str(postinst)], check=False).returncode, 0)

        install_text = install_sh.read_text(encoding="utf-8")
        for expected in (
            "ensure_vigil_user_and_dirs",
            'export PATH="/usr/local/bin:/root/.local/bin:$PATH"',
            "ensurepip --upgrade",
            "chown -R vigil:vigil",
            "/var/lib/raidcheck/raid_monitor.sqlite3",
            "/var/lib/vigil/raidcheck.sqlite3",
            "User=vigil",
            "Group=vigil",
            "ProtectSystem=strict",
            "systemctl daemon-reload",
        ):
            self.assertIn(expected, install_text)

        postinst_text = postinst.read_text(encoding="utf-8")
        for expected in (
            "chown -R vigil:vigil",
            "chgrp vigil",
            "chmod 0640",
            "/var/lib/raidcheck/raid_monitor.sqlite3",
            "/var/lib/vigil/raidcheck.sqlite3",
        ):
            self.assertIn(expected, postinst_text)

    def test_debian_packaging_files_syntax_and_ci_integration(self):
        repo_root = Path(__file__).resolve().parent.parent
        deb_dir = repo_root / "packaging" / "debian"
        build_script = repo_root / "scripts" / "build_deb.sh"

        for fname in ("control.in", "postinst", "prerm", "postrm", "vigil.sudoers.example"):
            self.assertTrue((deb_dir / fname).is_file(), f"Missing packaging/debian/{fname}")
        self.assertTrue(build_script.is_file(), "Missing scripts/build_deb.sh")

        for exec_file in (deb_dir / "postinst", deb_dir / "prerm", deb_dir / "postrm", build_script):
            self.assertTrue(os.access(exec_file, os.X_OK), f"{exec_file} must be executable")

        control_text = (deb_dir / "control.in").read_text(encoding="utf-8")
        self.assertIn("Package: vigil", control_text)
        self.assertIn("Version: @VERSION@", control_text)
        self.assertIn("Architecture: all", control_text)
        self.assertIn("Depends: python3 (>= 3.11), python3-venv, adduser, systemd", control_text)

        postinst_text = (deb_dir / "postinst").read_text(encoding="utf-8")
        self.assertIn("vigil", postinst_text)
        self.assertIn("/var/lib/vigil", postinst_text)
        self.assertIn("systemctl enable vigil.service", postinst_text)

        sudoers_text = (deb_dir / "vigil.sudoers.example").read_text(encoding="utf-8")
        self.assertIn("vigil", sudoers_text)

        # Syntax check maintainer scripts and build script
        self.assertEqual(subprocess.run(["bash", "-n", str(build_script)], check=False).returncode, 0)
        for sh_script in (deb_dir / "postinst", deb_dir / "prerm", deb_dir / "postrm"):
            self.assertEqual(subprocess.run(["sh", "-n", str(sh_script)], check=False).returncode, 0)

        ci_text = (repo_root / ".github" / "workflows" / "ci-release.yml").read_text(encoding="utf-8")
        self.assertIn("bash scripts/build_deb.sh", ci_text)

    def test_build_deb_script_produces_valid_deb_when_dpkg_deb_present(self):
        if not shutil.which("dpkg-deb"):
            self.skipTest("dpkg-deb not installed")

        repo_root = Path(__file__).resolve().parent.parent
        dist_dir = repo_root / "dist"
        existed_before = dist_dir.exists()
        before_files = set(dist_dir.iterdir()) if existed_before else set()

        try:
            proc = subprocess.run(
                ["bash", str(repo_root / "scripts" / "build_deb.sh")],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"build_deb.sh failed: {proc.stderr}\n{proc.stdout}")
            debs = list(dist_dir.glob("vigil_*_all.deb"))
            self.assertTrue(debs, "Expected vigil_<version>_all.deb in dist/")

            info = subprocess.run(
                ["dpkg-deb", "--info", str(debs[0])],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(info.returncode, 0)
            self.assertIn("Package: vigil", info.stdout)
        finally:
            if not existed_before:
                shutil.rmtree(dist_dir, ignore_errors=True)
            else:
                for item in dist_dir.iterdir():
                    if item not in before_files:
                        item.unlink(missing_ok=True)


class PrivilegeAndDeclutteredFrontendTests(unittest.TestCase):
    """Frontend DOM, CSS, and Node VM regression tests for Cockpit-style sudo elevation & decluttered UI."""

    def test_zero_duplicate_html_ids_privilege_dom_and_decluttered_css_contracts(self):
        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "static" / "index.html").read_text(encoding="utf-8")
        css = (repo_root / "static" / "styles.css").read_text(encoding="utf-8")
        js = (repo_root / "static" / "app.js").read_text(encoding="utf-8")

        # 1. Zero duplicate HTML IDs across static/index.html
        all_ids = re.findall(r'\bid=["\']([^"\']+)["\']', html)
        duplicates = {k: v for k, v in collections.Counter(all_ids).items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate HTML IDs found in static/index.html: {duplicates}",
        )

        # 2. Privilege indicator & Cockpit-style sudo elevation modal DOM IDs
        required_privilege_ids = [
            "nav-privilege-indicator",
            "btn-privilege-status",
            "nav-privilege-label",
            "modal-sudo-elevate",
            "sudo-modal-title",
            "btn-close-sudo-modal",
            "sudo-modal-reason",
            "sudo-modal-user-info",
            "sudo-elevate-form",
            "sudo-password-group",
            "sudo-password-input",
            "sudo-ttl-group",
            "sudo-ttl-select",
            "sudo-modal-feedback",
            "btn-drop-sudo-privileges",
            "btn-cancel-sudo-modal",
            "btn-submit-sudo-elevate",
        ]
        for dom_id in required_privilege_ids:
            self.assertIn(f'id="{dom_id}"', html, f"Missing #{dom_id} in static/index.html")

        # Verify TTL options (5, 15, 30, 60)
        for ttl in ("5", "15", "30", "60"):
            self.assertIn(f'<option value="{ttl}"', html)

        # Verify legacy page summary DOM IDs remain intact across views
        for summary_id in (
            "overview-raid-status-badge",
            "overview-docker-badge",
            "probes-total-count",
            "services-total-count",
            "audit-total-count",
            "backups-total-archives",
            "cron-active-jobs-count",
        ):
            self.assertIn(f'id="{summary_id}"', html, f"Missing preserved summary ID #{summary_id}")

        # 3. Clean borderless typographic summary CSS contracts & privilege styles
        for selector in (
            ".overview-status-ribbon",
            ".status-ribbon-compact",
            ".probes-status-ribbon",
            ".services-status-ribbon",
            ".audit-status-ribbon",
            ".backups-status-ribbon",
            ".cron-status-ribbon",
            ".overview-status-ribbon .pill-counter",
            ".overview-status-ribbon .count-number",
            ".overview-status-ribbon .status-badge",
            ".btn-privilege-trigger.priv-readonly",
            ".btn-privilege-trigger.priv-sudo",
            ".btn-privilege-trigger.priv-root",
            ".sudo-modal-card",
            ".btn-dependencies-pill",
            ".docker-filter-pill",
        ):
            self.assertIn(selector, css, f"Missing CSS selector {selector} in static/styles.css")

        # Verify borderless typographic strip rules (transparent bg, bottom hairline, tabular-nums)
        ribbon_start = css.find("/* Clean Typographic Page Summary Strips")
        self.assertGreater(ribbon_start, -1)
        ribbon_end = css.find("/* Decondensed System Metrics Grid", ribbon_start)
        self.assertGreater(ribbon_end, ribbon_start)
        ribbon_section = css[ribbon_start:ribbon_end]
        self.assertIn("background: transparent;", ribbon_section)
        self.assertIn("border: none;", ribbon_section)
        self.assertIn("border-bottom: 1px solid var(--border-subtle);", ribbon_section)
        self.assertIn("font-variant-numeric: tabular-nums;", ribbon_section)

        # Verify semantic color overrides inside typographic ribbons
        self.assertIn("/* Typographic Ribbon State Colors", css)

        # 4. Verify 403 PRIVILEGE_REQUIRED interceptor is wired into dependency & firewall handlers
        self.assertIn("handlePrivilegeRequiredResponse(resp, data, () => handleInstallDependency(", js)
        self.assertIn("handlePrivilegeRequiredResponse(resp, data, () => handleFirewallFormSubmit(", js)
        self.assertIn("handlePrivilegeRequiredResponse(resp, data, () => deleteFirewallRule(", js)

    def test_privilege_ui_and_403_retry_flow_in_node_vm(self):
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
    elements[id] = {{
      id,
      value: id === 'sudo-ttl-select' ? '15' : '',
      textContent: '',
      innerHTML: '',
      className: '',
      disabled: false,
      focused: false,
      attrs: {{}},
      classList: makeClassList(id === 'modal-sudo-elevate' || id === 'sudo-modal-reason' || id === 'btn-drop-sudo-privileges' ? ['hidden'] : []),
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k]; }},
      focus() {{ this.focused = true; }},
      querySelector(sel) {{ return sel === 'svg.priv-icon' ? privIconSvg : null; }},
    }};
  }}
  return elements[id];
}}

const apiCalls = [];
const toasts = [];
const timers = [];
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
  document: {{ getElementById: getEl }},
  window: {{
    setInterval: (fn, ms) => {{ timers.push({{ fn, ms }}); return timers.length; }},
    clearInterval: () => {{}},
    setTimeout: (fn) => {{ fn(); return 1; }},
  }},
  privilegeStatus: null,
  pendingPrivilegedRetry: null,
  privilegeCountdownTimer: null,
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  showToast: (t) => toasts.push(t),
  apiFetch: async (url, opts = {{}}) => {{
    apiCalls.push({{ url, opts }});
    return nextApiHandler(url, opts);
  }},
}});

for (const fnName of [
  'formatPrivilegeRemaining',
  'stopPrivilegeCountdownTimer',
  'startPrivilegeCountdownTimer',
  'setSudoModalFeedback',
  'renderPrivilegeStatus',
  'fetchPrivilegeStatus',
  'openSudoElevateModal',
  'closeSudoElevateModal',
  'handleSubmitSudoElevate',
  'handleDropSudoPrivileges',
  'handlePrivilegeRequiredResponse',
]) {{
  vm.runInContext(extractFunc(code, fnName), context);
}}

(async () => {{
  // 1. fetchPrivilegeStatus() -> readonly mode
  nextApiHandler = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ mode: 'readonly', user: 'vigil', sudo_available: true, remaining_seconds: 0 }}),
  }});
  await context.fetchPrivilegeStatus();
  if (apiCalls[0].url !== '/api/system/privileges') throw new Error('Expected GET /api/system/privileges');
  if (getEl('nav-privilege-label').textContent !== 'Read-Only') {{
    throw new Error('Expected Read-Only label, got: ' + getEl('nav-privilege-label').textContent);
  }}
  if (!getEl('btn-privilege-status').classList.contains('priv-readonly')) {{
    throw new Error('Expected priv-readonly class');
  }}
  if (!getEl('btn-drop-sudo-privileges').classList.contains('hidden')) {{
    throw new Error('Drop button must be hidden in readonly mode');
  }}

  // 2. renderPrivilegeStatus('root')
  context.renderPrivilegeStatus({{ mode: 'root', user: 'root', sudo_available: true, remaining_seconds: 0 }});
  if (getEl('nav-privilege-label').textContent !== 'Root') throw new Error('Expected Root label');
  if (!getEl('btn-privilege-status').classList.contains('priv-root')) throw new Error('Expected priv-root class');
  if (!getEl('sudo-password-group').classList.contains('hidden') || !getEl('btn-submit-sudo-elevate').classList.contains('hidden')) {{
    throw new Error('Password & submit controls should be hidden in root mode');
  }}

  // Restore readonly before 403 interception
  context.privilegeStatus = {{ mode: 'readonly', user: 'vigil', sudo_available: true, remaining_seconds: 0 }};
  context.renderPrivilegeStatus(context.privilegeStatus);

  // 3. handlePrivilegeRequiredResponse() ignores non-403 and intercepts HTTP 403 PRIVILEGE_REQUIRED
  if (context.handlePrivilegeRequiredResponse({{ status: 500 }}, {{ code: 'OTHER' }}, () => {{}})) {{
    throw new Error('Should not intercept 500 response');
  }}
  let retryCount = 0;
  const intercepted = context.handlePrivilegeRequiredResponse(
    {{ status: 403 }},
    {{ code: 'PRIVILEGE_REQUIRED', privilege_required: true, detail: 'Sudo required for apt-get' }},
    async () => {{ retryCount += 1; }}
  );
  if (!intercepted) throw new Error('Expected 403 PRIVILEGE_REQUIRED to be intercepted');
  if (getEl('modal-sudo-elevate').classList.contains('hidden')) throw new Error('Sudo modal did not open');
  if (getEl('sudo-modal-reason').classList.contains('hidden') || getEl('sudo-modal-reason').textContent !== 'Sudo required for apt-get') {{
    throw new Error('Reason banner mismatch: ' + getEl('sudo-modal-reason').textContent);
  }}

  // 4. Failed elevation still clears password input in finally and keeps modal open
  getEl('sudo-password-input').value = 'wrong-pw';
  getEl('sudo-ttl-select').value = '30';
  nextApiHandler = async () => ({{
    ok: false,
    status: 403,
    json: async () => ({{ detail: 'Invalid sudo password.' }}),
  }});
  await context.handleSubmitSudoElevate({{ preventDefault: () => {{}} }});
  if (getEl('sudo-password-input').value !== '') {{
    throw new Error('Password input was not cleared after failed elevation');
  }}
  if (getEl('sudo-modal-feedback').textContent !== 'Invalid sudo password.') {{
    throw new Error('Missing failed feedback message');
  }}
  if (retryCount !== 0) throw new Error('Retry callback must not execute on failed elevation');

  // 5. Successful elevation clears password, updates label to Admin · 30m, closes modal, and auto-runs retryCallback
  getEl('sudo-password-input').value = 'correct-pw';
  getEl('sudo-ttl-select').value = '30';
  nextApiHandler = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ mode: 'sudo', elevated: true, user: 'vigil', sudo_available: true, remaining_seconds: 1800 }}),
  }});
  await context.handleSubmitSudoElevate({{ preventDefault: () => {{}} }});
  const elevReq = apiCalls[apiCalls.length - 1];
  if (elevReq.url !== '/api/system/privileges/elevate' || elevReq.opts.method !== 'POST') {{
    throw new Error('Unexpected elevate endpoint: ' + JSON.stringify(elevReq));
  }}
  const elevBody = JSON.parse(elevReq.opts.body);
  if (elevBody.password !== 'correct-pw' || elevBody.ttl_minutes !== 30) {{
    throw new Error('Unexpected elevate body: ' + elevReq.opts.body);
  }}
  if (getEl('sudo-password-input').value !== '') {{
    throw new Error('Password input must be cleared immediately after submit');
  }}
  if (!getEl('modal-sudo-elevate').classList.contains('hidden')) {{
    throw new Error('Modal should close after successful elevation');
  }}
  if (getEl('nav-privilege-label').textContent !== 'Admin · 30m') {{
    throw new Error('Expected Admin · 30m label, got: ' + getEl('nav-privilege-label').textContent);
  }}
  if (!getEl('btn-privilege-status').classList.contains('priv-sudo')) {{
    throw new Error('Expected priv-sudo class');
  }}
  if (getEl('btn-drop-sudo-privileges').classList.contains('hidden')) {{
    throw new Error('Drop privileges button should be visible when sudo elevated');
  }}
  if (retryCount !== 1) throw new Error('Expected pendingPrivilegedRetry to auto-run exactly once, got ' + retryCount);
  if (!toasts.some((t) => t.title === 'Administrative Access Unlocked')) {{
    throw new Error('Missing Administrative Access Unlocked toast');
  }}

  // 6. handleDropSudoPrivileges() posts to /api/system/privileges/drop and reverts to Read-Only
  nextApiHandler = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ mode: 'readonly', elevated: false, user: 'vigil', sudo_available: true, remaining_seconds: 0 }}),
  }});
  await context.handleDropSudoPrivileges();
  const dropReq = apiCalls[apiCalls.length - 1];
  if (dropReq.url !== '/api/system/privileges/drop' || dropReq.opts.method !== 'POST') {{
    throw new Error('Unexpected drop endpoint: ' + JSON.stringify(dropReq));
  }}
  if (getEl('nav-privilege-label').textContent !== 'Read-Only') {{
    throw new Error('Expected Read-Only after drop, got: ' + getEl('nav-privilege-label').textContent);
  }}
  if (!getEl('btn-drop-sudo-privileges').classList.contains('hidden')) {{
    throw new Error('Drop button should hide after dropping privileges');
  }}
  if (!toasts.some((t) => t.title === 'Privileges Dropped')) {{
    throw new Error('Missing Privileges Dropped toast');
  }}

  console.log('PRIVILEGE_NODE_VM_PASS');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Node VM privilege test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("PRIVILEGE_NODE_VM_PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
