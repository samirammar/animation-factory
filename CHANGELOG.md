# Changelog

All notable changes to Animation Factory are documented in this file.
This project follows semantic versioning once public releases begin.

## [Unreleased]

### Added

- **Sounds, voice and music by AI (ElevenLabs)**: on the Feeling screen, sounds
  and music can be made by AI instead of by Komaya, and the hero gets short
  voice sounds (jump, big fall, cheer). Uses `eleven_text_to_sound_v3` and
  `music_v2_5`; results are kept in the game's AI audio folder. New
  ElevenLabs key in Settings.
- **Fine-tune the feeling**: a Feeling screen in the Fine-tune list sets the
  sounds' and music's volume, the kind and speed of music, and dust, shake
  (with its strength) and flickering torches one by one. Each sound can be
  heard first; changes go into the game with **Update my game**.
- **Settings in SQLite, keys encrypted**: all settings now live in `komaya.db`
  (an old `settings.json` moves in automatically). API keys can be pasted in
  Settings, **API keys**: saved encrypted, with the unlock key in the system
  keychain. Environment variables still work and are used first.
- **Drawing and video through the OpenAI package**: Settings picks the service
  (OpenAI, Google Gemini, xAI, or Other with its web address) and the model for
  pictures, and separately for videos (new **API service** video choice).
- **Feeling**: every game gets footsteps, jump and landing sounds, a looping
  tune that fits the place, dust puffs, a small shake on big landings and
  flickering torches. Switch each off or on in the game's Feeling card.
- **Games with many levels**: the game's page shows its levels and hero, with
  **Add a level** (one sentence per new place). Levels get their own checked
  shapes and a menu.
- **A game you can double-click**: each game is packed as `<Title>.app` next to
  its **Project files**, using the installed Godot's own player.
- **Make a game** (top of the sidebar): write one sentence about the game and
  press **Make my game**. A plan appears as you type (title, hero, place; all
  editable). Komaya draws the hero (or uses your picture), makes Idle, Run and
  Jump from one sprite sheet each, makes the world, and writes a playable
  Godot 4 project to `exports/game/<title>/`: hero with run, jump, coyote
  time and a jump buffer, a level with pits and platforms, background, props
  and a goal. **Play it** starts it in Godot. Parts already made are skipped,
  so pressing it again after a problem carries on. The other screens are now
  under **Fine-tune**.
- **New map: background layers and props.** Two more drawings each: a far
  layer and a middle layer that repeat sideways with no join and scroll at
  different speeds (`background.tscn`, Parallax2D), and props cut from one
  drawing, each a PNG plus a scene that stands where it is dropped. A combined
  preview shows one screen of the level. Three more quick-start places:
  Forest, Castle, Cave.

- **New map: building blocks for a level** (sidebar, World). Describe a place
  and the image route draws one square ground block and one floating
  platform, in a chosen character's style. Komaya cuts them into 12 tiles
  (9 from the block, 3 from the platform), blends the edges of repeating
  pieces so rows and columns show no seam, and draws again when a picture
  can't be cut. It writes a Godot 4 TileSet with collision (solid blocks,
  one-way platforms) plus a sample level scene to `exports/tilesets/<map>/`,
  and keeps the drawing, a marked copy and each tile under
  `working/maps/<map>/`. **My drawing** cuts your own picture. Recipes are
  saved in `maps/<map>.json`.
- **Clips from a sprite sheet** (New clip, Draw a sheet): the image route
  that designs characters draws every pose of the movement in one sheet
  (8 poses as 4 × 2, up to 16), with the character's reference images
  attached. Komaya cuts it from the drawing, not a fixed grid: loose bits
  join their pose, specks are dropped, touching poses are split at the
  emptiest gap, and a sheet with the wrong number of poses is drawn again
  instead of guessed. A sheet with flagged frames is redrawn and the best
  sheet is kept. `sheet.png`, a numbered `sheet_cut.png` and
  `sheet_cut.json` are kept next to the frames, and the result shows the
  marked sheet. **My sheet** cuts your own sheet (png, jpg or webp, plain or
  transparent background). Recipes gain a `sheet` block; `komaya build`
  runs it.
- **Headroom above the character**: clips from New clip and `komaya build`,
  and new animations, keep a top margin (4% of the frame height, at least
  2 px) so a jump or raised arm no longer touches the top edge. Existing
  animations are unchanged (`normalization.top_margin`, default 0).
- **Choose the video model** (Settings, Make clip videos with): the Gemini
  website, the Veo API, any fal.ai image-to-video model (such as Kling 4.5
  Preview, with `FAL_KEY`), or a tool on any MCP server, local or remote
  (Load tools lists them). Video options pass extra model inputs as JSON.
  Komaya speaks MCP itself, with no new dependency. Setup errors are not
  retried.
- **Clips from video**: New clip now asks for a video of the character
  moving (Gemini website on a Google AI plan, or a Veo model through the
  Gemini API) or takes your own video file. Komaya finds the cleanest
  repeating cycle, cuts the frames evenly from it, swaps flagged frames for
  their neighbours in the video, and keeps `source.mp4`, `start_frame.png`
  and `cut.json` next to the frames. The result shows the cut on a timeline.
  Recipes gain a `video` block; frame recipes still work.
- **Design with AI** (Characters): describe a character and Komaya draws it
  standing, side view, removes the background, and saves it as the first
  reference image.
- **Image generation settings** (Settings, Image generation): generate key
  poses through the Gemini website in Chrome (the default, with a dedicated
  profile you sign in to once) or through an image API. The API route
  supports Google Gemini and OpenAI (or any OpenAI-compatible endpoint via
  `OPENAI_BASE_URL`) with any model name; Load models lists the provider's
  current image models. API keys are read from `GEMINI_API_KEY` /
  `GOOGLE_API_KEY` / `OPENAI_API_KEY` and never saved. Includes retries
  (attempts per frame). Sign-in opens a normal Chrome window with that
  profile.
- **New clip screen** (sidebar, after Characters): pick a character, name
  the clip, write one line per pose (with an optional stick-figure pose
  guide), and press Generate frames. Frames appear as they arrive, flagged
  ones are redrawn, and the finished clip opens in the Studio or Quality
  Control. Runs keep going when you switch screens; Stop ends them and keeps
  the frames made so far. Each clip is saved as a recipe in the project's
  `recipes/` folder, so it can be loaded again or rebuilt with
  `komaya build`.
- **`komaya build`**: builds one clip from a JSON recipe. It generates the
  missing frames, processes and checks them, redraws flagged or empty frames,
  then exports a sprite sheet, Godot files and a preview video. It never
  approves a clip. See `docs/recipes.md`.
- **Screen color background mode**: keys out a green, magenta or blue
  screen everywhere, including enclosed gaps, with soft edges and colour
  spill removed. Recipes pick the screen colour automatically from the
  reference images, so a green character is drawn on magenta.
- **Match character size scaling**: evens out the character's size across
  frames before the shared fit, for art from image models.
- **Show the browser window** setting: run browser generation in a visible
  Chrome window (default) or in the background.
- **Renamed to Komaya** (コマ屋, "the frame shop"): new manga-page mark
  (app icon, web favicon, sidebar wordmark), a palette drawn from an
  animator's desk (sumi ink surfaces, washi text, blue-pencil actions,
  red-pencil playhead) and warm checkerboards. See `docs/brand.md`.
  Internal identifiers (package, settings folder, `animation-factory`
  command) are unchanged; a `komaya` command is added.
- **App-wide redesign** following `docs/design.md`:
  - Sidebar shows the pipeline as a connected rail, with the open project
    above it; a breadcrumb top bar carries Save.
  - Dashboard tracks every animation through the pipeline (imported,
    processed, quality approved, sheet built, in the Godot export), suggests
    the next step, and opens an animation in the Studio with one click.
  - Characters: reference art on a stage, readouts, and a filmstrip of real
    frame thumbnails per animation (loaded off the UI thread and cached).
    Pivot, direction and looping use segmented controls in the dialogs.
  - Frame Editor: large preview of the selection on a stage with
    previous/next controls, frame grid below, all edit tools in an
    inspector.
  - Quality Control: verdict panel with counts, issues grouped by severity
    and check with plain measured-versus-limit wording, review and
    thresholds in an inspector; thresholds dialog grouped into sections.
  - Sprite Sheets: sheet preview on a stage with size readouts; layout,
    spacing, margins and power-of-two in an inspector.
  - Godot Export: planned output as a file tree, method and checks in an
    inspector, recent exports list.
  - Sentence-case labels and plain wording across views and dialogs;
    dialogs get a bordered shape and a darker backdrop.
- **Animation Studio redesign**: screening-room layout with a dark stage,
  floating transport (single play/pause toggle, big timecode), and an
  exposure-sheet timeline that shows the real playback order (ping-pong
  return steps faded), per-step times, the loop point, an amber playhead,
  and drag-to-scrub. Inspector rebuilt with FPS presets, segmented controls,
  guide chips, and keycaps. New theme tokens for the stage, playhead, and
  onion colours.
- **Animation Studio review tools**: pixel-perfect scaling (default for frames
  up to 256 px), onion skin (1–2 frames each side, tinted earlier/later),
  ground line, cycle timing in the timeline header, and keyboard shortcuts
  (Space/K, ←/→, Shift+←/→, Home/End, O, G, P).
- **Export Video scale** option (1×–8×, nearest-neighbour), suggested from the
  frame size so small sprites export at a reviewable size.

### Fixed

- **Animation Studio sidebar**: the frame-rate slider no longer puts an invisible
  full-window layer over the app, which took clicks meant for the sidebar
  in test tools and screen readers.
- `komaya build` now rebuilds recipes saved by the New clip screen, whose
  paths start from the project folder.
- The Quality Control verdict panel drew square, clipped corners (Flutter
  cannot round borders whose sides differ).
- Character and animation dialog fields only filled half the dialog width.
- GIF export played at the wrong speed: every frame delay was truncated to
  whole centiseconds (18 fps played at 20 fps, 24 fps at 25 fps). Delays now
  follow the exact cumulative timeline.
- GIF export quantized each frame to its own palette, so flat colours
  flickered between frames. All frames now share one palette with no dither.
- MP4 export silently cropped the last row/column of odd-sized frames; frames
  are now padded to even dimensions.
- MP4 export used MPEG-4 Part 2 (`mp4v`), which browsers and chat apps do not
  play; H.264 is now used when available, with `mp4v` as the fallback.
- Repeating a play-once ping-pong animation in a video showed the seam frame
  twice in a row.
- Studio previews of small sprites were blurred by fractional LANCZOS
  upscaling.
- Changing FPS or speed while playing at a low rate waited for the old frame
  deadline (up to a second at 1 fps) before taking effect.
- Late progress updates overwrote "Cancelling…" in the Export Video dialog.
- Export Video failed silently when the save dialog could not open: the error
  went to a snackbar hidden behind the modal. Picker errors now show inline.
- Export Video now works in web/mobile clients (encodes first, then saves the
  bytes as a download), where the picker cannot return a local path.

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
