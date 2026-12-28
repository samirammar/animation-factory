# Animation Factory

Desktop production tool for turning AI-generated character art into game-ready 2D
animation assets for **Godot Engine 4**.

Built with Python, Flet, Pillow, OpenCV, NumPy, and Pydantic. Dependencies and
environments are managed exclusively with [uv](https://docs.astral.sh/uv/).

## Status

**Milestone 1 — Foundation** is implemented:

- Flet desktop application with a dark production-tool interface and a
  7-section navigation shell (Dashboard, Characters, Animation Studio, Frame
  Editor, Sprite Sheet Generator, Godot Export, Settings).
- Multi-project support: create, open, save, duplicate, and import projects.
- Portable `project.json` configuration with Pydantic validation and schema
  versioning; the project folder path is never serialized into the file.
- Atomic JSON writes (`temp file + fsync + os.replace`) for project and settings
  files, so a failed write cannot corrupt existing metadata.
- Recovery from interrupted processing: jobs left in `running` state are marked
  `interrupted` the next time the project opens, with a clear error message.
- Recent projects, last-project restore, and application settings persisted
  between sessions.
- Dashboard with project stats, processing status, recent projects, and recent
  exports.
- Explicit, clearly-labelled "planned" views for sections delivered in later
  milestones (no hidden stubs or fake features).

See [`docs/task-breakdown.md`](docs/task-breakdown.md) for the detailed task
breakdown, dependencies, and acceptance criteria for Milestones 2–7.

## Requirements

- Linux desktop session with graphical support (Flet desktop client is bundled
  through the `flet[desktop]` dependency on first run).
- Python 3.12+ (uv installs the pinned interpreter from `.python-version`).
- `uv` installed and on `PATH`.

No Conda or Docker required. No network access is required at runtime after the
initial dependency install and Flet desktop client cache.

## Setup

```bash
uv sync                # install runtime + dev dependencies into .venv
uv run pytest          # run the test suite
uv run animation-factory  # launch the desktop application
```

Equivalent launch commands:

```bash
uv run python -m animation_factory
```

Optional background-removal engine (Milestone 3):

```bash
uv sync --extra rembg
```

The base install stays lightweight; `rembg` and its ONNX runtime are optional
and only needed when AI background removal is selected.

## Data layout

### Application data

Settings (recent projects, last opened project, default projects folder, startup
behavior) are stored in:

- Linux: `~/.config/animation-factory/settings.json`
- macOS: `~/Library/Application Support/animation-factory/settings.json`
- Windows: `%APPDATA%\animation-factory\settings.json`

Override the location for portable installs or tests with
`ANIMATION_FACTORY_DATA_DIR=/path/to/data`.

A corrupt settings file is moved aside as `settings.json.corrupt` and defaults
are used so the application always starts.

### Project workspace

Each project lives in its own folder, default parent `~/AnimationFactoryProjects`:

```text
<project-folder>/
├── project.json      # portable project metadata (validated, schema-versioned)
├── sources/          # original imported artwork — never modified
├── working/          # intermediate processed files
├── approved/         # approved frames
├── spritesheets/     # generated sprite sheets + metadata
├── exports/          # Godot export output
└── logs/             # processing logs
```

Source artwork is kept separate from generated output so processing can never
overwrite the original files.

## Architecture

```text
src/animation_factory/
├── main.py                  # Flet entry point + console script
├── core/
│   ├── constants.py         # app/project constants, animation presets
│   ├── models.py            # Pydantic domain models + app settings
│   ├── config.py            # platform paths + SettingsStore
│   ├── project_manager.py   # create/open/save/duplicate/import + recents
│   └── events.py            # synchronous event bus
├── features/
│   ├── dashboard/           # dashboard view and cards
│   ├── projects/            # project dialogs (new, duplicate, confirm)
│   └── settings/            # application settings view
├── ui/
│   ├── app.py               # FactoryApp shell, actions, file pickers
│   ├── navigation.py        # section registry
│   ├── theme.py             # dark palette + Flet theme
│   └── components/          # reusable visual primitives, planned-section view
└── utils/
    └── files.py             # atomic JSON writes, slugify
```

UI code never performs image processing or file persistence directly; views call
`FactoryApp` actions, which delegate to `core` services. Future image-processing
modules will live in `processing/` (independent of Flet) and be invoked from
background tasks so the interface stays responsive.

## Testing

```bash
uv run pytest
```

Current unit tests cover atomic file writes, Pydantic model validation, settings
persistence and corruption recovery, project lifecycle (create, save, load,
duplicate, import, recents), interrupted-job recovery, and event dispatch.

## Milestones

| Milestone | Scope | Status |
| --- | --- | --- |
| 1 | Foundation: uv, Flet shell, navigation, project persistence | Implemented |
| 2 | Image import, character/animation workspaces, frame detection + extraction | Planned |
| 3 | Background removal, normalization, pivot alignment, batch pipeline | Planned |
| 4 | Animation Studio preview + Frame Editor | Planned |
| 5 | Quality Control checks + reports | Planned |
| 6 | Sprite Sheet Generator + Godot 4 export | Planned |
| 7 | Integration tests, performance, docs, Fedora packaging | Planned |
