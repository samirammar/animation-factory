"""Thumbnail rendering helpers for previews and reference images."""

from __future__ import annotations

import io
from functools import lru_cache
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


def _hex_to_rgba(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    cleaned = value.lstrip("#")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16), alpha)


def _draw_dashed_rectangle(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    color: tuple[int, int, int, int],
    dash: int = 6,
    width: int = 1,
) -> None:
    left, top, right, bottom = box
    x = left
    while x < right:
        draw.line([(x, top), (min(x + dash, right), top)], fill=color, width=width)
        draw.line([(x, bottom), (min(x + dash, right), bottom)], fill=color, width=width)
        x += dash * 2
    y = top
    while y < bottom:
        draw.line([(left, y), (left, min(y + dash, bottom))], fill=color, width=width)
        draw.line([(right, y), (right, min(y + dash, bottom))], fill=color, width=width)
        y += dash * 2


@lru_cache(maxsize=8)
def _studio_background_template(
    width: int, height: int, background: str, background_color: str
) -> Image.Image:
    canvas = Image.new("RGBA", (width, height), _CHECKER_DARK)
    draw = ImageDraw.Draw(canvas)
    if background == "color":
        try:
            fill = _hex_to_rgba(background_color)
        except (ValueError, IndexError):
            fill = _hex_to_rgba("#1B2430")
        draw.rectangle([0, 0, width - 1, height - 1], fill=fill)
    else:
        cell = max(8, min(width, height) // 22)
        for y in range(0, height, cell):
            for x in range(0, width, cell):
                if ((x // cell) + (y // cell)) % 2 == 0:
                    draw.rectangle(
                        [x, y, x + cell - 1, y + cell - 1], fill=_CHECKER_LIGHT
                    )
    return canvas


def render_studio_frame(
    image: Image.Image,
    *,
    width: int = 760,
    height: int = 460,
    background: str = "checker",
    background_color: str = "#1B2430",
    zoom: float = 1.0,
    grid: bool = False,
) -> bytes:
    """Render a Studio preview frame on a checkerboard or solid background."""
    rgba = image.convert("RGBA")
    canvas = _studio_background_template(
        width, height, background, background_color
    ).copy()

    margin = 16
    fit = min((width - margin * 2) / rgba.width, (height - margin * 2) / rgba.height)
    scale = fit * max(0.05, zoom)
    scaled_w = max(1, round(rgba.width * scale))
    scaled_h = max(1, round(rgba.height * scale))
    scaled = rgba.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    left = (width - scaled_w) // 2
    top = (height - scaled_h) // 2

    dest_left = max(0, left)
    dest_top = max(0, top)
    right = min(width, left + scaled_w)
    bottom = min(height, top + scaled_h)
    if right > dest_left and bottom > dest_top:
        cropped = scaled.crop(
            (
                dest_left - left,
                dest_top - top,
                right - left,
                bottom - top,
            )
        )
        canvas.alpha_composite(cropped, dest=(dest_left, dest_top))

    guide_draw = ImageDraw.Draw(canvas)
    # Frame bounds marker at 1× fit (visible even when zoomed beyond the panel).
    guide_draw.rectangle(
        [dest_left, dest_top, right - 1, bottom - 1],
        outline=_hex_to_rgba("#4C8DFF", 90),
        width=1,
    )
    if grid:
        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        line_color = _hex_to_rgba("#E7EDF5", 46)
        step = 32
        for x in range(0, width + step, step):
            overlay_draw.line([(x, 0), (x, height - 1)], fill=line_color, width=1)
        for y in range(0, height + step, step):
            overlay_draw.line([(0, y), (width - 1, y)], fill=line_color, width=1)
        canvas.alpha_composite(overlay)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def render_guided_preview(
    image: Image.Image,
    *,
    size: int = 225,
    show_guides: bool = True,
    pivot_pixel: tuple[float, float] | None = None,
    bbox: tuple[int, int, int, int] | None = None,
    clipped: bool = False,
    empty: bool = False,
) -> bytes:
    """Render a frame on a checkerboard with optional canvas, bbox, and pivot guides."""
    rgba = image.convert("RGBA")
    if rgba.width < 1 or rgba.height < 1:
        return b""
    margin = 14
    available = max(1, size - margin * 2)
    factor = min(available / rgba.width, available / rgba.height)
    scaled_w = max(1, round(rgba.width * factor))
    scaled_h = max(1, round(rgba.height * factor))
    scaled = rgba.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (size, size), _hex_to_rgba("#0D131B"))
    left = (size - scaled_w) // 2
    top = (size - scaled_h) // 2

    board = Image.new("RGBA", (scaled_w, scaled_h), _CHECKER_DARK)
    board_draw = ImageDraw.Draw(board)
    cell = max(6, size // 20)
    for y in range(0, scaled_h, cell):
        for x in range(0, scaled_w, cell):
            if ((x // cell) + (y // cell)) % 2 == 0:
                board_draw.rectangle(
                    [x, y, x + cell - 1, y + cell - 1], fill=_CHECKER_LIGHT
                )
    board.alpha_composite(scaled)
    canvas.alpha_composite(board, dest=(left, top))

    draw = ImageDraw.Draw(canvas)
    canvas_box = (left, top, left + scaled_w - 1, top + scaled_h - 1)
    draw.rectangle(canvas_box, outline=_hex_to_rgba("#4C8DFF"), width=1)

    def to_preview(x: float, y: float) -> tuple[int, int]:
        return (round(left + x * factor), round(top + y * factor))

    if show_guides and not empty:
        if bbox is not None:
            bbox_box = (
                *to_preview(bbox[0], bbox[1]),
                *to_preview(bbox[2], bbox[3]),
            )
            if clipped:
                _draw_dashed_rectangle(
                    draw, bbox_box, color=_hex_to_rgba("#FBBF24"), width=2
                )
            else:
                _draw_dashed_rectangle(
                    draw, bbox_box, color=_hex_to_rgba("#34D399"), width=1
                )
        if pivot_pixel is not None:
            px, py = to_preview(*pivot_pixel)
            color = _hex_to_rgba("#F87171")
            draw.line([(left, py), (left + scaled_w - 1, py)], fill=color, width=1)
            draw.line([(px, top), (px, top + scaled_h - 1)], fill=color, width=1)
            draw.ellipse([px - 3, py - 3, px + 3, py + 3], outline=color, width=2)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()
