"""Building blocks: cutting a ground block and a platform into tiles, and the Godot files."""

from __future__ import annotations

import base64
import re
import struct

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animation_factory.processing import godot_tileset, tile_maker
from animation_factory.processing.errors import FrameDetectionError

GREEN = (0, 255, 0)
SAND = (196, 160, 100)
GOLD = (220, 180, 40)


def drawing(
    *,
    backdrop=GREEN,
    block=(60, 180, 480, 480),
    platform: tuple[int, int, int, int] | None = (660, 300, 300, 90),
    extra: tuple[int, int, int, int] | None = None,
    hole: bool = False,
    mode: str = "RGB",
    shade: bool = True,
    bricks: bool = True,
) -> Image.Image:
    """A block with brick lines and a gold top band, and a platform, on a flat backdrop."""
    image = Image.new(mode, (1024, 768), backdrop)
    draw = ImageDraw.Draw(image)
    x, y, w, h = block
    draw.rectangle([x, y, x + w - 1, y + h - 1], fill=SAND)
    if shade:
        # Light falls from the top left, as in real drawings: a plain cut would show a step
        # wherever a piece meets a copy of itself.
        pixels = np.asarray(image, dtype=np.float32).copy()
        ys, xs = np.mgrid[0:h, 0:w]
        light = 1.15 - 0.45 * (xs / w) - 0.25 * (ys / h)
        grain = np.random.default_rng(7).normal(1.0, 0.03, size=(h, w))
        pixels[y : y + h, x : x + w, :3] *= (light * grain)[..., None]
        image = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), mode)
        draw = ImageDraw.Draw(image)
    for row, top in enumerate(range(y + 40, y + h - 30, 40) if bricks else ()):
        offset = 30 if row % 2 else 0
        for left in range(x + offset, x + w - 60, 60):
            draw.rectangle([left, top, left + 56, top + 36], outline=(140, 105, 60), width=3)
    draw.rectangle([x, y, x + w - 1, y + h // 12], fill=GOLD)
    if hole:
        draw.rectangle([x + w // 4, y + h // 4, x + 3 * w // 4, y + 3 * h // 4], fill=backdrop)
    if platform is not None:
        px, py, pw, ph = platform
        draw.rectangle([px, py, px + pw - 1, py + ph - 1], fill=SAND)
        draw.rectangle([px, py, px + pw - 1, py + ph // 4], fill=GOLD)
    if extra is not None:
        ex, ey, ew, eh = extra
        draw.rectangle([ex, ey, ex + ew - 1, ey + eh - 1], fill=SAND)
    return image


def _array(tile: Image.Image) -> np.ndarray:
    return np.asarray(tile.convert("RGBA"), dtype=np.int16)


def _step(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a - b).mean())


def _typical_step(image: np.ndarray, *, axis: int) -> float:
    count = image.shape[axis]
    return float(np.median([_step(np.take(image, i, axis=axis), np.take(image, i + 1, axis=axis)) for i in range(count - 1)]))


def _largest_step(image: np.ndarray, *, axis: int, skip: int | None = None) -> float:
    """The biggest change between neighbouring lines inside ``image`` (a brick line, say)."""
    count = image.shape[axis]
    steps = [
        _step(np.take(image, i, axis=axis), np.take(image, i + 1, axis=axis))
        for i in range(count - 1)
        if i != skip
    ]
    return max(steps)


def test_a_clean_drawing_gives_twelve_tiles_of_the_asked_size() -> None:
    cut = tile_maker.cut_tiles(drawing(), 32)
    assert set(cut.tiles) == {n for row in tile_maker.BLOCK_NAMES for n in row} | set(tile_maker.PLATFORM_NAMES)
    assert all(tile.size == (32, 32) for tile in cut.tiles.values())
    assert cut.backdrop == "#00FF00"
    assert cut.block_box[2] == pytest.approx(480, abs=4) and cut.platform_box[2] == pytest.approx(300, abs=4)
    atlas = cut.atlas()
    assert atlas.size == (3 * 32, 4 * 32)
    # The middle block is solid ground; the backdrop is gone everywhere.
    assert (np.asarray(cut.tiles["middle"].getchannel("A")) == 255).all()
    pixels = _array(atlas)
    green = (pixels[..., 1] > 200) & (pixels[..., 0] < 60) & (pixels[..., 3] > 0)
    assert not green.any()


@pytest.mark.parametrize("name", ["top", "middle", "bottom", "platform"])
def test_middle_pieces_repeat_side_by_side_without_a_seam(name: str) -> None:
    # Shaded, grainy ground with no brick lines: any step at the wrap would show.
    tile = _array(tile_maker.cut_tiles(drawing(bricks=False), 48).tiles[name])
    assert _step(tile[:, -1], tile[:, 0]) <= 3 * _typical_step(tile, axis=1) + 2


@pytest.mark.parametrize("name", ["left", "middle", "right"])
def test_middle_row_stacks_without_a_seam(name: str) -> None:
    tile = _array(tile_maker.cut_tiles(drawing(bricks=False), 48).tiles[name])
    assert _step(tile[-1], tile[0]) <= 3 * _typical_step(tile, axis=0) + 2


def test_neighbours_join_where_they_meet() -> None:
    cut = tile_maker.cut_tiles(drawing(), 48)
    pairs = [("top_left", "top"), ("top", "top_right"), ("left", "middle"), ("middle", "right")]
    for first, second in pairs:
        a, b = _array(cut.tiles[first]), _array(cut.tiles[second])
        both = np.concatenate([a, b], axis=1)
        assert _step(a[:, -1], b[:, 0]) <= _largest_step(both, axis=1, skip=a.shape[1] - 1) + 2, (first, second)
    for upper, lower in [("top", "middle"), ("middle", "bottom"), ("top_left", "left")]:
        a, b = _array(cut.tiles[upper]), _array(cut.tiles[lower])
        both = np.concatenate([a, b], axis=0)
        assert _step(a[-1], b[0]) <= _largest_step(both, axis=0, skip=a.shape[0] - 1) + 2, (upper, lower)


def test_solid_rows_follow_the_drawing() -> None:
    # The block sits flush with its box, so top tiles are solid from row 0;
    # a block with sky above its surface would start lower.
    cut = tile_maker.cut_tiles(drawing(), 32)
    assert cut.solid_tops["top"] == 0 and cut.solid_bottoms["middle"] == 32
    assert cut.solid_tops["platform"] == 0 and cut.solid_bottoms["platform"] == 32


def test_other_flat_backdrops_and_transparency_work() -> None:
    assert tile_maker.cut_tiles(drawing(backdrop=(235, 230, 220)), 32).backdrop is not None
    clear = drawing(backdrop=(0, 0, 0, 0), mode="RGBA")
    cut = tile_maker.cut_tiles(clear, 32)
    assert cut.backdrop is None and (np.asarray(cut.tiles["middle"].getchannel("A")) == 255).all()


def test_drawings_that_cannot_be_cut_say_why() -> None:
    with pytest.raises(FrameDetectionError, match="empty"):
        tile_maker.cut_tiles(Image.new("RGB", (400, 300), GREEN), 32)
    with pytest.raises(FrameDetectionError, match="no floating platform"):
        tile_maker.cut_tiles(drawing(platform=None), 32)
    with pytest.raises(FrameDetectionError, match="not square"):
        tile_maker.cut_tiles(drawing(block=(40, 300, 600, 200), platform=(700, 100, 240, 60)), 32)
    with pytest.raises(FrameDetectionError, match="large shapes"):
        tile_maker.cut_tiles(drawing(extra=(660, 500, 200, 200)), 32)
    with pytest.raises(FrameDetectionError, match="solid"):
        tile_maker.cut_tiles(drawing(hole=True), 32)
    with pytest.raises(FrameDetectionError, match="Tile size"):
        tile_maker.cut_tiles(drawing(), 4)


def test_sample_level_and_marked_drawing() -> None:
    cut = tile_maker.cut_tiles(drawing(), 16)
    level = tile_maker.sample_level(cut.tiles, 16)
    assert level.size == (16 * len(tile_maker.SAMPLE_LEVEL[0]), 16 * len(tile_maker.SAMPLE_LEVEL))
    assert all(len(line) == len(tile_maker.SAMPLE_LEVEL[0]) for line in tile_maker.SAMPLE_LEVEL)
    marked = tile_maker.mark_drawing(drawing(), cut)
    x, y, w, h = cut.block_box
    assert marked.getpixel((x + w // 3, y + h // 2)) == (255, 255, 255)


# ----------------------------------------------------------------- Godot


def test_tileset_has_every_block_solid_and_platforms_one_way() -> None:
    tops = {name: 0 for name in tile_maker.atlas_positions().values()}
    tops["top"] = 8
    bottoms = {name: 32 for name in tops}
    bottoms["platform"] = 20
    text = godot_tileset.build_tileset_tres("res://tilesets/temple/temple.png", 32, tops, bottoms)
    assert text.startswith('[gd_resource type="TileSet"')
    assert 'path="res://tilesets/temple/temple.png"' in text
    assert "tile_size = Vector2i(32, 32)" in text and "physics_layer_0/collision_layer = 1" in text
    assert len(re.findall(r"^\d+:\d+/0 = 0$", text, flags=re.M)) == 12
    assert len(re.findall(r"polygon_0/points", text)) == 12
    assert len(re.findall(r"one_way = true", text)) == 3
    # "top" (1:0) starts 8 px down: -16 + 8 = -8.
    assert "1:0/0/physics_layer_0/polygon_0/points = PackedVector2Array(-16, -8, 16, -8, 16, 16, -16, 16)" in text
    # "platform" (1:3) ends at its solid bottom: 20 - 16 = 4.
    assert "1:3/0/physics_layer_0/polygon_0/points = PackedVector2Array(-16, -16, 16, -16, 16, 4, -16, 4)" in text
    with pytest.raises(ValueError, match="res://"):
        godot_tileset.build_tileset_tres("tilesets/x.png", 32, tops, bottoms)


def test_sample_scene_paints_the_sample_level() -> None:
    scene = godot_tileset.build_sample_scene("res://tilesets/temple/temple.tres", "Temple")
    assert '[node name="Temple" type="Node2D"]' in scene and 'type="TileMapLayer"' in scene
    encoded = re.search(r'PackedByteArray\("([^"]+)"\)', scene).group(1)
    data = base64.b64decode(encoded)
    assert struct.unpack("<H", data[:2]) == (0,)
    cells = [struct.unpack("<hhHHHH", data[i : i + 12]) for i in range(2, len(data), 12)]
    filled = sum(ch != "." for line in tile_maker.SAMPLE_LEVEL for ch in line)
    assert len(cells) == filled and (len(data) - 2) % 12 == 0
    where = {(x, y): (ax, ay) for x, y, _source, ax, ay, _alt in cells}
    assert where[(0, 5)] == (0, 0)  # top_left
    assert where[(11, 1)] == (1, 3)  # platform middle
