<p align="center"><img src="packaging/icons/animation-factory.png" width="96" alt="Komaya mark"></p>

# Komaya

*コマ屋, "the frame shop". Frames in, Godot out.*

Komaya (formerly Animation Factory) is a desktop production tool for turning AI-generated character art into game-ready 2D
animation assets for **Godot Engine 4**.

Built with Python, Flet, Pillow, OpenCV, NumPy, and Pydantic. Dependencies and
environments are managed exclusively with [uv](https://docs.astral.sh/uv/).

## Status

**Milestones 1–7 are implemented.**

### Milestone 1 — Foundation

- Flet desktop application with a dark production-tool interface (see
  [docs/brand.md](docs/brand.md) and [docs/design.md](docs/design.md)) and a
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

### Milestone 3 — Processing: Background Removal, Normalization & Alignment

- **Processing workspace** launched from a character animation row (Tune icon
  **Process frames**) with a modal before/after preview and a Batch Process
  dialog for running the pipeline across selected animations.
- **Background removal** (optional per animation):
  - keep existing transparency (no pixel change),
  - border-connected color keying with manual hex color, border-color sampling,
    and 0–100 tolerance; enclosed background-colored details, one-pixel
    outlines, and semi-transparent edge pixels are preserved,
  - optional local AI removal with `rembg` when the extra is installed (clear
    inline message with install instructions otherwise).
- **Canvas normalization**: configurable width/height, transparent padding,
  aspect ratio preserved, one shared uniform scale factor for every frame of an
  animation (no per-frame scale fluctuations), `Fit uniformly` or `Canvas only`
  modes, optional upscaling (off by default), and lossless no-resample output
  when the scale is 1×.
- **Pivot & alignment**: center, bottom center, bottom left, bottom right, and
  custom normalized pivot; foot-contact baseline alignment; global X/Y offsets;
  per-frame manual X/Y offsets; clipping warnings; overlay guides (canvas border,
  opaque bounding box, pivot crosshair) on a checkerboard preview.
- **Reusable pipeline**: background removal → canvas normalization → pivot
  alignment. Every stage is deterministic, independently runnable via its own
  **Run Stage** button, and stores outputs under
  `working/<character_id>/<animation_id>/stages/<stage>/` with an atomic
  manifest. Fingerprints mark each stage as **Up to date** or **Needs run** when
  frames or settings change without touching the extracted originals.
- **Undo/reset**: **Reset Processing** restores default dimensions/pivot and
  clears manual offsets; extracted frames remain untouched and any stage can be
  re-run with new settings.
- **Background execution**: previews and stage runs execute off the UI thread
  with progress bars, cancellation, persisted `ProcessingJob` entries, and
  per-animation failure summaries in batch runs.

### Milestone 4 — Animation Studio & Frame Editor

- **Project schema v2** with ordered `Animation.frames` + rich `frame_meta`
  records (source path, extracted path, edited blob path, dimensions, per-frame
  pivot override, and reserved processed/approved paths). Schema v1 projects are
  migrated automatically on open (metadata backfilled from the extracted
  manifest when present) and re-saved as v2.
- **Animation Studio** (screening-room layout):
  - a dark stage where the frame's real canvas shows as a lit card, with a
    floating transport (first/previous/play-pause/next/last, big frame
    counter, time position, preview FPS, loop toggle);
  - an exposure-sheet timeline below the stage: one cell per playback step in
    playback order (ping-pong return steps faded), each labelled with its
    start time in ms, ending at the loop point with the total cycle time; an
    amber playhead follows playback, and dragging across the strip scrubs;
  - an inspector with frame-rate presets (12/18/24/30 and the saved rate),
    segmented speed, zoom, background, and onion-skin controls, guide chips,
    and a keycap shortcut legend;
  - real-time preview of the final export-equivalent frames (fresh stage outputs
    when available, otherwise an in-memory live preview of the current
    processing settings with a clear badge);
  - Play, Pause, Stop, Previous/Next frame, clickable frame timeline;
  - preview-only FPS (1–120), playback speed (0.25×–2×), loop toggle, and the
    animation's playback direction (forward, reverse, ping-pong);
  - transparent checkerboard or solid background colour, zoom (50%–300%), grid
    overlay, and frame counter;
  - **pixel-perfect scaling** (whole-number nearest-neighbour enlargement, on
    by default for frames up to 256 px) so sprites are not blurred, with a
    per-pixel grid when pixels are large enough;
  - **onion skin** (off / 1 / 2 frames each side): earlier frames ghosted in
    red, later frames in green, wrapping at the loop seam for looping
    animations;
  - **ground line** at the lowest opaque row across all frames, to spot foot
    sliding, bobbing, and floating or sinking frames;
  - timeline timing: seconds per cycle and milliseconds per frame at the
    current preview rate;
  - keyboard shortcuts: Space/K play-pause, ←/→ (or J/L, `,`/`.`) step,
    Shift+←/→ step 10, Home/End first/last, O onion skin, G ground line,
    P pixel-perfect (ignored while typing or when a dialog is open);
  - deterministic time-based `PreviewController` (no drift, non-overlapping
    timer updates) with per-animation preferences preserved for the session;
  - character/animation selectors for previewing animations independently;
  - **Export Video** button that saves the final frames as a review video:
    MP4 (H.264 where the OpenCV build supports it, otherwise `mp4v`; odd
    frame sizes are padded, never cropped) or animated GIF (exact frame timing
    and one shared palette, so no colour flicker), whole-number **scale**
    (1×–8×, suggested from the frame size), configurable FPS, repeat cycles,
    checkerboard or solid background colour, saved-frame playback direction
    and loop semantics, progress with cancellation, and a destination chosen
    in the save dialog.
- **Frame Editor**:
  - thumbnail grid with single selection, per-frame checkboxes for multi-select
    batch operations, Select All/Clear;
  - drag-and-drop reordering (`Draggable`/`DragTarget`) plus keyboard-accessible
    Move Earlier/Later buttons;
  - batch Duplicate, Delete, Replace image (file picker), Rotate 90° left/right,
    custom-angle rotation, Flip horizontal/vertical, Crop with pixel box,
    per-frame offsets, and per-frame pivot overrides;
  - immutable content-addressed edited PNG blobs under
    `working/<character>/<animation>/edited/blobs/`; extracted frames and
    original imports are never modified;
  - bounded undo/redo history (50 steps) covering every edit including delete,
    reorder, replace, crop, offsets, and pivot overrides;
  - edits persist across save/reopen, drive processing staleness, and are copied
    by Duplicate Animation; Restore Original Image discards image edits for
    selected frames.

### Milestone 5 — Quality Control

- **Dedicated Quality Control section** with character/animation selectors,
  automated checks, issue report, manual approval, and threshold editing.
- **Automated potential-issue checks** (guidance only; never presented as a
  quality guarantee):
  - missing frames, unreadable manifests, missing extracted/edited files;
  - empty and near-empty frames (visible pixel ratio);
  - exact duplicate frames (pixel hash) and near duplicates (64-bit perceptual
    dHash + Hamming distance);
  - incorrect output dimensions;
  - content touching canvas edges (bottom edge intelligently ignored when
    bottom/foot-contact alignment intentionally anchors content there);
  - unexpectedly transparent interior of the content bounding box;
  - bounding-box center X / foot-line drift from the animation median;
  - large content scale differences vs median height/area;
  - unusual bounding-box width/aspect variations;
  - potential animation discontinuities via frame-to-frame visual difference
    outliers (leave-one-out median baseline).
- **Project-level configurable thresholds** stored in `project.json`
  (`quality_thresholds`), editable from a Thresholds dialog with validation and
  defaults reset.
- **Persistent reports**: each animation stores `quality_report` in project
  metadata with generated timestamp, thresholds snapshot, fingerprint, issues
  (severity/check/frame context/message/measured value/threshold), and approval
  state/note/timestamp.
- **Report export**: **Export Report** saves the selected animation's report as
  a readable Markdown document (summary, thresholds, approval state, sorted
  issues with measured values and guidance, and an out-of-date warning when
  stale) to a location chosen in the save dialog.
- **Staleness tracking**: reports become outdated when frames, edits, order,
  processing settings, source files, or thresholds change, shown as a warning
  banner; re-running checks creates a fresh report and clears outdated results.
- **Manual approval**: checkbox + optional note persisted with timestamp.
  Error-level issues block approval; warning-level potential issues may be
  approved with a note after human review.
- **UI**: severity summary badges, sorted issue cards with check explanation,
  measured/threshold values and **Inspect frame** jump into Animation Studio at
  the exact frame; manual approval card; inline progress + cancellation while
  checks run off the UI thread; Dashboard shows quality approval/outdated
  counts; Animation Studio shows the current quality badge (approved, warnings,
  errors, outdated, unreviewed, clean).

### Milestone 6 — Sprite Sheet Generator & Godot 4 Export

- **Sprite sheet builder** (`processing/sprite_builder.py`): deterministic
  horizontal, vertical, and grid layouts (bounded columns), configurable X/Y
  spacing and margins, transparent background, and optional power-of-two
  output with content anchored top-left. Frames are pasted pixel-exact at
  integer rectangle coordinates without resampling; unsafe sizes are rejected
  and sheets over 8192px trigger a warning.
- **Sprite sheet service** (`core/sprite_service.py`): builds one sheet per
  animation from the final processed frames and atomically writes
  `spritesheets/<character>/<animation>.png` plus a detailed `.json` metadata
  file (character/animation ids and names, frame count, FPS, loop, playback
  direction, frame dimensions and order, pivot coordinates, sheet dimensions,
  layout settings, and per-frame rectangles). Settings persist per animation in
  `Animation.sheet_config`; regeneration never touches source frames.
- **Sprite Sheet Generator UI**: character/animation selectors, all layout and
  spacing/margin/power-of-two controls, live scaled checkerboard preview with
  frame outlines, dimension/oversize readout, output paths, progress +
  cancellation, and a persisted `sprite_sheet` background job.
- **Godot 4 exporter** (`core/godot_export_service.py`,
  `features/godot_export/exporter.py`): supports Method A (individual
  `animations/<animation>/frame_####.png`), Method B (one sheet PNG + metadata
  JSON per animation under `spritesheets/`), and both methods.
  - Generates real Godot 4 `SpriteFrames` `.tres` resources (`format=3`,
    correct `load_steps`, `ExtResource` Texture2D references, `AtlasTexture`
    sub-resources with `Rect2` regions for sheet mode, exact animation names,
    frame order, FPS speed, and loop flags).
  - Generates a `@tool extends EditorScript` helper
    (`tools/setup_animations.gd`) that adds `AnimatedSprite2D` nodes with the
    generated resources and saves the scene via `EditorInterface.save_scene()`,
    plus a README with import steps and full export `metadata.json`.
  - Writes to a staging folder, runs structural validation (and optional real
    Godot headless loading), then swaps into `exports/godot/` atomically.
    Failures and cancellation remove staging and leave any previous export
    intact; re-export replaces stale files deterministically and appends an
    `ExportRecord` to `project.export_history`.
  - Export history, defaults, and jobs persist in `project.json`; the
    Dashboard's recent exports and processing status cards update from them.
- **Godot Export UI**: character/animation selection with frame counts and
  quality badges, export method selector, planned output preview, optional
  Godot headless validation checkbox (enabled when `godot` is on `PATH`),
  explicit override confirmation when any selected animation is not manually
  approved (warning/error counts shown), background export with progress and
  cancellation, result card with structural and Godot validation summary,
  output path, SpriteFrames resources and file list, and an Open Export Folder
  action.

### Milestone 7 — Finalization

- **End-to-end integration tests** (`tests/integration/test_full_pipeline.py`):
  deterministic headless flow from synthetic sprite-sheet detection and manual
  grid extraction through background removal, normalization/alignment, QC
  approval, sprite sheet generation, Godot export (with optional real headless
  Godot validation), project reopen and artifact/metadata verification. Also
  covers cancellation/failure recovery around extraction, processing stage
  writes, and interrupted jobs.
- **Performance**: `scripts/benchmark_large_sheet.py` benchmarks a 4096×4096
  sheet with 110 frames through import, extraction, processing, and sheet build;
  `scripts/benchmark_copies.py` records before/after copy-optimization timings.
  Removed redundant full-frame conversions/copies in RGBA loading, background
  passthrough, extraction planning, sprite composition, and unclipped alpha
  compositing. See [`docs/performance.md`](docs/performance.md) for measured
  timings and UI-thread guarantees.
- **Error handling and recovery audit**: processing stage outputs are now
  written into sibling staging directories and swapped atomically, with leftover
  staging/backup recovery and prior output preservation on failure/cancel;
  sprite sheet PNG + JSON publish as a transactional pair with rollback;
  previously swallowed cleanup/restore/manifest errors now log at appropriate
  levels while user-facing errors surface inline or via snackbars. Regression
  tests cover failed/cancelled stage writes and failed sheet publication.
- **Documentation**: final README workflow, Godot import instructions,
  [`docs/schema-reference.md`](docs/schema-reference.md) for `project.json`,
  sheet/export metadata and `.tres` contracts, [`docs/performance.md`](docs/performance.md),
  and [`CHANGELOG.md`](CHANGELOG.md) release notes.
- **Fedora Linux packaging**: `packaging/build_bundle.sh` builds a
  self-contained x86_64 desktop bundle (`dist/animation-factory-0.1.0-linux-x86_64.tar.gz`)
  containing a private CPython 3.12 runtime, relocatable virtual environment with
  locked dependencies, bundled Flet desktop client, application wheel, launcher,
  `.desktop` entry, 256px/SVG icons, and `install.sh` (supports `--prefix` and
  installs under `~/.local` by default). No repository checkout or network is
  required at runtime. Verified extraction/install/`--version`/UI launch and
  project create/open from an isolated `/tmp` installation. See
  [`packaging/README.md`](packaging/README.md).

See [`docs/task-breakdown.md`](docs/task-breakdown.md) for the full milestone
breakdown.

## Requirements

- Linux desktop session with graphical support (Flet desktop client is bundled
  through the `flet[desktop]` dependency on first run).
- Python 3.12+ (uv installs the pinned interpreter from `.python-version`).
- `uv` installed and on `PATH`.
- Optional: a Godot 4 binary named `godot` on `PATH` to run real headless
  resource-load validation during export. Without it, exports still run full
  structural validation and the UI clearly reports Godot validation as skipped.
- For building the standalone Fedora bundle: `uv` and network access during the
  build only (to resolve/cache locked packages and the Flet desktop client).
  The resulting bundle runs offline.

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

Optional AI background-removal engine:

```bash
uv sync --extra rembg
```

The base install stays lightweight; `rembg` and its ONNX runtime are optional
and only needed when AI background removal is selected.

## Make a game (start here)

Open **Make a game** (top of the sidebar) and write one sentence, such as
"A small fox in a red scarf explores a misty forest." A plan appears at once:
the game's title, the hero's name and look, and the place. Change any of it in
plain words, or add your own picture of the hero. Press **Make my game**.

Komaya then makes, in order, skipping anything already made:

1. **Hero**: draws the character (or uses your picture).
2. **Idle, Run, Jump**: one sprite sheet each, cut into frames.
3. **World**: building blocks, two background layers and props.
4. **Feeling**: sounds, a tune that fits the place, and small effects.
5. **Game**: a game you can double-click (`<Title>.app` on a Mac) plus its
   project files for Godot 4, both in `exports/game/<title>/`.

Press **Play** to start it (Komaya needs Godot 4 installed once, free). Then
use **Add a level** on the game's page to grow the game one place at a time. If a step fails, press **Make my game** again: it carries on where it
stopped. The other screens, under **Fine-tune**, change one part at a time.
See [docs/make-a-game.md](docs/make-a-game.md).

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
   processed-frame total.
7. Click the Tune icon on an animation row to open **Process Frames**. Choose
   background handling, canvas size/scaling, pivot, foot-contact, global and
   per-frame offsets, review the before/after preview, then **Run Stage** or
   **Run All Stages**. **Reset Processing** restores defaults without touching
   extracted originals.
8. Use **Batch Process** on the Animations card to run all stages for several
   animations of the character with their saved profiles.
9. Open **Animation Studio** to preview the processed animation: step frames,
   play/pause/stop, adjust preview FPS/speed/loop, pick checkerboard or solid
   background, zoom, toggle the grid, pixel-perfect scaling, onion skin, and
   ground line, and click timeline frames (see the keyboard shortcuts above). **Export
   Video** saves an MP4 or animated GIF of the final frames for review (choose
   format, FPS, repeat cycles, and background in the dialog). Preview
   preferences persist per animation for the session.
10. Open **Frame Editor** to reorder (drag or arrow fallback), select one or
    more frames, and duplicate, delete, replace, rotate, flip, crop, offset, or
    override pivots with undo/redo. Edits persist and are picked up by the
    Studio (live preview badge until stages are re-run).
11. Open **Quality Control**, choose an animation, and click **Run Checks**.
    Review potential issues with frame context, adjust **Thresholds** if needed,
    then approve manually with an optional note (errors must be resolved first;
    warnings may be accepted with a note). **Export Report** saves the report as
    a Markdown file. The Dashboard and Animation Studio display the
    approval/outdated state.
12. Open **Sprite Sheet Generator**, choose an animation, adjust layout,
    spacing, margins, and power-of-two padding, inspect the live preview and
    warnings, then **Generate Sheet**. Files are written to
    `spritesheets/<character>/<animation>.png` and `.json`; regeneration works
    without touching sources.
13. Open **Godot Export**, select characters/animations, choose Method A
    (individual frames), Method B (sprite sheets), or both, review the output
    preview, and click **Export to Godot**. Unapproved animations require an
    explicit override confirmation. Export runs off the UI thread with progress
    and cancellation; validation results and output paths appear in the result
    card, and the Dashboard recent-exports/history updates.
14. To use the export in Godot 4: copy the contents of `exports/godot/` into
    your project root, open the project once so Godot imports the PNGs, then
    run `tools/setup_animations.gd` from the Script editor on your target scene.
15. To install the standalone desktop app on Fedora Linux:
    ```bash
    ./packaging/build_bundle.sh
    tar -xzf dist/animation-factory-0.1.0-linux-x86_64.tar.gz -C /tmp
    /tmp/animation-factory-0.1.0-linux-x86_64/install.sh
    ~/.local/bin/animation-factory
    ```
    See [`packaging/README.md`](packaging/README.md); the bundle is
    self-contained and runs without a repository checkout.

## Design a character

On **Characters**, press **Design with AI**, describe the character and press
**Draw it**. Komaya has it drawn standing, side view, facing right, on a flat
screen colour, removes the background and shows the result. **Use this
drawing** makes it the character's first reference image, which is where
every clip starts.

## Generate a clip

Open **New clip** in the sidebar, pick a character, describe the movement (or
press a quick start such as **Run**) and press **Make clip**. Komaya makes a
video of the character doing it, finds one clean cycle, cuts the frames,
cleans and checks them, then opens the clip for review. The video is kept
next to the frames. You can also give it your own video with **My video**.

Or choose **Draw a sheet**: Komaya asks the same image setup that designs
characters for every pose of the movement in one sprite sheet, cuts the poses
apart (loose swords join their pose, touching poses are split at the gap),
and keeps the sheet and a marked copy showing every cut. Drawing all poses in
one image keeps the character the same from frame to frame, and it works on a
free Gemini account. **My sheet** cuts a sheet you already have.

Pick where videos are made in **Settings**, **Make clip videos with**: the
Gemini website (needs a Google AI plan), the Veo API, any fal.ai model such as
Kling 4.5, or a tool on any MCP server. The model is your choice. Sheets and
character drawings use **Draw characters and frames with** and work on a free
account.

The same clip can be rebuilt from the terminal:
`uv run komaya build RECIPE.json --project DIR`. See
[docs/recipes.md](docs/recipes.md) for the recipe format.

## Make building blocks for a level

Open **New map** (under **Fine-tune** in the sidebar), describe the place (or
press a quick start such as **Temple**) and press **Make map**. Komaya asks
the image setup that designs characters for one picture with a square ground
block and a floating platform, in the chosen character's style. It cuts the
block into 9 pieces (corners, edges, middle) and the platform into 3, blends
the edges of the pieces that repeat so a row of them shows no seam, and draws
again if the picture can't be cut. The result card shows a small sample level
built from the blocks.

The Godot files land in `exports/tilesets/<map>/`: one image with all blocks,
a TileSet (`<map>.tres`) where the blocks are already solid and platforms can
be jumped through from below, and `sample_level.tscn`. Copy the `tilesets`
folder into your Godot project's main folder. **My drawing** cuts your own
picture of a block and a platform.

**Background and props** are on by default, one more drawing each. The
background has a far layer (sky and horizon) and a middle layer (columns,
trees) that repeat sideways and scroll at different speeds in
`background/background.tscn`. Props are separate objects, each with its own
PNG and a scene that stands on the point where you drop it, in `props/`.
See [docs/maps.md](docs/maps.md).

## Data layout

### Application data

All settings (recent projects, last opened project, default projects folder,
startup behavior, drawing and video choices) are stored in one SQLite database,
`komaya.db`, in:

- Linux: `~/.config/animation-factory/`
- macOS: `~/Library/Application Support/animation-factory/`
- Windows: `%APPDATA%\animation-factory\`

API keys typed in Settings, **API keys**, are kept in the same database,
encrypted (Fernet, from the `cryptography` package). The key that unlocks
them is kept in the system keychain (macOS Keychain, Windows Credential
Manager, or the Secret Service on Linux), never in the file, so a copied
`komaya.db` does not reveal them. A key set as an environment variable is
used first. An older `settings.json` is moved into the database on first start
and kept as `settings.json.migrated`.

Override the location for portable installs or tests with
`ANIMATION_FACTORY_DATA_DIR=/path/to/data`.

A corrupt settings database is moved aside as `komaya.db.corrupt` and defaults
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
│   └── <character_id>/<animation_id>/
│       ├── extracted/   # source frames + manifest.json (never modified)
│       ├── stages/      # per-stage outputs + manifests
│       │   ├── background_removal/
│       │   ├── normalization/
│       │   └── pivot_alignment/
│       └── edited/blobs/  # immutable edited-frame PNGs (content-addressed)
├── approved/         # approved frames
├── spritesheets/     # spritesheets/<character>/<animation>.png + .json
├── exports/          # exports/godot/ staged-and-swapped Godot export package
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
│   ├── processing_service.py# stages, fingerprints, preview, batch, jobs
│   ├── frame_editor_service.py # frame metadata, ops, immutable blobs, undo
│   ├── quality_service.py   # reports, fingerprints, approval, staleness
│   ├── sprite_service.py    # per-animation sheet build, metadata, atomic save
│   ├── godot_export_service.py # Godot export plan, staging, validation, history
│   ├── video_export_service.py # final frames -> MP4/GIF review video export
│   ├── playback.py          # shared forward/reverse/ping-pong frame sequence
│   └── events.py            # synchronous event bus
├── processing/              # headless image processing (no Flet imports)
│   ├── image_loader.py      # format validation, RGBA loading, natural sort
│   ├── frame_detector.py    # grid, connected components, manual regions
│   ├── frame_extractor.py   # frame planning, flags, lossless PNG writing
│   ├── background.py        # passthrough / color key / optional rembg
│   ├── normalization.py     # shared-scale canvas normalization
│   ├── alignment.py         # pivot, foot-contact, offsets, clipping
│   ├── frame_ops.py         # pure rotate/flip/crop/replace pixel operations
│   ├── quality.py           # deterministic quality checks (pure image logic)
│   ├── sprite_builder.py    # deterministic sheet layout + pixel-exact packing
│   ├── godot_resources.py   # SpriteFrames .tres, EditorScript, README generators
│   ├── godot_validation.py  # structural checks + optional headless Godot loading
│   ├── video.py             # MP4/GIF encoding over checkerboard/solid canvas
│   └── errors.py            # processing error/cancellation types
├── features/
│   ├── dashboard/           # dashboard view and cards
│   ├── characters/          # character workspace + dialogs
│   ├── frame_import/        # import wizard (sheet + individual images)
│   ├── processing/          # per-animation and batch processing dialogs
│   ├── preview/             # Animation Studio view, controller, preferences, video export dialog
│   ├── frame_editor/        # Frame Editor workspace + inspector
│   ├── quality_control/     # QC report view + thresholds dialog
│   ├── sprite_sheets/       # Sprite Sheet Generator view + live preview
│   ├── godot_export/        # Godot export view, exporter API, validation API
│   ├── projects/            # project dialogs (new, duplicate, confirm)
│   └── settings/            # application settings view
├── ui/
│   ├── app.py               # FactoryApp shell, actions, file pickers
│   ├── navigation.py        # section registry
│   ├── theme.py             # dark palette + Flet theme
│   └── components/          # primitives, dialogs, thumbnails, planned view
└── utils/
    └── files.py             # atomic writes, unique paths, slugify, slugs
packaging/                   # Fedora bundle: launcher, desktop entry, icons, installer
scripts/                     # benchmark_large_sheet.py, benchmark_copies.py
tests/
├── unit/                    # deterministic unit tests
└── integration/             # end-to-end headless pipeline tests
docs/                        # plan, task breakdown, schema reference, performance
CHANGELOG.md                 # release notes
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
copying when duplicating animations. Milestone 6 tests cover sheet layout
arithmetic/pixel exactness, metadata, atomic staging/cleanup, re-export
idempotency, `.tres` structure, validation failures, export history, and a
real Godot headless load test (skipped with an explicit reason when `godot` is
not on `PATH`). Integration tests in `tests/integration/` exercise the complete
headless sheet-to-Godot pipeline, reopen verification, and cancel/failure
recovery.

Benchmarks are documented in [`docs/performance.md`](docs/performance.md):

```bash
uv run python scripts/benchmark_large_sheet.py --json
uv run python scripts/benchmark_copies.py
```

## Milestones

| Milestone | Scope | Status |
| --- | --- | --- |
| 1 | Foundation: uv, Flet shell, navigation, project persistence | Implemented |
| 2 | Image import, character/animation workspaces, frame detection + extraction | Implemented |
| 3 | Background removal, normalization, pivot alignment, batch pipeline | Implemented |
| 4 | Animation Studio preview + Frame Editor | Implemented |
| 5 | Quality Control checks + reports | Implemented |
| 6 | Sprite Sheet Generator + Godot 4 export | Implemented |
| 7 | Integration tests, performance, docs, Fedora packaging | Implemented |

## Reference

- [`docs/schema-reference.md`](docs/schema-reference.md) — `project.json`,
  workspace layout, sprite sheet metadata, Godot export package/`.tres` schema.
- [`docs/performance.md`](docs/performance.md) — large-sheet timings, copy
  optimization before/after, UI responsiveness.
- [`packaging/README.md`](packaging/README.md) — standalone Fedora Linux bundle
  build/install/verification.
- [`CHANGELOG.md`](CHANGELOG.md) — release notes.
