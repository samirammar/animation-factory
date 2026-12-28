from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.errors import FrameOperationError
from animation_factory.processing.frame_ops import (
    crop_image,
    flip_horizontal,
    flip_vertical,
    image_to_png_bytes,
    rotate_image,
)

RED = (220, 40, 40, 255)
GREEN = (40, 200, 100, 255)
BLUE = (40, 100, 220, 255)


def _image(width: int = 24, height: int = 16) -> Image.Image:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([1, 1, width - 2, height - 2], fill=RED)
    draw.point((2, 3), fill=GREEN)
    draw.point((width - 3, height - 4), fill=BLUE)
    return image


def test_rotate_multiples_of_90_are_exact_and_expand_dimensions() -> None:
    image = _image(24, 16)
    ccw = rotate_image(image, 90)
    assert ccw.size == (16, 24)
    # (x, y) -> (y, width - 1 - x) for a 90° counter-clockwise transpose.
    assert ccw.getpixel((3, 24 - 1 - 2)) == GREEN
    assert ccw.getpixel((16 - 1 - 3, 24 - 1 - (24 - 3))) == BLUE
    assert ccw.getpixel((0, 0))[3] == 0

    cw = rotate_image(image, -90)
    assert cw.size == (16, 24)
    assert cw.getpixel((16 - 1 - 3, 2)) == GREEN

    half = rotate_image(image, 180)
    assert half.size == (24, 16)
    assert half.getpixel((24 - 1 - 2, 16 - 1 - 3)) == GREEN

    assert rotate_image(image, 360).tobytes() == image.tobytes()
    assert rotate_image(image, 0).tobytes() == image.tobytes()
    # The input is never modified.
    assert image.getpixel((2, 3)) == GREEN


def test_arbitrary_angle_rotates_with_transparent_corners() -> None:
    image = _image(20, 20)
    rotated = rotate_image(image, 45)
    assert rotated.mode == "RGBA"
    assert rotated.width > 20 and rotated.height > 20
    assert rotated.getpixel((0, 0))[3] == 0
    with pytest.raises(FrameOperationError, match="finite"):
        rotate_image(image, float("nan"))


def test_flip_horizontal_and_vertical() -> None:
    image = _image(10, 6)
    horizontal = flip_horizontal(image)
    assert horizontal.size == image.size
    assert horizontal.getpixel((9 - 2, 3)) == GREEN
    assert horizontal.getpixel((0, 0))[3] == 0

    vertical = flip_vertical(image)
    assert vertical.size == image.size
    assert vertical.getpixel((2, 6 - 1 - 3)) == GREEN
    assert image.getpixel((2, 3)) == GREEN  # input untouched


def test_crop_uses_half_open_box_and_validates_bounds() -> None:
    image = _image(24, 16)
    cropped = crop_image(image, 2, 2, 6, 5)
    assert cropped.size == (4, 3)
    assert cropped.getpixel((0, 1)) == image.getpixel((2, 3)) == GREEN
    with pytest.raises(FrameOperationError, match="outside"):
        crop_image(image, -1, 0, 4, 4)
    with pytest.raises(FrameOperationError, match="outside"):
        crop_image(image, 0, 0, 25, 4)
    with pytest.raises(FrameOperationError, match="positive"):
        crop_image(image, 4, 0, 4, 4)
    with pytest.raises(FrameOperationError, match="whole numbers"):
        crop_image(image, 0.5, 0, 4, 4)  # type: ignore[arg-type]


def test_png_bytes_roundtrip_is_lossless() -> None:
    image = _image(8, 8)
    data = image_to_png_bytes(image)
    with Image.open(__import__("io").BytesIO(data)) as decoded:
        assert decoded.convert("RGBA").tobytes() == image.tobytes()
