"""Unit, FastAPI integration, and Node.js VM frontend contract/XSS tests for Release Notes & Changelog."""

from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import api
import main
from test_main import asgi_get


class ReleaseNotesParserUnitTests(unittest.TestCase):
    """Unit tests for parse_changelog_releases() and helper behavior."""

    def setUp(self) -> None:
        main.clear_release_notes_cache()

    def tearDown(self) -> None:
        main.clear_release_notes_cache()

    def test_parses_real_repo_changelog_and_release_notes(self) -> None:
        changelog_text = main.get_full_changelog()
        release_notes_text = main.get_current_release_notes_file()
        current_ver = main.get_current_version_info()["current_version"]

        releases = main.parse_changelog_releases(
            changelog_text,
            current_version=current_ver,
            current_release_notes=release_notes_text,
        )
        self.assertGreater(len(releases), 10)

        by_version = {r["version"]: r for r in releases}

        # Verify RELEASE_NOTES.md dynamically enriches its matching release version (e.g. current_ver)
        rn_version, rn_title, rn_overview, _ = main._parse_current_release_notes_doc(
            release_notes_text
        )
        if rn_version and rn_version in by_version:
            r_curr = by_version[rn_version]
            self.assertEqual(r_curr["tag"], f"v{rn_version}")
            self.assertEqual(r_curr["is_current"], current_ver.lstrip("vV") == rn_version)
            if rn_title:
                self.assertEqual(r_curr["title"], rn_title)
            if rn_overview:
                self.assertIn(rn_overview, r_curr["overview"])

        # Verify 2.2.0 changelog metadata, sections, and counts remain intact
        r220 = by_version["2.2.0"]
        self.assertEqual(r220["tag"], "v2.2.0")
        self.assertEqual(r220["date"], "2026-12-14")
        self.assertEqual(r220["bump_type"], "minor")
        self.assertEqual(r220["is_current"], current_ver.lstrip("vV") == "2.2.0")
        self.assertEqual(
            r220["release_url"],
            "https://github.com/tony-vs-code/vigil/releases/tag/v2.2.0",
        )
        self.assertTrue(r220["markdown"].startswith("## [2.2.0]"))
        self.assertGreaterEqual(r220["item_counts"]["added"], 3)
        self.assertGreaterEqual(r220["item_counts"]["fixed"], 3)
        self.assertEqual(
            r220["item_counts"]["total"],
            r220["item_counts"]["added"] + r220["item_counts"]["fixed"],
        )

        # Legacy v0.9.0 uses ## Overview / ## Highlights & Enhancements / ## Reliability & Fixes
        # and must be parsed as 1 single release rather than 4 broken releases.
        v090_matches = [r for r in releases if r["version"] == "0.9.0"]
        self.assertEqual(len(v090_matches), 1)
        r090 = v090_matches[0]
        self.assertEqual(r090["tag"], "v0.9.0")
        self.assertEqual(r090["date"], "2026-10-30")
        self.assertIn("Direct Linux sysfs and Docker Unix socket streaming", r090["overview"])
        v090_cats = {sec["category"] for sec in r090["sections"]}
        self.assertEqual(v090_cats, {"added", "fixed"})
        self.assertEqual(r090["item_counts"]["added"], 7)
        self.assertEqual(r090["item_counts"]["fixed"], 5)

        # Also ensure no bogus versions from non-version ## subheadings leaked in
        self.assertNotIn("Overview", by_version)
        self.assertNotIn("Highlights & Enhancements", by_version)
        self.assertNotIn("Reliability & Fixes", by_version)

        # Nested sub-bullets in 1.7.4 are preserved attached to their parent bullet
        r174 = by_version["1.7.4"]
        first_fixed_item = r174["sections"][0]["items"][0]
        self.assertIn("GHCR (`ghcr.io`)", first_fixed_item)
        self.assertIn("\n  - Prioritized default, verified", first_fixed_item)
        self.assertIn("\n  - Sanitized registry tokens", first_fixed_item)

        # Bump types across major / minor / patch / oldest fallback
        self.assertEqual(by_version["2.0.0"]["bump_type"], "major")
        self.assertEqual(by_version["1.0.0"]["bump_type"], "major")
        self.assertEqual(by_version["2.1.1"]["bump_type"], "patch")
        self.assertEqual(by_version["2.1.0"]["bump_type"], "minor")
        self.assertEqual(by_version["0.2.0"]["bump_type"], "minor")

    def test_category_normalization_emojis_and_code_blocks(self) -> None:
        synthetic_changelog = (
            "# Changelog\n\n"
            "## [3.0.0] - 2026-12-20\n"
            "### Overview\n"
            "Major release summary 🚀\n"
            "- Overview bullet point\n"
            "### Features ✨\n"
            "- New dashboard widget 🎉\n"
            "  * Nested sub-bullet one\n"
            "    - Deep sub-bullet two\n"
            "### Bug Fixes 🐛\n"
            "- Fixed parser edge case\n"
            "  ```bash\n"
            "  # Not a heading\n"
            "  - not a new release item\n"
            "  echo ok\n"
            "  ```\n"
            "### Performance ⚡\n"
            "- Faster startup\n"
            "### Security 🔒\n"
            "- Strict header validation\n"
            "### Breaking Changes 💥\n"
            "- Removed legacy endpoint\n"
            "### Documentation\n"
            "- Updated operator guide\n\n"
            "## [2.9.1] - 2026-12-19\n"
            "### Deprecated\n"
            "- Old flag deprecated\n"
        )
        synthetic_rn = (
            "# Release v3.0.0: Next-Gen Telemetry 🚀\n\n"
            "## Overview\n"
            "Fallback overview from release notes.\n"
        )

        releases = main.parse_changelog_releases(
            synthetic_changelog,
            current_version="3.0.0",
            current_release_notes=synthetic_rn,
        )
        self.assertEqual(len(releases), 2)

        r300 = releases[0]
        self.assertEqual(r300["bump_type"], "major")
        self.assertTrue(r300["is_current"])
        self.assertEqual(r300["title"], "Next-Gen Telemetry")
        self.assertEqual(r300["overview"], "Major release summary")
        self.assertNotIn("🚀", r300["markdown"])
        self.assertNotIn("🎉", r300["markdown"])

        cats = [s["category"] for s in r300["sections"]]
        self.assertEqual(
            cats,
            ["overview", "added", "fixed", "changed", "security", "breaking", "other"],
        )
        self.assertEqual(
            r300["item_counts"],
            {"total": 7, "added": 1, "fixed": 1, "changed": 1, "security": 1, "breaking": 1},
        )
        added_item = r300["sections"][1]["items"][0]
        self.assertIn("\n  - Nested sub-bullet one", added_item)
        self.assertIn("\n    - Deep sub-bullet two", added_item)

        fixed_item = r300["sections"][2]["items"][0]
        self.assertIn("# Not a heading", fixed_item)
        self.assertIn("echo ok", fixed_item)

        self.assertEqual(releases[1]["bump_type"], "patch")
        self.assertEqual(releases[1]["sections"][0]["category"], "breaking")

    def test_synthesizes_fallback_when_changelog_missing_or_empty(self) -> None:
        rn = (
            "# Release v2.5.0: Standalone Hotfix\n\n"
            "## Overview\n"
            "Emergency release notes only.\n\n"
            "## Reliability & Fixes\n"
            "- Patched socket leak\n"
        )
        releases = main.parse_changelog_releases("", current_version="2.5.0", current_release_notes=rn)
        self.assertEqual(len(releases), 1)
        rel = releases[0]
        self.assertEqual(rel["version"], "2.5.0")
        self.assertEqual(rel["tag"], "v2.5.0")
        self.assertEqual(rel["bump_type"], "minor")
        self.assertTrue(rel["is_current"])
        self.assertEqual(rel["title"], "Standalone Hotfix")
        self.assertEqual(rel["overview"], "Emergency release notes only.")
        self.assertEqual(rel["item_counts"]["fixed"], 1)

        # Both empty -> empty list
        self.assertEqual(main.parse_changelog_releases("", current_version="2.5.0", current_release_notes=""), [])


class ReleaseNotesCacheAndPermissionTests(unittest.TestCase):
    """Tests for mtime/path cache invalidation and read-only/PermissionError resilience."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo_path = Path(self.temp_dir.name)
        (self.repo_path / "pyproject.toml").write_text(
            '[project]\nname = "systemalerts"\nversion = "1.2.3"\n',
            encoding="utf-8",
        )
        self._orig_repo_dir = main.REPO_DIR
        main.REPO_DIR = self.repo_path
        main.clear_release_notes_cache()

    def tearDown(self) -> None:
        main.REPO_DIR = self._orig_repo_dir
        main.clear_release_notes_cache()
        try:
            os.chmod(self.repo_path, 0o755)
            for p in self.repo_path.iterdir():
                os.chmod(p, 0o644)
        except OSError:
            pass
        self.temp_dir.cleanup()

    def test_cache_refreshes_on_file_modification_and_clear(self) -> None:
        cl_path = self.repo_path / "CHANGELOG.md"
        cl_path.write_text(
            "## [1.2.3] - 2026-12-10\n### Fixed\n- First bug\n",
            encoding="utf-8",
        )
        with patch.object(
            main,
            "get_current_version_info",
            return_value={"version": "1.2.3", "current_version": "1.2.3", "commit": "abc1234"},
        ):
            d1 = main.get_release_notes_data()
            self.assertEqual(d1["total_releases"], 1)
            self.assertEqual(d1["releases"][0]["version"], "1.2.3")
            first_key = main._RELEASE_NOTES_CACHE.get("key")
            self.assertIsNotNone(first_key)

            # Second read hits same cache key
            d2 = main.get_release_notes_data()
            self.assertEqual(d2["total_releases"], 1)
            self.assertEqual(main._RELEASE_NOTES_CACHE.get("key"), first_key)

            # Modify CHANGELOG.md -> mtime/size changes -> cache auto-refreshes
            cl_path.write_text(
                "## [1.2.4] - 2026-12-11\n### Added\n- Second feature\n\n"
                "## [1.2.3] - 2026-12-10\n### Fixed\n- First bug\n",
                encoding="utf-8",
            )
            os.utime(cl_path, ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
            d3 = main.get_release_notes_data()
            self.assertEqual(d3["total_releases"], 2)
            self.assertEqual(d3["releases"][0]["version"], "1.2.4")
            self.assertNotEqual(main._RELEASE_NOTES_CACHE.get("key"), first_key)

            main.clear_release_notes_cache()
            self.assertEqual(main._RELEASE_NOTES_CACHE, {})

    def test_missing_and_permission_error_degrade_gracefully(self) -> None:
        # Missing files -> clean empty state
        with patch.object(
            main,
            "get_current_version_info",
            return_value={"version": "1.2.3", "current_version": "1.2.3", "commit": "abc1234"},
        ):
            empty_data = main.get_release_notes_data()
            self.assertEqual(empty_data["total_releases"], 0)
            self.assertEqual(empty_data["filtered_count"], 0)
            self.assertEqual(empty_data["releases"], [])
            self.assertEqual(empty_data["current_release_notes"], "")

            # Only RELEASE_NOTES.md present -> synthesized fallback
            rn_path = self.repo_path / "RELEASE_NOTES.md"
            rn_path.write_text(
                "# Release v1.2.3: Fallback Title\n\n## Overview\nFallback overview\n",
                encoding="utf-8",
            )
            synth_data = main.get_release_notes_data()
            self.assertEqual(synth_data["total_releases"], 1)
            self.assertEqual(synth_data["releases"][0]["title"], "Fallback Title")

            # Simulated PermissionError reading files never crashes
            with (
                patch.object(main, "get_full_changelog", side_effect=PermissionError("denied")),
                patch.object(
                    main, "get_current_release_notes_file", side_effect=PermissionError("denied")
                ),
            ):
                perm_data = main.get_release_notes_data()
                self.assertEqual(perm_data["total_releases"], 0)
                self.assertEqual(perm_data["releases"], [])

            # Direct read_text OSError in get_current_release_notes_file returns ""
            with patch.object(Path, "read_text", side_effect=PermissionError("chmod 0555/0000")):
                self.assertEqual(main.get_current_release_notes_file(), "")

    def test_readonly_0555_repo_dir_succeeds_without_writes(self) -> None:
        cl_path = self.repo_path / "CHANGELOG.md"
        rn_path = self.repo_path / "RELEASE_NOTES.md"
        cl_path.write_text(
            "## [1.2.3] - 2026-12-12\n### Added\n- Read-only resilience check\n",
            encoding="utf-8",
        )
        rn_path.write_text(
            "# Release v1.2.3: Read-Only Build\n\n## Overview\nRuns cleanly under ProtectSystem=strict.\n",
            encoding="utf-8",
        )
        os.chmod(cl_path, 0o444)
        os.chmod(rn_path, 0o444)
        os.chmod(self.repo_path, 0o555)

        with patch.object(
            main,
            "get_current_version_info",
            return_value={"version": "1.2.3", "current_version": "1.2.3", "commit": "ro12345"},
        ):
            data = main.get_release_notes_data()
            self.assertEqual(data["total_releases"], 1)
            self.assertEqual(data["releases"][0]["title"], "Read-Only Build")
            self.assertEqual(
                data["releases"][0]["overview"],
                "Runs cleanly under ProtectSystem=strict.",
            )


class ReleaseNotesApiIntegrationTests(unittest.TestCase):
    """FastAPI integration tests for GET /api/releases and GET /api/changelog compatibility."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name)
        self.db_path = self.base_path / "test_releases.sqlite3"
        self._orig_db = main.RAID_STATE_DB
        main.RAID_STATE_DB = self.db_path
        main.init_state_db()
        main.create_user("reluser", "password123", email="rel@test.local")
        self.token = main.create_session("reluser")
        self.auth_cookies = {"session_token": self.token}
        main.clear_release_notes_cache()

    def tearDown(self) -> None:
        main.RAID_STATE_DB = self._orig_db
        main.clear_release_notes_cache()
        self.temp_dir.cleanup()

    def test_api_releases_requires_authentication(self) -> None:
        resp = asgi_get(api.app, "/api/releases")
        self.assertEqual(resp.status_code, 401)

    def test_api_releases_returns_structured_payload_and_skips_remote_by_default(self) -> None:
        with patch.object(main, "check_for_release_update") as mock_remote:
            resp = asgi_get(api.app, "/api/releases", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            mock_remote.assert_not_called()

        data = resp.json()
        self.assertIn("current_version", data)
        self.assertIn("current_commit", data)
        self.assertIn("total_releases", data)
        self.assertIn("filtered_count", data)
        self.assertIn("summary", data)
        self.assertIn("current_release_notes", data)
        self.assertIn("releases", data)
        self.assertIsNone(data["update_status"])
        self.assertGreater(data["total_releases"], 10)
        self.assertEqual(data["filtered_count"], data["total_releases"])
        self.assertEqual(data["summary"]["latest_version"], data["releases"][0]["version"])

    def test_api_releases_filtering_and_validation(self) -> None:
        full = asgi_get(api.app, "/api/releases", cookies=self.auth_cookies).json()

        # Filter by bump_type=major -> summary stays global, filtered_count matches major_count
        major_resp = asgi_get(
            api.app, "/api/releases?bump_type=major", cookies=self.auth_cookies
        )
        self.assertEqual(major_resp.status_code, 200)
        major_data = major_resp.json()
        self.assertEqual(major_data["total_releases"], full["total_releases"])
        self.assertEqual(major_data["summary"], full["summary"])
        self.assertEqual(major_data["filtered_count"], major_data["summary"]["major_count"])
        self.assertTrue(all(r["bump_type"] == "major" for r in major_data["releases"]))

        # Filter by category=fixed
        fixed_resp = asgi_get(
            api.app, "/api/releases?category=fixed", cookies=self.auth_cookies
        )
        self.assertEqual(fixed_resp.status_code, 200)
        fixed_data = fixed_resp.json()
        self.assertGreater(fixed_data["filtered_count"], 0)
        for rel in fixed_data["releases"]:
            self.assertTrue(rel["sections"])
            self.assertTrue(all(s["category"] == "fixed" for s in rel["sections"]))

        # Search query q
        q_resp = asgi_get(
            api.app, "/api/releases?q=ZFS", cookies=self.auth_cookies
        )
        self.assertEqual(q_resp.status_code, 200)
        q_data = q_resp.json()
        self.assertGreaterEqual(q_data["filtered_count"], 1)
        self.assertEqual(q_data["releases"][0]["version"], "2.2.0")

        # Invalid bump_type / category -> HTTP 400
        bad_bump = asgi_get(
            api.app, "/api/releases?bump_type=huge", cookies=self.auth_cookies
        )
        self.assertEqual(bad_bump.status_code, 400)

        bad_cat = asgi_get(
            api.app, "/api/releases?category=bogus", cookies=self.auth_cookies
        )
        self.assertEqual(bad_cat.status_code, 400)

        # Whitespace-only q returns full unfiltered result set
        ws_resp = asgi_get(
            api.app, "/api/releases?q=%20%20%20", cookies=self.auth_cookies
        )
        self.assertEqual(ws_resp.status_code, 200)
        self.assertEqual(ws_resp.json()["filtered_count"], full["total_releases"])

        # Combined bump_type + category + q filter
        combo_resp = asgi_get(
            api.app,
            "/api/releases?bump_type=minor&category=added&q=ZFS",
            cookies=self.auth_cookies,
        )
        self.assertEqual(combo_resp.status_code, 200)
        combo_data = combo_resp.json()
        self.assertGreaterEqual(combo_data["filtered_count"], 1)
        self.assertEqual(combo_data["releases"][0]["version"], "2.2.0")
        self.assertTrue(all(s["category"] == "added" for s in combo_data["releases"][0]["sections"]))

    def test_api_releases_permission_error_returns_200_empty_gracefully(self) -> None:
        with (
            patch.object(main, "get_full_changelog", side_effect=PermissionError("0555 denied")),
            patch.object(main, "get_current_release_notes_file", side_effect=PermissionError("0555 denied")),
        ):
            resp = asgi_get(api.app, "/api/releases", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["total_releases"], 0)
            self.assertEqual(body["filtered_count"], 0)
            self.assertEqual(body["releases"], [])

    def test_api_releases_offloads_via_asyncio_to_thread(self) -> None:
        with patch("api.asyncio.to_thread", wraps=api.asyncio.to_thread) as mock_to_thread:
            resp = asgi_get(api.app, "/api/releases", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            mock_to_thread.assert_called()
            self.assertIs(mock_to_thread.call_args.args[0], main.get_release_notes_data)

    def test_api_releases_check_remote_success_and_offline_graceful_fallback(self) -> None:
        fake_update = {
            "current_version": "2.2.0",
            "current_commit": "abc1234",
            "latest_version": "2.3.0",
            "latest_commit": "def5678",
            "update_available": True,
            "changelog": "",
            "release_notes": "New version available",
            "update_source": "github_api",
            "release_url": "https://github.com/tony-vs-code/vigil/releases/tag/v2.3.0",
        }
        with patch.object(main, "check_for_release_update", return_value=fake_update) as mock_upd:
            resp = asgi_get(
                api.app, "/api/releases?check_remote=true", cookies=self.auth_cookies
            )
            self.assertEqual(resp.status_code, 200)
            mock_upd.assert_called_once()
            body = resp.json()
            self.assertEqual(body["update_status"], fake_update)
            self.assertGreater(len(body["releases"]), 0)

        # Remote failure must NOT crash /api/releases
        with patch.object(
            main, "check_for_release_update", side_effect=RuntimeError("network unreachable")
        ):
            offline_resp = asgi_get(
                api.app, "/api/releases?check_remote=true", cookies=self.auth_cookies
            )
            self.assertEqual(offline_resp.status_code, 200)
            offline_body = offline_resp.json()
            self.assertGreater(len(offline_body["releases"]), 0)
            self.assertFalse(offline_body["update_status"]["update_available"])
            self.assertIn("network unreachable", offline_body["update_status"]["error"])

    def test_api_changelog_backward_compatibility(self) -> None:
        with patch.object(main, "get_full_changelog", return_value="# Changelog\n\n- v2.2.0"):
            resp = asgi_get(api.app, "/api/changelog", cookies=self.auth_cookies)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"changelog": "# Changelog\n\n- v2.2.0"})


class ReleaseNotesFrontendContractAndXssTests(unittest.TestCase):
    """Cross-tier DOM contract, CSS responsiveness, Node.js VM behavior, and XSS tests."""

    REPO_ROOT = Path(__file__).resolve().parent.parent
    INDEX_HTML = REPO_ROOT / "static" / "index.html"
    APP_JS = REPO_ROOT / "static" / "app.js"
    STYLES_CSS = REPO_ROOT / "static" / "styles.css"

    def test_html_dom_ids_no_duplicates_and_sidebar_nav_invariant(self) -> None:
        html_text = self.INDEX_HTML.read_text(encoding="utf-8")

        required_ids = (
            "view-releases",
            "releases-hero",
            "releases-current-version",
            "releases-current-commit",
            "releases-total-count",
            "releases-latest-date",
            "btn-releases-check-update",
            "btn-releases-refresh",
            "releases-update-callout",
            "releases-update-version-badge",
            "releases-update-preview",
            "btn-releases-open-update-modal",
            "releases-toolbar",
            "releases-search-input",
            "btn-releases-clear-search",
            "releases-view-mode-toggle",
            "btn-releases-mode-split",
            "btn-releases-mode-timeline",
            "releases-bump-filters",
            "releases-count-all",
            "releases-count-major",
            "releases-count-minor",
            "releases-count-patch",
            "releases-category-filters",
            "releases-loading-state",
            "releases-empty-state",
            "releases-empty-message",
            "btn-releases-reset-filters",
            "releases-split-layout",
            "releases-version-rail",
            "releases-rail-count",
            "releases-version-list",
            "releases-detail-pane",
            "releases-timeline-layout",
            "releases-timeline-list",
            "btn-releases-load-more",
            "nav-release-notes-btn",
            "sidebar-version-display",
            "version-badge",
            "modal-open-release-notes-btn",
            "modal-toggle-changelog-btn",
            "modal-toggle-changelog-text",
            "modal-release-notes",
            "update-modal",
        )
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html_text, f"Missing DOM ID #{dom_id} in static/index.html")

        # Zero duplicate IDs in index.html
        all_ids = re.findall(r'id=["\']([^"\']+)["\']', html_text)
        duplicates = {k: v for k, v in Counter(all_ids).items() if v > 1}
        self.assertEqual(duplicates, {}, f"Duplicate HTML IDs found: {duplicates}")

        # Sidebar nav preserves 4-section / 14-tab invariant and keeps #nav-release-notes-btn in .sidebar-footer
        nav_match = re.search(r'<nav class="sidebar-nav"[^>]*>(.*?)</nav>', html_text, re.S)
        self.assertIsNotNone(nav_match)
        nav_html = nav_match.group(1)
        sections = re.findall(r'<div class="sidebar-nav-section">', nav_html)
        tabs = re.findall(r'id="(nav-tab-[a-z]+)"', nav_html)
        self.assertEqual(len(sections), 4)
        self.assertEqual(len(tabs), 14)
        self.assertNotIn("nav-release-notes-btn", nav_html)

        footer_match = re.search(r'<div class="sidebar-footer"[^>]*>(.*?)</div>\s*</aside>', html_text, re.S)
        self.assertIsNotNone(footer_match)
        self.assertIn('id="nav-release-notes-btn"', footer_match.group(1))
        self.assertIn('role="button"', html_text.split('id="version-badge"')[1].split(">")[0])
        self.assertIn('tabindex="0"', html_text.split('id="version-badge"')[1].split(">")[0])

    def test_styles_css_responsive_and_dark_cockpit_classes(self) -> None:
        css_text = self.STYLES_CSS.read_text(encoding="utf-8")
        for selector in (
            ".releases-view-shell",
            ".releases-hero-card",
            ".releases-update-callout",
            ".releases-toolbar-card",
            ".releases-split-layout",
            ".releases-version-rail",
            ".releases-detail-pane",
            ".releases-timeline-layout",
            ".release-sublist",
            ".release-search-mark",
            "@media (max-width: 960px)",
            "@media (max-width: 640px)",
        ):
            self.assertIn(selector, css_text, f"Missing CSS rule/breakpoint: {selector}")

    def test_node_vm_release_notes_contracts_routing_rendering_and_xss(self) -> None:
        app_js_path = str(self.APP_JS)
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function createMockElement(id, tagName = 'DIV') {{
  const classes = new Set();
  if (id && (id.includes('modal') || id.includes('drawer') || id.startsWith('view-') || id.includes('callout') || id.includes('loading-state') || id.includes('empty-state') || id.includes('timeline-layout'))) {{
    if (id !== 'view-overview') classes.add('hidden');
  }}
  const attributes = {{}};
  const listeners = {{}};
  const children = [];
  let _text = '';
  let _html = '';
  const el = {{
    id: id,
    tagName: tagName.toUpperCase(),
    style: {{}},
    dataset: {{}},
    children: children,
    value: '',
    checked: false,
    disabled: false,
    focused: false,
    selected: false,
    scrollTop: 0,
    focus: () => {{ el.focused = true; }},
    select: () => {{ el.selected = true; }},
    remove: () => {{}},
    closest: (sel) => {{
      if (!sel) return null;
      if (sel.includes('[data-bump]') && attributes['data-bump']) return el;
      if (sel.includes('[data-category]') && attributes['data-category']) return el;
      if (sel.includes('.release-rail-item') && classes.has('release-rail-item')) return el;
      if (sel.includes('.btn-copy-release-md') && classes.has('btn-copy-release-md')) return el;
      if (sel.includes('.btn-open-in-reader') && classes.has('btn-open-in-reader')) return el;
      if (sel.includes('.btn-timeline-toggle') && classes.has('btn-timeline-toggle')) return el;
      if (sel === '.release-timeline-item' && classes.has('release-timeline-item')) return el;
      return null;
    }},
    addEventListener: (ev, fn) => {{
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    }},
    dispatchEvent: (evObj) => {{
      const event = Object.assign({{ target: el, preventDefault: () => {{}} }}, evObj);
      const list = listeners[event.type] || [];
      list.forEach((fn) => fn(event));
    }},
    appendChild: (child) => {{
      children.push(child);
      child.parentElement = el;
      return child;
    }},
    querySelector: (sel) => {{
      if (sel === 'span') return children[0] || createMockElement('', 'SPAN');
      if (sel === '.release-timeline-body') return el._bodyEl || null;
      return null;
    }},
    querySelectorAll: () => [],
    classList: {{
      add: (...cls) => cls.forEach((c) => classes.add(c)),
      remove: (...cls) => cls.forEach((c) => classes.delete(c)),
      contains: (cls) => classes.has(cls),
      toggle: (cls, force) => {{
        if (force === undefined) {{
          if (classes.has(cls)) {{ classes.delete(cls); return false; }}
          classes.add(cls); return true;
        }}
        if (force) classes.add(cls); else classes.delete(cls);
        return Boolean(force);
      }},
    }},
    get className() {{ return Array.from(classes).join(' '); }},
    set className(val) {{
      classes.clear();
      String(val || '').split(/\\s+/).filter(Boolean).forEach((c) => classes.add(c));
    }},
    setAttribute: (name, val) => {{ attributes[name] = String(val); }},
    getAttribute: (name) => (attributes[name] !== undefined ? attributes[name] : null),
    removeAttribute: (name) => {{ delete attributes[name]; }},
    get textContent() {{ return _text; }},
    set textContent(val) {{ _text = String(val); }},
    get innerHTML() {{ return _html; }},
    set innerHTML(val) {{
      _html = String(val);
      if (val === '') children.length = 0;
    }},
  }};
  return el;
}}

const elements = {{}};
function getEl(id) {{
  if (!elements[id]) {{
    let tag = 'DIV';
    if (id.includes('input')) tag = 'INPUT';
    else if (id.includes('btn')) tag = 'BUTTON';
    elements[id] = createMockElement(id, tag);
  }}
  return elements[id];
}}

const docListeners = {{}};
const mockDoc = {{
  getElementById: getEl,
  createElement: (tag) => createMockElement('', tag),
  querySelector: (sel) => (sel.startsWith('#') ? getEl(sel.slice(1)) : null),
  querySelectorAll: (sel) => {{
    if (sel === '#releases-bump-filters .releases-filter-pill') {{
      return ['all', 'major', 'minor', 'patch'].map((b) => {{
        const bEl = createMockElement('', 'BUTTON');
        bEl.classList.add('releases-filter-pill');
        bEl.setAttribute('data-bump', b);
        return bEl;
      }});
    }}
    if (sel === '#releases-category-filters .releases-filter-pill') {{
      return ['all', 'added', 'fixed', 'changed', 'security'].map((c) => {{
        const cEl = createMockElement('', 'BUTTON');
        cEl.classList.add('releases-filter-pill');
        cEl.setAttribute('data-category', c);
        return cEl;
      }});
    }}
    return [];
  }},
  addEventListener: (ev, fn) => {{
    if (!docListeners[ev]) docListeners[ev] = [];
    docListeners[ev].push(fn);
  }},
  body: createMockElement('body', 'BODY'),
  activeElement: null,
}};

// Ensure modal elements are marked hidden initially
['update-modal', 'settings-modal', 'auth-overlay', 'vigil-logs-modal', 'storage-snapshot-modal'].forEach((id) => {{
  getEl(id).classList.add('hidden');
}});

const copiedTexts = [];
const fetchCalls = [];
const replaceStateCalls = [];

// Synthetic 25-release dataset to test pagination, filtering, nested bullets, and XSS
const syntheticReleases = [
  {{
    version: '2.2.0',
    tag: 'v2.2.0',
    date: '2026-12-14',
    bump_type: 'minor',
    is_current: true,
    title: 'Native ZFS & Btrfs Storage Pool Monitoring',
    overview: 'Comprehensive **ZFS** & Btrfs support with `GET /api/storage/pools` and [docs](https://example.com/docs).',
    sections: [
      {{
        category: 'added',
        heading: 'Added',
        items: [
          'Added `GET /api/releases` endpoint\\n  - Supports `q`, `bump_type`, and `category`\\n  - Caches parsed markdown by mtime',
        ],
      }},
      {{
        category: 'fixed',
        heading: 'Fixed',
        items: ['Fixed R&D health probe & escaped <script>alert(1)</script> safely'],
      }},
    ],
    item_counts: {{ total: 2, added: 1, fixed: 1, changed: 0, security: 0, breaking: 0 }},
    markdown: '## [2.2.0] - 2026-12-14\\n### Added\\n- Added `GET /api/releases` endpoint',
    release_url: 'https://github.com/owner/app/releases/tag/v2.2.0',
  }},
  {{
    version: '2.0.0',
    tag: 'v2.0.0',
    date: '2026-11-20',
    bump_type: 'major',
    is_current: false,
    title: 'Major Architecture Overhaul',
    overview: 'Major milestone release.',
    sections: [
      {{
        category: 'security',
        heading: 'Security',
        items: ['Hardened session cookies and blocked [xss](javascript:alert(1)) links'],
      }},
    ],
    item_counts: {{ total: 1, added: 0, fixed: 0, changed: 0, security: 1, breaking: 0 }},
    markdown: '## [2.0.0] - 2026-11-20\\n### Security\\n- Hardened session cookies',
    release_url: 'javascript:alert(1)',
  }},
];
for (let i = 1; i <= 23; i++) {{
  const ver = `1.0.${{23 - i}}`;
  syntheticReleases.push({{
    version: ver,
    tag: `v${{ver}}`,
    date: `2026-10-${{String(25 - i).padStart(2, '0')}}`,
    bump_type: 'patch',
    is_current: false,
    title: `Patch Release ${{ver}}`,
    overview: `Maintenance fixes for ${{ver}}.`,
    sections: [{{ category: 'fixed', heading: 'Fixed', items: [`Fixed issue #${{i}}`] }}],
    item_counts: {{ total: 1, added: 0, fixed: 1, changed: 0, security: 0, breaking: 0 }},
    markdown: `## [${{ver}}] - 2026-10-01\\n### Fixed\\n- Fixed issue #${{i}}`,
    release_url: `https://github.com/owner/app/releases/tag/v${{ver}}`,
  }});
}}

const basePayload = {{
  current_version: '2.2.0',
  current_commit: 'abc1234',
  total_releases: syntheticReleases.length,
  filtered_count: syntheticReleases.length,
  summary: {{
    major_count: 1,
    minor_count: 1,
    patch_count: 23,
    latest_version: '2.2.0',
    latest_date: '2026-12-14',
  }},
  current_release_notes: '# Release v2.2.0',
  releases: syntheticReleases,
  update_status: null,
}};

const remoteUpdatePayload = Object.assign({{}}, basePayload, {{
  update_status: {{
    current_version: '2.2.0',
    current_commit: 'abc1234',
    latest_version: '2.3.0',
    latest_commit: 'def5678',
    update_available: true,
    release_notes: '### Highlights\\n- New release `v2.3.0` available',
    changelog: '',
  }},
}});

const ctx = vm.createContext({{
  document: mockDoc,
  window: {{
    location: {{ protocol: 'http:', host: 'localhost:8000', hash: '', pathname: '/' }},
    addEventListener: () => {{}},
    setTimeout: (fn) => {{ fn(); return 1; }},
    clearTimeout: () => {{}},
    setInterval: () => 1,
    clearInterval: () => {{}},
    requestAnimationFrame: (cb) => cb(100),
    cancelAnimationFrame: () => {{}},
    confirm: () => true,
  }},
  navigator: {{
    clipboard: {{
      writeText: async (txt) => {{ copiedTexts.push(txt); }},
    }},
  }},
  localStorage: {{ getItem: () => 'session-tok', setItem: () => {{}}, removeItem: () => {{}} }},
  history: {{
    replaceState: (_state, _title, url) => {{
      replaceStateCalls.push(url);
      ctx.window.location.hash = url;
    }},
  }},
  console: console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  setInterval: () => 1,
  clearInterval: () => {{}},
  requestAnimationFrame: (cb) => cb(100),
  cancelAnimationFrame: () => {{}},
  TextDecoder: TextDecoder,
  TextEncoder: TextEncoder,
  Headers: Headers,
  URLSearchParams: URLSearchParams,
  fetch: async (url) => {{
    const u = String(url);
    fetchCalls.push(u);
    if (u.includes('/api/auth/status')) {{
      return {{ ok: true, status: 200, json: async () => ({{ authenticated: true, username: 'admin', setup_required: false }}) }};
    }}
    if (u.includes('/api/releases?check_remote=true')) {{
      return {{ ok: true, status: 200, json: async () => remoteUpdatePayload }};
    }}
    if (u.includes('/api/releases')) {{
      return {{ ok: true, status: 200, json: async () => basePayload }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}) }};
  }},
}});

const appJs = fs.readFileSync({json.dumps(app_js_path)}, 'utf-8');
vm.runInContext(appJs, ctx);

(async () => {{
  // Initialize dashboard event wiring & mark authenticated
  vm.runInContext('initDashboard(); isAuthenticated = true;', ctx);
  await new Promise((r) => setImmediate(r));
  vm.runInContext('isAuthenticated = true;', ctx);

  // 1. XSS & Entity-Safe Highlighting Audit on formatReleaseInlineText
  const f = ctx.window.formatReleaseInlineText;
  assert.strictEqual(typeof f, 'function');

  const xss1 = f('<script>alert(1)</script> and <img src=x onerror=alert(1)>', 'script');
  assert(!xss1.includes('<script>'), 'Raw <script> tag must be escaped');
  assert(!xss1.includes('<img '), 'Raw <img> tag must be escaped');
  assert(xss1.includes('&lt;<mark class="release-search-mark">script</mark>&gt;'), 'Search mark must highlight inside escaped text safely');

  const xssLink1 = f('[bad](javascript:alert(1)) [data](data:text/html,<script>1</script>)');
  assert(!xssLink1.includes('href='), 'javascript: and data: links must NOT become anchor tags');
  assert(!xssLink1.includes('<script>'), 'Script inside data: URL must remain escaped');

  const xssLink2 = f('[tricky](https://example.com/a"onclick="alert(1))');
  assert(!xssLink2.includes('<a ') && !xssLink2.includes('href='), 'Attribute injection inside https:// link must be rejected');

  const safeLink = f('See [Release](https://github.com/owner/app/releases/tag/v2.2.0)', 'Release');
  assert(safeLink.includes('href="https://github.com/owner/app/releases/tag/v2.2.0"'));
  assert(safeLink.includes('<mark class="release-search-mark">Release</mark>'));

  const entitySafeAmp = f('ZFS & Btrfs <pool> "alpha"', 'amp');
  assert(entitySafeAmp.includes('&amp;'), '&amp; entity must NOT be corrupted by search="amp"');
  assert(!entitySafeAmp.includes('&<mark'), 'Must never split &amp; into &<mark>amp</mark>;');

  const entitySafeLt = f('Value < 10 & > 5', 'lt');
  assert(entitySafeLt.includes('&lt;') && !entitySafeLt.includes('&<mark'), '&lt; entity must NOT be corrupted');

  const searchAmp = f('R&D team', '&');
  assert(searchAmp.includes('R<mark class="release-search-mark">&amp;</mark>D'), 'Literal & search should highlight &amp; cleanly');

  // 2. Render detail card checks: nested sub-bullets + invalid release_url rejection
  const detail220 = ctx.window.renderReleaseDetailCard(syntheticReleases[0], 'ZFS');
  assert(detail220.includes('<ul class="release-sublist">'), 'Nested sub-bullets must render in .release-sublist');
  assert(detail220.includes('Supports <code>q</code>'), 'Inline code in sub-bullet should render');
  assert(detail220.includes('href="https://github.com/owner/app/releases/tag/v2.2.0"'));
  assert(detail220.includes('<mark class="release-search-mark">ZFS</mark>'));

  const detail200 = ctx.window.renderReleaseDetailCard(syntheticReleases[1], '');
  assert(!detail200.includes('href="javascript:alert(1)"'), 'Unsafe release_url must be omitted');
  assert(!detail200.includes('GitHub Release'), 'Unsafe release_url must not render GitHub Release button');

  // 3. Entry points & view switching + /api/releases fetch (default check_remote=false)
  getEl('nav-release-notes-btn').dispatchEvent({{ type: 'click' }});
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(vm.runInContext('currentViewTab', ctx), 'releases');
  assert(!getEl('view-releases').classList.contains('hidden'));
  assert(getEl('nav-release-notes-btn').classList.contains('active'));
  assert.strictEqual(getEl('page-title').textContent, 'Release Notes & Changelog');
  assert(fetchCalls.some((u) => u === '/api/releases'), 'Opening view should fetch /api/releases without check_remote');
  assert(!fetchCalls.some((u) => u.includes('check_remote=true')), 'Initial load must NOT call check_remote=true');

  // Hero stats & version rail populated
  assert.strictEqual(getEl('releases-current-version').textContent, 'v2.2.0');
  assert.strictEqual(getEl('releases-current-commit').textContent, 'abc1234');
  assert.strictEqual(getEl('releases-total-count').textContent, '25 releases');
  assert.strictEqual(getEl('releases-count-all').textContent, '25');
  assert.strictEqual(getEl('releases-count-major').textContent, '1');
  assert.strictEqual(getEl('releases-count-minor').textContent, '1');
  assert.strictEqual(getEl('releases-count-patch').textContent, '23');
  assert(getEl('releases-version-list').innerHTML.includes('v2.2.0'));
  assert(getEl('releases-detail-pane').innerHTML.includes('Native ZFS &amp; Btrfs Storage Pool Monitoring'));

  // 4. Version selection & hash deep-linking
  ctx.window.selectReleaseVersion('2.0.0', true);
  assert.strictEqual(vm.runInContext('selectedReleaseVersion', ctx), '2.0.0');
  assert.strictEqual(ctx.window.location.hash, '#releases/v2.0.0');
  assert(getEl('releases-detail-pane').innerHTML.includes('Major Architecture Overhaul'));

  for (const [hashVal, expectedVer] of [
    ['#releases', null],
    ['#release-notes', null],
    ['#changelog', null],
    ['#releases/v1.0.22', '1.0.22'],
    ['#releases/2.0.0', '2.0.0'],
  ]) {{
    ctx.window.location.hash = hashVal;
    vm.runInContext('syncTabFromHash();', ctx);
    assert.strictEqual(vm.runInContext('currentViewTab', ctx), 'releases');
    if (expectedVer) {{
      assert.strictEqual(vm.runInContext('selectedReleaseVersion', ctx), expectedVer);
    }}
  }}

  // 5. Split <-> Timeline toggle & pagination (Load More)
  ctx.window.setReleasesViewMode('timeline');
  assert(getEl('releases-split-layout').classList.contains('hidden'));
  assert(!getEl('releases-timeline-layout').classList.contains('hidden'));
  assert(!getEl('btn-releases-load-more').classList.contains('hidden'), 'Load More button should appear for >20 releases');
  assert(getEl('btn-releases-load-more').textContent.includes('5 remaining'));
  getEl('btn-releases-load-more').dispatchEvent({{ type: 'click' }});
  assert(getEl('btn-releases-load-more').classList.contains('hidden'), 'Load More hides once all 25 releases are visible');

  // Switch back to Split Reader
  ctx.window.setReleasesViewMode('split');
  assert(!getEl('releases-split-layout').classList.contains('hidden'));
  assert(getEl('releases-timeline-layout').classList.contains('hidden'));

  // 6. Filtering + Empty State + Reset Filters
  const searchInput = getEl('releases-search-input');
  searchInput.value = 'NONEXISTENT_QUERY_XYZ';
  searchInput.dispatchEvent({{ type: 'input' }});
  assert(!getEl('releases-empty-state').classList.contains('hidden'), 'Empty state must be visible when zero releases match');
  assert(getEl('releases-split-layout').classList.contains('hidden'));

  getEl('btn-releases-reset-filters').dispatchEvent({{ type: 'click' }});
  assert(getEl('releases-empty-state').classList.contains('hidden'), 'Reset Filters must hide empty state');
  assert(!getEl('releases-split-layout').classList.contains('hidden'));
  assert.strictEqual(searchInput.value, '');

  // Bump filter pill click
  const majorPill = createMockElement('', 'BUTTON');
  majorPill.setAttribute('data-bump', 'major');
  getEl('releases-bump-filters').dispatchEvent({{ type: 'click', target: majorPill }});
  assert.strictEqual(vm.runInContext('releasesBumpFilter', ctx), 'major');
  assert(getEl('releases-detail-pane').innerHTML.includes('v2.0.0'));
  getEl('btn-releases-reset-filters').dispatchEvent({{ type: 'click' }});

  // 7. Copy Markdown button click via #view-releases delegated listener
  const copyBtn = createMockElement('', 'BUTTON');
  copyBtn.classList.add('btn-copy-release-md');
  copyBtn.setAttribute('data-release-version', '2.2.0');
  getEl('view-releases').dispatchEvent({{ type: 'click', target: copyBtn }});
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(copiedTexts.length, 1);
  assert(copiedTexts[0].includes('## [2.2.0] - 2026-12-14'));

  // 8. Keyboard '/' quick-search shortcut focuses #releases-search-input
  searchInput.focused = false;
  (docListeners['keydown'] || []).forEach((fn) => fn({{
    key: '/',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    target: mockDoc.body,
    preventDefault: () => {{}},
  }}));
  assert.strictEqual(searchInput.focused, true, 'Pressing / on #view-releases must focus #releases-search-input');

  // 9. Modal -> Full View handoff & Version Badge click/keyboard entry points
  vm.runInContext('switchViewTab("overview", false);', ctx);
  getEl('update-modal').classList.remove('hidden');
  getEl('modal-open-release-notes-btn').dispatchEvent({{ type: 'click' }});
  assert(getEl('update-modal').classList.contains('hidden'), 'Modal must close on Open Full View click');
  assert.strictEqual(vm.runInContext('currentViewTab', ctx), 'releases');

  vm.runInContext('switchViewTab("overview", false);', ctx);
  getEl('version-badge').dispatchEvent({{ type: 'keydown', key: 'Enter' }});
  assert.strictEqual(vm.runInContext('currentViewTab', ctx), 'releases');

  // 10. Update Callout sync via renderUpdateNotice() & remote check button
  ctx.renderUpdateNotice({{ update_available: true, current_version: '2.2.0', latest_version: '2.3.0', release_notes: '### Highlights\\n- Upgrade ready' }});
  assert(!getEl('releases-update-callout').classList.contains('hidden'));
  assert(getEl('releases-update-version-badge').textContent.includes('v2.3.0'));
  assert(getEl('releases-update-preview').innerHTML.includes('Upgrade ready'));

  ctx.renderUpdateNotice({{ update_available: false }});
  assert(getEl('releases-update-callout').classList.contains('hidden'));

  getEl('btn-releases-check-update').dispatchEvent({{ type: 'click' }});
  await new Promise((r) => setImmediate(r));
  assert(fetchCalls.some((u) => u.includes('/api/releases?check_remote=true')));
  assert(!getEl('releases-update-callout').classList.contains('hidden'));

  console.log('NODE_VM_RELEASE_NOTES_OK');
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("NODE_VM_RELEASE_NOTES_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
