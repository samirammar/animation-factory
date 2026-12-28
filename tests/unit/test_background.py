from __future__ import annotations

import io
import sys
import types
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.background import (
    apply_background_removal,
    format_hex_color,
    parse_hex_color,
    remove_background_color,
    remove_background_rembg,
    sample_border_color,
)
from animation_factory.processing.errors import (
    BackgroundRemovalError,
    ProcessingCancelled,
)
from animation_factory.processing.image_loader import load_rgba

WHITE = (255, 255, 255, 255)
BLUE = (30, 80, 200, 255)
RED = (210, 40, 40, 255)


def _sheet_with_character() -> Image.Image:
    image = Image.new("RGBA", (24, 24), WHITE)
    draw = ImageDraw.Draw(image)
    # One-pixel outline plus body; a white "eye" is fully enclosed by the body.
    draw.rectangle([6, 6, 17, 17], outline=RED, fill=BLUE)
    draw.point([(11, 11), (12, 11), (11, 12), (12, 12)], fill=WHITE)
    # Semi-transparent white on the border must be preserved.
    image.putpixel((0, 1), (255, 255, 255, 140))
    return image


def test_color_keying_removes_only_border_connected_background() -> None:
    image = _sheet_with_character()
    result = remove_background_color(image, "#FFFFFF", tolerance=0)

    assert result.mode == "RGBA" and result.size == image.size
    # Border-connected background is removed.
    assert result.getpixel((0, 0))[3] == 0
    assert result.getpixel((23, 23))[3] == 0
    assert result.getpixel((3, 12))[3] == 0
    # Character body and one-pixel outline are untouched.
    assert result.getpixel((8, 8)) == BLUE
    assert result.getpixel((6, 6)) == RED
    assert result.getpixel((17, 17)) == RED
    # Enclosed white detail is kept because it does not touch the border.
    assert result.getpixel((11, 11)) == WHITE
    # Semi-transparent pixels are preserved exactly.
    assert result.getpixel((0, 1)) == (255, 255, 255, 140)
    # Input image was not mutated.
    assert image.getpixel((0, 0)) == WHITE


def test_tolerance_controls_removal_distance() -> None:
    image = Image.new("RGBA", (5, 1), (255, 255, 255, 255))
    image.putpixel((1, 0), (250, 250, 250, 255))
    image.putpixel((2, 0), (235, 235, 235, 255))
    image.putpixel((3, 0), (30, 30, 30, 255))
    image.putpixel((4, 0), (255, 255, 255, 255))

    strict = remove_background_color(image, "#FFFFFF", tolerance=0)
    assert [strict.getpixel((x, 0))[3] for x in range(5)] == [0, 255, 255, 255, 0]

    loose = remove_background_color(image, "#FFFFFF", tolerance=10)
    # 10% of max RGB distance (~441.7) allows ~44 units: both near-white pixels go.
    assert [loose.getpixel((x, 0))[3] for x in range(5)] == [0, 0, 0, 255, 0]

    medium = remove_background_color(image, "#FFFFFF", tolerance=2)
    # 2% (~8.8 units) removes the 250-level pixel but keeps the 235-level one.
    assert [medium.getpixel((x, 0))[3] for x in range(5)] == [0, 0, 255, 255, 0]


def test_color_keying_preserves_existing_transparency_and_empty_images() -> None:
    image = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    image.putpixel((1, 1), (10, 20, 30, 255))
    result = remove_background_color(image, "#FFFFFF", tolerance=100)
    assert result.getpixel((0, 0))[3] == 0
    assert result.getpixel((1, 1)) == (10, 20, 30, 255)

    with pytest.raises(BackgroundRemovalError, match="Tolerance"):
        remove_background_color(image, "#FFFFFF", tolerance=101)


def test_sample_border_color_picks_modal_opaque_border_color() -> None:
    image = Image.new("RGBA", (8, 8), (240, 240, 240, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 7, 0], fill=(20, 30, 40, 255))  # 8 pixels
    draw.rectangle([0, 7, 7, 7], fill=(20, 30, 40, 255))  # 8 pixels
    draw.rectangle([0, 0, 0, 7], fill=(20, 30, 40, 255))  # corners counted twice
    draw.rectangle([7, 0, 7, 7], fill=(20, 30, 40, 255))
    assert sample_border_color(image) == "#141E28"

    transparent = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    with pytest.raises(BackgroundRemovalError, match="No opaque border"):
        sample_border_color(transparent)


def test_hex_color_helpers() -> None:
    assert parse_hex_color("#fff") == (255, 255, 255)
    assert parse_hex_color("112233") == (17, 34, 51)
    assert format_hex_color((1, 2, 3)) == "#010203"
    assert format_hex_color((300, -5, 16)) == "#FF0010"
    with pytest.raises(BackgroundRemovalError):
        parse_hex_color("#12345")
    with pytest.raises(BackgroundRemovalError):
        parse_hex_color("#GGGGGG")


def test_apply_background_modes_and_cancellation() -> None:
    image = _sheet_with_character()
    unchanged = apply_background_removal(image, mode="none")
    assert unchanged is not image
    assert unchanged.getpixel((0, 0)) == WHITE

    keyed = apply_background_removal(
        image, mode="color", color="#fff", tolerance=0
    )
    assert keyed.getpixel((0, 0))[3] == 0

    with pytest.raises(BackgroundRemovalError, match="Unknown"):
        apply_background_removal(image, mode="magic")

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        remove_background_color(image, "#FFFFFF", cancel_event=cancel)


def test_rembg_missing_has_clear_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    image = _sheet_with_character()
    monkeypatch.setitem(sys.modules, "rembg", None)
    with pytest.raises(BackgroundRemovalError, match="uv sync --extra rembg"):
        remove_background_rembg(image)


def test_rembg_combines_alpha_without_losing_existing_transparency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = Image.new("RGBA", (3, 1), (255, 255, 255, 255))
    original.putpixel((1, 0), (200, 100, 50, 128))
    original.putpixel((2, 0), (0, 0, 0, 0))

    forecast = Image.new("RGBA", (3, 1), (0, 0, 0, 0))
    forecast.putpixel((0, 0), (9, 8, 7, 255))
    forecast.putpixel((1, 0), (4, 5, 6, 255))
    forecast.putpixel((2, 0), (1, 2, 3, 255))
    output_buffer = io.BytesIO()
    forecast.save(output_buffer, format="PNG")
    expected = output_buffer.getvalue()

    calls: list[bytes] = []

    def fake_remove(data: bytes) -> bytes:
        calls.append(data)
        return expected

    fake_module = types.ModuleType("rembg")
    fake_module.remove = fake_remove  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rembg", fake_module)

    result = remove_background_rembg(original)
    assert calls and len(calls[0]) > 0
    assert result.getpixel((0, 0)) == (9, 8, 7, 255)
    # Semi-transparent input stays at its original alpha, not overwritten by rembg.
    assert result.getpixel((1, 0))[3] == 128
    # Already-transparent input cannot become opaque.
    assert result.getpixel((2, 0))[3] == 0
    assert result.getpixel((2, 0))[:3] == (0, 0, 0)


def test_public_load_rgba_roundtrip_with_removed_background(tmp_path: Path) -> None:
    source = _sheet_with_character()
    keyed = remove_background_color(source, "#FFFFFF", tolerance=0)
    target = tmp_path / "keyed.png"
    keyed.save(target)
    reloaded = load_rgba(target)
    assert reloaded.getpixel((0, 0))[3] == 0
    assert reloaded.getpixel((11, 11)) == WHITE
