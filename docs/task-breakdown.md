# Animation Factory — Milestone 2–7 Task Breakdown

Milestones 1–5 are complete: foundation (uv project, Flet shell with navigation,
project persistence, recovery, settings, event bus), character/animation
workspaces with reference images, sprite-sheet and individual-image import,
grid/component/manual frame detection, lossless frame extraction with preview,
optional background removal, shared-scale canvas normalization, pivot/
foot-contact alignment, independently rerunnable pipeline stages, before/after
preview, batch processing, real-time Animation Studio playback, non-destructive
Frame Editor with undo/redo, and automated Quality Control with reports and
manual approval.

This document breaks the remaining work in `docs/plan.md` into independently
testable milestones with explicit dependencies and acceptance criteria. No
subsequent milestone begins until the previous milestone's acceptance criteria
and tests pass.

## Cross-milestone conventions

- **Schema changes**: bump `PROJECT_SCHEMA_VERSION` in `core/constants.py` and
  add a migration step in `ProjectManager.open_project`; load tests must cover
  the previous schema version.
- **Frame storage contract** (introduced in M2, extended in M3–M4):
  - `sources/` holds originals only; never written after import.
  - `working/<character_id>/<animation_id>/` holds derived stage outputs, each
    stage in its own subfolder with a `manifest.json` written atomically.
  - `approved/<character_id>/<animation_id>/` holds the final approved frames
    consumed by sprite-sheet and Godot export.
- **Background work**: every long operation is a
  `processing` function that accepts a progress callback and a cancellation
  token, runs on a worker thread (never on the Flet event loop), and updates
  `ProcessingJob` state. The Flet UI wraps it through a small job runner that
  marshals progress updates back to the page.
- **Stage independence**: each pipeline stage reads its input manifest/files and
  writes its own output folder, so any stage can be re-run without restarting
  earlier stages.
- **Test fixtures**: synthetic sprite sheets and frames are generated in
  `tests/fixtures/` or `tmp_path` (uniform grid, non-uniform grid, transparent
  margins, touching frames, empty cells, duplicates, alpha gradient edges).

---

## Milestone 2 — Characters, Animations, Image Import & Frame Extraction

**Status: Implemented.** Verified by unit tests and real desktop UI probes.

**Goal**: A user can manage characters and animations, import sprite sheets or
individual images through either import mode, auto- or manually detect frames,
preview extracted frames, and accept them into an animation without any source
file being modified.

**Prerequisites**: Milestone 1 complete.

### M2-1 Character workspace and animation management
- **Deps**: none (M1 models exist; extend them).
- **Deliverables**:
  - `features/characters/view.py`: character list for the open project, create /
    edit / delete character; fields: name, description, art style, frame
    dimension override (width + height together), pivot mode + custom
    coordinates.
  - Reference image import (multi-file): copy originals into
    `sources/characters/<character_id>/references/` with collision-safe names;
    record relative paths in `Character.reference_images`; never modify
    originals; reference panel remains accessible from character/animation
    screens.
  - `features/animations/` (or integrated into Characters workspace): create
    animation from `DEFAULT_ANIMATION_PRESETS` or custom name, rename,
    duplicate, delete, and per-animation FPS (1–120), loop toggle, playback
    direction (forward / reverse / ping-pong). Deleting a character/animation
    requires confirmation and only removes project metadata (files stay on disk
    unless an explicit cleanup action is confirmed).
  - Tests: `tests/unit/test_character_animation_service.py` covering CRUD,
    uniqueness validation, reference image copying (original bytes unchanged),
    persistence round-trip and reopen.
- **Acceptance criteria**:
  - Character and animation edits survive save, close, and reopen.
  - Duplicate animation names (case-insensitive) and partial dimension
    overrides are rejected with clear messages.
  - Reference images remain byte-identical to their originals after import and
    after any animation processing.

### M2-2 Image validation and staging (`processing/image_loader.py`)
- **Deps**: M2-1 (for source folder layout).
- **Deliverables**:
  - Validate and load PNG, JPG/JPEG, WEBP, TIFF via Pillow/OpenCV, returning
    image metadata (dimensions, mode, has_alpha, format, source path).
  - Stage imported files into `sources/imports/<import_id>/` via copy, never
    move or modify originals; preserve original file names in a manifest.
  - Clear `ImageLoadError` for unsupported/corrupt/oversized files; no partial
    source folders on failure.
  - Tests: each supported format loads; corrupt and unsupported files raise;
    original file hash unchanged; staged copy identical.
- **Acceptance criteria**: every supported format imports; unsupported/corrupt
  files produce actionable errors and leave no debris.

### M2-3 Frame detection engine (`processing/frame_detector.py`)
- **Deps**: M2-2.
- **Deliverables**:
  - `FrameRegion` model (`x`, `y`, `width`, `height`, optional source order).
  - **Grid detection**: detect rows/columns and cell dimensions; tolerant to
    small gutter noise; detects transparent padding and outer margins; never
    assumes every sheet is a perfectly uniform grid (report confidence and
    allow manual overrides).
  - **Connected-component detection** using alpha threshold and/or background
    difference, merging fragments into plausible frame regions via dilation
    configurable by user; deterministic ordering (row-major, top-to-bottom,
    left-to-right).
  - **Alpha-channel detection** and **manually defined regions** input.
  - Manual override API: columns, rows, cell width/height, spacing X/Y, outer
    margins.
  - Flags: `is_empty`, `is_duplicate_of`, reported to the caller — never
    silently dropped.
  - Tests: synthetic sheets with (a) uniform grid, (b) uniform grid + margins,
    (c) non-uniform cell spacing handled by manual overrides, (d) sparse
    character layout via connected components, (e) transparent empty cells, (f)
    duplicate frames, (g) touching/overlapping shapes behavior documented.
- **Acceptance criteria**: detection returns every expected region in
  deterministic order for all fixtures; manual overrides always take
  precedence; detection is pure (no files written).

### M2-4 Frame extraction engine (`processing/frame_extractor.py`)
- **Deps**: M2-3.
- **Deliverables**:
  - Extract each `FrameRegion` to
    `working/<character_id>/<animation_id>/extracted/frame_####.png` at original
    pixel quality (RGBA), optional trim of fully transparent outer margins.
  - Preserve ordering; validate dimensions; detect empty/duplicate frames and
    record them in `manifest.json` (atomic write).
  - `progress` callback and `CancelledError` handling: cancelled extraction
    writes nothing into the manifest (previous manifest intact).
  - Tests: exact pixel equality for lossless RGBA sources; ordering preserved;
    empty/duplicate entries reported; cancellation leaves previous state intact.
- **Acceptance criteria**: extracted files match source pixels of each region;
  no frame silently discarded; manifest round-trips and validates.

### M2-5 Import UI and extraction preview (`features/frame_import/`, `features/frame_extraction/`)
- **Deps**: M2-1, M2-2, M2-3, M2-4.
- **Deliverables**:
  - Mode A (sprite sheet): file picker (single image), auto grid detection
    preview, manual columns/rows/cell size/spacing/margins overrides, region
    overlay/thumbnail preview, extraction options (trim transparent margins,
    background mode = keep for now).
  - Mode B (individual images): multi-file picker and folder picker; natural
    filename sorting (e.g., `frame_2.png` before `frame_10.png`); manual
    reorder (up/down buttons for M2; drag-and-drop in M4 editor); duplicates
    allowed; empty files flagged.
  - Preview grid of detection/extraction results with frame index, dimensions,
    and warnings (empty/duplicate); user explicitly **Accept** or **Cancel**.
  - Extraction runs off the UI thread with progress bar + Cancel button.
  - Accepted frames attach to a chosen character + animation in order; source
    import remains under `sources/`.
  - Tests: sorting logic (unit tests), preview model tests; UI verified by
    launching the app.
- **Acceptance criteria**:
  - Both import modes work end-to-end on test images.
  - User sees detection/extraction results before accepting; cancel leaves
    project state unchanged.
  - UI remains responsive during extraction of a large sheet; progress is
    visible; accepted frames persist after reopening.
  - `uv run pytest` passes with all M2 tests.

---

## Milestone 3 — Processing: Background Removal, Normalization, Alignment & Batch Pipeline

**Status: Implemented.** Verified by unit tests and real desktop UI probes
(Processing dialog and Batch Process dialog).

**Goal**: The user can optionally remove backgrounds, normalize frame canvases,
apply pivots/foot-contact alignment, and rerun individual stages with visual
before/after comparison and undo.

**Prerequisites**: Milestone 2 complete (extracted frames with manifests).

**Delivered modules**
- `processing/background.py`: passthrough, border-connected color keying with
  hex color + 0–100 tolerance (preserves enclosed matching regions, thin
  outlines, and semi-transparent pixels), border color sampling, optional
  `rembg` with graceful missing-extra error and alpha-min combination.
- `processing/normalization.py`: fixed transparent canvas, shared uniform scale
  for all frames, `fit` / `none` modes, optional upscaling, aspect preserved,
  bicubic resampling only when scaling is required, empty frame handling.
- `processing/alignment.py`: center, bottom center, bottom left, bottom right,
  custom normalized pivot; foot-contact baseline; global and per-frame integer
  offsets; clipping detection; empty frames preserved as transparent canvases.
- `core/processing_service.py`: deterministic stage chain with SHA-256
  fingerprints over frames + relevant settings; stage outputs and manifests
  under `working/<character>/<animation>/stages/<stage>/`; independent stage
  reruns; in-memory before/after preview; cancellation + monotonic progress;
  batch runner with per-animation failure summary; job history helpers.
- `features/processing/dialog.py`: per-animation Processing workspace (pipeline
  stage cards with Up to date/Needs run, background/normalization/alignment
  controls, per-frame offset editor, before/after checkerboard preview with
  guides, Reset Processing, Run Stage / Run All Stages, progress + cancel,
  inline errors/feedback, background-thread execution).
- `features/processing/batch_dialog.py`: select animations with frames, run all
  stages using each saved profile, progress + cancel, success/failure summary.
- Tests: `tests/unit/test_background.py`,
  `tests/unit/test_normalization_alignment.py`,
  `tests/unit/test_processing_service.py`.

**Deviations from the original M3 outline**
- Color mode does not include optional soft-edge feathering; boundaries are
  preserved exactly and semi-transparent pixels are left untouched.
- UI is implemented as modal Processing/Batch Process dialogs launched from
  Characters (plus the existing `Characters` animation icons) rather than new
  navigation sections; Animation Studio remains Milestone 4.
- Batch processing selects multiple animations of one character, not multiple
  characters in one dialog.
- Project schema version stays 1 (the `Animation.processing` profile is an
  additive field with defaults; the v2 migration belongs to M4-1).

---

## Milestone 4 — Animation Studio & Frame Editor

**Status: Implemented.** Verified by unit tests and real desktop UI probes
(Animation Studio, Frame Editor, persistence and reopen).

**Goal**: Real-time preview of final export-equivalent frames plus visual frame
management with non-destructive edits and undo/redo.

**Prerequisites**: Milestone 3 complete.

**Delivered modules**
- `core/models.py`: `FrameMeta` records (source/extracted/edited/processed/
  approved project-relative paths, dimensions, per-frame pivot override) kept
  alongside ordered `Animation.frames`; schema v2 with frame-meta membership
  validation.
- `core/project_manager.py`: automatic v1→v2 migration on open (backfills
  metadata from the extracted manifest when present; absent files get safe
  defaults) and atomic persistence of the upgraded project.
- `core/frame_editor_service.py`: bounded (50-step) snapshot undo/redo and
  frame operations (reorder/move/set_order, delete, duplicate, replace, rotate,
  flip, crop, restore original image, offsets, pivot override). Edited images
  are content-addressed immutable PNG blobs under `working/.../edited/blobs/`.
  All mutations validate through `Animation` before replacing project state.
- `processing/frame_ops.py`: pure RGBA rotate (exact 90° multiples + arbitrary
  angle with transparent expansion), flip, crop, replacement load, lossless PNG
  encode.
- `features/preview/controller.py` + `state.py`: pure clock-injected
  `PreviewController` (forward/reverse/ping-pong, loop/non-loop finish, step,
  pause/resume, configure preserving frame, setup) and session preferences.
- `core/playback.py`: shared forward/reverse/ping-pong sequence builder used by
  both the Studio controller and video export.
- `processing/video.py`: deterministic MP4 (OpenCV `mp4v`) and animated GIF
  encoding of ordered RGBA frames composited on a checkerboard or solid
  background, with progress reporting and cancellation.
- `core/video_export_service.py`: final-frame resolution through
  `processing_service.load_final_frames`, option validation, saved direction
  and loop semantics, repeat cycles, suggested filenames, and atomic video
  file writes.
- `features/preview/view.py`: Animation Studio — character/animation selectors,
  final-frame loading (fresh stage outputs, otherwise in-memory live preview),
  Play/Pause/Stop/Prev/Next, timeline thumbnails with highlight, FPS slider,
  speed dropdown, loop toggle, checkerboard/solid background, zoom, grid
  overlay, frame counter, per-animation preference persistence, async loads,
  and playback timer cancellation via view `dispose()`.
- `features/preview/video_dialog.py`: **Export Video** dialog (MP4/GIF, FPS,
  repeat cycles, checkerboard/solid background, inline validation, save dialog,
  background encoding with progress and cancel-to-cleanup).
- `features/frame_editor/view.py`: thumbnail grid with selection checkboxes and
  click-to-select, Flet drag-and-drop reorder (`Draggable`/`DragTarget`) plus
  arrow-button fallback, inspector for batch operations, undo/redo buttons with
  operation labels, replace file-picker flow, inline validation feedback and
  snackbars, async thumbnail loading.
- `core/processing_service.py`: effective frame resolution prefers
  `frame_meta.edited_path`; fingerprints change when edits/order/offsets change;
  `load_final_frames` supplies final preview frames to the Studio.
- `core/character_service.py`: import populates frame metadata; duplicate
  animation copies extracted frames, edited blobs, metadata and remapped
  offsets/overrides (including editor-only frames).
- Tests: `tests/unit/test_frame_ops.py`,
  `tests/unit/test_preview_controller.py`,
  `tests/unit/test_frame_editor_service.py`,
  `tests/unit/test_video_export.py`.

**Deviations from the original M4 outline**
- Rich frame data is normalized as ordered `Animation.frames` plus
  `Animation.frame_meta` keyed by frame id rather than replacing the frame list
  with nested records (keeps M2/M3 manifests and tests compatible). The
  `processed_path`/`approved_path` fields are reserved for Milestones 5–6.
- Undo/redo history is bounded and scoped to the current editing session; edits,
  order, offsets and overrides persist after reopen, but history resets when the
  application restarts.
- Studio renders preview frames and guides to a fixed-resolution PNG canvas
  rather than using widget-level transforms; zoom/background/grid/playback all
  operate on the final processed frames.
- Drag-and-drop uses Flet `Draggable`/`DragTarget`; the handler and
  keyboard-accessible Move Earlier/Later fallback were verified in UI probes
  (pointer drag gesture itself is not automated by the desktop probe).

---

## Milestone 5 — Quality Control

**Status: Implemented.** Verified by pure-check unit tests, service/persistence
tests, and desktop UI probes (run checks, warnings, approval, outdated report,
threshold editing, Dashboard/Studio badges).

**Goal**: Automated checks flag potential animation problems with a report and
manual approval workflow. Wording must present them as potential issues, never
guarantees.

**Prerequisites**: Milestone 4 complete (frame metadata + preview).

**Delivered modules**
- `processing/quality.py`: pure deterministic checks:
  missing frame placeholders / no frames; empty & near-empty frames; exact +
  64-bit perceptual near-duplicate frames; incorrect dimensions; edge-touch
  clipping/transparency (bottom edge ignorable for foot/bottom-aligned
  animations); interior transparency ratio; bounding-box center/foot-line drift;
  scale height/area differences; bbox width/aspect variation; and animation
  discontinuity outliers (leave-one-out median baseline). Exports
  `CHECK_INFO` labels/explanations and progress/cancel support.
- `core/models.py`: `QualityThresholds`, `QualityIssue`, `QualitySeverity`,
  `QualityReport`; `Project.quality_thresholds`; `Animation.quality_report`.
- `core/quality_service.py`: resolution of final frames via
  `processing_service.load_final_frames` with graceful missing-file and
  processing-error reports; threshold conversion; SHA-256 report fingerprint
  covering frame order/meta, extracted manifest, per-frame source presence/size,
  processing config, and thresholds; report persistence; manual
  approve/revoke with note/timestamp; stale report detection; quality state
  (`unreviewed`/`stale`/`errors`/`approved`/`warnings`/`clean`) and project
  summary; Markdown report rendering and atomic file export.
- `features/quality_control/view.py`: dedicated Quality Control navigation
  section with selectors, run/re-run checks off the UI thread (progress +
  cancel), severity summary, sorted issue cards (check explanation, measured
  value, threshold, frame context, "Inspect frame" jump into Animation Studio),
  stale banner, manual approval card, **Export Report** Markdown save dialog,
  and threshold dialog.
- `features/quality_control/dialog.py`: project threshold editor with defaults,
  validation, atomic save, and automatic report-outdating.
- Dashboard project facts show quality approved / outdated counts; Animation
  Studio shows the current quality badge.
- Tests: `tests/unit/test_quality_checks.py`,
  `tests/unit/test_quality_service.py`.

**Deviations from the original M5 outline**
- The checks engine lives in `processing/quality.py` (pure/headless) with core
  orchestration in `core/quality_service.py`; models live in `core/models.py`.
- Thresholds are project-level only (no per-animation override UI yet).
- Quality Control is its own sidebar section (8th section) rather than a tab.
- Issues with a frame index offer an **Inspect frame** action that jumps into
  Animation Studio with that animation and frame selected; issue cards do not
  embed separate thumbnail images.
- Because the M3 alignment stage intentionally anchors each frame to its pivot,
  position drift is typically near-zero for aligned animations; the check still
  detects drift introduced by offsets/alternative pivots or modified frames.

---

## Milestone 6 — Sprite Sheet Generator & Godot 4 Export

**Goal**: One optimized sprite sheet + metadata per animation, and valid Godot
4 assets exported via either individual frames or sprite sheets, plus a
Godot-compatible editor script / Resource definitions.

**Prerequisites**: Milestone 5 complete (or M4 for basic export; final gate M5).

### M6-1 Sprite sheet builder (`processing/sprite_builder.py`)
- **Deps**: M4-1.
- **Deliverables**:
  - Layouts: horizontal, vertical, grid (max columns), configurable spacing
    (x/y) and margins; transparent background; optional power-of-two output
    (next power of two ≥ required sheet size, with content anchored top-left).
  - Deterministic frame rectangles; integer arithmetic validated; no frame
    overlap or clipping; preserves exact source pixels (no resampling).
  - Metadata JSON per sheet: character id/name, animation name, frame count,
    FPS, loop, playback direction, frame width/height, frame order (source frame
    ids + filenames), pivot coordinates, sheet dimensions, layout settings,
    frame rectangles (`x, y, w, h`). Atomic writes.
  - Tests: layout arithmetic for each layout, spacing/margins, PoT sizing,
    pixel-level comparison (sheet pixels equal frame pixels at rectangles),
    metadata schema, single-frame and large frame-count cases.
- **Acceptance criteria**: builder output verified pixel-exact on fixtures;
  metadata contains every required field from `docs/plan.md` §14.

### M6-2 Sprite Sheet Generator UI (`features/sprite_sheets/view.py`)
- **Deps**: M6-1.
- **Deliverables**:
  - Per-animation sheet generation with live preview (scaled for display),
    layout/spacing/margin/PoT controls, sheet dimension readout, warnings for
    oversized sheets.
  - Output to `spritesheets/<character>/<animation>.png` and `.json`; regenerate
    without touching sources; integrated with background job runner.
- **Acceptance criteria**: generate/regenerate works from UI; files and metadata
  persist; preview matches generated sheet.

### M6-3 Godot 4 export writer (`features/godot_export/exporter.py`, `validation.py`)
- **Deps**: M6-1, M5-1 (approval state optional).
- **Deliverables**:
  - **Method A — individual frames**:
    `exports/godot/characters/<character_slug>/animations/<animation_slug>/frame_####.png`
  - **Method B — sprite sheets**:
    `exports/godot/characters/<character_slug>/spritesheets/<animation_slug>.png`
    plus metadata JSON.
  - **Godot resources** (real Godot 4 syntax, not invented):
    - Valid `SpriteFrames` `.tres` resources with `load_steps`, `ExtResource`
      texture references (`Texture2D` PNGs), and for sheet mode `AtlasTexture`
      sub-resources referencing frame regions; animation names, FPS
      (`speed`), loop flag (`loop = true/false`), frame ordering.
    - An EditorScript (`.gd`, `@tool`, `extends EditorScript`) that creates
      `AnimatedSprite2D` nodes / applies `SpriteFrames` resources into the
      scene and saves the resources, or an equivalent import helper documented
      in the export README. No fictional `.import` format dependencies.
    - `metadata.json` per export mirroring project/character/animation/frame
      data.
  - **Validation** (`validation.py`): structural checks of generated `.tres`
    (header, `load_steps` count, resource ids, path references exist, scripts
    parse with GDScript syntax rules kept simple), PNG dimensions match frame
    rectangles. Optional real validation test: if `godot` 4.x binary is on
    `PATH`, run headless (e.g. `godot --headless --path <tmp_project> --import`
    or script load) and assert resources load with zero errors; otherwise mark
    that integration test skipped with explicit reason. Never claim validation
    ran without output.
  - Export history record added to `project.export_history`.
  - Tests: directory layouts for both methods, metadata contents, `.tres`
    structure/load_steps/ExtResource/AtlasTexture rects, editor script
    presence, atomic failure cleanup, re-export idempotency, export history
    update.
- **Acceptance criteria**: exported assets are valid Godot 4 resources per
  structural tests and headless Godot when available; user can import the
  output into Godot without recreating animations manually.

### M6-4 Godot export UI (`features/godot_export/view.py`)
- **Deps**: M6-3.
- **Deliverables**:
  - Select characters/animations, export method (A/B/both), output preview,
    validation summary, "Export" with progress/cancel, jump-to-folder path
    display, recent export card updates on dashboard.
  - Prevent or clearly warn about exporting unapproved/invalid animations
    (show QC issue counts; allow explicit override with confirmation).
- **Acceptance criteria**: export runs off UI thread, validation results shown,
  history updated, output paths match plan layout.

---

## Milestone 7 — Finalization

**Goal**: Production hardening, end-to-end validation, documentation, and
Fedora Linux packaging.

**Prerequisites**: Milestones 1–6 complete.

### M7-1 End-to-end integration tests (`tests/integration/`)
- **Deps**: M2–M6.
- **Deliverables**: scripted headless pipeline test with generated synthetic
  sprite sheet fixture: create project → create character/animations → import
  sheet → detect/extract → remove background → normalize/align → QC → generate
  sprite sheet → export Godot assets → reopen project and verify every artifact
  and metadata file. Also test cancel/failure recovery mid-pipeline.
- **Acceptance criteria**: integration test passes deterministically without UI
  or network; covers all acceptance criteria in `docs/plan.md` §22 that can be
  exercised headlessly.

### M7-2 Performance and responsiveness
- **Deps**: M2–M6.
- **Deliverables**: benchmark script (kept in `scripts/` or documented) for
  large sheet import/extraction/normalization/sheet build (e.g., 4096×4096
  sheets, 100+ frames); ensure work stays off UI thread, memory usage bounded,
  avoid unnecessary array copies in `processing/`; measure improvements before/
  after.
- **Acceptance criteria**: large-sheet processing keeps Flet responsive with
  progress updates and cancellation; documented timings on the dev machine.

### M7-3 Error handling and recovery audit
- **Deps**: all processing modules.
- **Deliverables**: audit every stage for actionable error messages, cleanup of
  partial outputs, retry path, cancellation safety, atomic manifests, and
  interrupted-job recovery; add missing tests.
- **Acceptance criteria**: no silent failure paths; every error surfaces in UI
  and logs; partial files never corrupt existing manifests.

### M7-4 Documentation
- **Deps**: M2–M6.
- **Deliverables**: final README (workflow tutorial: project → import →
  process → preview → edit → QC → sheet → Godot export), Godot import
  instructions, project.json/metadata schema reference, AGENTS.md updates,
  changelog/release notes.
- **Acceptance criteria**: a new user can follow README to take a sheet through
  export into Godot without external help.

### M7-5 Fedora Linux packaging
- **Deps**: M7-1, M7-4.
- **Deliverables**: decide and implement reproducible desktop packaging for
  Fedora (e.g., Flet's desktop build/PyInstaller bundling or a launcher + RPM
  spec once tested with the bundled Flet desktop client); `.desktop` entry,
  icon, launcher script, documented build script under `packaging/` that
  produces an installable `.rpm` or clearly packaged bundle. Verify app starts
  from packaged artifact on Fedora with a writable user data dir and no repo
  checkout.
- **Acceptance criteria**: packaged artifact installs/launches on Fedora,
  creates/opens a project, and all tests still pass from source.

### M7-6 Release gate
- **Deps**: M7-1..M7-5.
- **Deliverables**: run full test suite, manual UI walkthrough of §22 acceptance
  criteria, tag release, update docs status table.
- **Acceptance criteria**: all §22 criteria verified with evidence (test output
  or manual desktop session); no known critical defects.
