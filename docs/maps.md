# Building blocks for a level (New map)

A 2D platformer level is built from small square pictures, the **building
blocks** (tiles). In Godot you paint a level with them on a grid; each block
knows it is solid, so the character can stand on it. New map makes one set of
blocks for a place.

## How it works

1. You describe the place, for example "an ancient temple of sandstone blocks
   with a gold trim on top", and pick the block size and the character whose
   style the blocks should match.
2. The image route (Settings, **Draw characters and frames with**) draws one
   picture on a flat screen colour: a square ground block on the left and a
   thin floating platform on the right.
3. Komaya finds both pieces, removes the backdrop, and cuts:
   - the block into 3 × 3: top left, top, top right, left, middle, right,
     bottom left, bottom, bottom right;
   - the platform into 3: left end, middle, right end.
4. The pieces that repeat in a level (the middle column side by side, the
   middle row stacked) get their edges blended so a run of them shows no seam.
   Pieces that touched in the picture already join.
5. If the picture can't be cut (no platform, the block isn't square, extra
   shapes, a hollow block), Komaya asks for a new one, up to **Attempts per
   frame** in Settings.

## Files

For a map called "Temple":

| File | What it is |
| --- | --- |
| `maps/temple.json` | The recipe, to make the map again. |
| `working/maps/temple/drawing.png` | The picture the blocks were cut from (`drawing.tryN.png` are earlier tries). |
| `working/maps/temple/drawing_cut.png` | The same picture with the cut lines. |
| `working/maps/temple/tiles/*.png` | Each block on its own. |
| `working/maps/temple/sample_level.png` | A small level built from the blocks. |
| `working/maps/temple/tiles.json` | Where the pieces were found and where each block's solid part starts. |
| `exports/tilesets/temple/temple.png` | All 12 blocks on one image: the block on rows 1-3, the platform on row 4. |
| `exports/tilesets/temple/temple.tres` | Godot 4 TileSet. Blocks are solid from their walkable surface down; platform blocks are one-way. |
| `exports/tilesets/temple/sample_level.tscn` | A scene with a TileMapLayer painting the sample level. |

## Using them in Godot

1. Copy the `exports/tilesets` folder into your Godot project's main folder,
   so the files sit at `res://tilesets/temple/`.
2. Open `sample_level.tscn` to see the blocks together.
3. In your level, add a **TileMapLayer**, set its **Tile Set** to
   `temple.tres`, and paint. The character's body needs collision layer 1's
   mask to stand on the blocks.

## Your own drawing

Choose **My drawing** and pick a PNG, JPG or WebP with one square ground block
and one floating platform, apart, on a plain colour or a transparent
background.

## Limits

- One ground material per map. Slopes, inner corners and decorations (doors,
  torches) are not made yet.
- Blending can leave faint doubled lines where repeating pieces meet,
  most visible on regular brick patterns.
