"""Pure, non-destructive pixel operations used by the Frame Editor.

Every function accepts an RGBA image and returns a new RGBA image; inputs are
never modified. Operations never touch source files on disk.
"""

from __future__ import annotations

import io
import math
from pathlib import Path

from PIL import Image

from .errors import FrameOperationError
from .image_loader import load_rgba


def _rgba(image: Image.Image) -> Image.Image:
    return image if image.mode == "RGBA" else image.convert("RGBA")


def rotate_image(image: Image.Image, angle_degrees: float) -> Image.Image:
    """Rotate counter-clockwise by ``angle_degrees`` with transparent expansion.

    Multiples of 90° use exact lossless transposes; other angles expand the
    canvas with transparent corners.
    """
    if not math.isfinite(angle_degrees):
        raise FrameOperationError("Rotation angle must be a finite number.")
    rgba = _rgba(image)
    normalized = angle_degrees % 360.0
    if abs(normalized) < 1e-9:
        return rgba.copy()
    if abs(normalized - 90.0) < 1e-9:
        return rgba.transpose(Image.Transpose.ROTATE_90)
    if abs(normalized - 180.0) < 1e-9:
        return rgba.transpose(Image.Transpose.ROTATE_180)
    if abs(normalized - 270.0) < 1e-9:
        return rgba.transpose(Image.Transpose.ROTATE_270)
    try:
        rotated = rgba.rotate(
            normalized,
            resample=Image.Resampling.BICUBIC,
            expand=True,
            fillcolor=(0, 0, 0, 0),
        )
    except (ValueError, OSError) as exc:
        raise FrameOperationError(f"Could not rotate frame: {exc}") from exc
    return rotated.convert("RGBA")


def flip_horizontal(image: Image.Image) -> Image.Image:
    return _rgba(image).transpose(Image.Transpose.FLIP_LEFT_RIGHT)


def flip_vertical(image: Image.Image) -> Image.Image:
    return _rgba(image).transpose(Image.Transpose.FLIP_TOP_BOTTOM)


def crop_image(
    image: Image.Image, left: int, top: int, right: int, bottom: int
) -> Image.Image:
    """Crop to the half-open pixel box ``(left, top, right, bottom)``."""
    rgba = _rgba(image)
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in (left, top, right, bottom)):
        raise FrameOperationError("Crop coordinates must be whole numbers.")
    if left < 0 or top < 0 or right > rgba.width or bottom > rgba.height:
        raise FrameOperationError(
            f"Crop box ({left}, {top}, {right}, {bottom}) is outside the "
            f"{rgba.width}×{rgba.height} frame."
        )
    if right <= left or bottom <= top:
        raise FrameOperationError("Crop box must have a positive width and height.")
    return rgba.crop((left, top, right, bottom))


def load_image_for_replacement(path: str | Path) -> Image.Image:
    """Load a replacement image as RGBA (supports the project's image formats)."""
    return load_rgba(path)


def image_to_png_bytes(image: Image.Image) -> bytes:
    """Encode a PNG losslessly for an immutable edited-frame blob."""
    rgba = _rgba(image)
    buffer = io.BytesIO()
    rgba.save(buffer, format="PNG")
    return buffer.getvalue()


__all__ = [
    "crop_image",
    "flip_horizontal",
    "flip_vertical",
    "image_to_png_bytes",
    "load_image_for_replacement",
    "rotate_image",
]
