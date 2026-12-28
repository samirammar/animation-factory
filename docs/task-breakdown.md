# Animation Factory — Milestone 2–7 Task Breakdown

Milestones 1 and 2 are complete: foundation (uv project, Flet shell with all
seven navigation sections, project persistence, recovery, settings, event bus),
character/animation workspaces with reference images, sprite-sheet and
individual-image import, grid/component/manual frame detection, lossless frame
extraction with preview, progress/cancellation, and unit tests.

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

**Goal**: The user can optionally remove backgrounds, normalize frame canvases,
apply pivots/foot-contact alignment, and rerun individual stages with visual
before/after comparison and undo.

**Prerequisites**: Milestone 2 complete (extracted frames with manifests).

### M3-1 Background removal (`processing/transparency.py`)
- **Deps**: M2-4.
- **Deliverables**:
  - Strategies:
    - `passthrough`: keep existing alpha (already-transparent PNGs).
    - `color`: remove a user-selected background colour with tolerance
      (Euclidean/Lab colour distance), soft-edge feathering option, and
      alpha-preserving output for pixels that already have partial alpha.
    - `rembg`: optional engine; lazily imported so the app works without the
      `rembg` extra; clear actionable error dialog when unavailable. Model
      selection/caching handled locally; no network calls from the app code.
  - Colour picking helper: sample background colour from a chosen pixel of the
    image (UI reports the sampled colour and allows manual hex override).
  - Output: `working/.../background_removed/frame_####.png` + manifest; original
    extract untouched.
  - Preserve character outlines, thin weapons/accessories, and semi-transparent
    pixels (tests with anti-aliased edge fixtures). Colour mode only makes
    background pixels
    transparent; never flatten semi-transparent foreground pixels into opaque.
  - Tests: solid-colour removal accuracy, tolerance behavior, semi-transparent
    alpha preserved, `rembg` unavailable path raises expected error, source
    unchanged.
- **Acceptance criteria**: before/after compare available; color mode is
  deterministic across runs; disabled/off mode copies/links through with no
  pixel change; tests pass with and without `rembg` installed.

### M3-2 Canvas normalization (`processing/normalization.py`)
- **Deps**: M3-1 (or M2-4 when bg removal is skipped).
- **Deliverables**:
  - Target canvas width/height from character override or project defaults.
  - Aspect-ratio-preserving fit (`contain`) with no non-uniform stretching;
    transparent padding; optional `allow_upscale` flag (default off) and fit
    mode.
  - **Animation-level scale policy**: prefer a single shared scale factor for
    all frames of an animation (derived from the largest required fit) to avoid
    visible scale fluctuations; per-frame independent scaling is only an
    explicit option for special cases.
  - Output `working/.../normalized/frame_####.png` + manifest recording canvas
    size, scale, and offsets.
  - Tests: exact output dimensions; aspect ratio preserved; shared-scale policy
    keeps relative character size constant; no upscaling when disabled.
- **Acceptance criteria**: every normalized frame in an animation has identical
  dimensions; no stretching; regenerating a single stage is idempotent.

### M3-3 Alignment and pivot system (`processing/alignment.py`)
- **Deps**: M3-2.
- **Deliverables**:
  - Bounding-box detection of opaque content (alpha threshold configurable).
  - Alignment modes:
    - bounding-box center,
    - foot-contact (bottom-center based on bottom-most opaque rows, robust to
      small stray pixels/masks via percentile or cluster threshold),
    - configurable pivot modes: center, bottom center (recommended default for
      platformers), bottom left, bottom right, custom normalized coordinates.
  - Manual X/Y offsets per animation (default) and per frame override; offsets
    applied without resampling where integer.
  - Output `working/.../aligned/frame_####.png` + manifest with bbox, content
    center/bottom, pivot pixel coordinates.
  - Preview overlay helpers (pivot crosshair, bbox, guides, onion-skin option).
  - Tests: known-offset fixtures align to the expected pixel; custom pivot
    coordinates map correctly; bottom-center alignment equalizes foot lines;
    no independent per-frame scaling.
- **Acceptance criteria**: alignment guides and pivot overlays display in UI;
  pivot coordinates reported in manifest match the canvas; alignment can be
  re-run after changing pivot without re-normalizing.

### M3-4 Reusable processing pipeline and background jobs (`processing/pipeline.py`, `core/jobs.py`)
- **Deps**: M3-1, M3-2, M3-3.
- **Deliverables**:
  - `PipelineStage` protocol with `name`, `run(context) -> StageResult`;
    stages: import/extract (M2), background removal, normalization, pivot
    alignment, (M5 quality), (M6 sprite sheet, Godot export).
  - `JobContext`: project reference, character/animation scope, progress
    callback, cancellation event/token, logging to project `logs/`.
  - Job persistence in `project.processing_jobs` (atomic save at transitions);
    failures record error text and leave previous stage output intact.
  - UI job runner using worker threads + `page.run_task` marshaling; progress
    bars and Cancel; single-stage rerun controls per animation; "run from
    stage" option.
  - Tests: stage independence (run stage N after editing spec), cancellation at
    boundaries, failure path records `failed`, interrupted jobs recovered on
    reopen (already core behavior), rerun idempotency.
- **Acceptance criteria**: each stage is independently runnable from UI and
  tests; cancellation stops within a bounded time and no manifest is corrupted;
  UI stays responsive while jobs run.

### M3-5 Processing UI (`features/background_removal/`, `features/normalization/`)
- **Deps**: M3-1..M3-4.
- **Deliverables**:
  - Controls per character/animation: background mode (off/passthrough/color/
    rembg), colour picker + tolerance, canvas size override, fit mode, scale
    policy, alignment mode, pivot selector, offsets; "Run stage" and "Run all".
  - Before/after comparison view with per-frame navigation; undo processing
    (revert to previous stage output / re-run without the optional stage).
  - Batch operations across selected animations/characters, with per-animation
    progress and error summary.
- **Acceptance criteria**: before/after works; undo restores prior output;
  processing a batch shows accurate progress and cancellation; UI verified by
  launch for desktop layout.

---

## Milestone 4 — Animation Studio & Frame Editor

**Goal**: Real-time preview of final export-equivalent frames plus visual frame
management with non-destructive edits and undo/redo.

**Prerequisites**: Milestone 3 complete.

### M4-1 Frame model and schema migration
- **Deps**: M3.
- **Deliverables**:
  - Replace `Animation.frames: list[str]` with a rich `Frame` record (id,
    source/extracted/processed/approved relative paths, dimensions, offsets,
    pivot override, order) or equivalent normalized storage; update M2/M3
    manifests to map to frame ids.
  - Bump `PROJECT_SCHEMA_VERSION` to 2 with migration from v1 (existing frame
    id lists load with defaults where files are absent); test v1 fixture opens
    cleanly and re-saves as v2.
  - Tests: migration, JSON round-trip, uniqueness/order validation.
- **Acceptance criteria**: old M1/M2 projects open without data loss; new frame
  metadata persists and validates.

### M4-2 Animation Studio preview (`features/preview/`)
- **Deps**: M4-1, M3-5.
- **Deliverables**:
  - Play, pause, stop, previous/next frame, scrub timeline.
  - FPS override for preview vs animation default, playback speed, loop
    toggle; playback direction respected (forward, reverse, ping-pong).
  - Background choices: checkerboard transparency, solid colour (colour
    picker), dark/light; zoom controls; grid overlay; frame counter.
  - Preview renders exactly the frames that will be exported (final normalized/
    aligned approved/processed set, with the same scaling/pivoting rule).
  - Timeline strip with frame thumbnails, current-frame highlight, and
    independent preview per animation; preview selection persisted per session.
  - Non-overlapping playback timer logic isolated in a testable controller
    class (`PreviewController`) with unit tests for frame-at-time and
    direction/loop behavior; no UI-blocking loops.
- **Acceptance criteria**: playback at configured FPS advances frames on
  schedule in the running desktop app; loop/direction/step controls behave;
  timeline reflects current frame; no drift accumulation after long playback
  (timer computes frame from elapsed time).

### M4-3 Frame Editor (`features/frame_editor/`, `processing/frame_ops.py`)
- **Deps**: M4-1.
- **Deliverables**:
  - Thumbnail workspace: select single/multiple frames; drag-and-drop reorder
    (with keyboard-accessible fallback); delete, duplicate, replace, rotate
    (90° multiples + optional free angle), flip horizontal/vertical, crop.
  - Per-frame offset X/Y and pivot adjustments; batch operations apply to
    selection; operations write new/derived files in the editable stage folder
    and never touch `sources/`.
  - Undo/redo stack per animation (command pattern or snapshot manifest;
    bounded history); persistence of edits and order.
  - Tests: each pixel operation (rotation/flip/crop/duplicate/replace), ordering
    after reorder, undo/redo sequences, source-file immutability, batch
    selection semantics.
- **Acceptance criteria**: editing frames updates preview and persists after
  reopen; undo/redo restores exact prior state; original artwork bytes
  unchanged.

---

## Milestone 5 — Quality Control

**Goal**: Automated checks flag potential animation problems with a report and
manual approval workflow. Wording must present them as potential issues, never
guarantees.

**Prerequisites**: Milestone 4 complete (frame metadata + preview).

### M5-1 Quality checks engine (`features/quality_control/checks.py` + models)
- **Deps**: M4-1.
- **Deliverables**:
  - `QualityIssue` model: id, animation_id, frame_index (optional), check name,
    severity (`info` / `warning` / `error`), message, measured value, threshold.
  - Checks:
    1. missing frame files / gaps in frame order,
    2. empty or near-empty frames (opaque pixel ratio below threshold),
    3. duplicate frames (pixel hash + perceptual hash for near-duplicates),
    4. incorrect dimensions (canvas size mismatch),
    5. unexpected transparency (content touching canvas edges / unexpectedly
       transparent interior ratio),
    6. character position inconsistencies (bbox center / foot-line drift from
       animation median beyond threshold),
    7. large scale differences (bbox height/area ratio between frames),
    8. unusual bounding-box variations,
    9. potential animation discontinuities (frame-to-frame pixel diff / motion
       magnitude outliers).
  - Configurable thresholds (project-level defaults, per-animation override
    later); checks are deterministic and independent of UI.
  - Persist report per animation in project metadata or adjacent JSON; mark
    approved status + approver note + timestamp.
  - Tests with synthetic good/bad frame sets to trigger each check and a clean
    set producing no warnings; threshold boundary tests.
- **Acceptance criteria**: every check has a test proving it flags the intended
  fixture and stays quiet on a clean fixture; report persists.

### M5-2 Quality report UI (`features/quality_control/view.py`)
- **Deps**: M5-1.
- **Deliverables**:
  - Report screen for selected animation: summary counts by severity, list of
    issues, thumbnail jump-to-frame, measured values, explanation of the check,
    "potential issue — review manually" wording.
  - Manual approval toggle with optional note; re-run checks button; shows
    approved state in dashboard/preview.
  - Add navigation entry or integrate into Animation Studio/Frame Editor per
    plan navigation (Quality Control section can be added to navigation registry
    with its own section if desired, or a tab within studio).
- **Acceptance criteria**: warnings display with frame context; manual approval
  persists; quality report updates when frames change.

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
