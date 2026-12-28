# Changelog

All notable changes to Animation Factory are documented in this file.
This project follows semantic versioning once public releases begin.

## [0.1.0] — 2026-12-28

First production release. Completes Milestones 1–7 in `docs/plan.md` and
`docs/task-breakdown.md`.

### Added

- **Foundation**: Flet desktop shell with 7-section navigation, portable
  schema-versioned `project.json`, atomic metadata/project writes, recent
  projects, last-project restore, settings, and interrupted-job recovery.
- **Characters, animations, and import**: character/animation/reference-image
  management; synthetic sheet and individual-image import; automatic grid,
  connected-component, and manual frame extraction with preview flags; lossless
  PNG extraction, provenance manifests, and rollback on failure/cancel.
- **Processing pipeline**: border-connected color keying, optional local
  `rembg`, shared-scale canvas normalization, pivot/foot-contact alignment,
  per-frame offsets, fresh/stale stage fingerprints, batch processing, and
  background jobs with progress and cancellation.
- **Animation Studio & Frame Editor**: real-time playback/preview controls,
  checkerboard/background/zoom/grid options; MP4/GIF **Export Video** of the
  final frames for review (FPS, repeat cycles, checkerboard or solid
  background, progress and cancellation); non-destructive frame reorder,
  duplicate, delete, replace, rotate, flip, crop, offset/pivot overrides with
  undo/redo and content-addressed edit blobs.
- **Quality Control**: deterministic potential-issue checks, configurable
  thresholds, fingerprint-bound reports, staleness tracking, manual approval
  with notes, and Markdown report export via a save dialog.
- **Sprite Sheet Generator**: deterministic horizontal/vertical/grid layouts,
  spacing/margins, power-of-two padding, pixel-exact packing, metadata JSON,
  live scaled preview, and persisted sheet settings and jobs.
- **Godot 4 Export**: individual PNG frames, sprite sheets, or both; real
  `SpriteFrames` `.tres` resources with `AtlasTexture` regions; `@tool extends
  EditorScript` scene helper; README and full export metadata; structural and
  optional real headless Godot validation; atomic staging/swap with failure and
  cancellation recovery; QC override confirmation; persisted export history.
- **Finalization (M7)**: full headless integration tests, large-sheet
  benchmarks and copy-reduction optimizations, transactional stage/sheet
  writes, recovery hardening and logging audit, schema/performance/packaging
  documentation, CLI `--version`, and a self-contained Fedora Linux desktop
  bundle with launcher, desktop entry, icon, and installer.

### Fixed / hardened

- Processing stage writes now build in a sibling staging directory and swap
  atomically, preserving the previous stage output and manifest on failure or
  cancellation.
- Sprite sheet PNG + JSON are published as a logical pair with rollback to the
  previous pair if either replacement fails.
- Avoided redundant image conversions/copies in RGBA loading, background
  passthrough, frame extraction, sheet composition, and unclipped alpha
  compositing.

### Verification

- `uv run pytest` covers unit and integration suites, including a real Godot 4
  headless resource-load test when `godot` is on `PATH` (skipped with an
  explicit reason otherwise).
- `scripts/benchmark_large_sheet.py` and `scripts/benchmark_copies.py` record
  performance measurements on synthetic large sheets.
- Standalone Fedora bundle builds and launches without a repository checkout.
