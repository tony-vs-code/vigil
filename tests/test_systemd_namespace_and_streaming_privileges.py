import asyncio
import base64
import errno
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import zlib

import api
import main
from test_main import asgi_post


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


async def _collect_async(gen):
    items = []
    async for item in gen:
        items.append(item)
    return items


class SystemdNamespaceWrapperTests(unittest.TestCase):
    """Tests for _extract_env_overrides, _needs_systemd_namespace_escape, and _wrap_cmd_for_systemd_namespace."""

    def test_extract_env_overrides_filters_unchanged_and_invalid_keys(self):
        # 1. Small explicit override dict: keeps all valid keys even if already in os.environ
        with patch.dict(
            os.environ,
            {"EXISTING_VAR": "same", "OTHER": "old", "DEBIAN_FRONTEND": "noninteractive"},
            clear=False,
        ):
            explicit_overrides = main._extract_env_overrides({
                "EXISTING_VAR": "same",
                "OTHER": "new",
                "DEBIAN_FRONTEND": "noninteractive",
                "BAD;KEY": "val",
                "123INVALID": "val",
                "NULL_VAL": "abc\x00def",
                "": "empty_key",
            })
        self.assertEqual(
            explicit_overrides,
            {
                "EXISTING_VAR": "same",
                "OTHER": "new",
                "DEBIAN_FRONTEND": "noninteractive",
            },
        )

        # 2. Full os.environ snapshot (like install_system_dependency): filters unchanged ambient
        #    vars while ALWAYS forwarding _ALWAYS_FORWARD_PRIVILEGED_ENV_KEYS even if in os.environ
        ambient = {f"AMBIENT_{i}": f"v{i}" for i in range(12)}
        ambient["PATH"] = "/usr/bin:/bin"
        ambient["DEBIAN_FRONTEND"] = "noninteractive"
        ambient["UV_PYTHON_INSTALL_DIR"] = "/opt/vigil/.uv-python"
        with patch.dict(os.environ, ambient, clear=True):
            snapshot = {
                **os.environ,
                "DEBIAN_FRONTEND": "noninteractive",
                "UV_PYTHON_INSTALL_DIR": "/opt/vigil/.uv-python",
                "CHANGED_VAR": "updated",
            }
            snapshot_overrides = main._extract_env_overrides(snapshot)
        self.assertEqual(
            snapshot_overrides,
            {
                "DEBIAN_FRONTEND": "noninteractive",
                "UV_PYTHON_INSTALL_DIR": "/opt/vigil/.uv-python",
                "CHANGED_VAR": "updated",
            },
        )

    def test_needs_systemd_namespace_escape_respects_invocation_id_and_no_double_wrap(self):
        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
        ):
            os.environ.pop("INVOCATION_ID", None)
            self.assertFalse(main._needs_systemd_namespace_escape(["apt-get", "update"]))

        # Non-sandboxed systemd unit (e.g. GitHub Actions ubuntu-latest): INVOCATION_ID set, writable mounts -> False
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "gh-actions-runner-unit"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=False),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
        ):
            self.assertFalse(main._needs_systemd_namespace_escape(["apt-get", "update"]))
            self.assertFalse(main._needs_systemd_namespace_escape(["systemctl", "restart", "cron.service"]))

        # ProtectSystem=strict unit: INVOCATION_ID set + read-only mount -> True (except systemd-run itself)
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-123"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
        ):
            self.assertTrue(main._needs_systemd_namespace_escape(["apt-get", "update"]))
            self.assertFalse(main._needs_systemd_namespace_escape(["systemd-run", "--unit", "u", "true"]))
            self.assertFalse(main._needs_systemd_namespace_escape(["/usr/bin/systemd-run", "--unit", "u", "true"]))
            self.assertFalse(main._needs_systemd_namespace_escape([]))

        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-123"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value=None),
        ):
            self.assertFalse(main._needs_systemd_namespace_escape(["apt-get", "update"]))

    def test_has_readonly_system_mount_checks_st_rdonly(self):
        rdonly_stat = MagicMock(f_flag=getattr(os, "ST_RDONLY", 1))
        rw_stat = MagicMock(f_flag=0)
        with patch.object(main.os, "statvfs", side_effect=lambda p: rdonly_stat if p == "/usr" else rw_stat):
            self.assertTrue(main._has_readonly_system_mount())
        with patch.object(main.os, "statvfs", return_value=rw_stat):
            self.assertFalse(main._has_readonly_system_mount())
        with patch.object(main.os, "statvfs", side_effect=OSError("statvfs unavailable")):
            self.assertFalse(main._has_readonly_system_mount())

    def test_wrap_cmd_for_systemd_namespace_includes_cwd_and_validated_env(self):
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-abc"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
        ):
            wrapped = main._wrap_cmd_for_systemd_namespace(
                ["uv", "sync"],
                env_overrides={
                    "UV_PYTHON_INSTALL_DIR": "/opt/vigil/.uv-python",
                    "BAD-KEY": "nope",
                    "BAD_NUL": "a\x00b",
                },
                cwd="/opt/vigil",
            )
            self.assertEqual(
                wrapped,
                [
                    "systemd-run",
                    "--pipe",
                    "--wait",
                    "--quiet",
                    "--collect",
                    "--working-directory=/opt/vigil",
                    "--setenv=UV_PYTHON_INSTALL_DIR=/opt/vigil/.uv-python",
                    "--",
                    "uv",
                    "sync",
                ],
            )
            # No double-wrap when already systemd-run
            already = ["systemd-run", "--unit", "x", "/bin/bash", "-c", "true"]
            self.assertEqual(main._wrap_cmd_for_systemd_namespace(already), already)


class RunPrivilegedSystemdNamespaceTests(unittest.TestCase):
    """Tests for PrivilegeManager.run_privileged with INVOCATION_ID across all elevation modes."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_run_priv.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        self.pm = main.PrivilegeManager()

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_run_privileged_wraps_with_systemd_run_for_root_sudo_s_pty_and_sudo_n(self):
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-prod-1"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", side_effect=lambda c: "/usr/bin/systemd-run" if c == "systemd-run" else f"/usr/bin/{c}"),
        ):
            # 1. Root under ProtectSystem=strict
            with (
                patch.object(self.pm, "is_root", return_value=True),
                patch("subprocess.run", return_value=_completed(0, stdout="ok")) as mock_run,
            ):
                self.pm.run_privileged(
                    ["uv", "sync"],
                    cwd="/opt/vigil",
                    env={"UV_PYTHON_INSTALL_DIR": "/opt/vigil/.uv-python"},
                )
            self.assertEqual(
                mock_run.call_args.args[0],
                [
                    "systemd-run",
                    "--pipe",
                    "--wait",
                    "--quiet",
                    "--collect",
                    "--working-directory=/opt/vigil",
                    "--setenv=UV_PYTHON_INSTALL_DIR=/opt/vigil/.uv-python",
                    "--",
                    "uv",
                    "sync",
                ],
            )
            self.assertEqual(mock_run.call_args.kwargs.get("cwd"), "/opt/vigil")

            # 2. Same-user sudo -S
            with (
                patch.object(self.pm, "is_root", return_value=False),
                patch.object(self.pm, "sudo_available", return_value=True),
                patch.object(self.pm, "has_scoped_sudoers", return_value=False),
                patch("subprocess.run", return_value=_completed(0, stdout="ok")) as mock_run,
            ):
                self.pm.verify_and_elevate("sess-same", "pw-same")
                self.pm.run_privileged(
                    ["apt-get", "update"],
                    session_key="sess-same",
                    env={"DEBIAN_FRONTEND": "noninteractive"},
                )
            self.assertEqual(
                mock_run.call_args_list[-1].args[0],
                [
                    "sudo",
                    "-S",
                    "-p",
                    "",
                    "--",
                    "systemd-run",
                    "--pipe",
                    "--wait",
                    "--quiet",
                    "--collect",
                    "--setenv=DEBIAN_FRONTEND=noninteractive",
                    "--",
                    "apt-get",
                    "update",
                ],
            )

            # 3. Cross-user PTY su/sudo
            fake_admin = {
                "username": "sysadmin",
                "uid": 1000,
                "gid": 1000,
                "groups": ["sysadmin", "sudo"],
                "is_sudoer": True,
                "is_login_allowed": True,
            }
            with (
                patch.object(self.pm, "is_root", return_value=False),
                patch.object(self.pm, "sudo_available", return_value=True),
                patch.object(self.pm, "has_scoped_sudoers", return_value=False),
                patch.object(self.pm, "current_user", return_value="vigil"),
                patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
                patch.object(main, "_run_pty_su_command", return_value=(0, "ok")) as mock_pty,
            ):
                self.pm.verify_and_elevate("sess-pty", "pw-pty", linux_username="sysadmin")
                self.pm.run_privileged(
                    ["uv", "lock", "--upgrade"],
                    session_key="sess-pty",
                    cwd="/opt/vigil",
                    env={"UV_PYTHON_INSTALL_DIR": "/opt/vigil/.uv-python"},
                )
            pty_cmd_str = mock_pty.call_args_list[-1].args[2]
            self.assertIn("systemd-run --pipe --wait --quiet --collect", pty_cmd_str)
            self.assertIn("--working-directory=/opt/vigil", pty_cmd_str)
            self.assertIn("--setenv=UV_PYTHON_INSTALL_DIR=/opt/vigil/.uv-python", pty_cmd_str)

            # 4. sudo -n fallback (unscoped)
            with (
                patch.object(self.pm, "is_root", return_value=False),
                patch.object(self.pm, "has_scoped_sudoers", return_value=False),
                patch("subprocess.run", return_value=_completed(0, stdout="ok")) as mock_run,
            ):
                self.pm.run_privileged(["apt-get", "update"], session_key="sess-nopw")
            self.assertEqual(
                mock_run.call_args.args[0],
                [
                    "sudo",
                    "-n",
                    "--",
                    "systemd-run",
                    "--pipe",
                    "--wait",
                    "--quiet",
                    "--collect",
                    "--",
                    "apt-get",
                    "update",
                ],
            )

    def test_sudoers_scoped_does_not_break_cmnd_alias_with_systemd_run(self):
        main.create_user("scopedadmin", "DashPass!99", email="s@example.com")
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-scoped"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=True),
        ):
            self.pm.verify_and_elevate(
                "sess-scoped",
                "DashPass!99",
                actor="scopedadmin",
                auth_method="vigil_reauth",
            )
            with patch("subprocess.run", return_value=_completed(0, stdout="restarted")) as mock_run:
                proc = self.pm.run_privileged(
                    ["systemctl", "restart", "nginx.service"],
                    session_key="sess-scoped",
                    action="services.action",
                )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(
                mock_run.call_args.args[0],
                ["sudo", "-n", "--", "systemctl", "restart", "nginx.service"],
            )

            # When systemd-run is disallowed in scoped sudoers, env overrides use `env K=V` without systemd-run
            with patch("subprocess.run", return_value=_completed(0, stdout="ok")) as mock_run:
                self.pm.run_privileged(
                    ["apt-get", "update"],
                    session_key="sess-scoped",
                    env={"DEBIAN_FRONTEND": "noninteractive"},
                    action="packages.refresh",
                )
            self.assertEqual(
                mock_run.call_args.args[0],
                ["sudo", "-n", "--", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update"],
            )

            # When scoped sudoers explicitly permits /usr/bin/systemd-run, wrap with systemd-run
            with (
                patch.object(self.pm, "_scoped_sudoers_allows_systemd_run", return_value=True),
                patch("subprocess.run", return_value=_completed(0, stdout="ok")) as mock_run,
            ):
                self.pm.run_privileged(
                    ["apt-get", "update"],
                    session_key="sess-scoped",
                    env={"DEBIAN_FRONTEND": "noninteractive"},
                    action="packages.refresh",
                )
            self.assertEqual(
                mock_run.call_args.args[0],
                [
                    "sudo",
                    "-n",
                    "--",
                    "systemd-run",
                    "--pipe",
                    "--wait",
                    "--quiet",
                    "--collect",
                    "--setenv=DEBIAN_FRONTEND=noninteractive",
                    "--",
                    "apt-get",
                    "update",
                ],
            )

            # If sudoers denies a command with 'not allowed to execute', raise PrivilegeRequiredError
            with patch(
                "subprocess.run",
                return_value=_completed(1, stderr="Sorry, user vigil is not allowed to execute '/usr/bin/foo' as root"),
            ):
                with self.assertRaises(main.PrivilegeRequiredError):
                    self.pm.run_privileged(
                        ["/usr/bin/foo"],
                        session_key="sess-scoped",
                        action="packages.refresh",
                    )


class StreamPrivilegedTests(unittest.TestCase):
    """Tests for PrivilegeManager.stream_privileged across root, sudo -S, sudo -n, and PTY su/sudo (including NOPASSWD)."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_stream_priv.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        self.pm = main.PrivilegeManager()

    def tearDown(self):
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_stream_privileged_root_and_sudo_s_and_auth_failure(self):
        # 1. Root streaming with INVOCATION_ID
        mock_proc = MagicMock()
        mock_proc.stdout.readline = AsyncMock(side_effect=[b"line1\n", b"line2\n", b""])
        mock_proc.wait = AsyncMock(return_value=0)
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-root"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch.object(self.pm, "is_root", return_value=True),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_proc)) as mock_exec,
        ):
            events = asyncio.run(
                _collect_async(
                    self.pm.stream_privileged(["apt-get", "dist-upgrade"], env={"DEBIAN_FRONTEND": "noninteractive"})
                )
            )
        self.assertEqual(events, [("line", "line1\n"), ("line", "line2\n"), ("exit", 0)])
        exec_args = mock_exec.call_args.args
        self.assertEqual(exec_args[0], "systemd-run")
        self.assertIn("--setenv=DEBIAN_FRONTEND=noninteractive", exec_args)

        # 2. Same-user sudo -S strips sentinel and redacts password
        secret = "TopS3cret!"
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(0)),
        ):
            self.pm.verify_and_elevate("sess-s", secret)

        mock_sudo_proc = MagicMock()
        mock_sudo_proc.stdin = MagicMock()
        mock_sudo_proc.stdin.write = MagicMock()
        mock_sudo_proc.stdin.drain = AsyncMock()
        mock_sudo_proc.stdin.close = MagicMock()
        mock_sudo_proc.stdout.readline = AsyncMock(
            side_effect=[
                f"{main._SUDO_PTY_SENTINEL}Reading lists {secret}...\n".encode("utf-8"),
                b"Done\n",
                b"",
            ]
        )
        mock_sudo_proc.wait = AsyncMock(return_value=0)

        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_sudo_proc)),
        ):
            events_s = asyncio.run(
                _collect_async(self.pm.stream_privileged(["apt-get", "dist-upgrade"], session_key="sess-s"))
            )
        lines_s = "".join(p for k, p in events_s if k == "line")
        self.assertNotIn(main._SUDO_PTY_SENTINEL, lines_s)
        self.assertNotIn(secret, lines_s)
        self.assertIn("Reading lists ...", lines_s)
        self.assertEqual(events_s[-1], ("exit", 0))

        # 3. Same-user sudo -S auth failure invalidates session and raises PrivilegeRequiredError
        mock_bad_proc = MagicMock()
        mock_bad_proc.stdin = MagicMock()
        mock_bad_proc.stdin.drain = AsyncMock()
        mock_bad_proc.stdout.readline = AsyncMock(side_effect=[b"Sorry, try again.\n", b""])
        mock_bad_proc.wait = AsyncMock(return_value=1)

        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_bad_proc)),
        ):
            with self.assertRaises(main.PrivilegeRequiredError):
                asyncio.run(
                    _collect_async(self.pm.stream_privileged(["apt-get", "dist-upgrade"], session_key="sess-s"))
                )
        self.assertFalse(self.pm.has_active_session("sess-s"))

    def test_stream_privileged_sudo_n_auth_failure_raises_privilege_required(self):
        mock_n_proc = MagicMock()
        mock_n_proc.stdout.readline = AsyncMock(side_effect=[b"sudo: a password is required\n", b""])
        mock_n_proc.wait = AsyncMock(return_value=1)

        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "ensure_privileged", return_value=None),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_n_proc)),
        ):
            with self.assertRaises(main.PrivilegeRequiredError):
                asyncio.run(_collect_async(self.pm.stream_privileged(["apt-get", "update"])))

    def _install_su_shim(self, script_body: str) -> str:
        shim_dir = Path(self.temp_dir.name) / f"shim_{len(os.listdir(self.temp_dir.name))}"
        shim_dir.mkdir(parents=True)
        su_shim = shim_dir / "su"
        su_shim.write_text(f"#!{sys.executable}\n{script_body}", encoding="utf-8")
        os.chmod(su_shim, 0o755)
        return str(shim_dir)

    def test_stream_privileged_pty_with_sudo_sentinel_and_nopasswd(self):
        secret = "AdminPass!42"
        fake_admin = {
            "username": "sysadmin",
            "uid": 1000,
            "gid": 1000,
            "groups": ["sysadmin", "sudo"],
            "is_sudoer": True,
            "is_login_allowed": True,
        }

        # Case A: Password-prompted sudo with _SUDO_PTY_SENTINEL split across writes + slow PAM
        shim_prompt = self._install_su_shim(
            """
import sys, time
sys.stdout.write("Password: ")
sys.stdout.flush()
pw1 = sys.stdin.readline().rstrip("\\r\\n")
time.sleep(0.1)
sys.stdout.write("__VIGIL_SUDO_")
sys.stdout.flush()
time.sleep(0.05)
sys.stdout.write("PROMPT__")
sys.stdout.flush()
pw2 = sys.stdin.readline().rstrip("\\r\\n")
if pw1 != "AdminPass!42" or pw2 != "AdminPass!42":
    sys.stderr.write("Sorry, try again.\\n")
    sys.exit(1)
sys.stdout.write("first line output\\nsecond line output\\n")
sys.stdout.flush()
"""
        )

        orig_path = os.environ.get("PATH", "")
        with (
            patch.dict(os.environ, {"PATH": f"{shim_prompt}{os.pathsep}{orig_path}"}, clear=False),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            self.pm.verify_and_elevate("sess-pty-a", secret, linux_username="sysadmin")
            events_a = asyncio.run(
                _collect_async(self.pm.stream_privileged(["echo", "hi"], session_key="sess-pty-a", timeout=10))
            )
        out_a = "".join(p for k, p in events_a if k == "line")
        self.assertIn("first line output\n", out_a)
        self.assertIn("second line output\n", out_a)
        self.assertNotIn(main._SUDO_PTY_SENTINEL, out_a)
        self.assertNotIn(secret, out_a)
        self.assertEqual(events_a[-1], ("exit", 0))

        # Case B: Target user has NOPASSWD sudo (no _SUDO_PTY_SENTINEL printed!)
        shim_nopasswd = self._install_su_shim(
            """
import sys, time
sys.stdout.write("Password: ")
sys.stdout.flush()
pw1 = sys.stdin.readline().rstrip("\\r\\n")
if pw1 != "AdminPass!42":
    sys.stdout.write("su: Authentication failure\\n")
    sys.exit(1)
sys.stdout.write("nopasswd line 1\\nnopasswd line 2\\n")
sys.stdout.flush()
"""
        )
        with (
            patch.dict(os.environ, {"PATH": f"{shim_nopasswd}{os.pathsep}{orig_path}"}, clear=False),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            self.pm.verify_and_elevate("sess-pty-b", secret, linux_username="sysadmin")
            events_b = asyncio.run(
                _collect_async(self.pm.stream_privileged(["echo", "hi"], session_key="sess-pty-b", timeout=10))
            )
        out_b = "".join(p for k, p in events_b if k == "line")
        self.assertIn("nopasswd line 1\n", out_b)
        self.assertIn("nopasswd line 2\n", out_b)
        self.assertEqual(events_b[-1], ("exit", 0))

        # Case C: Wrong password in su fails and raises PrivilegeRequiredError + clears session
        shim_fail = self._install_su_shim(
            """
import sys
sys.stdout.write("Password: ")
sys.stdout.flush()
_ = sys.stdin.readline()
sys.stdout.write("su: Authentication failure\\n")
sys.stdout.flush()
sys.exit(1)
"""
        )
        with (
            patch.dict(os.environ, {"PATH": f"{shim_fail}{os.pathsep}{orig_path}"}, clear=False),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            self.pm.verify_and_elevate("sess-pty-c", secret, linux_username="sysadmin")
            with self.assertRaises(main.PrivilegeRequiredError):
                asyncio.run(
                    _collect_async(self.pm.stream_privileged(["echo", "hi"], session_key="sess-pty-c", timeout=10))
                )
        self.assertFalse(self.pm.has_active_session("sess-pty-c"))

        # Case D: Repeated _SUDO_PTY_SENTINEL triggers fast EOF abort and raises PrivilegeRequiredError
        shim_repeat = self._install_su_shim(
            """
import sys
sys.stdout.write("Password: ")
sys.stdout.flush()
_ = sys.stdin.readline()
sys.stdout.write("__VIGIL_SUDO_PROMPT__")
sys.stdout.flush()
_ = sys.stdin.readline()
sys.stdout.write("__VIGIL_SUDO_PROMPT__")
sys.stdout.flush()
tail = sys.stdin.read()
sys.stderr.write("Sorry, user sysadmin is not allowed to execute '/bin/echo hi' as root.\\n")
sys.stderr.flush()
sys.exit(1)
"""
        )
        with (
            patch.dict(os.environ, {"PATH": f"{shim_repeat}{os.pathsep}{orig_path}"}, clear=False),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            self.pm.verify_and_elevate("sess-pty-d", secret, linux_username="sysadmin")
            with self.assertRaises(main.PrivilegeRequiredError):
                asyncio.run(
                    _collect_async(self.pm.stream_privileged(["echo", "hi"], session_key="sess-pty-d", timeout=5))
                )
        self.assertFalse(self.pm.has_active_session("sess-pty-d"))

    def test_stream_privileged_timeout_kills_process_and_yields_exit_124(self):
        # 1. Root timeout
        root_proc = MagicMock()
        root_proc.returncode = None
        root_proc.kill = MagicMock()
        root_proc.wait = AsyncMock(return_value=-9)
        root_proc.stdout.readline = AsyncMock(side_effect=asyncio.TimeoutError())
        with (
            patch.object(self.pm, "is_root", return_value=True),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=root_proc)),
        ):
            events_root = asyncio.run(_collect_async(self.pm.stream_privileged(["sleep", "99"], timeout=1)))
        root_proc.kill.assert_called_once()
        self.assertEqual(events_root[-1], ("exit", 124))
        self.assertIn("timed out", "".join(p for k, p in events_root if k == "line").lower())

        # 2. Same-user sudo -S timeout
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(0)),
        ):
            self.pm.verify_and_elevate("sess-to", "pw-to")

        sudo_s_proc = MagicMock()
        sudo_s_proc.returncode = None
        sudo_s_proc.kill = MagicMock()
        sudo_s_proc.wait = AsyncMock(return_value=-9)
        sudo_s_proc.stdin = MagicMock()
        sudo_s_proc.stdin.write = MagicMock()
        sudo_s_proc.stdin.drain = AsyncMock()
        sudo_s_proc.stdin.close = MagicMock()
        sudo_s_proc.stdout.readline = AsyncMock(side_effect=asyncio.TimeoutError())
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=sudo_s_proc)),
        ):
            events_s = asyncio.run(
                _collect_async(self.pm.stream_privileged(["sleep", "99"], session_key="sess-to", timeout=1))
            )
        sudo_s_proc.kill.assert_called_once()
        self.assertEqual(events_s[-1], ("exit", 124))

        # 3. sudo -n timeout
        sudo_n_proc = MagicMock()
        sudo_n_proc.returncode = None
        sudo_n_proc.kill = MagicMock()
        sudo_n_proc.wait = AsyncMock(return_value=-9)
        sudo_n_proc.stdout.readline = AsyncMock(side_effect=asyncio.TimeoutError())
        with (
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "ensure_privileged", return_value=None),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=sudo_n_proc)),
        ):
            events_n = asyncio.run(_collect_async(self.pm.stream_privileged(["sleep", "99"], timeout=1)))
        sudo_n_proc.kill.assert_called_once()
        self.assertEqual(events_n[-1], ("exit", 124))

        # 4. Cross-user PTY timeout
        shim_hang = self._install_su_shim(
            """
import sys, time
sys.stdout.write("Password: ")
sys.stdout.flush()
_ = sys.stdin.readline()
time.sleep(5)
"""
        )
        fake_admin = {
            "username": "sysadmin",
            "uid": 1000,
            "gid": 1000,
            "groups": ["sysadmin", "sudo"],
            "is_sudoer": True,
            "is_login_allowed": True,
        }
        orig_path = os.environ.get("PATH", "")
        with (
            patch.dict(os.environ, {"PATH": f"{shim_hang}{os.pathsep}{orig_path}"}, clear=False),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=False),
            patch.object(self.pm, "current_user", return_value="vigil"),
            patch.object(main, "get_host_linux_user_info", return_value=fake_admin),
            patch.object(main, "_run_pty_su_command", return_value=(0, "ok")),
        ):
            self.pm.verify_and_elevate("sess-pty-to", "pw-pty", linux_username="sysadmin")
            events_pty = asyncio.run(
                _collect_async(self.pm.stream_privileged(["sleep", "5"], session_key="sess-pty-to", timeout=1))
            )
        self.assertEqual(events_pty[-1], ("exit", 124))

    def test_stream_privileged_sudoers_scoped_skips_systemd_run_unless_allowed(self):
        main.create_user("streamscoped", "DashPass!99", email="ss@example.com")
        mock_proc = MagicMock()
        mock_proc.stdout.readline = AsyncMock(side_effect=[b"ok\n", b""])
        mock_proc.wait = AsyncMock(return_value=0)

        with (
            patch.dict(os.environ, {"INVOCATION_ID": "inv-stream-scoped"}, clear=False),
            patch.object(main, "_has_readonly_system_mount", return_value=True),
            patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch.object(self.pm, "is_root", return_value=False),
            patch.object(self.pm, "sudo_available", return_value=True),
            patch.object(self.pm, "has_scoped_sudoers", return_value=True),
        ):
            self.pm.verify_and_elevate(
                "sess-stream-scoped",
                "DashPass!99",
                actor="streamscoped",
                auth_method="vigil_reauth",
            )
            with (
                patch.object(self.pm, "_scoped_sudoers_allows_systemd_run", return_value=False),
                patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_proc)) as mock_exec,
            ):
                events = asyncio.run(
                    _collect_async(
                        self.pm.stream_privileged(
                            ["apt-get", "dist-upgrade"],
                            session_key="sess-stream-scoped",
                            env={"DEBIAN_FRONTEND": "noninteractive"},
                            action="packages.upgrade",
                        )
                    )
                )
            self.assertEqual(events[-1], ("exit", 0))
            self.assertEqual(
                mock_exec.call_args.args,
                ("sudo", "-n", "--", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "dist-upgrade"),
            )

            # Reset mock side_effect and verify systemd-run IS used when explicitly permitted
            mock_proc.stdout.readline = AsyncMock(side_effect=[b"ok\n", b""])
            with (
                patch.object(self.pm, "_scoped_sudoers_allows_systemd_run", return_value=True),
                patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=mock_proc)) as mock_exec,
            ):
                events_allowed = asyncio.run(
                    _collect_async(
                        self.pm.stream_privileged(
                            ["apt-get", "dist-upgrade"],
                            session_key="sess-stream-scoped",
                            env={"DEBIAN_FRONTEND": "noninteractive"},
                            action="packages.upgrade",
                        )
                    )
                )
            self.assertEqual(events_allowed[-1], ("exit", 0))
            self.assertEqual(mock_exec.call_args.args[:4], ("sudo", "-n", "--", "systemd-run"))


class HardenedPackageDockerAndAuditEndpointTests(unittest.TestCase):
    """Tests for PackageManager streaming/Python upgrade on 0555 REPO_DIR, Docker install, backups EROFS, and API guards."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_hardened_ops.sqlite3"
        self.db_patcher = patch.object(main, "RAID_STATE_DB", self.db_path)
        self.db_patcher.start()
        main.init_db()
        main.create_user("adminuser", "DashPass!123", email="admin@example.com")
        self.session_token = main.create_session(
            "adminuser", auth_source="system", linux_username="sysadmin"
        )
        self.auth_cookies = {"session_token": self.session_token}
        self.pm = main.PackageManager()
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()

    def tearDown(self):
        with main.privilege_manager._lock:
            main.privilege_manager._sessions.clear()
            main.privilege_manager._expired_sessions.clear()
        self.db_patcher.stop()
        self.temp_dir.cleanup()

    def test_apt_run_upgrade_stream_routes_through_stream_privileged(self):
        async def fake_stream(cmd, **kwargs):
            self.assertEqual(kwargs.get("action"), "packages.upgrade")
            self.assertEqual(kwargs.get("env"), {"DEBIAN_FRONTEND": "noninteractive"})
            yield ("line", "Unpacking curl...\n")
            yield ("exit", 0)

        with (
            patch.object(self.pm, "is_supported", return_value=True),
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(main.privilege_manager, "stream_privileged", side_effect=fake_stream),
        ):
            chunks = asyncio.run(
                _collect_async(self.pm.run_upgrade_stream(packages=["curl"], dry_run=False, session_key="sess-1"))
            )
        joined = "".join(chunks)
        self.assertIn("Unpacking curl...", joined)
        self.assertIn("[SUCCESS] Package installation completed successfully.", joined)

    def test_python_upgrade_and_stream_on_readonly_0555_repo_with_privileged_rollback_and_restart(self):
        ro_repo = Path(self.temp_dir.name) / "ro-vigil"
        ro_repo.mkdir(parents=True)
        lock_file = ro_repo / "uv.lock"
        orig_lock = ("# original lock\n" + ("package-entry = 'v1'\n" * 9000)).encode("utf-8")
        lock_file.write_bytes(orig_lock)
        os.chmod(lock_file, 0o444)
        os.chmod(ro_repo, 0o555)

        priv_calls = []

        def fake_run_privileged(cmd, **kwargs):
            priv_calls.append((cmd, kwargs))
            # Simulate root executing the command by temporarily restoring write permissions
            if cmd[:2] == [sys.executable, "-c"]:
                os.chmod(ro_repo, 0o755)
                os.chmod(lock_file, 0o644)
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                finally:
                    os.chmod(lock_file, 0o444)
                    os.chmod(ro_repo, 0o555)
                return proc
            if cmd[:2] == ["uv", "lock"] or cmd == ["uv", "sync"]:
                os.chmod(ro_repo, 0o755)
                os.chmod(lock_file, 0o644)
                try:
                    lock_file.write_bytes(b"# mutated lock")
                finally:
                    os.chmod(lock_file, 0o444)
                    os.chmod(ro_repo, 0o555)
            return _completed(0, stdout="ok")

        try:
            # 1. Sync upgrade_python_packages(): smoke failure triggers chunked privileged rollback without PermissionError
            with (
                patch.object(main, "REPO_DIR", ro_repo),
                patch.object(main, "_resolve_uv_binary", return_value="uv"),
                patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
                patch.object(main.privilege_manager, "is_root", return_value=False),
                patch.object(main.privilege_manager, "run_privileged", side_effect=fake_run_privileged),
                patch.object(self.pm, "run_python_smoke_test", return_value={"passed": False, "error": "boom", "output": "", "returncode": 1}),
            ):
                res = self.pm.upgrade_python_packages(packages=["fastapi"], dry_run=False, restart_service=False, session_key="sess-py")
            self.assertFalse(res["success"])
            self.assertTrue(res["rolled_back"])
            self.assertEqual(lock_file.read_bytes(), orig_lock)
            self.assertTrue(any(c[0][:3] == ["chmod", "-R", "a+rX"] for c in priv_calls))
            self.assertTrue(any(c[0][:2] == ["uv", "sync"] and "--frozen" in c[0] for c in priv_calls))
            self.assertTrue(
                all(
                    c[1].get("cwd") == str(ro_repo)
                    and c[1].get("env") == {"UV_PYTHON_INSTALL_DIR": str(ro_repo / ".uv-python")}
                    for c in priv_calls
                    if c[0][0] == "uv"
                )
            )

            # 2. Streaming upgrade_python_packages_stream(): success + systemd-run --no-block --collect restart
            priv_calls.clear()
            stream_calls = []

            async def fake_stream_priv(cmd, **kwargs):
                stream_calls.append((cmd, kwargs))
                yield ("line", f"ran {' '.join(cmd)}\n")
                yield ("exit", 0)

            smoke_proc = MagicMock()
            smoke_proc.stdout.readline = AsyncMock(side_effect=[b"Smoke PASS\n", b""])
            smoke_proc.wait = AsyncMock(return_value=0)

            with (
                patch.object(main, "REPO_DIR", ro_repo),
                patch.object(main, "_resolve_uv_binary", return_value="uv"),
                patch.object(main.shutil, "which", return_value="/usr/bin/systemd-run"),
                patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
                patch.object(main.privilege_manager, "is_root", return_value=False),
                patch.object(main.privilege_manager, "stream_privileged", side_effect=fake_stream_priv),
                patch.object(main.privilege_manager, "run_privileged", side_effect=fake_run_privileged),
                patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=smoke_proc)),
            ):
                out_chunks = asyncio.run(
                    _collect_async(
                        self.pm.upgrade_python_packages_stream(
                            packages=["fastapi"],
                            dry_run=False,
                            restart_service=True,
                            session_key="sess-py",
                        )
                    )
                )
            joined_out = "".join(out_chunks)
            self.assertIn("[SUCCESS] Smoke test passed!", joined_out)
            self.assertIn("[SUCCESS] Service restart triggered successfully.", joined_out)
            self.assertEqual(len(stream_calls), 2)
            self.assertEqual(stream_calls[0][1].get("cwd"), str(ro_repo))
            self.assertEqual(
                stream_calls[0][1].get("env"),
                {"UV_PYTHON_INSTALL_DIR": str(ro_repo / ".uv-python")},
            )
            restart_cmds = [c[0] for c in priv_calls if c[0][0] == "systemd-run"]
            self.assertEqual(len(restart_cmds), 1)
            self.assertIn("--no-block", restart_cmds[0])
            self.assertIn("--collect", restart_cmds[0])
            self.assertIn("systemctl restart vigil.service", restart_cmds[0][-1])

            # 3. Streaming upgrade_python_packages_stream(): PrivilegeRequiredError mid-stream rolls back & re-raises
            async def fake_stream_auth_fail(cmd, **kwargs):
                if cmd[:2] == ["uv", "lock"]:
                    os.chmod(ro_repo, 0o755)
                    os.chmod(lock_file, 0o644)
                    try:
                        lock_file.write_bytes(b"# dirty before sync fail")
                    finally:
                        os.chmod(lock_file, 0o444)
                        os.chmod(ro_repo, 0o555)
                    yield ("line", "locked\n")
                    yield ("exit", 0)
                    return
                raise main.PrivilegeRequiredError("expired mid-stream", action="packages.python.upgrade")

            with (
                patch.object(main, "REPO_DIR", ro_repo),
                patch.object(main, "_resolve_uv_binary", return_value="uv"),
                patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
                patch.object(main.privilege_manager, "is_root", return_value=False),
                patch.object(main.privilege_manager, "stream_privileged", side_effect=fake_stream_auth_fail),
                patch.object(main.privilege_manager, "run_privileged", side_effect=fake_run_privileged),
            ):
                with self.assertRaises(main.PrivilegeRequiredError):
                    asyncio.run(
                        _collect_async(
                            self.pm.upgrade_python_packages_stream(
                                packages=["fastapi"],
                                dry_run=False,
                                session_key="sess-py",
                            )
                        )
                    )
            self.assertEqual(lock_file.read_bytes(), orig_lock)
        finally:
            os.chmod(ro_repo, 0o755)
            if lock_file.exists():
                os.chmod(lock_file, 0o644)

    def test_restore_uv_lock_snapshot_multi_chunk_on_readonly_0555_repo(self):
        ro_repo = Path(self.temp_dir.name) / "ro-vigil-large"
        ro_repo.mkdir(parents=True)
        lock_file = ro_repo / "uv.lock"
        # Incompressible deterministic payload so zlib+base64 exceeds 48,000 bytes (multi-chunk branch)
        incompressible_lock = random.Random(42).randbytes(60000)
        compressed_b64_len = len(base64.b64encode(zlib.compress(incompressible_lock, level=9)))
        self.assertGreater(compressed_b64_len, 48000)
        lock_file.write_bytes(b"# corrupted")
        os.chmod(lock_file, 0o444)
        os.chmod(ro_repo, 0o555)

        chunk_calls = []

        def fake_run_privileged(cmd, **kwargs):
            chunk_calls.append(cmd)
            os.chmod(ro_repo, 0o755)
            os.chmod(lock_file, 0o644)
            try:
                return subprocess.run(cmd, capture_output=True, text=True, check=False)
            finally:
                os.chmod(lock_file, 0o444)
                os.chmod(ro_repo, 0o555)

        try:
            with patch.object(main.privilege_manager, "run_privileged", side_effect=fake_run_privileged):
                self.pm._restore_uv_lock_snapshot(
                    lock_file,
                    incompressible_lock,
                    session_key="sess-large",
                    use_priv=True,
                )
            # Expect >= 2 chunk writes + 1 finalize call
            self.assertGreaterEqual(len(chunk_calls), 3)
            self.assertEqual(lock_file.read_bytes(), incompressible_lock)
            self.assertFalse(lock_file.with_name(f".{lock_file.name}.rollback.tmp").exists())
        finally:
            os.chmod(ro_repo, 0o755)
            if lock_file.exists():
                os.chmod(lock_file, 0o644)

    def test_streaming_endpoints_enforce_privilege_before_streaming_response(self):
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(1, stderr="sudo: a password is required\n")),
        ):
            for path, body, expected_action in (
                ("/api/packages/upgrade?stream=true", {"packages": ["curl"], "dry_run": False}, "packages.upgrade"),
                ("/api/packages/upgrade/stream", {"packages": ["curl"], "dry_run": False}, "packages.upgrade"),
                ("/api/packages/python/upgrade?stream=true", {"packages": ["fastapi"], "dry_run": False}, "packages.python.upgrade"),
                ("/api/packages/python/upgrade/stream", {"packages": ["fastapi"], "dry_run": False}, "packages.python.upgrade"),
            ):
                resp = asgi_post(api.app, path, cookies=self.auth_cookies, json_body=body)
                self.assertEqual(resp.status_code, 403, msg=f"{path}: {resp.text}")
                self.assertEqual(resp.json()["code"], "PRIVILEGE_REQUIRED")
                self.assertEqual(resp.json()["action"], expected_action)

    def test_docker_install_uses_systemd_run_no_block_collect(self):
        dm = main.DockerManager()
        with (
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(
                main.shutil,
                "which",
                side_effect=lambda c: "/usr/bin/systemd-run" if c == "systemd-run" else None,
            ),
            patch.object(main.privilege_manager, "run_privileged", return_value=_completed(0)) as mock_priv,
        ):
            res = dm.install_docker(session_key="sess-doc")
        self.assertEqual(res["status"], "installing")
        cmd = mock_priv.call_args.args[0]
        self.assertEqual(cmd[0], "systemd-run")
        self.assertIn("--no-block", cmd)
        self.assertIn("--collect", cmd)
        self.assertIn("mktemp", cmd[-1])
        self.assertEqual(mock_priv.call_args.kwargs.get("action"), "docker.install")

    def test_restore_backup_archive_handles_erofs_and_ssh_ban_uses_privileged_fail2ban(self):
        backups_dir = Path(self.temp_dir.name) / "backups"
        backups_dir.mkdir(parents=True)
        main.update_app_settings({"backup_dir": str(backups_dir)})
        archive_name = "erofs_test.tar.gz"
        archive_path = backups_dir / archive_name
        sample_file = Path(self.temp_dir.name) / "cfg.txt"
        sample_file.write_text("data", encoding="utf-8")
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(sample_file, arcname="cfg.txt")

        restore_dest = Path(self.temp_dir.name) / "etc_ro_target"
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "INSERT INTO backup_archives (filename, target_type, target_name, source_path, size_bytes, sha256, created_at) "
                "VALUES (?, 'directory', 'cfg', ?, ?, 'deadbeef', ?)",
                (archive_name, str(restore_dest / "cfg.txt"), archive_path.stat().st_size, 1.0),
            )
            conn.commit()
        finally:
            conn.close()

        erofs_err = OSError(errno.EROFS, "Read-only file system")
        orig_mkdir = Path.mkdir

        def selective_mkdir(path_self, *args, **kwargs):
            if path_self == restore_dest:
                raise erofs_err
            return orig_mkdir(path_self, *args, **kwargs)

        with (
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(main, "_validate_safe_host_directory", return_value=restore_dest),
            patch.object(Path, "mkdir", autospec=True, side_effect=selective_mkdir),
            patch.object(tarfile.TarFile, "extract", side_effect=erofs_err),
            patch.object(main, "_run_host_privileged_cmd", return_value=_completed(0)) as mock_priv_cmd,
        ):
            res = main.restore_backup_archive(
                archive_name,
                destination_path=str(restore_dest),
                session_key="sess-bk",
            )
        self.assertEqual(res["restored_files"], 1)
        cmds_run = [c.args[0] for c in mock_priv_cmd.call_args_list]
        self.assertIn(["mkdir", "-p", str(restore_dest)], cmds_run)
        self.assertTrue(any(c[0] == "tar" and "-xzf" in c for c in cmds_run))

        # Verify ssh.ban runs fail2ban-client status via _run_host_privileged_cmd when session_key is active
        with (
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(main, "_run_ufw_command", return_value=(True, "Rule added")),
            patch.object(main.shutil, "which", side_effect=lambda c: "/usr/bin/fail2ban-client" if c == "fail2ban-client" else None),
            patch.object(main, "_run_host_privileged_cmd", return_value=_completed(0)) as mock_f2b_priv,
            patch.object(main, "get_ssh_security_telemetry", return_value={}),
            patch.object(main, "get_ufw_firewall_status", return_value={}),
        ):
            main.manage_ssh_ip_ban("ban", "203.0.113.77", session_key="sess-ban")
        f2b_cmds = [c.args[0] for c in mock_f2b_priv.call_args_list]
        self.assertIn(["fail2ban-client", "status", "sshd"], f2b_cmds)
        self.assertIn(["fail2ban-client", "set", "sshd", "banip", "203.0.113.77"], f2b_cmds)

        # Verify DEPENDENCY_INSTALL_SPECS['docker'] runs both steps through _run_host_privileged_cmd
        # so both execute in host /tmp (via systemd-run) rather than vigil's PrivateTmp
        with (
            patch.object(main, "_run_host_privileged_cmd", return_value=_completed(0)) as mock_dep_priv,
            patch.object(main.docker_manager, "invalidate_cache"),
        ):
            dep_res = main.install_system_dependency("docker", session_key="sess-dep")
        self.assertTrue(dep_res["success"])
        self.assertEqual(mock_dep_priv.call_count, 2)
        self.assertEqual(
            [c.args[0] for c in mock_dep_priv.call_args_list],
            main.DEPENDENCY_INSTALL_SPECS["docker"]["commands"],
        )


if __name__ == "__main__":
    unittest.main()
