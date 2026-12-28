#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export FLET_VIEW_PATH="$APP_DIR/flet-client"
export ANIMATION_FACTORY_PACKAGED=1
exec "$APP_DIR/venv/bin/python" -m animation_factory "$@"
