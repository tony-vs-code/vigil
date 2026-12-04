#!/usr/bin/env bash
set -euo pipefail
umask 022

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

VERSION="$(python3 -c '
import re
try:
    import tomllib
    with open("pyproject.toml", "rb") as f:
        print(tomllib.load(f)["project"]["version"])
except ModuleNotFoundError:
    with open("pyproject.toml", "r", encoding="utf-8") as f:
        in_project = False
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("["):
                in_project = s == "[project]"
                continue
            if in_project:
                m = re.match(r"^version\s*=\s*[\x27\"]([^\x27\"]+)[\x27\"]", s)
                if m:
                    print(m.group(1))
                    break
')"

if [ -z "$VERSION" ]; then
    echo "Failed to read version from pyproject.toml" >&2
    exit 1
fi

if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "dpkg-deb not found; please install dpkg" >&2
    exit 1
fi

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

PKG_ROOT="${STAGE_DIR}/vigil_${VERSION}_all"
mkdir -p \
    "${PKG_ROOT}/DEBIAN" \
    "${PKG_ROOT}/opt/vigil" \
    "${PKG_ROOT}/lib/systemd/system" \
    "${PKG_ROOT}/etc/vigil"

# Stage application runtime files
cp -a "${ROOT_DIR}/main.py" "${PKG_ROOT}/opt/vigil/"
cp -a "${ROOT_DIR}/api.py" "${PKG_ROOT}/opt/vigil/"
cp -a "${ROOT_DIR}/pyproject.toml" "${PKG_ROOT}/opt/vigil/"
if [ -d "${ROOT_DIR}/static" ]; then
    cp -a "${ROOT_DIR}/static" "${PKG_ROOT}/opt/vigil/"
fi
if [ -f "${ROOT_DIR}/README.md" ]; then
    cp -a "${ROOT_DIR}/README.md" "${PKG_ROOT}/opt/vigil/"
fi

# Stage systemd service & sudoers example
cp -a "${ROOT_DIR}/systemd/vigil.service" "${PKG_ROOT}/lib/systemd/system/vigil.service"
cp -a "${ROOT_DIR}/packaging/debian/vigil.sudoers.example" "${PKG_ROOT}/etc/vigil/vigil.sudoers.example"
chmod 0644 "${PKG_ROOT}/lib/systemd/system/vigil.service" "${PKG_ROOT}/etc/vigil/vigil.sudoers.example"

# Stage Debian control metadata and maintainer scripts
sed "s/@VERSION@/${VERSION}/g" "${ROOT_DIR}/packaging/debian/control.in" > "${PKG_ROOT}/DEBIAN/control"
cp -a "${ROOT_DIR}/packaging/debian/postinst" "${PKG_ROOT}/DEBIAN/postinst"
cp -a "${ROOT_DIR}/packaging/debian/prerm" "${PKG_ROOT}/DEBIAN/prerm"
cp -a "${ROOT_DIR}/packaging/debian/postrm" "${PKG_ROOT}/DEBIAN/postrm"
chmod 0755 "${PKG_ROOT}" "${PKG_ROOT}/DEBIAN" "${PKG_ROOT}/DEBIAN/postinst" "${PKG_ROOT}/DEBIAN/prerm" "${PKG_ROOT}/DEBIAN/postrm"
chmod 0644 "${PKG_ROOT}/DEBIAN/control"

mkdir -p "${ROOT_DIR}/dist"
OUT_DEB="${ROOT_DIR}/dist/vigil_${VERSION}_all.deb"

if dpkg-deb --help 2>&1 | grep -q -- '--root-owner-group'; then
    dpkg-deb --build --root-owner-group "$PKG_ROOT" "$OUT_DEB"
else
    dpkg-deb --build "$PKG_ROOT" "$OUT_DEB"
fi

echo "Built Debian package: ${OUT_DEB}"
