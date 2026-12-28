"""Thumbnail rendering helpers for previews and reference images."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw

_CHECKER_LIGHT = (34, 46, 60, 255)
_CHECKER_DARK = (24, 33, 44, 255)


def render_thumbnail(image: Image.Image, *, size: int = 88, checkerboard: bool = True) -> bytes:
    """Render ``image`` centered on a square checkerboard as PNG bytes."""
    rgba = image.convert("RGBA")
    if rgba.width < 1 or rgba.height < 1:
        return b""
    thumb = rgba.copy()
    thumb.thumbnail((size, size), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (size, size), _CHECKER_DARK)
    if checkerboard:
        draw = ImageDraw.Draw(canvas)
        cell = max(4, size // 11)
        for y in range(0, size, cell):
            for x in range(0, size, cell):
                if ((x // cell) + (y // cell)) % 2 == 0:
                    draw.rectangle(
                        [x, y, x + cell - 1, y + cell - 1], fill=_CHECKER_LIGHT
                    )

    offset = ((size - thumb.width) // 2, (size - thumb.height) // 2)
    canvas.alpha_composite(thumb, dest=offset)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def thumbnail_from_file(
    path: str | Path, *, size: int = 110, checkerboard: bool = True
) -> bytes | None:
    """Return PNG thumbnail bytes for a file, or ``None`` if it cannot be read."""
    try:
        with Image.open(path) as image:
            image.load()
            return render_thumbnail(image, size=size, checkerboard=checkerboard)
    except Exception:  # display boundary: unreadable previews fall back to an icon
        return None
