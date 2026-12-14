import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import psutil

import api
import main
from test_main import asgi_get, asgi_post, asgi_request


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _fake_linux_user_info(username: str):
    users = {
        "sysadmin": {
            "username": "sysadmin",
            "uid": 1000,
            "gid": 1000,
            "gecos": "System Administrator",
            "home": "/home/sysadmin",
            "shell": "/bin/bash",
            "groups": ["sysadmin", "sudo", "docker"],
            "is_sudoer": True,
            "is_login_allowed": True,
        },
        "adminuser": {
            "username": "adminuser",
            "uid": 1001,
            "gid": 1001,
            "gecos": "Host Admin",
            "home": "/home/adminuser",
            "shell": "/bin/bash",
            "groups": ["adminuser", "sudo"],
            "is_sudoer": True,
            "is_login_allowed": True,
        },
        "readonlyuser": {
            "username": "readonlyuser",
            "uid": 1002,
            "gid": 1002,
            "gecos": "Read Only Operator",
            "home": "/home/readonlyuser",
            "shell": "/bin/bash",
            "groups": ["readonlyuser", "users"],
            "is_sudoer": False,
            "is_login_allowed": True,
        },
    }
    return users.get(username)


class SudoPolicyAndReauthUnitTests(unittest.TestCase):
    """Unit tests for v1.7.0 privilege policy, expiry diagnostics, Polkit/UAC elevation, and vigl_reauth."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_v170_unit.sqlite3"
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

    def test_privilege_policy_covers_all_18_sudo_actions_and_7_non_sudo_categories(self):
        policy = main.get_privilege_policy()
        actions = policy["sudo_actions"]
        non_sudo = policy["non_sudo_categories"]
        expected_actions = {
            "services.action",
            "packages.refresh",
            "packages.upgrade",
            "packages.python.upgrade",
            "update.apply",
            "dependencies.install",
            "docker.install",
            "firewall.rule.add",
            "firewall.rule.delete",
            "ssh.ban",
            "users.create",
            "users.update",
            "users.delete",
            "groups.create",
            "groups.delete",
            "groups.members",
            "processes.kill",
            "backups.restore",
            "storage.pool.scrub",
            "storage.snapshot.create",
            "storage.snapshot.delete",
        }
        self.assertEqual(set(actions.keys()), expected_actions)
        self.assertEqual(set(policy["sudo_action_names"]), expected_actions)
        for key, meta in actions.items():
            self.assertTrue(meta["requires_sudo"], msg=key)
            self.assertTrue(meta["label"], msg=key)
            self.assertTrue(meta["binaries"], msg=key)
            self.assertTrue(meta["description"], msg=key)

        expected_non_sudo = [
            "docker",
            "telemetry",
            "settings",
            "registries",
            "probes",
            "cron",
            "auth",
        ]
        self.assertEqual(non_sudo, expected_non_sudo)
        self.assertEqual(
            policy["elevation_modes"], ["pam_sudo", "polkit_admin", "vigil_reauth"]
        )
        self.assertIn("scoped_sudoers_configured", policy)

    def test_expired_session_sets_expired_flag_and_reason_diagnostic(self):
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(0)),
        ):
            st = self.pm.verify_and_elevate(
                "sess-exp",
                "Adm1nSecret!",
                ttl_seconds=60,
                actor="sysadmin",
            )
            self.assertTrue(st["elevated"])
            self.assertFalse(st["expired"])

            # Force expiry
            self.pm._sessions["sess-exp"]["expires_at"] = time.time() - 5.0
            st_after = self.pm.get_status("sess-exp")
            self.assertFalse(st_after["elevated"])
            self.assertEqual(st_after["mode"], "readonly")
            self.assertTrue(st_after["expired"])

            with self.assertRaises(main.PrivilegeRequiredError) as ctx:
                self.pm.ensure_privileged(
                    session_key="sess-exp",
                    action="services.action",
                    linux_username="sysadmin",
                    auth_source="system",
                )
            self.assertEqual(ctx.exception.reason, "expired")
            self.assertEqual(ctx.exception.action, "services.action")

            # Re-elevating clears expired flag
            st_re = self.pm.verify_and_elevate(
                "sess-exp",
                "Adm1nSecret!",
                ttl_seconds=120,
                actor="sysadmin",
            )
            self.assertTrue(st_re["elevated"])
            self.assertFalse(st_re["expired"])

    def test_non_sudo_user_polkit_uac_elevation_and_pty_execution(self):
        secret = "SysAdminPass#42"
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")) as mock_pty,
        ):
            # Non-sudoer cannot elevate with own non-sudo Linux account
            with self.assertRaises(PermissionError):
                self.pm.verify_and_elevate(
                    "sess-ro",
                    "ReadOnlyPass!",
                    linux_username="readonlyuser",
                    actor="readonlyuser",
                )

            # Diagnostic for un-elevated non-sudoer reports reason="not_sudo_user"
            err = self.pm.build_privilege_required_error(
                session_key="sess-ro",
                action="firewall.rule.add",
                linux_username="readonlyuser",
                auth_source="system",
            )
            self.assertEqual(err.reason, "not_sudo_user")
            self.assertFalse(err.is_sudoer)

            # Polkit/UAC: non-sudoer submits host sudo administrator `sysadmin`
            st = self.pm.verify_and_elevate(
                "sess-ro",
                secret,
                ttl_seconds=300,
                linux_username="sysadmin",
                actor="readonlyuser",
                ip_address="192.0.2.10",
            )
            self.assertTrue(st["elevated"])
            self.assertEqual(st["mode"], "sudo")
            self.assertEqual(st["effective_admin_user"], "sysadmin")
            self.assertTrue(st["is_sudoer"])
            mock_pty.assert_called_once()
            self.assertEqual(mock_pty.call_args.args[0], "sysadmin")
            self.assertIn(f"-p '{main._SUDO_PTY_SENTINEL}'", mock_pty.call_args.args[2])
            self.assertEqual(
                mock_pty.call_args.kwargs.get("second_prompt_sentinel"),
                main._SUDO_PTY_SENTINEL,
            )

            proc = self.pm.run_privileged(
                ["systemctl", "restart", "nginx.service"],
                session_key="sess-ro",
                action="services.action",
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(mock_pty.call_count, 2)
            self.assertEqual(mock_pty.call_args.args[0], "sysadmin")
            self.assertIn(f"-p '{main._SUDO_PTY_SENTINEL}'", mock_pty.call_args.args[2])
            self.assertEqual(
                mock_pty.call_args.kwargs.get("second_prompt_sentinel"),
                main._SUDO_PTY_SENTINEL,
            )

            # Verify plaintext secret never leaked into audit logs
            for row in self._get_audit_logs():
                self.assertNotIn(secret, row["description"] or "")
                self.assertNotIn(secret, row["metadata"] or "")

    def test_scoped_sudoers_vigil_reauth_workflow(self):
        main.create_user("adminuser", "VigilDash#99", email="admin@example.com")
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=True),
        ):
            # Even with scoped sudoers, Vigil requires re-auth before executing
            with self.assertRaises(main.PrivilegeRequiredError) as ctx:
                self.pm.ensure_privileged(
                    session_key="sess-scoped",
                    action="packages.refresh",
                )
            self.assertTrue(ctx.exception.sudoers_scoped)
            self.assertEqual(ctx.exception.reason, "not_elevated")

            # Wrong Vigil password fails
            with self.assertRaises(PermissionError):
                self.pm.verify_and_elevate(
                    "sess-scoped",
                    "WrongDashPass",
                    actor="adminuser",
                    auth_method="vigil_reauth",
                )

            # Correct Vigil password unlocks sudoers_scoped mode
            st = self.pm.verify_and_elevate(
                "sess-scoped",
                "VigilDash#99",
                ttl_seconds=600,
                actor="adminuser",
                auth_method="vigil_reauth",
            )
            self.assertTrue(st["elevated"])
            self.assertEqual(st["mode"], "sudoers_scoped")
            self.assertTrue(st["sudoers_scoped"])

            with patch("subprocess.run", return_value=_completed(0, stdout="Hit:1")) as mock_run:
                proc = self.pm.run_privileged(
                    ["apt-get", "update"],
                    session_key="sess-scoped",
                    action="packages.refresh",
                )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(
                mock_run.call_args.args[0],
                ["sudo", "-n", "--", "apt-get", "update"],
            )

    def test_kernel_no_new_privs_blocks_with_actionable_error_and_status_flag(self):
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch.object(main, "_has_kernel_no_new_privs", return_value=True),
        ):
            status = self.pm.get_status("sess-nnp")
            self.assertTrue(status["no_new_privs"])

            with self.assertRaises(PermissionError) as ctx:
                self.pm.verify_and_elevate(
                    "sess-nnp",
                    "SysAdminPass#42",
                    linux_username="sysadmin",
                    actor="adminuser",
                )
            msg = str(ctx.exception)
            self.assertIn("NoNewPrivs=1", msg)
            self.assertIn("ProtectKernelTunables=yes", msg)
            self.assertIn("systemctl restart vigil.service", msg)

    def test_run_pty_su_command_waits_for_sentinel_after_slow_pam_and_strips_sentinel(self):
        import sys

        shim_dir = Path(self.temp_dir.name) / "su_shim_bin"
        shim_dir.mkdir(parents=True)
        su_shim = shim_dir / "su"
        su_shim.write_text(
            "\n".join([
                f"#!{sys.executable}",
                "import sys, time",
                "sys.stdout.write('Password: ')",
                "sys.stdout.flush()",
                "pw1 = sys.stdin.readline().rstrip('\\r\\n')",
                "# Simulate slow PAM authentication (>200ms, well past legacy 80ms blind timer)",
                "time.sleep(0.25)",
                "sys.stdout.write('__VIGIL_SUDO_PROMPT__')",
                "sys.stdout.flush()",
                "pw2 = sys.stdin.readline().rstrip('\\r\\n')",
                "if pw1 != 'S3cretOne!' or pw2 != 'S3cretOne!':",
                "    sys.stderr.write(f'MISMATCH pw1={pw1!r} pw2={pw2!r}\\n')",
                "    sys.exit(1)",
                "sys.stdout.write('pty-sentinel-verified\\n')",
                "sys.stdout.flush()",
            ]),
            encoding="utf-8",
        )
        os.chmod(su_shim, 0o755)

        orig_path = os.environ.get("PATH", "")
        with patch.dict(os.environ, {"PATH": f"{shim_dir}{os.pathsep}{orig_path}"}):
            rc, out = main._run_pty_su_command(
                "sysadmin",
                "S3cretOne!",
                f"sudo -S -k -p '{main._SUDO_PTY_SENTINEL}' -v",
                second_password="S3cretOne!",
                timeout=10,
                second_prompt_sentinel=main._SUDO_PTY_SENTINEL,
            )

        self.assertEqual(rc, 0, msg=out)
        self.assertIn("pty-sentinel-verified", out)
        self.assertNotIn(main._SUDO_PTY_SENTINEL, out)
        self.assertNotIn("S3cretOne!", out)


class SudoPolicyAndEndpointsIntegrationTests(unittest.TestCase):
    """End-to-end API tests verifying 403 -> elevate -> 200 across Tier-2 sudo routes and non-sudo routes."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_v170_api.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.create_user("adminuser", "DashPass!123", email="admin@example.com")
        self.session_token = main.create_session(
            "adminuser", auth_source="system", linux_username="sysadmin"
        )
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

    def _assert_403_priv(self, resp, expected_action: str, expected_reason: str = "not_elevated"):
        self.assertEqual(resp.status_code, 403, msg=resp.text)
        data = resp.json()
        self.assertEqual(data["code"], "PRIVILEGE_REQUIRED")
        self.assertTrue(data["privilege_required"])
        self.assertEqual(data["action"], expected_action)
        self.assertEqual(data["reason"], expected_reason)

    def test_policy_endpoint_auth_and_schema(self):
        self.assertEqual(asgi_get(api.app, "/api/system/privileges/policy").status_code, 401)
        resp = asgi_get(api.app, "/api/system/privileges/policy", cookies=self.auth_cookies)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["sudo_action_names"]), 21)
        self.assertIn("services.action", body["sudo_actions"])
        self.assertIn("docker", body["non_sudo_categories"])

    def test_privileged_endpoints_enforce_403_and_succeed_after_elevation(self):
        # Create a test tar.gz backup archive under temp_dir and configure backup_dir setting
        backups_dir = Path(self.temp_dir.name) / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        main.update_app_settings({"backup_dir": str(backups_dir)})
        archive_name = "test_backup_v170.tar.gz"
        archive_path = backups_dir / archive_name
        sample_file = Path(self.temp_dir.name) / "hello.txt"
        sample_file.write_text("hello", encoding="utf-8")
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(sample_file, arcname="hello.txt")
        restore_dir = Path(self.temp_dir.name) / "restore_target"
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "INSERT INTO backup_archives (filename, target_type, target_name, source_path, size_bytes, sha256, created_at) "
                "VALUES (?, 'directory', 'sample', ?, ?, 'deadbeef', ?)",
                (archive_name, str(restore_dir / "src"), archive_path.stat().st_size, time.time()),
            )
            conn.commit()
        finally:
            conn.close()

        def fake_which(cmd: str):
            return (
                f"/usr/sbin/{cmd}"
                if cmd in {"ufw", "systemctl", "apt-get", "useradd", "usermod", "userdel", "groupadd", "groupdel", "gpasswd"}
                else None
            )

        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch.object(main.shutil, "which", side_effect=fake_which),
            patch("subprocess.run", return_value=_completed(1, stderr="sudo: a password is required\n")),
        ):
            # 1. services.action
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/services/nginx/action",
                    cookies=self.auth_cookies,
                    json_body={"action": "restart"},
                ),
                "services.action",
            )
            # 2. firewall.rule.add
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/network/firewall/rules",
                    cookies=self.auth_cookies,
                    json_body={"action": "allow", "port": "8080", "proto": "tcp"},
                ),
                "firewall.rule.add",
            )
            # 3. firewall.rule.delete
            self._assert_403_priv(
                asgi_request(
                    api.app,
                    "DELETE",
                    "/api/network/firewall/rules/1",
                    cookies=self.auth_cookies,
                ),
                "firewall.rule.delete",
            )
            # 4. ssh.ban
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/network/ssh-security/ban",
                    cookies=self.auth_cookies,
                    json_body={"action": "ban", "ip": "203.0.113.50"},
                ),
                "ssh.ban",
            )
            # 5. packages.refresh
            self._assert_403_priv(
                asgi_post(api.app, "/api/packages/refresh", cookies=self.auth_cookies),
                "packages.refresh",
            )
            # 6. packages.upgrade (dry_run=False)
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/packages/upgrade",
                    cookies=self.auth_cookies,
                    json_body={"packages": ["curl"], "dry_run": False},
                ),
                "packages.upgrade",
            )
            # 7. packages.python.upgrade (dry_run=False)
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/packages/python/upgrade",
                    cookies=self.auth_cookies,
                    json_body={"packages": ["fastapi"], "dry_run": False},
                ),
                "packages.python.upgrade",
            )
            # 8. users.create
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/system/users",
                    cookies=self.auth_cookies,
                    json_body={"username": "ubuntu", "create_home": True},
                ),
                "users.create",
            )
            # 9. groups.create
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/system/groups",
                    cookies=self.auth_cookies,
                    json_body={"name": "operators"},
                ),
                "groups.create",
            )
            # 10. processes.kill (AccessDenied triggers privileged kill)
            with patch.object(main.psutil, "Process", side_effect=psutil.AccessDenied(pid=42424)):
                self._assert_403_priv(
                    asgi_post(
                        api.app,
                        "/api/processes/42424/kill",
                        cookies=self.auth_cookies,
                        json_body={"signal": "SIGTERM"},
                    ),
                    "processes.kill",
                )
            # 11. dependencies.install
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/system/dependencies/install",
                    cookies=self.auth_cookies,
                    json_body={"subsystem": "smartmontools"},
                ),
                "dependencies.install",
            )
            # 12. backups.restore
            with patch.object(main, "_validate_safe_host_directory", return_value=restore_dir):
                self._assert_403_priv(
                    asgi_post(
                        api.app,
                        f"/api/backups/archives/{archive_name}/restore",
                        cookies=self.auth_cookies,
                        json_body={"destination_path": str(restore_dir)},
                    ),
                    "backups.restore",
                )
            # 13. docker.install
            with patch.object(main.docker_manager, "is_installed", return_value=False):
                self._assert_403_priv(
                    asgi_post(api.app, "/api/docker/install", cookies=self.auth_cookies),
                    "docker.install",
                )
            # 14. update.apply
            self._assert_403_priv(
                asgi_post(api.app, "/api/update/apply", cookies=self.auth_cookies),
                "update.apply",
            )
            # 15. users.update
            self._assert_403_priv(
                asgi_request(
                    api.app,
                    "PUT",
                    "/api/system/users/ubuntu",
                    cookies=self.auth_cookies,
                    json_body={"locked": True},
                ),
                "users.update",
            )
            # 16. users.delete
            self._assert_403_priv(
                asgi_request(
                    api.app,
                    "DELETE",
                    "/api/system/users/ubuntu",
                    cookies=self.auth_cookies,
                ),
                "users.delete",
            )
            # 17. groups.delete
            self._assert_403_priv(
                asgi_request(
                    api.app,
                    "DELETE",
                    "/api/system/groups/operators",
                    cookies=self.auth_cookies,
                ),
                "groups.delete",
            )
            # 18. groups.members
            self._assert_403_priv(
                asgi_post(
                    api.app,
                    "/api/system/groups/operators/members",
                    cookies=self.auth_cookies,
                    json_body={"action": "add", "username": "ubuntu"},
                ),
                "groups.members",
            )

        # Now elevate session as sysadmin via API and verify 200 responses
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch.object(main.privilege_manager, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
            patch.object(main.shutil, "which", side_effect=fake_which),
        ):
            elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "SysAdminPass#42", "linux_username": "sysadmin", "ttl_minutes": 15},
            )
            self.assertEqual(elev.status_code, 200, msg=elev.text)
            self.assertTrue(elev.json()["elevated"])

            # Verify elevated execution succeeds (200) across representative endpoints
            self.assertEqual(
                asgi_post(
                    api.app,
                    "/api/services/nginx/action",
                    cookies=self.auth_cookies,
                    json_body={"action": "restart"},
                ).status_code,
                200,
            )
            self.assertEqual(
                asgi_post(
                    api.app,
                    "/api/network/firewall/rules",
                    cookies=self.auth_cookies,
                    json_body={"action": "allow", "port": "8080", "proto": "tcp"},
                ).status_code,
                200,
            )
            self.assertEqual(
                asgi_post(
                    api.app,
                    "/api/system/users",
                    cookies=self.auth_cookies,
                    json_body={"username": "ubuntu", "create_home": True},
                ).status_code,
                200,
            )
            self.assertEqual(
                asgi_post(
                    api.app,
                    "/api/system/groups",
                    cookies=self.auth_cookies,
                    json_body={"name": "operators"},
                ).status_code,
                200,
            )
            with patch.object(main, "_validate_safe_host_directory", return_value=restore_dir):
                rest_resp = asgi_post(
                    api.app,
                    f"/api/backups/archives/{archive_name}/restore",
                    cookies=self.auth_cookies,
                    json_body={"destination_path": str(restore_dir)},
                )
                self.assertEqual(rest_resp.status_code, 200, msg=rest_resp.text)
                self.assertTrue((restore_dir / "hello.txt").is_file())

    def test_expired_and_non_sudo_user_403_reasons_via_api(self):
        # 1. Non-sudoer Linux user gets reason="not_sudo_user"
        main.create_user("readonlyuser", "ReadOnly!99", email="ro@example.com")
        ro_tok = main.create_session(
            "readonlyuser", auth_source="system", linux_username="readonlyuser"
        )
        ro_cookies = {"session_token": ro_tok}
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch("subprocess.run", return_value=_completed(1, stderr="sudo: a password is required\n")),
        ):
            resp = asgi_post(
                api.app,
                "/api/services/nginx/action",
                cookies=ro_cookies,
                json_body={"action": "restart"},
            )
            self._assert_403_priv(resp, "services.action", expected_reason="not_sudo_user")
            self.assertEqual(resp.json()["linux_username"], "readonlyuser")
            self.assertFalse(resp.json()["is_sudoer"])

        # 2. Expired elevated session gets reason="expired"
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch.object(main.privilege_manager, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", side_effect=_fake_linux_user_info),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            elev = asgi_post(
                api.app,
                "/api/system/privileges/elevate",
                cookies=self.auth_cookies,
                json_body={"password": "SysAdminPass#42", "linux_username": "sysadmin", "ttl_minutes": 1},
            )
            self.assertEqual(elev.status_code, 200)
            main.privilege_manager._sessions[self.session_token]["expires_at"] = time.time() - 10.0
            resp_exp = asgi_post(
                api.app,
                "/api/services/nginx/action",
                cookies=self.auth_cookies,
                json_body={"action": "restart"},
            )
            self._assert_403_priv(resp_exp, "services.action", expected_reason="expired")

    def test_non_sudo_categories_work_with_zero_elevation(self):
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.docker_manager, "list_stacks", return_value=[]),
        ):
            for path in (
                "/api/docker/stacks",
                "/api/settings",
                "/api/docker/registries",
                "/api/probes",
                "/api/cron/jobs",
            ):
                resp = asgi_get(api.app, path, cookies=self.auth_cookies)
                self.assertEqual(resp.status_code, 200, msg=f"{path} -> {resp.text}")


class SudoGlobalReauthFrontendTests(unittest.TestCase):
    """DOM contracts and Node VM behavioral tests for v1.7.0 global apiFetch() re-auth & policy details."""

    def test_zero_duplicate_html_ids_and_v170_dom_contracts(self):
        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "static" / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        counts = {}
        for el_id in ids:
            counts[el_id] = counts.get(el_id, 0) + 1
        duplicates = {k: v for k, v in counts.items() if v > 1}
        self.assertEqual(duplicates, {}, f"Duplicate HTML IDs found: {duplicates}")

        for req_id in (
            "modal-sudo-elevate",
            "sudo-modal-reason",
            "sudo-auth-mode-note",
            "sudo-username-input",
            "sudo-password-input",
            "sudo-ttl-select",
            "btn-submit-sudo-elevate",
            "sudo-policy-details",
            "sudo-policy-summary",
        ):
            self.assertIn(f'id="{req_id}"', html, f"Missing required v1.7.0 DOM ID: {req_id}")

    def test_apifetch_403_reauth_replay_cancel_loop_guard_expiry_and_policy_in_node_vm(self):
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
      'modal-sudo-elevate',
      'sudo-modal-reason',
      'sudo-auth-mode-note',
      'btn-drop-sudo-privileges',
      'sudo-modal-feedback',
    ].includes(id) ? ['hidden'] : [];
    elements[id] = {{
      id,
      value: id === 'sudo-ttl-select' ? '15' : '',
      textContent: '',
      innerHTML: '',
      className: initialHidden.join(' '),
      disabled: false,
      focused: false,
      attrs: {{}},
      classList: makeClassList(initialHidden),
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k]; }},
      focus() {{ this.focused = true; }},
      querySelector(sel) {{ return sel === 'svg.priv-icon' ? privIconSvg : null; }},
    }};
  }}
  return elements[id];
}}

const fetchCalls = [];
const toasts = [];
const intervals = [];
let fetchHandler = null;

class MockHeaders {{
  constructor(init = {{}}) {{
    this.map = {{}};
    if (init) {{
      for (const [k, v] of Object.entries(init)) {{
        this.map[String(k).toLowerCase()] = String(v);
      }}
    }}
  }}
  has(k) {{ return Object.prototype.hasOwnProperty.call(this.map, String(k).toLowerCase()); }}
  set(k, v) {{ this.map[String(k).toLowerCase()] = String(v); }}
  get(k) {{ return this.map[String(k).toLowerCase()]; }}
}}

function makeResponse(status, bodyObj) {{
  const text = JSON.stringify(bodyObj);
  return {{
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(text),
    clone() {{ return makeResponse(status, bodyObj); }},
  }};
}}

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
  Headers: MockHeaders,
  document: {{ getElementById: getEl }},
  window: {{
    setInterval: (fn, ms) => {{ intervals.push({{ fn, ms }}); return intervals.length; }},
    clearInterval: () => {{}},
    setTimeout: (fn) => {{ fn(); return 1; }},
  }},
  currentAuthStatus: null,
  privilegeStatus: null,
  pendingPrivilegedRetry: null,
  pendingSudoReauthResolver: null,
  privilegeCountdownTimer: null,
  cachedPrivilegePolicy: null,
  getStoredToken: () => 'tok-123',
  handleUnauthorized: async () => {{}},
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  showToast: (t) => toasts.push(t),
  fetch: async (url, opts = {{}}) => {{
    fetchCalls.push({{ url, opts }});
    return fetchHandler(url, opts);
  }},
}});

for (const fnName of [
  'apiFetch',
  'formatPrivilegeRemaining',
  'stopPrivilegeCountdownTimer',
  'startPrivilegeCountdownTimer',
  'setSudoModalFeedback',
  'renderPrivilegeStatus',
  'fetchPrivilegeStatus',
  'formatPrivilegeReasonMessage',
  'promptSudoReauth',
  'fetchPrivilegePolicySummary',
  'openSudoElevateModal',
  'closeSudoElevateModal',
  'handleSubmitSudoElevate',
  'handlePrivilegeRequiredResponse',
]) {{
  vm.runInContext(extractFunc(code, fnName), context);
}}

(async () => {{
  // 1. Expired 403 PRIVILEGE_REQUIRED -> modal opens with expired message -> submit -> replay returns 200
  context.privilegeStatus = {{
    mode: 'readonly',
    elevated: false,
    user: 'vigil',
    linux_username: 'sysadmin',
    auth_source: 'system',
    is_sudoer: true,
    can_elevate: true,
    sudo_available: true,
    remaining_seconds: 0,
  }};
  let actionAttempt = 0;
  fetchHandler = async (url, opts) => {{
    if (url === '/api/services/nginx/action') {{
      actionAttempt += 1;
      if (actionAttempt === 1) {{
        return makeResponse(403, {{
          code: 'PRIVILEGE_REQUIRED',
          privilege_required: true,
          reason: 'expired',
          action: 'services.action',
          linux_username: 'sysadmin',
          is_sudoer: true,
          sudoers_scoped: false,
        }});
      }}
      return makeResponse(200, {{ status: 'ok', service: 'nginx.service', action: 'restart' }});
    }}
    if (url === '/api/system/privileges/elevate') {{
      return makeResponse(200, {{
        mode: 'sudo',
        elevated: true,
        user: 'vigil',
        linux_username: 'sysadmin',
        is_sudoer: true,
        can_elevate: true,
        sudo_available: true,
        remaining_seconds: 900,
      }});
    }}
    return makeResponse(200, {{}});
  }};

  const pendingCall = context.apiFetch('/api/services/nginx/action', {{
    method: 'POST',
    body: JSON.stringify({{ action: 'restart' }}),
  }});
  await new Promise((r) => setTimeout(r, 15));
  if (getEl('modal-sudo-elevate').classList.contains('hidden')) {{
    throw new Error('Expected #modal-sudo-elevate to open on 403 PRIVILEGE_REQUIRED');
  }}
  if (!getEl('sudo-modal-reason').textContent.toLowerCase().includes('expired')) {{
    throw new Error('Expected expired message, got: ' + getEl('sudo-modal-reason').textContent);
  }}
  if (getEl('sudo-username-input').value !== 'sysadmin') {{
    throw new Error('Expected sysadmin pre-filled for sudoer');
  }}
  getEl('sudo-password-input').value = 'SysAdmin#1';
  await context.handleSubmitSudoElevate({{ preventDefault: () => {{}} }});
  const finalResp = await pendingCall;
  if (finalResp.status !== 200) {{
    throw new Error('Expected replayed request to return 200, got: ' + finalResp.status);
  }}
  if (actionAttempt !== 2) {{
    throw new Error('Expected exact 2 calls to action endpoint (403 then replay), got: ' + actionAttempt);
  }}

  // 2. not_sudo_user + Polkit/UAC can_elevate_as_admin + Cancel returns original 403 without hanging
  context.privilegeStatus = {{
    mode: 'readonly',
    elevated: false,
    user: 'vigil',
    linux_username: 'readonlyuser',
    auth_source: 'system',
    is_sudoer: false,
    can_elevate: false,
    can_elevate_as_admin: true,
    sudo_available: true,
    sudoers_scoped: true,
    remaining_seconds: 0,
  }};
  context.renderPrivilegeStatus(context.privilegeStatus);
  if (getEl('btn-submit-sudo-elevate').disabled) {{
    throw new Error('Polkit/UAC can_elevate_as_admin must keep submit button enabled');
  }}
  if (getEl('sudo-auth-mode-note').classList.contains('hidden')) {{
    throw new Error('sudo-auth-mode-note should be visible when sudoers_scoped is true');
  }}

  fetchHandler = async () => makeResponse(403, {{
    code: 'PRIVILEGE_REQUIRED',
    privilege_required: true,
    reason: 'not_sudo_user',
    action: 'firewall.rule.add',
    linux_username: 'readonlyuser',
    is_sudoer: false,
    sudoers_scoped: true,
  }});
  const cancelCall = context.apiFetch('/api/network/firewall/rules', {{ method: 'POST', body: '{{}}' }});
  await new Promise((r) => setTimeout(r, 15));
  if (getEl('sudo-username-input').value !== '') {{
    throw new Error('Expected empty sudo-username-input on not_sudo_user prompt so operator enters admin username');
  }}
  if (!getEl('sudo-modal-reason').textContent.toLowerCase().includes('read-only')) {{
    throw new Error('Expected read-only explanation on not_sudo_user, got: ' + getEl('sudo-modal-reason').textContent);
  }}
  context.closeSudoElevateModal({{ clearRetry: true }});
  const cancelResp = await cancelCall;
  if (cancelResp.status !== 403 || !cancelResp._privilegePromptHandled) {{
    throw new Error('Expected original 403 with _privilegePromptHandled after cancel');
  }}

  // 3. _skipPrivilegeRetry loop guard returns 403 directly without opening modal again
  const prevModalHidden = getEl('modal-sudo-elevate').classList.contains('hidden');
  if (!prevModalHidden) throw new Error('Modal should be closed');
  const skipResp = await context.apiFetch('/api/services/nginx/action', {{
    method: 'POST',
    _skipPrivilegeRetry: true,
  }});
  if (skipResp.status !== 403) throw new Error('Expected 403 on _skipPrivilegeRetry');
  if (!getEl('modal-sudo-elevate').classList.contains('hidden')) {{
    throw new Error('Modal must NOT open when _skipPrivilegeRetry is true');
  }}

  // 4. Countdown timer expiry resets UI to Read-Only and emits Sudo Session Expired toast
  context.privilegeStatus = {{ mode: 'sudo', elevated: true, user: 'vigil', remaining_seconds: 15, sudo_available: true }};
  intervals.length = 0;
  context.startPrivilegeCountdownTimer();
  if (intervals.length !== 1) throw new Error('Expected 1 countdown interval');
  fetchHandler = async () => makeResponse(200, {{ mode: 'readonly', elevated: false, expired: true, remaining_seconds: 0 }});
  intervals[0].fn();
  if (context.privilegeStatus.mode !== 'readonly' || context.privilegeStatus.elevated !== false) {{
    throw new Error('Countdown expiry must reset privilegeStatus to readonly');
  }}
  if (!toasts.some((t) => t.title === 'Sudo Session Expired')) {{
    throw new Error('Missing Sudo Session Expired toast');
  }}

  // 5. #sudo-policy-details toggle fetches GET /api/system/privileges/policy and renders #sudo-policy-summary
  fetchHandler = async (url) => {{
    if (url === '/api/system/privileges/policy') {{
      return makeResponse(200, {{
        sudo_actions: {{
          'services.action': {{ label: 'Manage Systemd Services', description: 'Start/stop units' }},
          'firewall.rule.add': {{ label: 'Add Firewall Rule', description: 'Add UFW rule' }},
        }},
        sudo_action_names: ['firewall.rule.add', 'services.action'],
        non_sudo_categories: ['docker', 'telemetry', 'settings'],
      }});
    }}
    return makeResponse(200, {{}});
  }};
  await context.fetchPrivilegePolicySummary();
  const summaryHtml = getEl('sudo-policy-summary').innerHTML;
  if (!summaryHtml.includes('Manage Systemd Services') || !summaryHtml.includes('Add Firewall Rule')) {{
    throw new Error('sudo-policy-summary did not render fetched sudo_actions: ' + summaryHtml);
  }}
  if (!summaryHtml.toLowerCase().includes('docker')) {{
    throw new Error('sudo-policy-summary did not render fetched non_sudo_categories: ' + summaryHtml);
  }}

  console.log('V170_NODE_VM_PASS');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(
            proc.returncode,
            0,
            f"v1.7.0 Node VM test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("V170_NODE_VM_PASS", proc.stdout)


class PublicRepoHygieneTests(unittest.TestCase):
    """Ensure no personal usernames, private repo names, or private hostnames leak into public code."""

    def test_no_personal_identifiers_in_public_files(self):
        repo_root = Path(__file__).resolve().parent.parent
        files_to_scan = [
            repo_root / "main.py",
            repo_root / "api.py",
            repo_root / "install.sh",
            repo_root / "README.md",
            repo_root / "static" / "index.html",
            repo_root / "static" / "app.js",
            repo_root / "static" / "styles.css",
        ]
        packaging_dir = repo_root / "packaging" / "debian"
        if packaging_dir.is_dir():
            files_to_scan.extend(p for p in packaging_dir.iterdir() if p.is_file())

        forbidden_patterns = (
            (re.compile(r"\banthony\b", re.IGNORECASE), "personal username"),
            (re.compile(r"stock-check", re.IGNORECASE), "private repo name"),
            (re.compile(r"\bmedia01\b", re.IGNORECASE), "private hostname"),
            (re.compile(r"e\.g\.\s*'tony-vs-code'", re.IGNORECASE), "personal GitHub owner example"),
        )

        violations = []
        for fpath in files_to_scan:
            if not fpath.is_file():
                continue
            content = fpath.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(content.splitlines(), 1):
                for pat, label in forbidden_patterns:
                    if pat.search(line):
                        violations.append(f"{fpath.relative_to(repo_root)}:{lineno} [{label}]: {line.strip()}")

        self.assertEqual(violations, [], "Public repo hygiene violations found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
