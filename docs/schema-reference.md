# Project, metadata, and export schema reference

All JSON files are UTF-8, pretty-printed, and written atomically. Application
settings live outside projects in `settings.json`; everything below lives in the
project folder except where noted.

## `project.json` (schema version 2)

Top-level fields:

| Field | Type / default | Notes |
| --- | --- | --- |
| `schema_version` | integer, `2` | Versions > 2 are rejected; v1 is migrated on open. |
| `id` | string | Opaque project identifier. |
| `name` | non-empty string, ≤ 80 chars | Display name; folder chosen separately. |
| `description` | string, `""` | Free text. |
| `target_engine` | `"godot_4"` | Validated enum. |
| `frame_width`, `frame_height` | integers 8–4096, default `128` | Default canvas dimensions. |
| `default_fps` | integer 1–120, default `12` | Default animation FPS. |
| `default_export_format` | `"png_frames"` \| `"sprite_sheets"` | Project default. |
| `godot_export_method` | `"individual_frames"` \| `"sprite_sheets"` \| `"both"`, default `"both"` | Last/default Godot export method. |
| `created_at`, `updated_at` | ISO-8601 UTC timestamps | Updated on project saves. |
| `characters` | array of character objects | Unique ids and case-insensitive names. |
| `quality_thresholds` | object | Project-level QC thresholds (see below). |
| `export_history` | array of export records | Appended on successful Godot export. |
| `processing_jobs` | array of job records | Running/pending/finished jobs, trimmed to recent history. |

`Project.directory` is a runtime-only binding and is **never serialized**.

### Character object

| Field | Notes |
| --- | --- |
| `id` | Unique id. |
| `name` | Unique case-insensitively, ≤ 80 chars. |
| `description`, `art_style` | Free text. |
| `reference_images` | Project-relative paths under `sources/characters/<id>/references/`. |
| `frame_width`, `frame_height` | Optional per-character canvas override (both set together). |
| `pivot` | `{mode, x?, y?}`; modes `center`, `bottom_center`, `bottom_left`, `bottom_right`, `custom`; custom uses normalized `x`/`y` in 0..1. |
| `animations` | Array of animation objects (unique ids and case-insensitive names). |
| `created_at`, `updated_at` | Timestamps. |

### Animation object

| Field | Notes |
| --- | --- |
| `id` | Unique id within character. |
| `name` | Unique case-insensitively per character, ≤ 60 chars. |
| `fps` | Integer 1–120. |
| `loop` | Boolean. |
| `playback_direction` | `"forward"`, `"reverse"`, or `"ping_pong"`. |
| `frames` | Ordered list of frame ids. |
| `frame_meta` | Map of frame id → frame metadata; keys must match `frames`. |
| `processing` | Pipeline profile: `{background, normalization, alignment}`. |
| `quality_report` | `null` or latest fingerprint-bound `QualityReport`. |
| `sheet_config` | Sprite sheet layout settings (additive in schema v2). |

### `frame_meta` entry

| Field | Notes |
| --- | --- |
| `source_path` | Project-relative original/provenance path (optional). |
| `extracted_path` | Project-relative extracted frame PNG (optional). |
| `edited_path` | Project-relative immutable content-addressed edit blob (optional). |
| `processed_path`, `approved_path` | Reserved project-relative paths. |
| `width`, `height` | Pixel dimensions 1–32768. |
| `pivot_override` | Optional pivot config overriding animation alignment pivot. |

Extracted frames live under `working/<character_id>/<animation_id>/extracted/`
with a `manifest.json` (schema version 1) listing frame ids, filenames, source
provenance, region rectangles, dimensions, duplicate/empty/trim flags. Edited
blobs live under `working/.../edited/blobs/` and are never overwritten.

### Processing profile

- `background`: `{mode: "none"|"color"|"rembg", color: "#RRGGBB", tolerance: 0..100}`
- `normalization`: `{width, height, scale_mode: "fit"|"none", allow_upscale: bool}`
- `alignment`: `{pivot, foot_contact: bool, offset_x, offset_y, frame_offsets: {frame_id: {x, y}}}`

Each stage output lives under `working/<character_id>/<animation_id>/stages/<stage>/`
(`background_removal`, `normalization`, `pivot_alignment`) with `frame_####.png`
and a manifest containing `fingerprint`, `settings`, per-frame metadata, and
warnings. Stage writes are staged and swapped atomically.

### Quality report (`Animation.quality_report`)

`{animation_id, generated_at, fingerprint, frame_count, thresholds, issues[],
approved, approval_note, approved_at}`. Each issue has `{id, animation_id,
frame_index?, frame_id?, check, severity: "info"|"warning"|"error", message,
measured_value?, threshold?}`. Any change to frames, frame metadata, source
markers, processing settings, or thresholds changes `fingerprint`, making old
reports stale and unable to count as approved.

### `Animation.sheet_config`

`{layout: "horizontal"|"vertical"|"grid", max_columns: 1..256, spacing_x,
spacing_y: 0..1024, margin_left/top/right/bottom: 0..4096, power_of_two: bool}`.
Layouts and options follow `docs/plan.md` §14.

### Export record (`Project.export_history[]`)

`{id, created_at, format: "png_frames"|"sprite_sheets", destination:
"exports/godot", character_names[], animation_count, frame_count}`.

### Processing job (`Project.processing_jobs[]`)

`{id, label, stage, status: "pending"|"running"|"completed"|"failed"|
"cancelled"|"interrupted", progress: 0..1, error?, character_id?,
animation_id?, created_at, updated_at}`. Jobs left `running` when the app closes
are marked `interrupted` with an explanatory error on the next open.

## Project workspace layout

```text
<project>/
├── project.json
├── sources/
│   ├── characters/<character_id>/references/
│   └── imports/<import_id>/                # staged originals/provenance
├── working/<character_id>/<animation_id>/
│   ├── extracted/frame_####.png + manifest.json
│   ├── stages/<stage>/frame_####.png + manifest.json
│   └── edited/blobs/<sha256>.png
├── approved/
├── spritesheets/<character_slug>/<animation_slug>.png + .json
├── exports/godot/                          # atomically published export package
└── logs/
```

Slugs are lowercase filesystem-safe names derived from display names; collisions
within a scope deterministically append a short id suffix.

## Sprite sheet metadata JSON

Written beside each generated sheet at
`spritesheets/<character_slug>/<animation_slug>.json` (and copied into Godot
exports under `characters/<character_slug>/spritesheets/`):

```json
{
  "schema_version": 1,
  "generator": "Animation Factory",
  "character_id": "...",
  "character_name": "Desert Hero",
  "character_slug": "desert-hero",
  "animation_id": "...",
  "animation_name": "Walk",
  "animation_slug": "walk",
  "frame_count": 6,
  "fps": 10,
  "loop": true,
  "playback_direction": "forward",
  "frame_width": 48,
  "frame_height": 48,
  "frames_source": "stage",
  "pivot": {"mode": "bottom_center", "x": 0.5, "y": 1.0, "pixel_x": 24.0, "pixel_y": 48.0},
  "sheet_file": "spritesheets/desert-hero/walk.png",
  "metadata_file": "spritesheets/desert-hero/walk.json",
  "sheet_width": 256,
  "sheet_height": 128,
  "layout": {"type": "grid", "columns": 3, "rows": 2, "cell_width": 48, "cell_height": 48, "base_width": 148, "base_height": 99, "width": 256, "height": 128, "max_columns": 3, "spacing_x": 1, "spacing_y": 1, "margin_left": 1, "margin_top": 1, "margin_right": 1, "margin_bottom": 1, "power_of_two": true, "power_of_two_applied": true},
  "frame_order": ["frame-id-1", "..."],
  "frames": [
    {"index": 0, "frame_id": "...", "source_file": "...", "filename": "frame_0.png", "x": 1, "y": 1, "w": 48, "h": 48}
  ]
}
```

Frames are pasted pixel-exact with no resampling; margins/spacing/power-of-two
padding are transparent.

## Godot 4 export package (`exports/godot/`)

```text
exports/godot/
├── README.md
├── metadata.json
├── tools/setup_animations.gd
└── characters/<character_slug>/
    ├── <character_slug>_sprite_frames.tres
    ├── animations/<animation_slug>/frame_####.png        # Method A / both
    └── spritesheets/<animation_slug>.png + .json          # Method B / both
```

### Export `metadata.json`

Top-level: `{schema_version: 1, generator, generated_at, project: {id, name},
target_engine: "godot_4", method: "individual_frames"|"sprite_sheets"|"both",
characters[], tools: {editor_script, readme, sprite_frames[]},
animation_count, frame_count}`.

Each character: `{character_id, character_name, character_slug, sprite_frames,
animations[]}`. Each animation: `{animation_id, animation_name,
animation_slug, fps, loop, playback_direction, frame_count, frame_width,
frame_height, frames_source: "stage"|"preview", pivot, methods[],
individual_frames[] (relative paths), sprite_sheet, sprite_metadata,
sheet_width, sheet_height, layout, frames[], quality: {state, approved}}`.

Each frame entry: `{index, frame_id, source_file, filename, width, height, x,
y, w, h}`; `x/y/w/h` are the sheet rect (or full frame rect for individual-only
exports). Every path in `metadata.json` is relative to the export root and
`res://` resource paths in `.tres`/`.gd` map to those same files.

### `SpriteFrames` `.tres`

Real Godot 4 text resource (`format=3`): `[gd_resource type="SpriteFrames"
load_steps=N format=3]` where `N = ext_resources + sub_resources + 1`;
`ExtResource` entries of type `Texture2D` point at exported PNGs; sheet exports
use `AtlasTexture` sub-resources with `region = Rect2(x, y, w, h)`; `[resource]`
contains `animations = [...]` with frame `texture` references, `loop`, `name`
(escaped string), and `speed` equal to animation FPS. Individual-only exports
reference frame PNGs directly; both/sheet exports reference sheet atlases.

### `tools/setup_animations.gd`

`@tool extends EditorScript` that contains a `CHARACTER_RESOURCES` const mapping
display names to generated `res://..._sprite_frames.tres` resources and default
animations. Running it from Godot's Script editor adds one `AnimatedSprite2D`
per character to the open scene (unique child names), assigns `SpriteFrames` and
the default animation, and saves the scene via `EditorInterface.save_scene()`.
No `.import` files are fabricated; Godot imports the PNGs itself.

### Validation

Structural validation checks metadata, paths, PNG readability/dimensions, `.tres`
header/load step counts/resource ids/references/Atlas regions against metadata
rects, per-sheet metadata consistency, and EditorScript markers/delimiter
balance. Optional real validation copies the export to a temporary Godot 4
project, runs `--headless --import`, `--check-only --script
res://tools/setup_animations.gd`, and loads every `SpriteFrames` resource in
Godot, asserting all animations have frames with readable textures.

## Export history and jobs

`ExportRecord.destination` is the project-relative `"exports/godot"` path;
the UI and result object expose the absolute path. Sprite sheet generation and
Godot export create persisted `ProcessingJob` entries (`stage: "sprite_sheet"`
and `"godot_export_<method>"`) so the Dashboard shows progress/recovery state.
