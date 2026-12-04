import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
TRUNK_RELEASE_SCRIPT = REPO_ROOT / "scripts" / "trunk_release.sh"
CHECK_CI_SCRIPT = REPO_ROOT / ".agents" / "skills" / "check-ci" / "scripts" / "check_ci.py"


def _load_check_ci_module():
    spec = importlib.util.spec_from_file_location("check_ci_mod", str(CHECK_CI_SCRIPT))
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Unable to load check_ci module from {CHECK_CI_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


def _init_sample_repo(
    base_dir: Path,
    *,
    version: str = "1.7.2",
    py_version: str | None = None,
    lock_version: str | None = None,
    with_release_notes: bool = True,
    with_changelog_entry: bool = True,
    with_check_ci: bool = False,
) -> tuple[Path, Path]:
    bare_origin = base_dir / "origin.git"
    bare_origin.mkdir(parents=True)
    _git(bare_origin, "init", "--bare", "-b", "main")

    work = base_dir / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.name", "CI Release Bot")
    _git(work, "config", "user.email", "ci-bot@example.com")
    _git(work, "remote", "add", "origin", str(bare_origin))

    pv = py_version if py_version is not None else version
    lv = lock_version if lock_version is not None else version

    (work / "pyproject.toml").write_text(
        f'[project]\nname = "systemalerts"\nversion = "{pv}"\n',
        encoding="utf-8",
    )
    (work / "uv.lock").write_text(
        f'version = 1\n\n[[package]]\nname = "systemalerts"\nversion = "{lv}"\n',
        encoding="utf-8",
    )
    if with_release_notes:
        (work / "RELEASE_NOTES.md").write_text(
            f"# Release v{version}\n\n- Improved reliability.\n",
            encoding="utf-8",
        )
    if with_changelog_entry:
        (work / "CHANGELOG.md").write_text(
            f"# Changelog\n\n## [{version}] - 2026-12-03\n- Trunk release improvements.\n",
            encoding="utf-8",
        )
    else:
        (work / "CHANGELOG.md").write_text(
            "# Changelog\n\n## [1.0.0] - 2026-01-01\n- Initial release.\n",
            encoding="utf-8",
        )

    scripts_dir = work / "scripts"
    scripts_dir.mkdir(parents=True)
    copied_script = scripts_dir / "trunk_release.sh"
    shutil.copy2(TRUNK_RELEASE_SCRIPT, copied_script)
    os.chmod(copied_script, 0o755)

    if with_check_ci:
        ci_dir = work / ".agents" / "skills" / "check-ci" / "scripts"
        ci_dir.mkdir(parents=True)
        ci_script = ci_dir / "check_ci.py"
        ci_script.write_text(
            "\n".join([
                "import os, pathlib, sys",
                "log = os.environ.get('FAKE_CI_LOG', '')",
                "if log:",
                "    with open(log, 'a', encoding='utf-8') as fh:",
                "        fh.write(' '.join(sys.argv[1:]) + '\\n')",
                "sys.exit(0)",
            ]),
            encoding="utf-8",
        )
        os.chmod(ci_script, 0o755)

    (work / ".gitignore").write_text(
        ".agents/\n.env\ndist/\n",
        encoding="utf-8",
    )
    (work / ".agents").mkdir(parents=True, exist_ok=True)
    (work / ".agents" / "config.md").write_text("local agent config\n", encoding="utf-8")

    _git(work, "add", "-A")
    _git(work, "commit", "-m", "chore: initial repo")
    _git(work, "push", "-u", "origin", "main")
    return work, bare_origin


class TrunkReleaseScriptTests(unittest.TestCase):
    """Tests for scripts/trunk_release.sh guards, dry-run, and shimmed E2E workflow."""

    def test_script_exists_executable_and_valid_bash_syntax(self):
        self.assertTrue(TRUNK_RELEASE_SCRIPT.is_file())
        self.assertTrue(os.access(TRUNK_RELEASE_SCRIPT, os.X_OK))
        res = subprocess.run(
            ["bash", "-n", str(TRUNK_RELEASE_SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)

        help_res = subprocess.run(
            [str(TRUNK_RELEASE_SCRIPT), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("--dry-run", help_res.stdout)

    def test_branch_and_semver_guards_reject_forbidden_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work, _ = _init_sample_repo(Path(tmp), version="1.7.2")
            script = str(work / "scripts" / "trunk_release.sh")

            for bad_branch in (
                "release/v1.7.2",
                "release/1.7.2",
                "main",
                "master",
                "feature/oops",
                "feat/bad;rm -rf /",
                "fix/$(whoami)",
            ):
                res = subprocess.run(
                    [script, bad_branch, "1.7.2", "Test release", "--dry-run"],
                    cwd=str(work),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(
                    res.returncode, 0, msg=f"Branch {bad_branch!r} should be rejected"
                )

            for bad_ver in ("v1.7.2", "1.7", "1.7.2-beta;id"):
                res = subprocess.run(
                    [script, "fix/test-guard", bad_ver, "Test release", "--dry-run"],
                    cwd=str(work),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(
                    res.returncode, 0, msg=f"Version {bad_ver!r} should be rejected"
                )

    def test_version_parity_and_curated_docs_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. pyproject.toml mismatch
            w1, _ = _init_sample_repo(base / "case1", version="1.7.2", py_version="1.7.1")
            r1 = subprocess.run(
                [str(w1 / "scripts" / "trunk_release.sh"), "feat/parity", "1.7.2", "Test", "--dry-run"],
                cwd=str(w1),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(r1.returncode, 0)
            self.assertIn("pyproject.toml", r1.stderr)

            # 2. uv.lock mismatch
            w2, _ = _init_sample_repo(base / "case2", version="1.7.2", lock_version="1.7.1")
            r2 = subprocess.run(
                [str(w2 / "scripts" / "trunk_release.sh"), "feat/parity", "1.7.2", "Test", "--dry-run"],
                cwd=str(w2),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(r2.returncode, 0)
            self.assertIn("uv.lock", r2.stderr)

            # 3. Missing RELEASE_NOTES.md
            w3, _ = _init_sample_repo(base / "case3", version="1.7.2", with_release_notes=False)
            r3 = subprocess.run(
                [str(w3 / "scripts" / "trunk_release.sh"), "feat/parity", "1.7.2", "Test", "--dry-run"],
                cwd=str(w3),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("RELEASE_NOTES.md", r3.stderr)

            # 4. Missing [1.7.2] entry in CHANGELOG.md
            w4, _ = _init_sample_repo(base / "case4", version="1.7.2", with_changelog_entry=False)
            r4 = subprocess.run(
                [str(w4 / "scripts" / "trunk_release.sh"), "feat/parity", "1.7.2", "Test", "--dry-run"],
                cwd=str(w4),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(r4.returncode, 0)
            self.assertIn("CHANGELOG.md", r4.stderr)

    def test_dry_run_validates_without_mutating_git_or_calling_gh(self):
        with tempfile.TemporaryDirectory() as tmp:
            work, bare = _init_sample_repo(Path(tmp), version="1.7.2")
            (work / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [1.7.2] - 2026-12-03\n- Dry run test.\n",
                encoding="utf-8",
            )
            res = subprocess.run(
                [
                    str(work / "scripts" / "trunk_release.sh"),
                    "feat/dry-run-check",
                    "1.7.2",
                    "Dry run validation",
                    "--dry-run",
                ],
                cwd=str(work),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[DRY RUN]", res.stdout)
            self.assertIn("feat: Dry run validation (v1.7.2)", res.stdout)
            # Still on main and no branch pushed to bare origin
            cur = _git(work, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            self.assertEqual(cur, "main")
            branches = _git(bare, "branch").stdout
            self.assertNotIn("feat/dry-run-check", branches)

    def test_full_e2e_trunk_release_with_shimmed_gh_and_local_bare_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work, bare = _init_sample_repo(base, version="1.7.2", with_check_ci=True)

            # Create dirty feature change + sensitive untracked files that must NOT be staged
            (work / "feature_work.txt").write_text("trunk release feature\n", encoding="utf-8")
            (work / ".env").write_text("DISCORD_TOKEN=secret\n", encoding="utf-8")
            (work / "secret.key").write_text("PRIVATE\n", encoding="utf-8")
            (work / "test.sqlite3").write_text("SQLITE\n", encoding="utf-8")

            gh_log = base / "gh_calls.log"
            ci_log = base / "ci_calls.log"
            bin_dir = base / "shim_bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                "\n".join([
                    f"#!{sys.executable}",
                    "import os, pathlib, subprocess, sys",
                    "args = sys.argv[1:]",
                    "with open(os.environ['FAKE_GH_LOG'], 'a', encoding='utf-8') as fh:",
                    "    fh.write(' '.join(args) + '\\n')",
                    "bare = os.environ['FAKE_BARE_ORIGIN']",
                    "state_file = pathlib.Path(os.environ['FAKE_PR_STATE_FILE'])",
                    "if args[:2] == ['pr', 'create']:",
                    "    print('https://github.com/tony-vs-code/vigil/pull/99')",
                    "    sys.exit(0)",
                    "if args[:2] == ['pr', 'merge']:",
                    "    if '--auto' in args:",
                    "        state_file.write_text('OPEN', encoding='utf-8')",
                    "        sys.exit(0)",
                    "    # Simulate PR merge on origin bare repo + auto-tag v1.7.2",
                    "    state_file.write_text('MERGED', encoding='utf-8')",
                    "    tmp_clone = pathlib.Path(os.environ['FAKE_MERGE_WORK'])",
                    "    subprocess.run(['git', 'clone', bare, str(tmp_clone)], check=True, capture_output=True)",
                    "    subprocess.run(['git', 'config', 'user.name', 'GitHub'], cwd=str(tmp_clone), check=True)",
                    "    subprocess.run(['git', 'config', 'user.email', 'noreply@example.com'], cwd=str(tmp_clone), check=True)",
                    "    subprocess.run(['git', 'merge', '--no-ff', 'origin/chore/test-script', '-m', 'Merge pull request #99'], cwd=str(tmp_clone), check=True, capture_output=True)",
                    "    subprocess.run(['git', 'push', 'origin', 'main'], cwd=str(tmp_clone), check=True, capture_output=True)",
                    "    subprocess.run(['git', 'tag', 'v1.7.2'], cwd=str(tmp_clone), check=True)",
                    "    subprocess.run(['git', 'push', 'origin', 'v1.7.2'], cwd=str(tmp_clone), check=True, capture_output=True)",
                    "    if '--delete-branch' in args:",
                    "        subprocess.run(['git', 'push', 'origin', '--delete', 'chore/test-script'], cwd=str(tmp_clone), check=True, capture_output=True)",
                    "    sys.exit(0)",
                    "if args[:2] == ['pr', 'view']:",
                    "    print(state_file.read_text(encoding='utf-8').strip() if state_file.exists() else 'OPEN')",
                    "    sys.exit(0)",
                    "if args[:2] == ['release', 'view']:",
                    "    print('{\"tagName\":\"v1.7.2\",\"url\":\"https://github.com/tony-vs-code/vigil/releases/tag/v1.7.2\"}')",
                    "    sys.exit(0)",
                    "sys.exit(0)",
                ]),
                encoding="utf-8",
            )
            os.chmod(fake_gh, 0o755)

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "VIGIL_RELEASE_SLEEP": "0",
                "FAKE_GH_LOG": str(gh_log),
                "FAKE_CI_LOG": str(ci_log),
                "FAKE_BARE_ORIGIN": str(bare),
                "FAKE_PR_STATE_FILE": str(base / "pr_state.txt"),
                "FAKE_MERGE_WORK": str(base / "merge_clone"),
            }

            res = subprocess.run(
                [
                    str(work / "scripts" / "trunk_release.sh"),
                    "chore/test-script",
                    "1.7.2",
                    "Add automated trunk release helper",
                ],
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

            # Verify repo returned cleanly to main, deleted local & remote feature branch, and pulled tag
            self.assertEqual(_git(work, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "main")
            local_branches = _git(work, "branch").stdout
            self.assertNotIn("chore/test-script", local_branches)
            remote_branches = _git(bare, "branch").stdout
            self.assertNotIn("chore/test-script", remote_branches)
            self.assertIn("v1.7.2", _git(work, "tag", "-l").stdout)

            # Verify commit message & .env / .key / .sqlite3 / .agents/ were NOT committed
            head_msg = _git(work, "log", "-1", "--pretty=%B", "HEAD^2").stdout.strip()
            self.assertEqual(head_msg, "chore: Add automated trunk release helper (v1.7.2)")
            committed_files = _git(work, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
            self.assertIn("feature_work.txt", committed_files)
            self.assertNotIn(".env", committed_files)
            self.assertNotIn("secret.key", committed_files)
            self.assertNotIn("test.sqlite3", committed_files)
            self.assertFalse(any(f.startswith(".agents/") for f in committed_files))

            # Verify gh and check_ci calls
            gh_calls = gh_log.read_text(encoding="utf-8")
            self.assertIn("pr create --title v1.7.2: Add automated trunk release helper", gh_calls)
            self.assertIn("pr merge 99 --merge --delete-branch", gh_calls)
            self.assertIn("release view v1.7.2 --json tagName,url,assets", gh_calls)

            ci_calls = ci_log.read_text(encoding="utf-8").strip().splitlines()
            branch_sha = _git(work, "rev-parse", "HEAD^2").stdout.strip()
            main_sha = _git(work, "rev-parse", "HEAD").stdout.strip()
            self.assertEqual(
                ci_calls,
                [
                    f"--watch --sha {branch_sha} --branch chore/test-script",
                    f"--watch --sha {main_sha} --branch main",
                ],
            )

    def test_trunk_release_aborts_before_merge_when_check_ci_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work, bare = _init_sample_repo(base, version="1.7.2", with_check_ci=True)
            ci_script = work / ".agents" / "skills" / "check-ci" / "scripts" / "check_ci.py"
            ci_script.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
            (work / "fix_work.txt").write_text("fix\n", encoding="utf-8")

            gh_log = base / "gh_calls.log"
            bin_dir = base / "shim_bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                "\n".join([
                    f"#!{sys.executable}",
                    "import os, sys",
                    "args = sys.argv[1:]",
                    "with open(os.environ['FAKE_GH_LOG'], 'a', encoding='utf-8') as fh:",
                    "    fh.write(' '.join(args) + '\\n')",
                    "if args[:2] == ['pr', 'create']:",
                    "    print('https://github.com/tony-vs-code/vigil/pull/101')",
                    "sys.exit(0)",
                ]),
                encoding="utf-8",
            )
            os.chmod(fake_gh, 0o755)

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "FAKE_GH_LOG": str(gh_log),
            }
            res = subprocess.run(
                [
                    str(work / "scripts" / "trunk_release.sh"),
                    "fix/ci-gate",
                    "1.7.2",
                    "Verify CI failure aborts merge",
                ],
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            gh_calls = gh_log.read_text(encoding="utf-8")
            self.assertIn("pr create", gh_calls)
            self.assertNotIn("pr merge 101 --merge", gh_calls)

    @unittest.skipUnless(
        CHECK_CI_SCRIPT.is_file(),
        "Local .agents check_ci.py script is gitignored and absent in clean CI checkouts",
    )
    def test_check_ci_watch_ignores_stale_green_run_until_target_sha_completes(self):
        check_ci = _load_check_ci_module()
        target_sha = "deadbeef1234567890abcdef1234567890abcdef"
        old_sha = "0000000011111111222222223333333344444444"

        stale_green_run = {
            "id": 100,
            "name": "CI & Release",
            "head_branch": "main",
            "head_sha": old_sha,
            "status": "completed",
            "conclusion": "success",
            "html_url": "https://github.com/tony-vs-code/vigil/actions/runs/100",
        }
        in_progress_target = {
            "id": 101,
            "name": "CI & Release",
            "head_branch": "fix/ci-hardening",
            "head_sha": target_sha,
            "status": "in_progress",
            "conclusion": None,
            "html_url": "https://github.com/tony-vs-code/vigil/actions/runs/101",
        }
        completed_target_pass = {
            **in_progress_target,
            "status": "completed",
            "conclusion": "success",
        }
        completed_target_fail = {
            **in_progress_target,
            "status": "completed",
            "conclusion": "failure",
        }

        # 1. Poll 1 sees only stale green run -> waits; Poll 2 sees target in_progress -> waits; Poll 3 passes -> 0
        with (
            patch.object(check_ci, "get_repo_slug", return_value="tony-vs-code/vigil"),
            patch.object(
                check_ci,
                "fetch_workflow_runs",
                side_effect=[
                    [stale_green_run],
                    [in_progress_target, stale_green_run],
                    [completed_target_pass, stale_green_run],
                ],
            ) as mock_fetch,
            patch.object(check_ci.time, "sleep", return_value=None),
        ):
            rc_pass = check_ci.main(["--watch", "--sha", target_sha, "--branch", "fix/ci-hardening", "--timeout", "60"])
        self.assertEqual(rc_pass, 0)
        self.assertEqual(mock_fetch.call_count, 3)

        # 2. Target SHA run fails even though older SHA run is green -> returns 1
        with (
            patch.object(check_ci, "get_repo_slug", return_value="tony-vs-code/vigil"),
            patch.object(
                check_ci,
                "fetch_workflow_runs",
                side_effect=[[stale_green_run], [completed_target_fail, stale_green_run]],
            ),
            patch.object(check_ci.time, "sleep", return_value=None),
        ):
            rc_fail = check_ci.main(["--watch", "--sha", target_sha[:12], "--branch", "fix/ci-hardening", "--timeout", "60"])
        self.assertEqual(rc_fail, 1)

        # 3. Target SHA never appears before timeout -> returns 2 (does NOT fall back to stale green run)
        with (
            patch.object(check_ci, "get_repo_slug", return_value="tony-vs-code/vigil"),
            patch.object(check_ci, "fetch_workflow_runs", return_value=[stale_green_run]),
            patch.object(check_ci.time, "time", side_effect=[0.0, 0.5, 10.0]),
            patch.object(check_ci.time, "sleep", return_value=None),
        ):
            rc_timeout = check_ci.main(["--watch", "--sha", target_sha, "--timeout", "5"])
        self.assertEqual(rc_timeout, 2)

        # 4. Non-watch mode filters by --sha and --branch cleanly
        with (
            patch.object(check_ci, "get_repo_slug", return_value="tony-vs-code/vigil"),
            patch.object(check_ci, "fetch_workflow_runs", return_value=[completed_target_fail, stale_green_run]),
        ):
            rc_list_fail = check_ci.main(["--sha", target_sha, "--branch", "fix/ci-hardening"])
            rc_list_missing = check_ci.main(["--sha", "9999999"])
        self.assertEqual(rc_list_fail, 1)
        self.assertEqual(rc_list_missing, 1)

    def test_python310_without_tomllib_fallback_works_in_dry_run_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_site = base / "no_tomllib_site"
            fake_site.mkdir()
            (fake_site / "tomllib.py").write_text(
                "raise ModuleNotFoundError(\"No module named 'tomllib'\")\n",
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "PYTHONPATH": f"{fake_site}{os.pathsep}{os.environ.get('PYTHONPATH', '')}".strip(os.pathsep),
            }

            work_ok, _ = _init_sample_repo(base / "ok", version="1.7.2")
            res_ok = subprocess.run(
                [
                    str(work_ok / "scripts" / "trunk_release.sh"),
                    "fix/py310-compat",
                    "1.7.2",
                    "Python 3.10 tomllib fallback",
                    "--dry-run",
                ],
                cwd=str(work_ok),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_ok.returncode, 0, msg=res_ok.stderr)
            self.assertIn("[DRY RUN]", res_ok.stdout)

            work_bad, _ = _init_sample_repo(
                base / "bad", version="1.7.2", lock_version="1.7.1"
            )
            res_bad = subprocess.run(
                [
                    str(work_bad / "scripts" / "trunk_release.sh"),
                    "fix/py310-compat",
                    "1.7.2",
                    "Mismatch test",
                    "--dry-run",
                ],
                cwd=str(work_bad),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            self.assertIn("uv.lock", res_bad.stderr)


if __name__ == "__main__":
    unittest.main()
