#!/usr/bin/env python3
"""Helper script for GitHub Actions CI/CD Zero-Touch release workflow."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"

_CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(?:feat|fix|chore|refactor|docs|perf|ci|build|test)(?:\([^)]*\))?!?\s*:\s*",
    re.IGNORECASE,
)
_BREAKING_BANG_RE = re.compile(
    r"^[a-zA-Z0-9_-]+(?:\([^)]*\))?!\s*:",
)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"(`+)[^\n]*?\1")
_BREAKING_FOOTER_RE = re.compile(r"(?m)^[ \t]*BREAKING[ -]CHANGE\s*:\s*\S")
_MERGE_BRANCH_RE = re.compile(
    r"^Merge pull request #\d+ from [^/\s]+/([^\s]+)",
)


def _has_breaking_change_footer(text: str) -> bool:
    """Return True if text has a real Conventional Commits BREAKING CHANGE footer outside code blocks."""
    if not text:
        return False
    cleaned = _FENCED_CODE_RE.sub("", text)
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    return bool(_BREAKING_FOOTER_RE.search(cleaned))


def _resolve_pyproject_path(repo_root: Optional[Path] = None) -> Path:
    if repo_root is None or repo_root == REPO_ROOT:
        return PYPROJECT_PATH
    return Path(repo_root) / "pyproject.toml"


def get_current_version(repo_root: Path = REPO_ROOT) -> str:
    text = _resolve_pyproject_path(repo_root).read_text(encoding="utf-8")
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            m = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if m:
                return m.group(1)
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else "0.1.0"


def calculate_next_patch(current_ver: str) -> str:
    cur = current_ver.lstrip("v")
    parts = cur.split(".")
    if len(parts) == 3 and parts[2].isdigit():
        parts[2] = str(int(parts[2]) + 1)
        return ".".join(parts)
    return f"{cur}.1"


def calculate_next_version(current_ver: str, bump_kind: str) -> str:
    cur = (current_ver or "").strip().lstrip("v")
    kind = (bump_kind or "patch").strip().lower()
    if kind == "none":
        return cur

    parts = cur.split(".")
    if (
        len(parts) >= 3
        and parts[0].isdigit()
        and parts[1].isdigit()
        and (m_patch := re.match(r"^(\d+)", parts[2])) is not None
    ):
        major = int(parts[0])
        minor = int(parts[1])
        patch = int(m_patch.group(1))
        if kind == "major":
            return f"{major + 1}.0.0"
        if kind == "minor":
            return f"{major}.{minor + 1}.0"
        return f"{major}.{minor}.{patch + 1}"

    return calculate_next_patch(cur)


def bump_patch_version(current_ver: str, repo_root: Path = REPO_ROOT) -> str:
    new_ver = calculate_next_patch(current_ver)
    pyproject_path = _resolve_pyproject_path(repo_root)
    text = pyproject_path.read_text(encoding="utf-8")
    updated = re.sub(
        r'^version\s*=\s*"[^"]+"',
        f'version = "{new_ver}"',
        text,
        count=1,
        flags=re.MULTILINE,
    )
    pyproject_path.write_text(updated, encoding="utf-8")
    return new_ver


def detect_bump_kind(
    *,
    branch: str = "",
    pr_title: str = "",
    pr_body: str = "",
    labels: list[str] | None = None,
    commit_messages: list[str] | None = None,
    head_subject: str = "",
) -> str:
    head_subj = (head_subject or "").strip()
    title_str = (pr_title or "").strip()
    body_str = (pr_body or "").strip()
    msgs = [str(m).strip() for m in (commit_messages or []) if str(m).strip()]
    labels_lower = {
        str(lbl).strip().lower() for lbl in (labels or []) if str(lbl).strip()
    }

    branch_str = (branch or "").strip()
    if not branch_str and head_subj:
        m = _MERGE_BRANCH_RE.match(head_subj)
        if m:
            branch_str = m.group(1).strip()

    # 1. Skip / Loop Prevention
    if head_subj.lower().startswith("chore(release):"):
        return "none"
    skip_markers = ("[skip release]", "[no release]", "[skip ci]")
    for text_to_check in (head_subj.lower(), title_str.lower()):
        if any(marker in text_to_check for marker in skip_markers):
            return "none"
    if "skip-release" in labels_lower or "no-release" in labels_lower:
        return "none"

    # 2. Explicit Label Override
    if "release:major" in labels_lower:
        return "major"
    if "release:minor" in labels_lower:
        return "minor"
    if "release:patch" in labels_lower:
        return "patch"

    # 3. Breaking / Major Detection
    if _has_breaking_change_footer(body_str) or any(
        _has_breaking_change_footer(msg) for msg in msgs
    ):
        return "major"
    if _BREAKING_BANG_RE.match(title_str) or _BREAKING_BANG_RE.match(head_subj):
        return "major"

    # 4. Feature / Minor Detection
    if branch_str.startswith("feat/"):
        return "minor"
    if re.match(r"^feat(?:\(|:)", title_str, re.IGNORECASE):
        return "minor"
    for msg in msgs:
        first_line = msg.splitlines()[0].strip()
        if first_line.startswith("Merge pull request ") or first_line.startswith("Merge branch "):
            continue
        if first_line.lower().startswith("chore(release):"):
            continue
        if re.match(r"^feat(?:\(|:)", first_line, re.IGNORECASE):
            return "minor"

    # 5. Default Patch
    return "patch"


def update_version_files(new_ver: str, repo_root: Path = REPO_ROOT) -> None:
    clean_ver = new_ver.strip().lstrip("v")
    pyproject_path = _resolve_pyproject_path(repo_root)
    py_text = pyproject_path.read_text(encoding="utf-8")

    # Update version inside [project] section only
    lines = py_text.splitlines(keepends=True)
    in_project = False
    replaced = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            in_project = stripped == "[project]"
            continue
        if in_project and re.match(r'^version\s*=\s*"[^"]+"', stripped):
            lines[idx] = re.sub(
                r'^(version\s*=\s*")([^"]+)(")',
                rf"\g<1>{clean_ver}\g<3>",
                line,
                count=1,
            )
            replaced = True
            break
    if not replaced:
        updated_py = re.sub(
            r'^version\s*=\s*"[^"]+"',
            f'version = "{clean_ver}"',
            py_text,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        updated_py = "".join(lines)
    pyproject_path.write_text(updated_py, encoding="utf-8")

    uv_lock_path = Path(repo_root) / "uv.lock"
    if uv_lock_path.is_file():
        lock_text = uv_lock_path.read_text(encoding="utf-8")
        parts = re.split(r"(?m)(?=^\[\[package\]\]\s*$)", lock_text)
        for idx, block in enumerate(parts):
            if re.search(r'(?m)^name\s*=\s*"systemalerts"\s*$', block):
                parts[idx] = re.sub(
                    r'(?m)^(version\s*=\s*")([^"]+)(")',
                    rf"\g<1>{clean_ver}\g<3>",
                    block,
                    count=1,
                )
                break
        uv_lock_path.write_text("".join(parts), encoding="utf-8")


def _clean_summary_text(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"^v?\d+\.\d+\.\d+\s*[:\-–—]\s*", "", text)
    text = _CONVENTIONAL_PREFIX_RE.sub("", text)
    text = re.sub(r"\s*\(v?\d+\.\d+\.\d+\)\s*$", "", text)
    text = re.sub(r"\s*\[(?:skip ci|skip release|no release)\]\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:^|\s)[0-9a-f]{7,40}(?=\s|$)", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _clean_commit_subjects(commit_subjects: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for subj in commit_subjects or []:
        s = (subj or "").strip().splitlines()[0].strip() if subj else ""
        if not s:
            continue
        lower = s.lower()
        if (
            lower.startswith("merge pull request ")
            or lower.startswith("merge branch ")
            or lower.startswith("chore(release):")
        ):
            continue
        item = _clean_summary_text(s)
        if item and item.lower() not in seen:
            seen.add(item.lower())
            cleaned.append(item)
    return cleaned


def _strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def _has_structured_markdown(body: str) -> bool:
    if not body:
        return False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("## Overview") or s.startswith("## Highlights") or s.startswith("### "):
            return True
        if re.match(r"^[-*]\s+\S+", s):
            return True
    return False


def _categorize_bullet(text: str, raw_hint: str = "") -> str:
    combined = f"{raw_hint} {text}".lower()
    if re.search(r"\b(fix|fixed|fixes|bug|patch|harden|hardening|prevent|resolve|regression|guard|error|crash|stale)\b", combined):
        return "fixed"
    if re.search(r"\b(add|added|new|support|implement|introduce|enable|feat|upgrade|gpu|live|stream|multi-vendor)\b", combined):
        return "added"
    return "changed"


def generate_release_docs(
    *,
    new_ver: str,
    pr_title: str = "",
    pr_body: str = "",
    pr_number: Optional[int] = None,
    branch: str = "",
    commit_subjects: list[str] | None = None,
    release_date: Optional[str] = None,
    repo_root: Path = REPO_ROOT,
) -> tuple[str, str]:
    clean_ver = new_ver.strip().lstrip("v")
    date_str = release_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cleaned_commits = _clean_commit_subjects(commit_subjects)

    clean_title = _clean_summary_text(pr_title)
    if not clean_title and cleaned_commits:
        clean_title = cleaned_commits[0]
    if not clean_title and branch:
        slug = branch.split("/", 1)[-1].replace("-", " ").replace("_", " ").strip()
        if slug:
            clean_title = slug.capitalize()
    if not clean_title:
        clean_title = "Maintenance & Reliability Release"

    normalized_body = _strip_html_comments((pr_body or "").replace("\r\n", "\n")).strip()
    release_header = f"# Release v{clean_ver}: {clean_title}"

    if _has_structured_markdown(normalized_body):
        body_lines = normalized_body.splitlines()
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        if body_lines and body_lines[0].strip().startswith("# "):
            body_lines.pop(0)
            while body_lines and not body_lines[0].strip():
                body_lines.pop(0)
        body_section = "\n".join(body_lines).strip()
        if body_section:
            release_notes_text = f"{release_header}\n\n{body_section}\n"
        else:
            release_notes_text = f"{release_header}\n\n## Overview\nVigil v{clean_ver} delivers {clean_title}.\n"
    else:
        overview_text = normalized_body if normalized_body else f"Vigil v{clean_ver} delivers {clean_title}."
        if pr_number:
            overview_text = f"{overview_text} (#{pr_number})"

        highlights: list[str] = []
        fixes: list[str] = []
        for raw_subj in commit_subjects or []:
            s = (raw_subj or "").strip().splitlines()[0].strip() if raw_subj else ""
            if not s:
                continue
            low = s.lower()
            if low.startswith("merge pull request ") or low.startswith("merge branch ") or low.startswith("chore(release):"):
                continue
            item = _clean_summary_text(s)
            if not item:
                continue
            cat = _categorize_bullet(item, s)
            bullet = f"- {item}"
            if cat == "fixed":
                if bullet not in fixes:
                    fixes.append(bullet)
            else:
                if bullet not in highlights:
                    highlights.append(bullet)

        if not highlights and not fixes:
            if _categorize_bullet(clean_title, f"{branch} {pr_title}") == "fixed":
                fixes.append(f"- {clean_title}")
            else:
                highlights.append(f"- {clean_title}")
        if not highlights:
            highlights.append(f"- {clean_title}")
        if not fixes:
            fixes.append("- Stability, hygiene, and automated CI validation improvements.")

        release_notes_text = (
            f"{release_header}\n\n"
            f"## Overview\n{overview_text}\n\n"
            f"## Highlights & Enhancements\n" + "\n".join(highlights) + "\n\n"
            f"## Reliability & Fixes\n" + "\n".join(fixes) + "\n"
        )

    root_path = Path(repo_root)
    (root_path / "RELEASE_NOTES.md").write_text(release_notes_text, encoding="utf-8")

    # Build categorized CHANGELOG entry
    added_bullets: list[str] = []
    fixed_bullets: list[str] = []
    changed_bullets: list[str] = []

    current_section_hint = ""
    extracted_bullets: list[tuple[str, str]] = []
    for line in release_notes_text.splitlines():
        s = line.strip()
        if s.startswith("## ") or s.startswith("### "):
            current_section_hint = s.lstrip("#").strip()
            continue
        m_bullet = re.match(r"^[-*]\s+(.+)$", s)
        if m_bullet:
            b_text = m_bullet.group(1).strip()
            if b_text:
                extracted_bullets.append((b_text, current_section_hint))

    if extracted_bullets:
        seen_b: set[str] = set()
        for b_text, sec_hint in extracted_bullets:
            if b_text.lower() in seen_b:
                continue
            seen_b.add(b_text.lower())
            cat = _categorize_bullet(b_text, f"{sec_hint} {branch} {pr_title}")
            line_item = f"- {b_text}"
            if cat == "added":
                added_bullets.append(line_item)
            elif cat == "fixed":
                fixed_bullets.append(line_item)
            else:
                changed_bullets.append(line_item)
    else:
        cat = _categorize_bullet(clean_title, f"{branch} {pr_title}")
        line_item = f"- {clean_title}"
        if cat == "added":
            added_bullets.append(line_item)
        elif cat == "fixed":
            fixed_bullets.append(line_item)
        else:
            changed_bullets.append(line_item)

    entry_lines = [f"## [{clean_ver}] - {date_str}"]
    if added_bullets:
        entry_lines.append("### Added")
        entry_lines.extend(added_bullets)
    if fixed_bullets:
        if len(entry_lines) > 1:
            entry_lines.append("")
        entry_lines.append("### Fixed")
        entry_lines.extend(fixed_bullets)
    if changed_bullets:
        if len(entry_lines) > 1:
            entry_lines.append("")
        entry_lines.append("### Changed")
        entry_lines.extend(changed_bullets)
    changelog_entry_text = "\n".join(entry_lines).rstrip() + "\n"

    changelog_path = root_path / "CHANGELOG.md"
    if changelog_path.is_file():
        existing_cl = changelog_path.read_text(encoding="utf-8")
        if f"## [{clean_ver}]" not in existing_cl:
            m_first = re.search(r"(?m)^## \[", existing_cl)
            if m_first:
                prefix = existing_cl[: m_first.start()].rstrip()
                rest = existing_cl[m_first.start() :].lstrip()
                updated_cl = f"{prefix}\n\n{changelog_entry_text}\n{rest}"
            else:
                updated_cl = f"{existing_cl.rstrip()}\n\n{changelog_entry_text}"
            changelog_path.write_text(updated_cl, encoding="utf-8")
    else:
        changelog_path.write_text(
            "# Changelog\n\nAll notable changes to the SystemAlerts project are documented in this file.\n\n"
            + changelog_entry_text,
            encoding="utf-8",
        )

    return release_notes_text, changelog_entry_text


def _run_git(repo_root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _parse_pr_json(pr_json_arg: str) -> dict[str, object]:
    if not pr_json_arg:
        return {}
    raw = pr_json_arg.strip()
    cand_path = Path(raw)
    if cand_path.is_file():
        raw = cand_path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    if isinstance(parsed, list):
        return parsed[0] if parsed and isinstance(parsed[0], dict) else {}
    if isinstance(parsed, dict):
        return parsed
    return {}


def _write_github_output(github_output: str, values: dict[str, str]) -> None:
    if not github_output:
        return
    out_path = Path(github_output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8") as fh:
        for k, v in values.items():
            clean_val = str(v).replace("\r", " ").replace("\n", " ")
            fh.write(f"{k}={clean_val}\n")


def _prepare_auto_release(
    *,
    pr_json: str = "",
    force_patch: bool = False,
    repo_root: Path = REPO_ROOT,
    github_output: str = "",
) -> dict[str, object]:
    pr_meta = _parse_pr_json(pr_json)
    pr_number_raw = pr_meta.get("number")
    pr_number = int(pr_number_raw) if isinstance(pr_number_raw, int) else None
    pr_title = str(pr_meta.get("title") or "")
    pr_body = str(pr_meta.get("body") or "")
    branch = str(pr_meta.get("headRefName") or "")
    raw_labels = pr_meta.get("labels") or []
    labels = [
        str(lbl.get("name") if isinstance(lbl, dict) else lbl)
        for lbl in raw_labels
        if lbl is not None
    ]

    head_subject = _run_git(repo_root, "log", "-1", "--pretty=%s")
    last_tag = _run_git(repo_root, "describe", "--tags", "--abbrev=0", "--match", "v*")
    if last_tag:
        raw_log = _run_git(repo_root, "log", f"{last_tag}..HEAD", "--pretty=%s")
    else:
        raw_log = _run_git(repo_root, "log", "-n", "20", "--pretty=%s")
    commit_subjects = [line.strip() for line in raw_log.splitlines() if line.strip()]

    current_ver = get_current_version(repo_root=repo_root)
    bump_kind = detect_bump_kind(
        branch=branch,
        pr_title=pr_title,
        pr_body=pr_body,
        labels=labels,
        commit_messages=commit_subjects,
        head_subject=head_subject,
    )

    is_release_loop = head_subject.strip().lower().startswith("chore(release):")
    if bump_kind == "none" and force_patch and not is_release_loop:
        bump_kind = "patch"

    if bump_kind == "none":
        result: dict[str, object] = {
            "skip_release": True,
            "bump_kind": "none",
            "current_ver": current_ver,
            "new_ver": current_ver,
        }
        _write_github_output(
            github_output,
            {"skip_release": "true", "bump_kind": "none", "new_ver": current_ver},
        )
        return result

    new_ver = calculate_next_version(current_ver, bump_kind)
    update_version_files(new_ver, repo_root=repo_root)
    generate_release_docs(
        new_ver=new_ver,
        pr_title=pr_title,
        pr_body=pr_body,
        pr_number=pr_number,
        branch=branch,
        commit_subjects=commit_subjects,
        repo_root=repo_root,
    )
    result = {
        "skip_release": False,
        "bump_kind": bump_kind,
        "current_ver": current_ver,
        "new_ver": new_ver,
    }
    _write_github_output(
        github_output,
        {"skip_release": "false", "bump_kind": bump_kind, "new_ver": new_ver},
    )
    return result


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        print(
            "Usage: release_helper.py [get-version | bump-patch [current_ver] | prepare-auto-release ...]",
            file=sys.stderr,
        )
        return 1

    action = args_list[0]
    if action == "get-version":
        print(get_current_version())
        return 0
    if action == "bump-patch":
        cur = args_list[1] if len(args_list) > 1 else get_current_version()
        print(bump_patch_version(cur))
        return 0
    if action == "prepare-auto-release":
        parser = argparse.ArgumentParser(prog="release_helper.py prepare-auto-release")
        parser.add_argument("--pr-json", default="")
        parser.add_argument("--force-patch", action="store_true")
        parser.add_argument("--repo-root", default=str(REPO_ROOT))
        parser.add_argument("--github-output", default="")
        parsed = parser.parse_args(args_list[1:])
        res = _prepare_auto_release(
            pr_json=parsed.pr_json,
            force_patch=parsed.force_patch,
            repo_root=Path(parsed.repo_root).resolve(),
            github_output=parsed.github_output,
        )
        print(json.dumps(res))
        return 0

    print(f"Unknown action: {action}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
