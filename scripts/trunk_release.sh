#!/usr/bin/env bash
set -euo pipefail
export GH_PAGER=cat PAGER=cat GIT_PAGER=cat

usage() {
    cat <<'EOF'
Usage:
  Zero-Touch Mode (Recommended):
    ./scripts/trunk_release.sh <branch> "<summary>" [--body-file <file> | --notes "<markdown>"] [--dry-run]

  Legacy Explicit-Version Mode:
    ./scripts/trunk_release.sh <branch> <version> "<summary>" [--dry-run]

Arguments:
  <branch>     Short-lived PR branch matching (feat|fix|chore|refactor|docs|perf)/<slug>
               (release/*, main, and master are strictly rejected)
  <version>    (Legacy mode) Target release semver (e.g. 1.7.2) matching pyproject.toml and uv.lock
  <summary>    Concise release/PR title summary

Options:
  --body-file <file>   Markdown file to use as the PR body (Zero-Touch mode)
  --notes "<markdown>" Inline Markdown string to use as the PR body (Zero-Touch mode)
  --dry-run            Validate all safety guards and print planned steps without mutating git/gh
  -h, --help           Show this help message
EOF
}

DRY_RUN=false
BODY_FILE=""
NOTES_TEXT=""
HAS_NOTES=false
POSITIONAL=()

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        --body-file)
            if [ "$#" -lt 2 ]; then
                echo "ERROR: --body-file requires a file path argument." >&2
                exit 1
            fi
            BODY_FILE="$2"
            shift 2
            ;;
        --notes)
            if [ "$#" -lt 2 ]; then
                echo "ERROR: --notes requires a Markdown string argument." >&2
                exit 1
            fi
            NOTES_TEXT="$2"
            HAS_NOTES=true
            shift 2
            ;;
        -*)
            echo "ERROR: Unknown option '$1'" >&2
            usage >&2
            exit 1
            ;;
        *)
            POSITIONAL+=("$1")
            shift
            ;;
    esac
done

if [ "${#POSITIONAL[@]}" -eq 2 ]; then
    MODE="zero_touch"
    BRANCH="${POSITIONAL[0]}"
    VERSION=""
    SUMMARY="${POSITIONAL[1]}"
elif [ "${#POSITIONAL[@]}" -eq 3 ]; then
    MODE="legacy"
    BRANCH="${POSITIONAL[0]}"
    VERSION="${POSITIONAL[1]}"
    SUMMARY="${POSITIONAL[2]}"
else
    echo "ERROR: Expected 2 arguments (<branch> \"<summary>\") or 3 arguments (<branch> <version> \"<summary>\")." >&2
    usage >&2
    exit 1
fi

if [ -z "$SUMMARY" ]; then
    echo "ERROR: <summary> cannot be empty." >&2
    exit 1
fi

# 1. Strict Branch Naming Guard
if [[ "$BRANCH" == "main" || "$BRANCH" == "master" || "$BRANCH" == release/* ]]; then
    echo "ERROR: Trunk-based workflow forbids branch '$BRANCH'. Use feat/*, fix/*, chore/*, refactor/*, docs/*, or perf/*." >&2
    exit 1
fi
if [[ ! "$BRANCH" =~ ^(feat|fix|chore|refactor|docs|perf)/[a-z0-9][a-z0-9._-]*$ ]]; then
    echo "ERROR: Invalid branch name '$BRANCH'. Must match ^(feat|fix|chore|refactor|docs|perf)/[a-z0-9][a-z0-9._-]*$" >&2
    exit 1
fi

# 2. Strict Semver Validation (Legacy Mode only)
if [ "$MODE" = "legacy" ]; then
    if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "ERROR: Invalid version '$VERSION'. Must match semantic version X.Y.Z (e.g. 1.7.2)." >&2
        exit 1
    fi
fi

if [ -n "$BODY_FILE" ] && [ "$HAS_NOTES" = "true" ]; then
    echo "ERROR: Cannot specify both --body-file and --notes." >&2
    exit 1
fi
if [ -n "$BODY_FILE" ] && [ ! -s "$BODY_FILE" ]; then
    echo "ERROR: --body-file '$BODY_FILE' is missing or empty." >&2
    exit 1
fi

# Ensure we are at the git repository root
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -z "$REPO_ROOT" ]; then
    echo "ERROR: Must be executed inside a git repository." >&2
    exit 1
fi
cd "$REPO_ROOT"

# 3. Current Branch Guard
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$CURRENT_BRANCH" != "main" ] && [ "$CURRENT_BRANCH" != "$BRANCH" ]; then
    echo "ERROR: Refusing to start release from unrelated branch '$CURRENT_BRANCH'. Switch to 'main' (or '$BRANCH') first." >&2
    exit 1
fi

PYTHON_BIN=""
if [ -x "${REPO_ROOT}/.venv/bin/python" ]; then
    PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
else
    for py_cand in python3.12 python3.11 python3; do
        if command -v "$py_cand" >/dev/null 2>&1; then
            PYTHON_BIN="$(command -v "$py_cand")"
            break
        fi
    done
fi
if [ -z "$PYTHON_BIN" ]; then
    echo "ERROR: Python 3 interpreter not found." >&2
    exit 1
fi

if [ "$MODE" = "legacy" ]; then
    # 4. Version Parity Check (pyproject.toml + uv.lock)
    if [ ! -f "pyproject.toml" ] || [ ! -f "uv.lock" ]; then
        echo "ERROR: Missing pyproject.toml or uv.lock in repository root '$REPO_ROOT'." >&2
        exit 1
    fi

    "$PYTHON_BIN" - "$VERSION" <<'PYEOF'
import re
import sys

target = sys.argv[1]

def read_pyproject_version(path: str) -> str:
    try:
        import tomllib
        with open(path, "rb") as fh:
            return str(tomllib.load(fh).get("project", {}).get("version") or "")
    except ModuleNotFoundError:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        in_project = False
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("["):
                in_project = stripped == "[project]"
                continue
            if in_project:
                m = re.match(r'^version\s*=\s*["\']([^"\']+)["\']', stripped)
                if m:
                    return m.group(1)
        return ""

def check_uv_lock_version(path: str, expected: str) -> bool:
    try:
        import tomllib
        with open(path, "rb") as fh:
            lock_data = tomllib.load(fh)
        packages = lock_data.get("package", [])
        return any(
            isinstance(pkg, dict)
            and pkg.get("name") == "systemalerts"
            and str(pkg.get("version") or "") == expected
            for pkg in packages
        )
    except ModuleNotFoundError:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        blocks = re.split(r"(?m)^\[\[package\]\]\s*$", text)
        for block in blocks[1:]:
            name_m = re.search(r'(?m)^name\s*=\s*["\']([^"\']+)["\']', block)
            ver_m = re.search(r'(?m)^version\s*=\s*["\']([^"\']+)["\']', block)
            if name_m and ver_m and name_m.group(1) == "systemalerts" and ver_m.group(1) == expected:
                return True
        return False

py_ver = read_pyproject_version("pyproject.toml")
if py_ver != target:
    sys.stderr.write(
        f"ERROR: pyproject.toml version '{py_ver}' does not match requested release '{target}'.\n"
    )
    sys.exit(1)

if not check_uv_lock_version("uv.lock", target):
    sys.stderr.write(
        f"ERROR: uv.lock does not contain package 'systemalerts' at version '{target}'. Run 'uv lock' first.\n"
    )
    sys.exit(1)
PYEOF

    # 5. Curated Documentation Check
    if [ ! -s "RELEASE_NOTES.md" ]; then
        echo "ERROR: RELEASE_NOTES.md is missing or empty." >&2
        exit 1
    fi
    if [ ! -s "CHANGELOG.md" ]; then
        echo "ERROR: CHANGELOG.md is missing or empty." >&2
        exit 1
    fi
    if ! grep -Fq "[${VERSION}]" CHANGELOG.md; then
        echo "ERROR: CHANGELOG.md does not contain an entry header for [${VERSION}]." >&2
        exit 1
    fi
fi

# 6. Pre-flight Secret / Hygiene Check on already-staged files
check_staged_hygiene() {
    local bad_files
    bad_files="$(git diff --cached --name-only | grep -E '(^|/)\.env$|^\.agents/|^dist/|\.sqlite3$|\.key$' || true)"
    if [ -n "$bad_files" ]; then
        echo "ERROR: Refusing to release with sensitive/ignored files staged:" >&2
        echo "$bad_files" >&2
        exit 1
    fi
}
check_staged_hygiene

TEMP_BODY_FILE=""
cleanup() {
    if [ -n "$TEMP_BODY_FILE" ] && [ -f "$TEMP_BODY_FILE" ]; then
        rm -f "$TEMP_BODY_FILE"
    fi
}
trap cleanup EXIT

PREFIX="${BRANCH%%/*}"
if [ "$MODE" = "zero_touch" ]; then
    COMMIT_MSG="${PREFIX}: ${SUMMARY}"
    PR_TITLE="${PREFIX}: ${SUMMARY}"
    if [ -n "$BODY_FILE" ]; then
        PR_BODY_FILE="$BODY_FILE"
    else
        TEMP_BODY_FILE="$(mktemp)"
        if [ "$HAS_NOTES" = "true" ] && [ -n "$NOTES_TEXT" ]; then
            printf '%s\n' "$NOTES_TEXT" > "$TEMP_BODY_FILE"
        else
            printf '## Overview\n%s\n' "$SUMMARY" > "$TEMP_BODY_FILE"
        fi
        PR_BODY_FILE="$TEMP_BODY_FILE"
    fi
else
    COMMIT_MSG="${PREFIX}: ${SUMMARY} (v${VERSION})"
    PR_TITLE="v${VERSION}: ${SUMMARY}"
    PR_BODY_FILE="RELEASE_NOTES.md"
fi

echo "==> Trunk-Based Release Guards Passed (${MODE})"
echo "    Branch:  $BRANCH (from $CURRENT_BRANCH)"
if [ "$MODE" = "legacy" ]; then
    echo "    Version: v$VERSION"
else
    echo "    Version: auto-determined on main merge by CI & Auto-Release"
fi
echo "    Commit:  $COMMIT_MSG"
echo "    PR:      $PR_TITLE"

if [ "$DRY_RUN" = "true" ]; then
    echo "==> [DRY RUN] Would execute:"
    if [ "$CURRENT_BRANCH" = "main" ]; then
        echo "    git checkout -b $BRANCH"
    fi
    echo "    git add -A && git reset -q -- .env .agents dist '*.sqlite3' '*.key'"
    echo "    git commit -m \"$COMMIT_MSG\""
    echo "    git push -u origin $BRANCH"
    echo "    gh pr create --title \"$PR_TITLE\" --body-file $PR_BODY_FILE --base main --head $BRANCH"
    echo "    gh pr merge <PR_NUM> --auto --merge --delete-branch || true"
    echo "    watch PR CI (.agents/skills/check-ci/scripts/check_ci.py --watch or gh pr checks --watch)"
    echo "    gh pr merge <PR_NUM> --merge --delete-branch (if not yet MERGED)"
    echo "    git checkout main && git pull origin main --tags && git branch -d $BRANCH"
    if [ "$MODE" = "zero_touch" ]; then
        echo "    watch main CI & Auto-Release, pull bot version bump commit/tag, and verify gh release view v<RESOLVED_VER>"
    else
        echo "    watch main release CI & verify gh release view v${VERSION}"
    fi
    exit 0
fi

if ! command -v gh >/dev/null 2>&1; then
    echo "ERROR: GitHub CLI ('gh') is required to create and merge release PRs." >&2
    exit 1
fi

if [ "$CURRENT_BRANCH" = "main" ]; then
    echo "==> Creating branch $BRANCH..."
    git checkout -b "$BRANCH"
fi

echo "==> Staging release changes safely (excluding .env, .agents/, dist/, *.sqlite3, *.key)..."
git add -A
git reset -q -- .env .agents dist '*.sqlite3' '*.key' 2>/dev/null || true
check_staged_hygiene

if ! git diff --cached --quiet; then
    echo "==> Committing release changes..."
    git commit -m "$COMMIT_MSG"
else
    echo "==> Working tree has no new staged diff; pushing existing commits on $BRANCH..."
fi

echo "==> Pushing $BRANCH to origin..."
git push -u origin "$BRANCH"

echo "==> Opening Pull Request to main..."
PR_URL="$(gh pr create --title "$PR_TITLE" --body-file "$PR_BODY_FILE" --base main --head "$BRANCH")"
echo "    PR created: $PR_URL"

PR_NUM="$(printf '%s' "$PR_URL" | sed -E 's#.*/([0-9]+)/*$#\1#' | tr -d '[:space:]')"
if [[ ! "$PR_NUM" =~ ^[0-9]+$ ]]; then
    PR_NUM="$(gh pr view "$BRANCH" --json number -q .number 2>/dev/null || true)"
fi
if [[ ! "$PR_NUM" =~ ^[0-9]+$ ]]; then
    echo "ERROR: Could not determine PR number from '$PR_URL'." >&2
    exit 1
fi

echo "==> Enabling auto-merge (best-effort) on PR #$PR_NUM..."
gh pr merge "$PR_NUM" --auto --merge --delete-branch >/dev/null 2>&1 || true

echo "==> Watching PR #$PR_NUM CI checks..."
PR_HEAD_SHA="$(git rev-parse HEAD)"
if [ -f ".agents/skills/check-ci/scripts/check_ci.py" ]; then
    "$PYTHON_BIN" .agents/skills/check-ci/scripts/check_ci.py --watch --sha "$PR_HEAD_SHA" --branch "$BRANCH"
else
    gh pr checks "$PR_NUM" --watch
fi

PR_STATE="$(gh pr view "$PR_NUM" --json state -q .state 2>/dev/null || echo "")"
if [ "$PR_STATE" != "MERGED" ]; then
    echo "==> Merging PR #$PR_NUM and deleting remote branch..."
    gh pr merge "$PR_NUM" --merge --delete-branch
fi

echo "==> Switching back to main and syncing..."
git checkout main
git pull origin main --tags
git branch -d "$BRANCH" || true

VIGIL_RELEASE_SLEEP="${VIGIL_RELEASE_SLEEP:-5}"
if [ "$VIGIL_RELEASE_SLEEP" -gt 0 ] 2>/dev/null; then
    sleep "$VIGIL_RELEASE_SLEEP"
fi

MAIN_HEAD_SHA="$(git rev-parse HEAD)"
if [ -f ".agents/skills/check-ci/scripts/check_ci.py" ]; then
    echo "==> Watching release workflow on main..."
    "$PYTHON_BIN" .agents/skills/check-ci/scripts/check_ci.py --watch --sha "$MAIN_HEAD_SHA" --branch main
fi

if [ "$MODE" = "zero_touch" ]; then
    echo "==> Syncing bot release commit and tag from origin/main..."
    git pull origin main --tags
    if [ -f ".github/scripts/release_helper.py" ]; then
        RESOLVED_VER="$("$PYTHON_BIN" .github/scripts/release_helper.py get-version)"
    else
        RESOLVED_VER="$("$PYTHON_BIN" -c 'import re; t=open("pyproject.toml", encoding="utf-8").read(); m=re.search(r"^version\s*=\s*\"([^\"]+)\"", t, re.M); print(m.group(1) if m else "0.1.0")')"
    fi
    echo "==> Verifying GitHub Release v${RESOLVED_VER}..."
    gh release view "v${RESOLVED_VER}" --json tagName,url,assets | cat
else
    echo "==> Pulling release tag and verifying GitHub Release v${VERSION}..."
    git pull origin main --tags
    gh release view "v${VERSION}" --json tagName,url,assets | cat
fi
git branch -a
