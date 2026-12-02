import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent


class _SysrootHarness:
    """Isolated temporary sysroot and PATH command shim harness for install/upgrade tests."""

    def __init__(self, initial_groups: tuple[str, ...] = ("systemd-journal", "adm")) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.sysroot = self.root / "sysroot"
        self.shim_bin = self.root / "shims"
        self.state_dir = self.root / "state"

        self.sysroot.mkdir(parents=True, exist_ok=True)
        self.shim_bin.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

        (self.sysroot / "etc").mkdir(parents=True, exist_ok=True)
        (self.sysroot / "etc" / "os-release").write_text(
            'ID=debian\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
            encoding="utf-8",
        )

        self.groups_file = self.state_dir / "groups.txt"
        self.users_file = self.state_dir / "users.txt"
        self.log_file = self.state_dir / "commands.jsonl"
        self.pip_flag_file = self.state_dir / "pip_bootstrapped.txt"

        self.groups_file.write_text("\n".join(initial_groups) + ("\n" if initial_groups else ""), encoding="utf-8")
        self.users_file.write_text("", encoding="utf-8")
        self.log_file.write_text("", encoding="utf-8")

        self._install_shims()

    def cleanup(self) -> None:
        self.temp_dir.cleanup()

    def _write_exec(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def _install_shims(self) -> None:
        py = sys.executable
        common_hdr = f"""#!{py}
import json
import os
import sys
from pathlib import Path

STATE_DIR = Path({str(self.state_dir)!r})
GROUPS_FILE = STATE_DIR / "groups.txt"
USERS_FILE = STATE_DIR / "users.txt"
LOG_FILE = STATE_DIR / "commands.jsonl"
PIP_FLAG = STATE_DIR / "pip_bootstrapped.txt"

def log_cmd(tool, argv):
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({{"tool": tool, "argv": argv, "exe": sys.argv[0]}}) + "\\n")
"""

        self._write_exec(
            self.shim_bin / "getent",
            common_hdr
            + """
log_cmd("getent", sys.argv[1:])
if len(sys.argv) >= 3 and sys.argv[1] == "group":
    target = sys.argv[2]
    groups = {g.strip() for g in GROUPS_FILE.read_text(encoding="utf-8").splitlines() if g.strip()}
    sys.exit(0 if target in groups else 2)
sys.exit(2)
""",
        )

        for grp_tool in ("addgroup", "groupadd"):
            self._write_exec(
                self.shim_bin / grp_tool,
                common_hdr
                + f"""
log_cmd({grp_tool!r}, sys.argv[1:])
name = sys.argv[-1]
groups = [g.strip() for g in GROUPS_FILE.read_text(encoding="utf-8").splitlines() if g.strip()]
if name not in groups:
    groups.append(name)
    GROUPS_FILE.write_text("\\n".join(groups) + "\\n", encoding="utf-8")
sys.exit(0)
""",
            )

        for usr_tool in ("adduser", "useradd"):
            self._write_exec(
                self.shim_bin / usr_tool,
                common_hdr
                + f"""
log_cmd({usr_tool!r}, sys.argv[1:])
name = sys.argv[-1]
users = [u.strip() for u in USERS_FILE.read_text(encoding="utf-8").splitlines() if u.strip()]
if name not in users:
    users.append(name)
    USERS_FILE.write_text("\\n".join(users) + "\\n", encoding="utf-8")
sys.exit(0)
""",
            )

        self._write_exec(
            self.shim_bin / "id",
            common_hdr
            + """
log_cmd("id", sys.argv[1:])
if len(sys.argv) >= 3 and sys.argv[1] == "-u":
    target = sys.argv[2]
    users = {u.strip() for u in USERS_FILE.read_text(encoding="utf-8").splitlines() if u.strip()}
    if target in users:
        print("999")
        sys.exit(0)
    sys.exit(1)
sys.exit(0)
""",
        )

        for simple_tool in ("usermod", "chown", "chgrp", "git"):
            self._write_exec(
                self.shim_bin / simple_tool,
                common_hdr
                + f"""
log_cmd({simple_tool!r}, sys.argv[1:])
sys.exit(0)
""",
            )

        self._write_exec(
            self.shim_bin / "systemctl",
            common_hdr
            + """
log_cmd("systemctl", sys.argv[1:])
if len(sys.argv) >= 2 and sys.argv[1] in ("is-active", "is-enabled"):
    sys.exit(1)
sys.exit(0)
""",
        )

        self._write_exec(
            self.shim_bin / "hostname",
            common_hdr
            + """
log_cmd("hostname", sys.argv[1:])
print("127.0.0.1")
sys.exit(0)
""",
        )

        self._write_exec(
            self.shim_bin / "python3",
            common_hdr
            + f"""
args = sys.argv[1:]
if len(args) >= 3 and args[0] == "-m" and args[1] == "venv":
    log_cmd("python3", args)
    venv_dir = Path(args[2])
    (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
    py_target = venv_dir / "bin" / "python"
    shutil.copy2({str(self.shim_bin / "fake_venv_python")!r}, py_target) if Path({str(self.shim_bin / "fake_venv_python")!r}).exists() else None
    sys.exit(0)
os.execv({py!r}, [{py!r}] + args)
""",
        )

        # Fake venv python binary: simulates `uv venv` (no pip until `ensurepip` runs)
        self._write_exec(
            self.shim_bin / "fake_venv_python",
            common_hdr
            + f"""
args = sys.argv[1:]
log_cmd("venv_python", args)
if len(args) >= 2 and args[0] == "-m" and args[1] == "pip":
    if not PIP_FLAG.exists():
        sys.stderr.write(sys.argv[0] + ": No module named pip\\n")
        sys.exit(1)
    if len(args) >= 3 and args[2] == "--version":
        print("pip 24.0 from fake venv")
    sys.exit(0)
if len(args) >= 2 and args[0] == "-m" and args[1] == "ensurepip":
    PIP_FLAG.write_text("1", encoding="utf-8")
    print("Successfully installed pip")
    sys.exit(0)
os.execv({py!r}, [{py!r}] + args)
""",
        )

    def make_uv_shim(self, target_path: Path) -> None:
        py = sys.executable
        self._write_exec(
            target_path,
            f"""#!{py}
import json
import os
import shutil
import sys
from pathlib import Path

LOG_FILE = Path({str(self.state_dir / "commands.jsonl")!r})
FAKE_VENV_PY = Path({str(self.shim_bin / "fake_venv_python")!r})

def log_cmd(argv):
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({{
            "tool": "uv",
            "argv": argv,
            "exe": sys.argv[0],
            "uv_python_install_dir": os.environ.get("UV_PYTHON_INSTALL_DIR", ""),
        }}) + "\\n")

args = sys.argv[1:]
log_cmd(args)
if args and args[0] == "--version":
    print("uv 0.5.0 (test)")
    sys.exit(0)
if args and args[0] == "venv":
    venv_dir = Path(args[-1])
    (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
    py_dst = venv_dir / "bin" / "python"
    if py_dst.is_symlink() or py_dst.exists():
        py_dst.unlink()
    shutil.copy2(FAKE_VENV_PY, py_dst)
    py_dst.chmod(0o755)
    sys.exit(0)
if len(args) >= 2 and args[0] == "pip" and args[1] == "install":
    sys.exit(0)
sys.exit(0)
""",
        )

    def make_fake_venv(self, venv_dir: Path, has_pip: bool = False) -> Path:
        (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
        py_exec = venv_dir / "bin" / "python"
        shutil.copy2(self.shim_bin / "fake_venv_python", py_exec)
        py_exec.chmod(0o755)
        if has_pip:
            self.pip_flag_file.write_text("1", encoding="utf-8")
        return py_exec

    def stage_repo_in_sysroot(self, rel_dir: str = "opt/vigil") -> Path:
        dest = self.sysroot / rel_dir
        dest.mkdir(parents=True, exist_ok=True)
        for fname in ("install.sh", "pyproject.toml", "main.py", "api.py"):
            shutil.copy2(REPO_ROOT / fname, dest / fname)
        (dest / "systemd").mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / "systemd" / "vigil.service", dest / "systemd" / "vigil.service")
        return dest

    def read_logs(self) -> list[dict]:
        entries = []
        for line in self.log_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
        return entries

    def build_env(self) -> dict[str, str]:
        return {
            "HOME": str(self.root / "home"),
            "PATH": f"{self.shim_bin}:/usr/bin:/bin",
            "VIGIL_SYSROOT": str(self.sysroot),
            "VIGIL_SKIP_ROOT_CHECK": "1",
            "VIGIL_SKIP_SYS_PKGS": "1",
        }


class EndToEndInstallAndUpgradeTests(unittest.TestCase):
    """End-to-end execution tests for install.sh, vigil update, postinst, and .deb artifacts."""

    def test_1_fresh_install_sh_end_to_end_sysroot(self):
        # Only systemd-journal and adm exist (docker group intentionally absent)
        h = _SysrootHarness(initial_groups=("systemd-journal", "adm"))
        try:
            h.make_uv_shim(h.shim_bin / "uv")
            repo_dir = h.stage_repo_in_sysroot("opt/vigil")

            proc = subprocess.run(
                ["bash", str(repo_dir / "install.sh"), "--in-place"],
                cwd=str(repo_dir),
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"install.sh failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

            logs = h.read_logs()
            tools = [e["tool"] for e in logs]
            self.assertTrue(any(t in ("addgroup", "groupadd") for t in tools))
            self.assertTrue(any(t in ("adduser", "useradd") for t in tools))

            # usermod added existing groups (systemd-journal, adm) and did NOT add missing docker group
            usermod_groups = [e["argv"][1] for e in logs if e["tool"] == "usermod" and len(e["argv"]) >= 2]
            self.assertIn("systemd-journal", usermod_groups)
            self.assertIn("adm", usermod_groups)
            self.assertNotIn("docker", usermod_groups)

            # /etc/vigil/vigil.env created with 0640
            env_file = h.sysroot / "etc" / "vigil" / "vigil.env"
            self.assertTrue(env_file.is_file())
            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o640)

            # Hardened systemd unit generated with only existing SupplementaryGroups
            unit_file = h.sysroot / "etc" / "systemd" / "system" / "vigil.service"
            self.assertTrue(unit_file.is_file())
            unit_text = unit_file.read_text(encoding="utf-8")
            self.assertIn("User=vigil", unit_text)
            self.assertIn("Group=vigil", unit_text)
            self.assertIn("ProtectSystem=strict", unit_text)
            self.assertIn("SupplementaryGroups=systemd-journal adm", unit_text)
            self.assertNotIn("docker", unit_text)

            # /usr/local/bin/vigil installed and executable
            cli_bin = h.sysroot / "usr" / "local" / "bin" / "vigil"
            self.assertTrue(cli_bin.is_file())
            self.assertTrue(os.access(cli_bin, os.X_OK))

            # systemctl daemon-reload ran before systemctl enable --now vigil.service
            systemctl_cmds = [e["argv"] for e in logs if e["tool"] == "systemctl"]
            reload_idx = next(i for i, a in enumerate(systemctl_cmds) if a == ["daemon-reload"])
            enable_idx = next(i for i, a in enumerate(systemctl_cmds) if a == ["enable", "--now", "vigil.service"])
            self.assertLess(reload_idx, enable_idx)

            # uv venv used --python-preference only-system, explicit system python, and UV_PYTHON_INSTALL_DIR outside /root
            uv_venv_calls = [e for e in logs if e["tool"] == "uv" and e["argv"] and e["argv"][0] == "venv"]
            self.assertEqual(len(uv_venv_calls), 1)
            venv_argv = uv_venv_calls[0]["argv"]
            self.assertIn("--python-preference", venv_argv)
            pref_idx = venv_argv.index("--python-preference")
            self.assertEqual(venv_argv[pref_idx + 1], "only-system")
            self.assertIn("--python", venv_argv)
            py_idx = venv_argv.index("--python")
            self.assertFalse(venv_argv[py_idx + 1].startswith("/root/"))
            uv_py_dir = uv_venv_calls[0]["uv_python_install_dir"]
            self.assertTrue(uv_py_dir.endswith("/.uv-python"))
            self.assertFalse(uv_py_dir.startswith("/root/"))

            # .venv and python executable are accessible to non-root vigil (a+rX)
            venv_dir = repo_dir / ".venv"
            venv_py = venv_dir / "bin" / "python"
            self.assertTrue(stat.S_IMODE(venv_dir.stat().st_mode) & stat.S_IROTH)
            self.assertTrue(stat.S_IMODE(venv_dir.stat().st_mode) & stat.S_IXOTH)
            self.assertTrue(stat.S_IMODE(venv_py.stat().st_mode) & stat.S_IROTH)
            self.assertTrue(stat.S_IMODE(venv_py.stat().st_mode) & stat.S_IXOTH)
        finally:
            h.cleanup()

    def test_2_legacy_root_to_nonroot_upgrade_via_vigil_update_media01_scenario(self):
        h = _SysrootHarness(initial_groups=("docker", "systemd-journal", "adm"))
        try:
            # Place uv ONLY in $SYSROOT/root/.local/bin (NOT in caller PATH, simulating sudo secure_path)
            uv_path = h.sysroot / "root" / ".local" / "bin" / "uv"
            h.make_uv_shim(uv_path)

            # Stage repo and install CLI helper (simulating initial v1.5.1 CLI + legacy root DB)
            repo_dir = h.stage_repo_in_sysroot("opt/vigil")
            h.make_fake_venv(repo_dir / ".venv", has_pip=False)

            # First install CLI helper cleanly using a temp install run or extract /usr/local/bin/vigil
            # Run install.sh with temporary uv in shim_bin removed right after, OR let install.sh find root/.local/bin/uv
            proc_init = subprocess.run(
                ["bash", str(repo_dir / "install.sh"), "--in-place"],
                cwd=str(repo_dir),
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_init.returncode, 0, proc_init.stderr)

            # Reset state to pre-upgrade legacy host state:
            # - Remove vigil user & group
            # - Pre-seed real SQLite DB at /var/lib/raidcheck/raid_monitor.sqlite3 with real rows
            # - Remove /var/lib/vigil/raidcheck.sqlite3
            # - Clear command logs
            h.groups_file.write_text("docker\nsystemd-journal\nadm\n", encoding="utf-8")
            h.users_file.write_text("", encoding="utf-8")
            h.log_file.write_text("", encoding="utf-8")
            legacy_db = h.sysroot / "var" / "lib" / "raidcheck" / "raid_monitor.sqlite3"
            new_db = h.sysroot / "var" / "lib" / "vigil" / "raidcheck.sqlite3"
            if new_db.exists():
                new_db.unlink()
            conn = sqlite3.connect(str(legacy_db))
            conn.execute("CREATE TABLE users (username TEXT PRIMARY KEY, role TEXT)")
            conn.execute("INSERT INTO users VALUES ('anthony', 'admin')")
            conn.execute("CREATE TABLE container_registries (id TEXT PRIMARY KEY, name TEXT)")
            conn.execute("INSERT INTO container_registries VALUES ('reg1', 'GHCR')")
            conn.commit()
            conn.close()

            # Execute vigil update with clean caller PATH (uv is NOT in PATH)
            cli_bin = h.sysroot / "usr" / "local" / "bin" / "vigil"
            proc_upd = subprocess.run(
                [str(cli_bin), "update"],
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_upd.returncode,
                0,
                f"vigil update failed:\nSTDOUT:\n{proc_upd.stdout}\nSTDERR:\n{proc_upd.stderr}",
            )

            # Verify vigil user & group were created
            self.assertIn("vigil", h.users_file.read_text(encoding="utf-8"))
            self.assertIn("vigil", h.groups_file.read_text(encoding="utf-8"))

            # Verify legacy SQLite DB was migrated intact with exact rows preserved
            self.assertTrue(new_db.is_file())
            conn2 = sqlite3.connect(str(new_db))
            users = conn2.execute("SELECT username, role FROM users").fetchall()
            regs = conn2.execute("SELECT id, name FROM container_registries").fetchall()
            conn2.close()
            self.assertEqual(users, [("anthony", "admin")])
            self.assertEqual(regs, [("reg1", "GHCR")])

            logs = h.read_logs()
            # uv pip install ran using /root/.local/bin/uv (no 'No module named pip'!)
            uv_pip_calls = [
                e for e in logs
                if e["tool"] == "uv" and e["argv"][:2] == ["pip", "install"]
            ]
            self.assertEqual(len(uv_pip_calls), 1)
            self.assertEqual(Path(uv_pip_calls[0]["exe"]), uv_path)

            # chown -R vigil:vigil ran on state dirs
            chown_calls = [e for e in logs if e["tool"] == "chown" and "vigil:vigil" in e["argv"]]
            self.assertTrue(chown_calls)

            # systemctl daemon-reload ran before systemctl restart vigil.service
            sc_cmds = [e["argv"] for e in logs if e["tool"] == "systemctl"]
            reload_idx = next(i for i, a in enumerate(sc_cmds) if a == ["daemon-reload"])
            restart_idx = next(i for i, a in enumerate(sc_cmds) if a == ["restart", "vigil.service"])
            self.assertLess(reload_idx, restart_idx)
        finally:
            h.cleanup()

    def test_3_vigil_update_ensurepip_fallback_when_uv_absent(self):
        h = _SysrootHarness(initial_groups=("systemd-journal", "adm"))
        try:
            # Install CLI first with a temporary uv shim, then remove uv completely
            temp_uv = h.shim_bin / "uv"
            h.make_uv_shim(temp_uv)
            repo_dir = h.stage_repo_in_sysroot("opt/vigil")
            proc_init = subprocess.run(
                ["bash", str(repo_dir / "install.sh"), "--in-place"],
                cwd=str(repo_dir),
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_init.returncode, 0, proc_init.stderr)

            # Remove uv shim and ensure fake venv python has NO pip initially
            temp_uv.unlink()
            if h.pip_flag_file.exists():
                h.pip_flag_file.unlink()
            h.log_file.write_text("", encoding="utf-8")

            cli_bin = h.sysroot / "usr" / "local" / "bin" / "vigil"
            proc_upd = subprocess.run(
                [str(cli_bin), "update"],
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_upd.returncode,
                0,
                f"vigil update ensurepip fallback failed:\nSTDOUT:\n{proc_upd.stdout}\nSTDERR:\n{proc_upd.stderr}",
            )

            venv_py_calls = [e["argv"] for e in h.read_logs() if e["tool"] == "venv_python"]
            self.assertIn(["-m", "pip", "--version"], venv_py_calls)
            self.assertIn(["-m", "ensurepip", "--upgrade"], venv_py_calls)
            self.assertIn(["-m", "pip", "install", "-e", "."], venv_py_calls)
            ensure_idx = venv_py_calls.index(["-m", "ensurepip", "--upgrade"])
            install_idx = venv_py_calls.index(["-m", "pip", "install", "-e", "."])
            self.assertLess(ensure_idx, install_idx)
        finally:
            h.cleanup()

    def test_4_debian_postinst_configure_end_to_end_with_legacy_db_migration(self):
        h = _SysrootHarness(initial_groups=("docker", "systemd-journal", "adm"))
        try:
            # Pre-seed /opt/vigil/.venv, /etc/vigil/vigil.env, and legacy /var/lib/raidcheck/raid_monitor.sqlite3
            venv_dir = h.sysroot / "opt" / "vigil" / ".venv"
            h.make_fake_venv(venv_dir, has_pip=True)

            etc_vigil = h.sysroot / "etc" / "vigil"
            etc_vigil.mkdir(parents=True, exist_ok=True)
            env_file = etc_vigil / "vigil.env"
            env_file.write_text("PORT=8000\n", encoding="utf-8")
            env_file.chmod(0o600)

            legacy_dir = h.sysroot / "var" / "lib" / "raidcheck"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            legacy_db = legacy_dir / "raid_monitor.sqlite3"
            conn = sqlite3.connect(str(legacy_db))
            conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO app_settings VALUES ('raid_device', '/dev/md0')")
            conn.commit()
            conn.close()

            proc = subprocess.run(
                ["sh", str(REPO_ROOT / "packaging" / "debian" / "postinst"), "configure"],
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"postinst failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

            self.assertIn("vigil", h.users_file.read_text(encoding="utf-8"))
            self.assertIn("vigil", h.groups_file.read_text(encoding="utf-8"))

            new_db = h.sysroot / "var" / "lib" / "vigil" / "raidcheck.sqlite3"
            self.assertTrue(new_db.is_file())
            conn2 = sqlite3.connect(str(new_db))
            rows = conn2.execute("SELECT key, value FROM app_settings").fetchall()
            conn2.close()
            self.assertEqual(rows, [("raid_device", "/dev/md0")])

            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o640)

            logs = h.read_logs()
            self.assertTrue(any(e["tool"] == "chown" and "vigil:vigil" in e["argv"] for e in logs))
            sc_cmds = [e["argv"] for e in logs if e["tool"] == "systemctl"]
            reload_idx = sc_cmds.index(["daemon-reload"])
            enable_idx = sc_cmds.index(["enable", "vigil.service"])
            restart_idx = sc_cmds.index(["restart", "vigil.service"])
            self.assertLess(reload_idx, enable_idx)
            self.assertLess(enable_idx, restart_idx)
        finally:
            h.cleanup()

    def test_5_deb_package_contents_and_control_metadata_inspection(self):
        if not shutil.which("dpkg-deb"):
            self.skipTest("dpkg-deb not installed")

        dist_dir = REPO_ROOT / "dist"
        existed_before = dist_dir.exists()
        before_files = set(dist_dir.iterdir()) if existed_before else set()

        try:
            proc = subprocess.run(
                ["bash", str(REPO_ROOT / "scripts" / "build_deb.sh")],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"build_deb.sh failed: {proc.stderr}")
            deb_file = next(dist_dir.glob("vigil_*_all.deb"))

            contents = subprocess.run(
                ["dpkg-deb", "-c", str(deb_file)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for expected_path in (
                "./opt/vigil/main.py",
                "./opt/vigil/api.py",
                "./opt/vigil/static/index.html",
                "./lib/systemd/system/vigil.service",
                "./etc/vigil/vigil.sudoers.example",
            ):
                self.assertIn(expected_path, contents)

            info = subprocess.run(
                ["dpkg-deb", "-I", str(deb_file)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertIn("Package: vigil", info)

            with tempfile.TemporaryDirectory() as ctrl_tmp:
                subprocess.run(
                    ["dpkg-deb", "-e", str(deb_file), ctrl_tmp],
                    check=True,
                )
                for script in ("postinst", "prerm", "postrm"):
                    script_path = Path(ctrl_tmp) / script
                    self.assertTrue(script_path.is_file())
                    self.assertTrue(os.access(script_path, os.X_OK), f"{script} must be executable")
        finally:
            if not existed_before:
                shutil.rmtree(dist_dir, ignore_errors=True)
            else:
                for item in dist_dir.iterdir():
                    if item not in before_files:
                        item.unlink(missing_ok=True)

    def test_6_vigil_update_repairs_root_symlinked_uv_venv(self):
        h = _SysrootHarness(initial_groups=("docker", "systemd-journal", "adm"))
        try:
            uv_path = h.sysroot / "usr" / "local" / "bin" / "uv"
            h.make_uv_shim(uv_path)
            repo_dir = h.stage_repo_in_sysroot("opt/vigil")

            proc_init = subprocess.run(
                ["bash", str(repo_dir / "install.sh"), "--in-place"],
                cwd=str(repo_dir),
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_init.returncode, 0, proc_init.stderr)

            # Simulate broken media01 .venv/bin/python symlinked into /root/.local/share/uv/...
            venv_py = repo_dir / ".venv" / "bin" / "python"
            venv_py.unlink()
            venv_py.symlink_to("/root/.local/share/uv/python/cpython-3.11.9-linux-x86_64-gnu/bin/python3.11")
            # Also restrict .venv mode initially to simulate restrictive root umask
            (repo_dir / ".venv").chmod(0o700)
            h.log_file.write_text("", encoding="utf-8")

            cli_bin = h.sysroot / "usr" / "local" / "bin" / "vigil"
            proc_upd = subprocess.run(
                [str(cli_bin), "update"],
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_upd.returncode,
                0,
                f"vigil update failed to repair /root symlinked venv:\nSTDOUT:\n{proc_upd.stdout}\nSTDERR:\n{proc_upd.stderr}",
            )

            logs = h.read_logs()
            uv_venv_calls = [e for e in logs if e["tool"] == "uv" and e["argv"] and e["argv"][0] == "venv"]
            self.assertEqual(len(uv_venv_calls), 1)
            self.assertIn("--python-preference", uv_venv_calls[0]["argv"])
            self.assertIn("only-system", uv_venv_calls[0]["argv"])
            self.assertFalse(uv_venv_calls[0]["uv_python_install_dir"].startswith("/root/"))

            uv_pip_calls = [e for e in logs if e["tool"] == "uv" and e["argv"][:2] == ["pip", "install"]]
            self.assertEqual(len(uv_pip_calls), 1)

            # Repaired .venv/bin/python no longer points inside /root/ and is accessible (a+rX)
            self.assertFalse(venv_py.is_symlink())
            self.assertTrue(stat.S_IMODE((repo_dir / ".venv").stat().st_mode) & stat.S_IROTH)
            self.assertTrue(stat.S_IMODE((repo_dir / ".venv").stat().st_mode) & stat.S_IXOTH)
            self.assertTrue(stat.S_IMODE(venv_py.stat().st_mode) & stat.S_IXOTH)

            sc_cmds = [e["argv"] for e in logs if e["tool"] == "systemctl"]
            reload_idx = next(i for i, a in enumerate(sc_cmds) if a == ["daemon-reload"])
            restart_idx = next(i for i, a in enumerate(sc_cmds) if a == ["restart", "vigil.service"])
            self.assertLess(reload_idx, restart_idx)
        finally:
            h.cleanup()

    def test_7_ubuntu_2204_python310_provisions_uv_python311_and_repairs_home_symlink(self):
        h = _SysrootHarness(initial_groups=("systemd-journal", "adm"))
        try:
            h.make_uv_shim(h.shim_bin / "uv")
            # Override python3 shim to simulate Ubuntu 22.04 system Python 3.10
            py_exe = sys.executable
            h._write_exec(
                h.shim_bin / "python3",
                f"""#!{py_exe}
import os
import sys
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "-c" and "version_info.major" in args[1]:
    print("3.10")
    sys.exit(0)
os.execv({py_exe!r}, [{py_exe!r}] + args)
""",
            )
            repo_dir = h.stage_repo_in_sysroot("opt/vigil")

            proc_init = subprocess.run(
                ["bash", str(repo_dir / "install.sh"), "--in-place"],
                cwd=str(repo_dir),
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_init.returncode, 0, f"Ubuntu 22.04 install.sh failed:\n{proc_init.stderr}")

            logs = h.read_logs()
            uv_venv_calls = [e for e in logs if e["tool"] == "uv" and e["argv"] and e["argv"][0] == "venv"]
            self.assertEqual(len(uv_venv_calls), 1)
            self.assertEqual(
                uv_venv_calls[0]["argv"],
                ["venv", "--clear", "--python", "3.11", f"{repo_dir}/.venv"],
            )
            self.assertNotIn("--python-preference", uv_venv_calls[0]["argv"])
            self.assertEqual(uv_venv_calls[0]["uv_python_install_dir"], f"{repo_dir}/.uv-python")

            # Now simulate private /home/anthony/.local/share/uv/... symlink on vigil update
            venv_py = repo_dir / ".venv" / "bin" / "python"
            venv_py.unlink()
            venv_py.symlink_to("/home/anthony/.local/share/uv/python/cpython-3.11.9/bin/python3.11")
            h.log_file.write_text("", encoding="utf-8")

            cli_bin = h.sysroot / "usr" / "local" / "bin" / "vigil"
            proc_upd = subprocess.run(
                [str(cli_bin), "update"],
                env=h.build_env(),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_upd.returncode, 0, f"vigil update failed:\n{proc_upd.stderr}")

            upd_logs = h.read_logs()
            upd_venv_calls = [e for e in upd_logs if e["tool"] == "uv" and e["argv"] and e["argv"][0] == "venv"]
            self.assertEqual(len(upd_venv_calls), 1)
            self.assertEqual(
                upd_venv_calls[0]["argv"],
                ["venv", "--clear", "--python", "3.11", f"{repo_dir}/.venv"],
            )
            self.assertEqual(upd_venv_calls[0]["uv_python_install_dir"], f"{repo_dir}/.uv-python")
            self.assertFalse(venv_py.is_symlink())
        finally:
            h.cleanup()


if __name__ == "__main__":
    unittest.main()
