import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_post


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class HardenedSelfUpdateTests(unittest.TestCase):
    """Tests for v1.7.1 UI update detection and non-root ProtectSystem=strict self-update."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_self_update.sqlite3"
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

    def test_check_for_release_update_uses_github_api_when_git_fetch_succeeds_with_stale_tags(self):
        def fake_check_output(cmd, **_kwargs):
            if cmd[:3] == ["git", "fetch", "origin"]:
                return b""  # succeeds silently without fetching newer remote tag
            if cmd[:3] == ["git", "tag", "-l"]:
                return b"v1.7.0\n"
            raise AssertionError(f"Unexpected command: {cmd}")

        gh_payload = {
            "tag": "v1.7.1",
            "version": "1.7.1",
            "release_notes": "Hardened non-root self-update fix",
            "commit": "abc1234",
            "html_url": "https://github.com/tony-vs-code/vigil/releases/tag/v1.7.1",
        }
        with (
            patch.object(
                main,
                "get_current_version_info",
                return_value={"version": "1.7.0", "commit": "0001111"},
            ),
            patch.object(main, "check_output", side_effect=fake_check_output),
            patch.object(main, "_fetch_latest_github_release", return_value=gh_payload),
        ):
            res = main.check_for_release_update()

        self.assertTrue(res["update_available"])
        self.assertEqual(res["latest_version"], "1.7.1")
        self.assertEqual(res["update_source"], "github_api")
        self.assertEqual(
            res["release_url"],
            "https://github.com/tony-vs-code/vigil/releases/tag/v1.7.1",
        )
        self.assertIn("Hardened non-root self-update fix", res["release_notes"])

    def test_check_for_release_update_uses_github_api_on_readonly_0555_repo_dir(self):
        ro_repo = Path(self.temp_dir.name) / "ro-repo"
        ro_repo.mkdir(parents=True)
        os.chmod(ro_repo, 0o555)
        gh_payload = {
            "tag": "v1.7.2",
            "version": "1.7.2",
            "release_notes": "Release from GitHub API",
            "commit": "def5678",
            "html_url": "https://github.com/tony-vs-code/vigil/releases/tag/v1.7.2",
        }
        try:
            with (
                patch.object(main, "REPO_DIR", ro_repo),
                patch.object(
                    main,
                    "get_current_version_info",
                    return_value={"version": "1.7.0", "commit": "0001111"},
                ),
                patch.object(main, "_fetch_latest_github_release", return_value=gh_payload),
            ):
                res = main.check_for_release_update()
        finally:
            os.chmod(ro_repo, 0o755)

        self.assertTrue(res["update_available"])
        self.assertEqual(res["latest_version"], "1.7.2")
        self.assertEqual(res["update_source"], "github_api")

    def test_apply_release_update_requires_privilege_and_rejects_invalid_semver_tag(self):
        with (
            patch.object(main.privilege_manager, "is_root", return_value=False),
            patch.object(main.privilege_manager, "sudo_available", return_value=True),
            patch.object(main.privilege_manager, "has_scoped_sudoers", return_value=False),
            patch("subprocess.run", return_value=_completed(1, stderr="sudo: a password is required\n")),
        ):
            resp = asgi_post(api.app, "/api/update/apply", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(resp.json()["code"], "PRIVILEGE_REQUIRED")
            self.assertEqual(resp.json()["action"], "update.apply")

        # Malformed/injection version rejected with ValueError
        with (
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(
                main,
                "check_for_release_update",
                return_value={"latest_version": "1.7.1; rm -rf /", "latest_commit": "deadbeef"},
            ),
        ):
            with self.assertRaises(ValueError):
                main.apply_release_update(session_key="sess-valid")

    def test_apply_release_update_uses_systemd_run_for_git_install_and_records_audit(self):
        fake_repo = Path(self.temp_dir.name) / "vigil-repo"
        (fake_repo / ".git").mkdir(parents=True)

        with (
            patch.object(main, "REPO_DIR", fake_repo),
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(
                main,
                "check_for_release_update",
                return_value={"latest_version": "1.7.1", "latest_commit": "abc1234"},
            ),
            patch.object(
                main.shutil,
                "which",
                side_effect=lambda c: "/usr/bin/systemd-run" if c == "systemd-run" else None,
            ),
            patch.object(main.privilege_manager, "run_privileged", return_value=_completed(0)) as mock_run_priv,
        ):
            res = main.apply_release_update(session_key="sess-elev")

        self.assertEqual(res["status"], "updating")
        self.assertEqual(res["target_version"], "1.7.1")
        self.assertEqual(res["install_mode"], "git")
        self.assertEqual(res["runner"], "systemd-run")

        called_cmd = mock_run_priv.call_args.args[0]
        self.assertEqual(called_cmd[0], "systemd-run")
        self.assertIn("--unit", called_cmd)
        self.assertEqual(called_cmd[-3:-1], ["/bin/bash", "-c"])
        script = called_cmd[-1]
        self.assertIn("fetch origin --tags --force", script)
        self.assertIn('checkout -f "$TARGET_TAG"', script)
        self.assertIn('UV_PYTHON_INSTALL_DIR="$REPO_DIR/.uv-python"', script)
        self.assertIn('chmod -R a+rX "$REPO_DIR"', script)
        self.assertIn("systemctl daemon-reload", script)
        self.assertIn("systemctl restart vigil.service", script)

        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT event_type, description FROM audit_logs WHERE event_type = 'system.update.apply'"
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertIn("v1.7.1", row[1])

    def test_apply_release_update_deb_install_with_systemd_run_and_direct_fallback(self):
        fake_repo_no_git = Path(self.temp_dir.name) / "vigil-deb"
        fake_repo_no_git.mkdir(parents=True)

        # Deb install with systemd-run available
        with (
            patch.object(main, "REPO_DIR", fake_repo_no_git),
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(
                main,
                "check_for_release_update",
                return_value={"latest_version": "1.7.1", "latest_commit": "abc1234"},
            ),
            patch.object(
                main.shutil,
                "which",
                side_effect=lambda c: "/usr/bin/systemd-run" if c == "systemd-run" else None,
            ),
            patch.object(main.privilege_manager, "run_privileged", return_value=_completed(0)) as mock_run_priv,
        ):
            res_systemd = main.apply_release_update(session_key="sess-elev")

        self.assertEqual(res_systemd["status"], "updating")
        self.assertEqual(res_systemd["install_mode"], "deb")
        self.assertEqual(res_systemd["runner"], "systemd-run")
        called_systemd = mock_run_priv.call_args.args[0]
        self.assertEqual(called_systemd[0], "systemd-run")
        self.assertIn("vigil_1.7.1_all.deb", called_systemd[-1])
        self.assertIn("dpkg -i", called_systemd[-1])

        # Fallback when systemd-run is absent
        with (
            patch.object(main, "REPO_DIR", fake_repo_no_git),
            patch.object(main.privilege_manager, "ensure_privileged", return_value=None),
            patch.object(
                main,
                "check_for_release_update",
                return_value={"latest_version": "1.7.1", "latest_commit": "abc1234"},
            ),
            patch.object(main.shutil, "which", return_value=None),
            patch.object(main.privilege_manager, "run_privileged", return_value=_completed(0)) as mock_run_direct,
        ):
            res_direct = main.apply_release_update(session_key="sess-elev")

        self.assertEqual(res_direct["status"], "updating")
        self.assertEqual(res_direct["install_mode"], "deb")
        self.assertEqual(res_direct["runner"], "direct")
        called_direct = mock_run_direct.call_args.args[0]
        self.assertEqual(called_direct[:2], ["/bin/bash", "-c"])
        self.assertIn("vigil_1.7.1_all.deb", called_direct[2])
        self.assertIn("dpkg -i", called_direct[2])
        self.assertIn("systemctl restart vigil.service", called_direct[2])


if __name__ == "__main__":
    unittest.main()
