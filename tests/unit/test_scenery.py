"""Background layers and props: cutting, repeating, and their Godot scenes."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animation_factory.processing import godot_scenery, scenery
from animation_factory.processing.errors import FrameDetectionError

GREEN = (0, 255, 0)
STONE = (190, 150, 95)
DARK = (120, 90, 60)


def far_drawing() -> Image.Image:
    """A sky that darkens to the right, dunes and a pyramid: its ends do not match."""
    ys, xs = np.mgrid[0:576, 0:1024]
    sky = np.dstack([200 - xs * 0.08, 150 + ys * 0.1, 120 + xs * 0.05]).clip(0, 255).astype(np.uint8)
    image = Image.fromarray(sky, "RGB")
    draw = ImageDraw.Draw(image)
    draw.polygon([(300, 420), (420, 250), (540, 420)], fill=(210, 170, 110))
    draw.rectangle([0, 420, 1023, 575], fill=(220, 185, 130))
    return image


def middle_drawing(*, gaps: bool = True) -> Image.Image:
    """Columns standing on the bottom edge of a green screen."""
    image = Image.new("RGB", (1024, 576), GREEN)
    draw = ImageDraw.Draw(image)
    if not gaps:
        draw.rectangle([0, 300, 1023, 575], fill=STONE)
        return image
    for left, top in ((60, 200), (260, 120), (470, 260), (680, 160), (880, 230)):
        draw.rectangle([left, top, left + 80, 575], fill=STONE)
        draw.rectangle([left - 10, top, left + 90, top + 20], fill=DARK)
    return image


def props_drawing(*, speck: bool = False) -> Image.Image:
    """Four objects of different heights in a row, with a loose flame above the first."""
    image = Image.new("RGB", (1200, 600), GREEN)
    draw = ImageDraw.Draw(image)
    draw.rectangle([80, 300, 110, 500], fill=DARK)  # torch pole
    draw.ellipse([82, 262, 108, 292], fill=(255, 140, 20))  # flame, not touching the pole
    draw.rectangle([300, 100, 420, 500], fill=STONE)  # statue, the tallest
    draw.ellipse([600, 380, 700, 500], fill=(170, 80, 40))  # vase
    draw.rectangle([900, 250, 940, 500], fill=(150, 60, 120))  # palm
    if speck:
        draw.rectangle([1150, 50, 1153, 53], fill=STONE)
    return image


def _step(image: Image.Image) -> tuple[float, float]:
    """(difference across the repeat join, typical difference between neighbouring columns)."""
    data = np.asarray(image.convert("RGB"), dtype=np.float32)
    columns = np.abs(np.diff(data, axis=1)).mean(axis=(0, 2))
    join = np.abs(data[:, 0] - data[:, -1]).mean()
    return float(join), float(np.median(columns))


# ------------------------------------------------------------------ layers


def test_far_layer_fills_the_screen_height_and_repeats() -> None:
    layer = scenery.far_layer(far_drawing(), 720)
    width, height = layer.size
    assert height == 720
    assert width == round(1280 * (1 - 0.12))  # 1024 × 720/576 = 1280, less the blended band
    assert np.asarray(layer.image)[..., 3].min() == 255
    join, typical = _step(layer.image)
    plain_join, _ = _step(far_drawing().resize((1280, 720)))
    assert join < plain_join / 4
    assert join <= typical * 4 + 2


def test_middle_layer_is_cut_through_gaps() -> None:
    layer = scenery.middle_layer(middle_drawing(), 300)
    assert layer.size[1] == 300
    alpha = np.asarray(layer.image)[..., 3]
    assert alpha[:, 0].max() == 0 and alpha[:, -1].max() == 0
    assert alpha[-1].max() == 255  # the columns stand on the bottom edge
    assert "gaps" in layer.notes[0]


def test_middle_layer_without_gaps_is_blended() -> None:
    layer = scenery.middle_layer(middle_drawing(gaps=False), 200)
    assert "blended" in layer.notes[0]
    assert layer.size[1] == 200


def test_empty_or_bad_layers_are_refused() -> None:
    with pytest.raises(FrameDetectionError, match="empty"):
        scenery.middle_layer(Image.new("RGB", (400, 300), GREEN), 200)
    with pytest.raises(FrameDetectionError, match="height"):
        scenery.far_layer(far_drawing(), 10)


def test_blend_ends_needs_room() -> None:
    with pytest.raises(FrameDetectionError, match="too narrow"):
        scenery.blend_ends(np.zeros((10, 3, 4), dtype=np.float32))


# ------------------------------------------------------------------- props


def test_props_are_cut_in_order_and_keep_their_sizes() -> None:
    cut = scenery.cut_props(props_drawing(), 96)
    assert len(cut.props) == 4
    xs = [prop.box[0] for prop in cut.props]
    assert xs == sorted(xs)
    heights = [prop.image.height for prop in cut.props]
    assert max(heights) == 96 and heights[1] == 96  # the statue is the tallest
    torch_box = cut.props[0].box
    assert torch_box[1] <= 265  # the loose flame joined the torch
    scale = 96 / cut.props[1].box[3]
    assert abs(cut.props[2].image.height - cut.props[2].box[3] * scale) <= 1
    for prop in cut.props:
        alpha = np.asarray(prop.image)[..., 3]
        assert alpha.max() == 255


def test_props_drop_specks_and_need_something() -> None:
    assert len(scenery.cut_props(props_drawing(speck=True), 64).props) == 4
    with pytest.raises(FrameDetectionError, match="empty"):
        scenery.cut_props(Image.new("RGB", (300, 200), GREEN), 64)


def test_mark_props_numbers_each_one() -> None:
    image = props_drawing()
    marked = scenery.mark_props(image, scenery.cut_props(image, 64))
    assert marked.size == image.size and marked.mode == "RGB"
    assert marked.getpixel((300, 100)) == (255, 214, 10)


# ------------------------------------------------------------------- godot


def test_background_scene_has_a_repeating_parallax_per_layer() -> None:
    text = godot_scenery.build_background_scene(
        [
            godot_scenery.LayerSpec("far", "res://bg/far.png", 1126, 720, 0.15, 0),
            godot_scenery.LayerSpec("middle", "res://bg/middle.png", 500, 300, 0.45, 276),
        ]
    )
    assert text.startswith("[gd_scene load_steps=3 format=3]")
    assert text.count('type="Parallax2D"') == 2
    assert "scroll_scale = Vector2(0.15, 1)" in text and "repeat_size = Vector2(1126, 0)" in text
    assert "repeat_times = 3" in text and "repeat_times = 4" in text
    assert '[node name="Picture" type="Sprite2D" parent="Middle"]' in text
    assert "position = Vector2(0, 276)" in text
    with pytest.raises(ValueError):
        godot_scenery.build_background_scene([])
    with pytest.raises(ValueError, match="res://"):
        godot_scenery.build_background_scene([godot_scenery.LayerSpec("far", "bg/far.png", 10, 10, 0.1, 0)])


def test_prop_scene_stands_on_its_origin() -> None:
    text = godot_scenery.build_prop_scene("res://props/wall-torch.png", "wall-torch", 31, 96)
    assert '[node name="WallTorch" type="Sprite2D"]' in text
    assert "offset = Vector2(-15, -96)" in text and "centered = false" in text
    assert godot_scenery.node_name("3 jars") == "Prop3Jars"
