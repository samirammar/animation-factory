# AGENTS.md — Development Rules for Animation Factory

Read `docs/plan.md` (product requirements) and `docs/task-breakdown.md`
(milestones, dependencies, acceptance criteria) before changing code.

## Commands

```bash
uv sync                       # install dependencies from uv.lock
uv run pytest                 # run tests (must pass before a feature is complete)
uv run animation-factory      # run the desktop app
uv run python -m animation_factory
```

- Use **uv exclusively** for dependencies: `uv add`, `uv add --dev`,
  `uv add --optional <group>`. Never use `pip`, Conda, or Docker.
- Keep `pyproject.toml` and `uv.lock` in sync. Commit both.
- `rembg` is an optional extra (`uv sync --extra rembg`); core features must
  import and work without it.
- No AI API integrations, no cloud dependencies for local processing, no
  network requirement at runtime. Use local models/engines only when explicitly
  selected by the user.

## Architecture boundaries

- `core/` — domain models, validation, project/settings persistence, events.
  Must not import `flet`, `ui`, or `features`.
- `processing/` — pure image/CPU work (image loading, frame detection,
  extraction, background removal, normalization, alignment; later quality
  checks, sheet building). Must not import `flet`, `ui`, or `core`; accepts
  progress callbacks and cancellation tokens. Must be usable from tests and
  scripts headlessly.
- `core/character_service.py` and `core/import_service.py` — validated
  in-memory mutations plus staged import/frame-manifest handling. Services do
  not save `project.json`; the UI controller saves via `commit_project_change`.
- `core/processing_service.py` — deterministic processing stages over extracted
  frames, fingerprint-based freshness, in-memory preview, batch runner, job
  history helpers. Original extracted frames are read-only; stage outputs live
  under `working/<character>/<animation>/stages/<stage>/`. Effective sources
  resolve `Animation.frame_meta[id].edited_path` first, otherwise the extracted
  manifest file.
- `core/sprite_service.py` / `core/godot_export_service.py` — sprite sheet and
  Godot export orchestration. Sheet PNG + JSON publish as a transactional pair;
  Godot exports stage under `exports/.godot_staging_*`, validate, then swap
  into `exports/godot/` atomically. Never publish partial exports or overwrite
  a previous export on failure/cancellation. Processing stage outputs are also
  written into sibling staging dirs and swapped atomically.
- `core/frame_editor_service.py` — bounded undo/redo snapshots and frame ops
  (reorder/delete/duplicate/replace/rotate/flip/crop/offset/pivot override).
  Edited images are immutable content-addressed blobs under
  `working/.../edited/blobs/`; never overwrite a blob or an extracted frame.
- `processing/quality.py` — pure deterministic quality checks on final frames
  (missing frames, empty/near-empty, duplicates/perceptual near-duplicates,
  dimensions, edge/interior transparency, position drift, scale/bbox variation,
  discontinuity outliers). No Flet/core imports.
- `core/quality_service.py` — resolves final frames for checks, fingerprints
  animation state + thresholds for report staleness, persists reports and manual
  approval in project metadata. Error-level issues block approval; warning-level
  issues may be approved with a note. Wording must always describe potential
  issues for manual review, never guaranteed defects or guarantees of quality.
- `features/preview/controller.py` — pure clock-injected playback logic; keep
  it free of Flet/timer imports so drift/loop/direction behavior stays unit
  testable.
- `features/` — feature-specific UI and dialogs. Call `core`/`processing`
  services; do not reimplement persistence or image logic in views.
- `ui/` — application shell, navigation, theme, shared components.
- Views never perform blocking processing on the Flet event loop. Run long work
  off the UI thread (`page.run_thread` / worker threads) with progress reporting
  and cancellation, then marshal updates back to the UI.
- Stateful views with timers/async loaders (`AnimationStudioView`,
  `FrameEditorView`) expose `dispose()`; register it on
  `FactoryApp._view_cleanup` via `_build_current_view` so refresh/navigation
  cancels tasks and stops playback. View cleanup must never raise.

## Non-negotiable safety rules

1. **Never modify, downscale, or overwrite original source artwork.** Copy
   imports into `sources/`; write derived files only to `working/`, `approved/`,
   `spritesheets/`, or `exports/`.
2. Use atomic writes (`animation_factory.utils.files.atomic_write_json` /
   `atomic_write_text` / `atomic_write_bytes`) for project metadata, settings,
   manifests, and any file whose partial state would corrupt user work.
   Imported originals are copied into `sources/imports/<import_id>/` and staged
   references into `sources/characters/<id>/references/`; only copies created
   by an unaccepted import are removed on cancel.
3. Never silently drop a frame. Report empty/duplicate/invalid frames and let
   the user decide.
4. Background removal and destructive-looking edits must be undoable and must
   never touch the original source copy.
5. Do not invent Godot file formats. Generated resources must match Godot 4
   syntax and be validated (structural tests plus headless Godot verification
   when the binary is available).

## Project file contract

- `project.json` stores portable metadata only. `Project.directory` is a
  runtime binding and is excluded from serialization.
- Increment `PROJECT_SCHEMA_VERSION` and add an explicit migration in
  `ProjectManager.open_project` whenever the schema changes incompatibly.
  Newer-version files must be rejected with a clear `ProjectValidationError`.
- Character/animation data lives inside `project.json`; relative paths are
  preferred for project-owned files (reference images, frames, exports).
- Schema v2 keeps ordered frame ids in `Animation.frames` and rich metadata in
  `Animation.frame_meta` (`FrameMeta`). `ProjectManager.open_project` migrates
  v1 projects (backfilling meta from the extracted manifest when available) and
  persists v2. Never let `frame_meta` contain ids missing from `frames`.
- Quality data is additive in schema v2: `Project.quality_thresholds` stores
  project-level defaults and `Animation.quality_report` stores the latest
  fingerprint-bound report + approval. Any change to frames, frame metadata,
  processing settings, source files, or thresholds must change the report
  fingerprint so stale reports never count as approved.
- Milestone 6 fields are also additive in schema v2: `Animation.sheet_config`
  stores per-animation sprite sheet layout settings and
  `Project.godot_export_method` stores the last/default Godot export method.
  Export history stays in `Project.export_history`; generated files live under
  `spritesheets/` and `exports/godot/`.
- Application-level settings (recents, last project, default projects folder)
  live only in `settings.json` under the app data dir — never inside a project.

## UI conventions

- Dark palette and spacing come from `ui/theme.py` (`COLORS`, `SIDEBAR_WIDTH`);
  component builders live in `ui/components/primitives.py`. Do not hardcode a
  second set of colors or button styles in feature views.
- Flet 1.x API only: `ft.run(...)`, `ft.Page.show_dialog(...)` /
  `pop_dialog(...)`, `ft.FilledButton` / `OutlinedButton` / `TextButton`,
  `ft.Icons.*`. `ElevatedButton` no longer exists.
- Flet 1.2 layout gotchas verified by probes: a tall `AlertDialog` with
  `scrollable=True` can render nothing — use `scrollable=False` with a bounded
  content height and an inner scrolling `Column`. `ft.Row(wrap=True)` inside a
  scrollable dialog column can render a grey `ErrorWidget` — use a plain `Row`
  sized to fit, or a `ListView`. Flet dialog `Row`/`Container` labels clip at
  the scroll viewport top edge; keep a small spacer there.
- Do not call `app.show_snack(...)` from inside a modal dialog: Flet stacks the
  snackbar with dialogs, so a later `pop_dialog()` may dismiss the snackbar
  instead of the dialog. Use inline feedback text inside the dialog and keep
  `pop_dialog()` for the dialog itself.
- Flet event handlers may take zero args or one event arg, sync or async.
  **Do not use `lambda x=value: ...` as a click handler** — Flet counts default
  params and will pass the event object into `x`. Use `functools.partial` or a
  zero-argument nested function for closures.
- Navigation sections not yet implemented in the current milestone must render
  `build_planned_section(...)` with the milestone number and planned
  capabilities — never a dead button or a fake working screen.
- User-facing errors are shown inline for form validation and via `show_snack`
  for action failures; never silent failures or raw tracebacks.

## Code conventions

- Python 3.12+, full type hints, `from __future__ import annotations`.
- Modular feature-based layout per `docs/plan.md`; keep functions/classes
  clearly named; avoid speculative abstractions and global mutable state.
- Use Pydantic v2 models for persisted data (`StrEnum`, `field_validator`,
  `model_validator`, `ConfigDict`).
- Raise domain errors (`ProjectError` subclasses) from core services; UI catches
  them and reports cleanly.
- No placeholder implementations of real functionality. Work for a milestone is
  complete only when its acceptance criteria and tests pass.

## Tests

- pytest tests live in `tests/unit/` and `tests/integration/` with reusable
  fixtures in `tests/conftest.py`. Integration tests must run headlessly and
  deterministically without network/Flet; real Godot tests skip with an
  explicit reason when the binary is absent.
- `scripts/benchmark_large_sheet.py` and `scripts/benchmark_copies.py` are the
  performance measurement entry points; record timings in
  `docs/performance.md` when changing hot image paths.
- `packaging/` contains the reproducible Fedora bundle builder, launcher,
  desktop entry, icons, and installer. Build output lives in gitignored
  `build/`/`dist/`; do not commit build artifacts.
- Every processing module (frame detection, extraction, background removal,
  normalization, alignment, sprite sheet builder, Godot export, project
  persistence) requires deterministic tests built on generated/synthetic images
  stored under `tests/fixtures/` (or created in `tmp_path`).
- Tests must not depend on real user artwork, network access, or a Flet window.
- Keep `uv run pytest` green after every change. Do not mark a feature complete
  while its tests fail.
- When adding user-visible behavior, verify the actual Flet surface (launch app,
  check layout/state) in addition to unit tests. For headless verification use a
  temporary probe script; do not leave throwaway scripts in the repository.
