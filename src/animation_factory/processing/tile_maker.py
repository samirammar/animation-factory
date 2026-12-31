"""Turn one drawing of a ground block and a floating platform into game tiles.

The drawing holds two pieces on a plain backdrop (a screen colour, another
flat colour, or transparency): a big square block of ground and a thin
platform. The block is cut into a 3 × 3 set (corners, edges, middle) and the
platform into 3 (left end, middle, right end). Pieces cut from one painting
already join where they touched; the pieces that repeat in a level (the
middle column side by side, the middle row on top of each other) have their
edges blended so a run of them shows no seam.

Pure image work: no Flet, no core imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw

from .background import remove_background_color, remove_screen_color
from .errors import FrameDetectionError
from .sheet_cutter import _find_ink, _pieces

TILE_IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
TILE_SIZES = (16, 32, 48, 64, 96, 128)
MIN_TILE = 8
MAX_TILE = 256

BLOCK_NAMES = (
    ("top_left", "top", "top_right"),
    ("left", "middle", "right"),
    ("bottom_left", "bottom", "bottom_right"),
)
PLATFORM_NAMES = ("platform_left", "platform", "platform_right")
# Atlas: the block's 3 × 3 on rows 0-2, the platform on row 3.
ATLAS_COLUMNS = 3
ATLAS_ROWS = 4

# Shapes smaller than this share of the biggest one are specks.
_SPECK_SHARE = 0.02
# A block whose sides differ by more than this is not the square asked for.
_BLOCK_ASPECT = (0.55, 1.8)
# The platform is wider than tall.
_PLATFORM_MIN_ASPECT = 1.4
# The middle of the block must be solid ground.
_MIDDLE_SOLID = 0.9
_EDGE_BLEND = 0.15  # share of a tile blended at a repeating edge; wider shows doubled lines


@dataclass
class TileCut:
    """The tiles cut from one drawing, plus what was found on the way."""

    tiles: dict[str, Image.Image]
    tile_size: int
    block_box: tuple[int, int, int, int]  # x, y, w, h in the drawing
    platform_box: tuple[int, int, int, int]
    backdrop: str | None
    solid_tops: dict[str, int] = field(default_factory=dict)  # first solid row per tile
    solid_bottoms: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def atlas(self) -> Image.Image:
        size = self.tile_size
        sheet = Image.new("RGBA", (ATLAS_COLUMNS * size, ATLAS_ROWS * size), (0, 0, 0, 0))
        for (column, row), name in atlas_positions().items():
            sheet.alpha_composite(self.tiles[name], (column * size, row * size))
        return sheet

    def describe(self) -> str:
        text = f"Cut 12 building blocks of {self.tile_size} × {self.tile_size} px: 9 from the ground block, 3 from the platform."
        if self.notes:
            text += " " + " ".join(self.notes)
        return text


def atlas_positions() -> dict[tuple[int, int], str]:
    """(column, row) in the atlas for every tile name."""
    positions = {
        (column, row): name for row, names in enumerate(BLOCK_NAMES) for column, name in enumerate(names)
    }
    positions.update({(column, 3): name for column, name in enumerate(PLATFORM_NAMES)})
    return positions


# ------------------------------------------------------------- finding


def _keyed(image: Image.Image) -> tuple[Image.Image, np.ndarray, str | None]:
    """The drawing with its backdrop made transparent, the shape mask and the backdrop."""
    ink = _find_ink(image)
    if ink.backdrop is None:  # already transparent
        return image.convert("RGBA"), ink.mask, None
    opaque = Image.fromarray(np.ascontiguousarray(ink.pixels[..., :3]), "RGB")
    if ink.screen:
        keyed = remove_screen_color(opaque, ink.backdrop)
    else:
        keyed = remove_background_color(opaque.convert("RGBA"), ink.backdrop, tolerance=24)
    return keyed, ink.mask, ink.backdrop


def find_pieces(image: Image.Image) -> tuple[Image.Image, tuple[int, int, int, int], tuple[int, int, int, int], str | None]:
    """Find the block and the platform; return the keyed drawing and both boxes."""
    keyed, mask, backdrop = _keyed(image)
    pieces, _ = _pieces(mask)
    if not pieces:
        raise FrameDetectionError("The drawing is empty: nothing was found on its backdrop.")
    biggest = max(p.area for p in pieces)
    shapes = sorted((p for p in pieces if p.area >= _SPECK_SHARE * biggest), key=lambda p: p.area, reverse=True)
    block = shapes[0]
    ratio = block.w / max(1, block.h)
    if not _BLOCK_ASPECT[0] <= ratio <= _BLOCK_ASPECT[1]:
        raise FrameDetectionError(
            f"The ground block is not square enough ({block.w} × {block.h} px); it should be about as wide as tall."
        )
    platforms = [p for p in shapes[1:] if p.w / max(1, p.h) >= _PLATFORM_MIN_ASPECT and p.area >= 0.04 * block.area]
    if not platforms:
        raise FrameDetectionError("The drawing has no floating platform next to the ground block.")
    # Any other big shape (a second block, a loose rock) means the drawing is not the one asked for.
    others = [p for p in shapes[1:] if p is not platforms[0] and p.area >= 0.15 * block.area]
    if others:
        raise FrameDetectionError(
            f"The drawing has {len(shapes)} large shapes, but only a ground block and a platform were asked for."
        )
    platform = platforms[0]
    return (
        keyed,
        (block.x, block.y, block.w, block.h),
        (platform.x, platform.y, platform.w, platform.h),
        backdrop,
    )


# ------------------------------------------------------------- cutting


def _premultiplied(image: Image.Image) -> np.ndarray:
    data = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.0
    data[..., :3] *= data[..., 3:4]
    return data


def _straight(data: np.ndarray) -> Image.Image:
    out = data.copy()
    alpha = out[..., 3:4]
    out[..., :3] = np.where(alpha > 1e-4, out[..., :3] / np.maximum(alpha, 1e-4), 0.0)
    return Image.fromarray((np.clip(out, 0.0, 1.0) * 255 + 0.5).astype(np.uint8), "RGBA")


def _ramp(size: int, width: int) -> np.ndarray:
    """0 at both edges, rising to 1 over ``width`` pixels."""
    position = np.arange(size, dtype=np.float32)
    distance = np.minimum(position + 0.5, size - position - 0.5)
    linear = np.clip(distance / max(1, width), 0.0, 1.0)
    return linear * linear * (3.0 - 2.0 * linear)


def _seamless(tile: np.ndarray, axis: int) -> np.ndarray:
    """Blend the tile's edges with its half-shifted copy so it repeats along ``axis``."""
    size = tile.shape[axis]
    shifted = np.roll(tile, size // 2, axis=axis)
    weight = _ramp(size, max(1, round(size * _EDGE_BLEND)))
    shape = [1, 1, 1]
    shape[axis] = size
    weight = weight.reshape(shape)
    return tile * weight + shifted * (1.0 - weight)


def _fade_into(tile: np.ndarray, target: np.ndarray, axis: int, at_end: bool) -> np.ndarray:
    """Cross-fade one edge strip of ``tile`` into the same strip of ``target``."""
    size = tile.shape[axis]
    width = max(1, round(size * _EDGE_BLEND))
    weight = np.zeros(size, dtype=np.float32)  # how much of target to show
    ramp = (np.arange(width, dtype=np.float32) + 1.0) / width
    ramp = ramp * ramp * (3.0 - 2.0 * ramp)
    if at_end:
        weight[size - width :] = ramp
    else:
        weight[:width] = ramp[::-1]
    shape = [1, 1, 1]
    shape[axis] = size
    weight = weight.reshape(shape)
    return tile * (1.0 - weight) + target * weight


def _repeat_pass(grid: list[list[np.ndarray]], axis: int) -> None:
    """Make the middle tile of every line repeat along ``axis`` and fade its neighbours into it.

    ``axis`` 1 works on rows (side by side), 0 on columns (stacked). Every
    blend weight depends only on the position along ``axis``, so a later
    pass along the other axis keeps the joins this pass made.
    """
    lines = grid if axis == 1 else [list(column) for column in zip(*grid)]
    for line in lines:
        if len(line) < 3:
            continue
        middle = _seamless(line[1], axis)
        # The middle's far edge leads into its near edge, so the first tile
        # fades into the middle's far strip and the last into its near strip.
        line[0] = _fade_into(line[0], middle, axis, at_end=True)
        line[2] = _fade_into(line[2], middle, axis, at_end=False)
        line[1] = middle
    if axis == 0:
        for column, line in enumerate(lines):
            for row, tile in enumerate(line):
                grid[row][column] = tile


def _cut_grid(image: Image.Image, box: tuple[int, int, int, int], columns: int, rows: int, size: int) -> list[list[np.ndarray]]:
    x, y, w, h = box
    piece = image.crop((x, y, x + w, y + h)).resize((columns * size, rows * size), Image.Resampling.LANCZOS)
    data = _premultiplied(piece)
    return [
        [data[row * size : (row + 1) * size, column * size : (column + 1) * size].copy() for column in range(columns)]
        for row in range(rows)
    ]


def _solid_rows(tile: Image.Image) -> tuple[int, int]:
    """First and last row where at least half the tile is solid; (size, size) if none."""
    alpha = np.asarray(tile.getchannel("A"), dtype=np.uint8)
    solid = np.flatnonzero((alpha > 127).mean(axis=1) >= 0.5)
    if solid.size == 0:
        return tile.height, tile.height
    return int(solid[0]), int(solid[-1]) + 1


def cut_tiles(image: Image.Image, tile_size: int) -> TileCut:
    """Find the block and the platform in ``image`` and cut them into tiles."""
    if not MIN_TILE <= tile_size <= MAX_TILE:
        raise FrameDetectionError(f"Tile size must be {MIN_TILE} to {MAX_TILE} pixels.")
    keyed, block_box, platform_box, backdrop = find_pieces(image)
    block = _cut_grid(keyed, block_box, 3, 3, tile_size)
    _repeat_pass(block, axis=1)
    _repeat_pass(block, axis=0)
    platform = _cut_grid(keyed, platform_box, 3, 1, tile_size)
    _repeat_pass(platform, axis=1)

    tiles: dict[str, Image.Image] = {}
    for row, names in enumerate(BLOCK_NAMES):
        for column, name in enumerate(names):
            tiles[name] = _straight(block[row][column])
    for column, name in enumerate(PLATFORM_NAMES):
        tiles[name] = _straight(platform[0][column])

    middle_alpha = np.asarray(tiles["middle"].getchannel("A"), dtype=np.uint8)
    solid_share = float((middle_alpha > 127).mean())
    if solid_share < _MIDDLE_SOLID:
        raise FrameDetectionError(
            f"The inside of the ground block is only {solid_share:.0%} solid; it should be filled ground."
        )
    cut = TileCut(tiles=tiles, tile_size=tile_size, block_box=block_box, platform_box=platform_box, backdrop=backdrop)
    for name, tile in tiles.items():
        top, bottom = _solid_rows(tile)
        cut.solid_tops[name] = top
        cut.solid_bottoms[name] = bottom
    top_ground = cut.solid_tops["top"]
    if top_ground >= tile_size:
        raise FrameDetectionError("The top of the ground block came out empty; no walkable surface was found.")
    if top_ground > tile_size // 2:
        cut.notes.append(f"The walkable surface starts {top_ground} px down the top blocks; collision follows it.")
    return cut


# ------------------------------------------------------------- showing


# A small level: '.' empty, block letters by position, 'p' platform pieces.
SAMPLE_LEVEL = (
    "................",
    "..........<=>...",
    "................",
    "...<==>.........",
    "...........78888",
    "78889......45555",
    "45556...78855555",
    "45556...45555555",
)
_SAMPLE_KEYS = {
    "7": "top_left", "8": "top", "9": "top_right",
    "4": "left", "5": "middle", "6": "right",
    "1": "bottom_left", "2": "bottom", "3": "bottom_right",
    "<": "platform_left", "=": "platform", ">": "platform_right",
}


def sample_level(tiles: dict[str, Image.Image], tile_size: int, *, sky: tuple[int, int, int] = (36, 40, 56)) -> Image.Image:
    """A tiny level built from the tiles, to judge how they look together."""
    rows, columns = len(SAMPLE_LEVEL), len(SAMPLE_LEVEL[0])
    picture = Image.new("RGBA", (columns * tile_size, rows * tile_size), (*sky, 255))
    for row, line in enumerate(SAMPLE_LEVEL):
        for column, key in enumerate(line):
            name = _SAMPLE_KEYS.get(key)
            if name is not None:
                picture.alpha_composite(tiles[name], (column * tile_size, row * tile_size))
    return picture.convert("RGB")


def mark_drawing(image: Image.Image, cut: TileCut) -> Image.Image:
    """The drawing with the cut lines on the block and the platform."""
    marked = image.convert("RGB").copy()
    draw = ImageDraw.Draw(marked)
    line = max(2, round(max(marked.size) / 400))
    for (x, y, w, h), columns, rows in ((cut.block_box, 3, 3), (cut.platform_box, 3, 1)):
        for step in range(columns + 1):
            px = x + round(step * w / columns)
            draw.line([(px, y), (px, y + h)], fill=(255, 255, 255), width=line)
        for step in range(rows + 1):
            py = y + round(step * h / rows)
            draw.line([(x, py), (x + w, py)], fill=(255, 255, 255), width=line)
        draw.rectangle([x - line, y - line, x + w + line, y + h + line], outline=(20, 20, 28), width=line)
    return marked


__all__ = [
    "ATLAS_COLUMNS",
    "ATLAS_ROWS",
    "BLOCK_NAMES",
    "MAX_TILE",
    "MIN_TILE",
    "PLATFORM_NAMES",
    "SAMPLE_LEVEL",
    "TILE_IMAGE_TYPES",
    "TILE_SIZES",
    "TileCut",
    "atlas_positions",
    "cut_tiles",
    "find_pieces",
    "mark_drawing",
    "sample_level",
]
