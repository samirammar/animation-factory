# Fedora Linux packaging

Animation Factory ships as a self-contained Linux x86_64 desktop bundle
(`dist/animation-factory-<version>-linux-x86_64.tar.gz`). The bundle includes a
private CPython 3.12 runtime, a relocatable virtual environment with pinned
runtime dependencies from `uv.lock`, the Flet desktop client, the application
wheel, launcher, `.desktop` entry, icons, and installer. It requires no repo
checkout, no network access, and no system Python packages at runtime.

## Build

Prerequisites: Fedora Linux x86_64, `uv`, and the Flet desktop client supported
by Flet 1.2 (`flet_desktop.ensure_client_cached()` downloads/caches it if
needed during the build). Build-time dependency downloads use `uv`/PyPI; the
resulting bundle runs offline.

```bash
uv sync
./packaging/build_bundle.sh
```

Output: `dist/animation-factory-0.1.0-linux-x86_64.tar.gz` and an unpacked tree
at `build/fedora-bundle/animation-factory-0.1.0-linux-x86_64/`.

## Install / run

```bash
tar -xzf dist/animation-factory-0.1.0-linux-x86_64.tar.gz -C /tmp
cd /tmp/animation-factory-0.1.0-linux-x86_64
./install.sh                 # installs under ~/.local
# or: ./install.sh --prefix /usr/local
~/.local/bin/animation-factory
```

`install.sh` copies the self-contained app to `<prefix>/lib/animation-factory`,
adds `<prefix>/bin/animation-factory`, installs the `.desktop` entry with the
installed executable path, and installs 256px + scalable SVG icons under
`<prefix>/share/icons/hicolor/`. To run directly without installing:

```bash
./bin/animation-factory
```

The launcher sets `FLET_VIEW_PATH` to the bundled Flet client and uses the
bundled Python environment, so no repository checkout is required.

## Verification

```bash
# No repo checkout: extract outside the repo and launch from /tmp
/usr/bin/env -i PATH=/usr/bin:/bin HOME=/tmp/af-home \
  ANIMATION_FACTORY_DATA_DIR=/tmp/af-home/config \
  /tmp/animation-factory-0.1.0-linux-x86_64/bin/animation-factory --version

/usr/bin/desktop-file-validate packaging/animation-factory.desktop
```
