#!/bin/sh
# Install an extracted Animation Factory bundle for the current user or a prefix.
set -eu

PREFIX="${HOME}/.local"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --prefix)
            [ "$#" -ge 2 ] || { echo "error: --prefix requires a path" >&2; exit 2; }
            PREFIX="$2"
            shift 2
            ;;
        --prefix=*)
            PREFIX="${1#--prefix=}"
            shift
            ;;
        -h|--help)
            echo "Usage: ./install.sh [--prefix PATH]   (default: \$HOME/.local)"
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            exit 2
            ;;
    esac
done

BUNDLE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$PREFIX"
PREFIX=$(CDPATH= cd -- "$PREFIX" && pwd)
APP_DEST="$PREFIX/lib/animation-factory"
BIN_DIR="$PREFIX/bin"
APP_DESKTOP_DIR="$PREFIX/share/applications"
ICON_256_DIR="$PREFIX/share/icons/hicolor/256x256/apps"
ICON_SVG_DIR="$PREFIX/share/icons/hicolor/scalable/apps"

echo "Installing Animation Factory into $PREFIX"
rm -rf "$APP_DEST"
mkdir -p "$APP_DEST" "$BIN_DIR" "$APP_DESKTOP_DIR" "$ICON_256_DIR" "$ICON_SVG_DIR"
cp -a "$BUNDLE_DIR/lib/animation-factory/." "$APP_DEST/"

cat > "$BIN_DIR/animation-factory" <<WRAPPER
#!/bin/sh
exec "$APP_DEST/launch.sh" "\$@"
WRAPPER
chmod 755 "$BIN_DIR/animation-factory"

sed "s|^Exec=.*|Exec=$BIN_DIR/animation-factory|" \
    "$BUNDLE_DIR/share/applications/animation-factory.desktop" \
    > "$APP_DESKTOP_DIR/animation-factory.desktop"
chmod 644 "$APP_DESKTOP_DIR/animation-factory.desktop"
cp -a "$BUNDLE_DIR/share/icons/hicolor/256x256/apps/animation-factory.png" "$ICON_256_DIR/"
cp -a "$BUNDLE_DIR/share/icons/hicolor/scalable/apps/animation-factory.svg" "$ICON_SVG_DIR/"

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$APP_DESKTOP_DIR/animation-factory.desktop" || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APP_DESKTOP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "Launch with: $BIN_DIR/animation-factory"
echo "Desktop entry: $APP_DESKTOP_DIR/animation-factory.desktop"
