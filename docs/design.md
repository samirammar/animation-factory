# Komaya design language

Brand, name, palette origins and the mark are in [brand.md](brand.md).

The app is a screening room for game animation. Artwork is judged in the
dark; everything else stays quiet so the sprite is the brightest thing on
screen.

## Principles

1. **Art sits on a stage.** Any frame, sprite, sheet, or reference preview
   goes on `stage(...)` (dark radial light from below). Render frames with
   `render_studio_frame(..., stage=True)` or transparent PNGs so the light
   shows around the canvas and the canvas edge reads as a lit card.
2. **One surface per job, not a grid of identical cards.** A screen is
   usually: header, a main work area (stage or list), and an `inspector(...)`
   rail on the right with `section(...)` groups separated by space. Use
   `card(...)` for genuinely separate objects (a character, a recent
   project), not as a wrapper around every block.
3. **Colour has meaning, like an animator's pencils.** Blue pencil
   (`accent`, gunjō ultramarine) = actions and selection. Red pencil
   (`playhead`, shu vermilion) = "now" in time only (current frame,
   playhead, time readouts) and the brand mark. Bamboo green / kerria gold /
   crimson = status (success/warning/error). Onion skin: `onion_previous`
   red, `onion_next` green. Surfaces are warm sumi ink and text is washi
   paper; nothing else is saturated.
4. **Numbers are readouts.** Counts, FPS, sizes, durations that matter use
   the large light numeral style (`big_number(...)`, `stat_card(...)`).
5. **Direct manipulation over forms.** Choices with 2–7 short options use
   `segmented_control(...)`; on/off view options use `toggle_chip(...)`;
   keep dropdowns for long or dynamic lists (characters, animations).
6. **Words are plain.** Sentence case everywhere. No ALL-CAPS labels, no
   eyebrow labels above headings, no "A · B · C" meta strings (write
   "128×128 px, 12 fps"), no arrows appended to buttons. Buttons say what
   happens ("Export video", "Run stages"). Errors say what happened and what
   to do.

## Tokens (`ui/theme.py`)

| Token | Use |
| --- | --- |
| `bg`, `sidebar`, `surface`, `surface_alt` | workspace layers |
| `stage`, `stage_glow` | artwork stage gradient |
| `hud` | translucent floating controls over a stage |
| `accent`, `accent_soft` | actions, selection |
| `playhead`, `playhead_soft` | current time/frame only |
| `paper`, `ink` | brand mark colours; dark text on light fills |
| `success`, `warning`, `error` (+ `_soft`) | status |
| `onion_previous`, `onion_next` | onion skin |

Type: the platform sans (Roboto). Page title 28/600, section title 13/600,
body 12–14/400, readouts 26–34/300. Radius: 14 for surfaces, 8–9 for
controls, 99 for status badges.

## Components (`ui/components/primitives.py`)

`page_header`, `card`, `stage`, `inspector`, `section`, `big_number`,
`stat_card`, `segmented_control`, `toggle_chip`, `keycap`, `badge`,
`empty_state`, buttons (`primary_button`, `secondary_button`,
`ghost_button`, `danger_button`, `icon_button`), and form fields
(`styled_text_field`, `styled_dropdown`).

## Shell

The sidebar draws Characters → New clip → Animation Studio → Frame Editor → Quality
Control → Sprite Sheets → Godot Export as a connected pipeline (the order
work flows); Dashboard sits above it and Settings below. The top bar is a
slim "project › section" path with Save.
