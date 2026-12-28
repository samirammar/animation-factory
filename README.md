# Animation Factory

Desktop production tool for turning AI-generated character art into game-ready 2D
animation assets for **Godot Engine 4**.

Built with Python, Flet, Pillow, OpenCV, NumPy, and Pydantic. Dependencies and
environments are managed exclusively with [uv](https://docs.astral.sh/uv/).

## Status

**Milestones 1–2 are implemented.**

### Milestone 1 — Foundation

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

### Milestone 2 — Characters, Animations, Import & Frame Extraction

- **Characters workspace**: create, edit, and delete characters with
  description, art style, optional per-character frame dimensions, and pivot
  configuration (center, bottom center, bottom left, bottom right, custom
  normalized coordinates).
- **Reference images**: import multiple reference images; originals are copied
  into `sources/characters/<character_id>/references/` and never modified.
  Thumbnails stay visible in the character workspace throughout production.
- **Animation management**: create animations from the standard presets (Idle,
  Walk, Run, Jump, Fall, Land, Attack, Heavy Attack, Dash, Hit, Death, Climb,
  Block, Dodge) or a custom name; rename, edit FPS (1–120), loop, playback
  direction, duplicate (including extracted frames), and delete.
- **Mode A — Sprite sheet import**: supports PNG, JPG/JPEG, WEBP, and TIFF.
  Automatic grid detection with editable manual overrides (columns, rows, cell
  size, spacing, margins), connected-component detection (merge gap + minimum
  part area), and manually defined frame regions (`x, y, width, height`).
- **Mode B — Individual images**: multi-file selection, folder import, natural
  filename sorting (`frame_2` before `frame_10`), duplicate skipping, and manual
  reordering before extraction.
- **Extraction preview**: shows every frame with thumbnail, dimensions, empty
  frame and duplicate frame flags, and a summary before anything is accepted.
  No frame is silently discarded.
- **Background execution**: staging, analysis, and saving run off the Flet UI
  thread with a determinate progress bar and Stop button.
- **Frame writing**: accepted frames are saved losslessly as RGBA PNGs under
  `working/<character_id>/<animation_id>/extracted/` with an atomic
  `manifest.json` (frame ids, order, source, region, flags, dimensions) and are
  appended to the target animation in order. Staged originals remain under
  `sources/imports/<import_id>/` as provenance.

Sections not yet built (Animation Studio, Frame Editor, Sprite Sheet Generator,
Godot Export) show clearly labelled planned status views. See
[`docs/task-breakdown.md`](docs/task-breakdown.md) for the remaining milestones.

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

## Quick workflow (current)

1. Create or open a project from the **Dashboard**.
2. Open **Characters** → **New Character**, then optionally **Add Images** to
   import reference artwork.
3. Create an animation (**New Animation**) or let **Import Frames** create one
   for you.
4. Click **Import Frames**, choose **Sprite Sheet** or **Individual Images**:
   - Sprite sheet: pick an image; auto grid detection fills the grid fields and
     builds a preview. If detection does not fit the sheet, edit the grid
     values, switch to **Connected components**, or enter **Manual regions** and
     click **Update Preview**.
   - Individual images: add files or a whole folder, reorder with the arrow
     buttons if needed, then click **Update Preview**.
5. Review the preview (frame count, empty/duplicate warnings), toggle
   transparent-margin trimming if desired, then click **Accept N Frames**.
6. Saved frames appear in the animation row's frame count and in the dashboard's
   processed-frame total. Multi-stage image processing, preview playback, frame
   editing, quality checks, sprite sheets, and Godot export arrive in Milestones
   3–6.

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
│   ├── characters/<character_id>/references/   # copied reference images
│   └── imports/<import_id>/                    # staged import originals
├── working/          # intermediate processed files
│   └── <character_id>/<animation_id>/extracted/  # frames + manifest.json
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
│   ├── character_service.py # character/animation/reference-image operations
│   ├── import_service.py    # staging, extraction plans, accept + manifest
│   └── events.py            # synchronous event bus
├── processing/              # headless image processing (no Flet imports)
│   ├── image_loader.py      # format validation, RGBA loading, natural sort
│   ├── frame_detector.py    # grid, connected components, manual regions
│   ├── frame_extractor.py   # frame planning, flags, lossless PNG writing
│   └── errors.py            # processing error/cancellation types
├── features/
│   ├── dashboard/           # dashboard view and cards
│   ├── characters/          # character workspace + dialogs
│   ├── frame_import/        # import wizard (sheet + individual images)
│   ├── projects/            # project dialogs (new, duplicate, confirm)
│   └── settings/            # application settings view
├── ui/
│   ├── app.py               # FactoryApp shell, actions, file pickers
│   ├── navigation.py        # section registry
│   ├── theme.py             # dark palette + Flet theme
│   └── components/          # primitives, dialogs, thumbnails, planned view
└── utils/
    └── files.py             # atomic writes, unique paths, slugify
```

UI code never performs image processing or file persistence directly; views call
`FactoryApp` actions, which delegate to `core` and `processing`. Processing
modules are independent of Flet and run on worker threads via
`asyncio.to_thread`, reporting progress to the UI event loop so the interface
stays responsive.

## Testing

```bash
uv run pytest
```

Unit tests cover atomic file writes, Pydantic model validation, settings
persistence and corruption recovery, project lifecycle, interrupted-job
recovery, event dispatch, character/animation/reference-image operations, image
format loading and natural sorting, grid/component/manual frame detection,
frame planning (empty/duplicate/trim flags), cancellation, PNG writing,
manifest persistence, rollback on save failure, appending imports, and frame
copying when duplicating animations.

## Milestones

| Milestone | Scope | Status |
| --- | --- | --- |
| 1 | Foundation: uv, Flet shell, navigation, project persistence | Implemented |
| 2 | Image import, character/animation workspaces, frame detection + extraction | Implemented |
| 3 | Background removal, normalization, pivot alignment, batch pipeline | Planned |
| 4 | Animation Studio preview + Frame Editor | Planned |
| 5 | Quality Control checks + reports | Planned |
| 6 | Sprite Sheet Generator + Godot 4 export | Planned |
| 7 | Integration tests, performance, docs, Fedora packaging | Planned |
