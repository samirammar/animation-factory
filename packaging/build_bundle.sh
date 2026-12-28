#!/usr/bin/env bash
# Build a self-contained Fedora Linux x86_64 desktop bundle for Animation Factory.
#
# The bundle contains a private CPython 3.12 runtime, a relocatable virtual
# environment with locked runtime dependencies, the Flet desktop client, the
# application wheel, launcher, desktop entry, icons, and installer. Runtime use
# requires no repository checkout, no network access, and no system Python
# packages.
set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"

VERSION="${VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -n 1)}"
DIST_DIR="${DIST_DIR:-$ROOT/dist}"
BUILD_ROOT="${BUILD_ROOT:-$ROOT/build/fedora-bundle}"
BUNDLE_NAME="animation-factory-${VERSION}-linux-x86_64"
STAGE="$BUILD_ROOT/$BUNDLE_NAME"
APP_DIR="$STAGE/lib/animation-factory"

rm -rf "$STAGE"
mkdir -p "$APP_DIR" "$STAGE/bin" "$STAGE/share/applications" \
    "$STAGE/share/icons/hicolor/256x256/apps" \
    "$STAGE/share/icons/hicolor/scalable/apps"

echo "==> Resolving Python 3.12 runtime"
PY_PREFIX=$(uv run --frozen python -c 'import sys; print(sys.base_prefix)' | tail -n 1)
PY_BIN="$PY_PREFIX/bin/python3.12"
if [ ! -x "$PY_BIN" ]; then
    echo "error: Python 3.12 interpreter not found at $PY_BIN" >&2
    exit 1
fi

echo "==> Copying private Python runtime (version $("$PY_BIN" --version))"
mkdir -p "$APP_DIR/runtime/python"
cp -a "$PY_PREFIX/." "$APP_DIR/runtime/python/"

echo "==> Creating relocatable virtual environment"
uv venv --relocatable --python "$PY_BIN" "$APP_DIR/venv" >/dev/null
# Make the environment independent of build-machine absolute paths.
ln -sfn ../../runtime/python/bin/python3.12 "$APP_DIR/venv/bin/python"
ln -sfn python "$APP_DIR/venv/bin/python3"
ln -sfn python "$APP_DIR/venv/bin/python3.12"
sed -i "s|^home = .*|home = ../../runtime/python/bin|" "$APP_DIR/venv/pyvenv.cfg"
rm -f "$APP_DIR/venv/bin/activate" "$APP_DIR/venv/bin/activate.csh" \
      "$APP_DIR/venv/bin/activate.fish" "$APP_DIR/venv/bin/Activate.ps1"

echo "==> Installing locked runtime dependencies"
REQ_FILE="$BUILD_ROOT/requirements.txt"
uv export --frozen --no-dev --no-hashes --no-header --no-annotate \
    --no-emit-project --output-file "$REQ_FILE" >/dev/null
uv pip install --python "$APP_DIR/venv/bin/python" --requirements "$REQ_FILE" >/dev/null

echo "==> Building and installing application wheel"
WHEEL_DIR="$BUILD_ROOT/wheels"
rm -rf "$WHEEL_DIR"
uv build --wheel --out-dir "$WHEEL_DIR" "$ROOT" >/dev/null
WHEEL=$(find "$WHEEL_DIR" -maxdepth 1 -name 'animation_factory-*.whl' -print -quit)
if [ -z "$WHEEL" ]; then
    echo "error: application wheel was not built" >&2
    exit 1
fi
uv pip install --python "$APP_DIR/venv/bin/python" --no-deps "$WHEEL" >/dev/null

echo "==> Bundling Flet desktop client"
CLIENT_CACHE=$(uv run --frozen python -c 'import flet_desktop; print(flet_desktop.ensure_client_cached())' | tail -n 1)
if [ ! -x "$CLIENT_CACHE/flet/flet" ]; then
    echo "error: Flet desktop client not found in $CLIENT_CACHE" >&2
    exit 1
fi
mkdir -p "$APP_DIR/flet-client"
cp -a "$CLIENT_CACHE/flet/." "$APP_DIR/flet-client/"

echo "==> Adding launcher, desktop entry, icons, and installer"
cp "$ROOT/packaging/launch.sh" "$APP_DIR/launch.sh"
chmod 755 "$APP_DIR/launch.sh" "$APP_DIR/flet-client/flet"
cp "$ROOT/packaging/launcher.sh" "$STAGE/bin/animation-factory"
chmod 755 "$STAGE/bin/animation-factory"
cp "$ROOT/packaging/animation-factory.desktop" "$STAGE/share/applications/animation-factory.desktop"
cp "$ROOT/packaging/icons/animation-factory.png" "$STAGE/share/icons/hicolor/256x256/apps/animation-factory.png"
cp "$ROOT/packaging/icons/animation-factory.svg" "$STAGE/share/icons/hicolor/scalable/apps/animation-factory.svg"
cp "$ROOT/packaging/install.sh" "$STAGE/install.sh"
chmod 755 "$STAGE/install.sh"
cp "$ROOT/README.md" "$STAGE/README.md"
cp "$ROOT/CHANGELOG.md" "$STAGE/CHANGELOG.md"
mkdir -p "$STAGE/docs"
cp "$ROOT/docs/schema-reference.md" "$STAGE/docs/schema-reference.md"
cp "$ROOT/docs/performance.md" "$STAGE/docs/performance.md"
cp "$ROOT/packaging/README.md" "$STAGE/docs/packaging.md"

echo "==> Verifying bundle self-containment"
BUNDLE_PARENT=$(CDPATH= cd -- "$STAGE" && pwd)
(
    cd /tmp
    env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT/fake-home" \
        PYTHONPATH= PYTHONHOME= \
        "$BUNDLE_PARENT/bin/animation-factory" --version
)

echo "==> Creating tarball"
mkdir -p "$DIST_DIR"
TARBALL="$DIST_DIR/${BUNDLE_NAME}.tar.gz"
tar --sort=name --owner=0 --group=0 --numeric-owner \
    -C "$BUILD_ROOT" -cf - "$BUNDLE_NAME" | gzip -n -9 > "$TARBALL"
echo "Built: $TARBALL"
echo "Size:  $(du -h "$TARBALL" | cut -f1)"
