"""Thumbnail rendering helpers for previews and reference images."""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

_CHECKER_LIGHT = (44, 39, 49, 255)
_CHECKER_DARK = (31, 27, 35, 255)


def render_thumbnail(
    image: Image.Image,
    *,
    size: int = 88,
    checkerboard: bool = True,
    transparent: bool = False,
) -> bytes:
    """Render ``image`` centered on a square checkerboard as PNG bytes.

    ``transparent=True`` (without a checkerboard) keeps the square clear so the
    art sits directly on whatever surface shows it, such as a dark stage.
    """
    rgba = image.convert("RGBA")
    if rgba.width < 1 or rgba.height < 1:
        return b""
    thumb = rgba.copy()
    thumb.thumbnail((size, size), Image.Resampling.LANCZOS)

    fill = (0, 0, 0, 0) if transparent and not checkerboard else _CHECKER_DARK
    canvas = Image.new("RGBA", (size, size), fill)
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
            fill = _hex_to_rgba("#221E26")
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


STUDIO_MARGIN = 16
ONION_PREVIOUS_TINT = (255, 92, 92)
ONION_NEXT_TINT = (72, 214, 140)
_GROUND_LINE_COLOR = (251, 191, 36, 200)


def studio_scale(
    source_size: tuple[int, int],
    *,
    width: int,
    height: int,
    zoom: float = 1.0,
    pixel_perfect: bool = False,
) -> float:
    """Scale that maps a frame of ``source_size`` into the Studio panel.

    ``pixel_perfect`` snaps enlargements to whole numbers so every source pixel
    becomes an identical square block; fractional scales (for example 3.34×)
    make some pixel columns wider than others and blur sprite outlines.
    """
    src_w, src_h = max(1, source_size[0]), max(1, source_size[1])
    fit = min(
        (width - STUDIO_MARGIN * 2) / src_w, (height - STUDIO_MARGIN * 2) / src_h
    )
    scale = fit * max(0.05, zoom)
    if pixel_perfect and scale >= 1.0:
        scale = float(max(1, math.floor(scale + 1e-9)))
    return scale


def _onion_ghost(
    image: Image.Image, tint: tuple[int, int, int], opacity: float
) -> Image.Image:
    """Tinted, translucent copy of ``image`` for onion skinning."""
    rgba = image.convert("RGBA")
    red, green, blue, alpha = rgba.split()
    gray = Image.merge("RGB", (red, green, blue)).convert("L")
    # Keep shading so limbs stay readable, but push the hue toward the tint.
    ghost = Image.merge(
        "RGB",
        tuple(
            gray.point(lambda value, c=channel: round(value * 0.35 + c * 0.65))
            for channel in tint
        ),
    ).convert("RGBA")
    ghost.putalpha(alpha.point(lambda value: round(value * opacity)))
    return ghost


def render_studio_frame(
    image: Image.Image,
    *,
    width: int = 760,
    height: int = 460,
    background: str = "checker",
    background_color: str = "#221E26",
    zoom: float = 1.0,
    grid: bool = False,
    pixel_perfect: bool = False,
    onion: Sequence[tuple[Image.Image, tuple[int, int, int], float]] = (),
    ground_y: int | None = None,
    stage: bool = False,
) -> bytes:
    """Render a Studio preview frame on a checkerboard or solid background.

    ``onion`` lists ``(image, tint, opacity)`` ghosts drawn beneath the frame
    (neighbouring frames for onion skinning). ``ground_y`` is a source-pixel
    row drawn as a ground guide, so foot sliding and bobbing are easy to spot.

    ``stage`` draws the checkerboard/solid backdrop only inside the frame's
    real bounds and leaves the rest transparent, so the frame reads as a lit
    card on the Studio's stage and its exact canvas edges are visible.
    """
    rgba = image.convert("RGBA")
    template = _studio_background_template(width, height, background, background_color)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0)) if stage else template.copy()

    scale = studio_scale(
        rgba.size, width=width, height=height, zoom=zoom, pixel_perfect=pixel_perfect
    )
    scaled_w = max(1, round(rgba.width * scale))
    scaled_h = max(1, round(rgba.height * scale))
    resample = (
        Image.Resampling.NEAREST
        if pixel_perfect and scale >= 1.0
        else Image.Resampling.LANCZOS
    )
    left = (width - scaled_w) // 2
    top = (height - scaled_h) // 2

    dest_left = max(0, left)
    dest_top = max(0, top)
    right = min(width, left + scaled_w)
    bottom = min(height, top + scaled_h)
    visible = right > dest_left and bottom > dest_top
    crop_box = (dest_left - left, dest_top - top, right - left, bottom - top)
    if stage and visible:
        frame_box = (dest_left, dest_top, right, bottom)
        canvas.paste(template.crop(frame_box), frame_box[:2])

    def composite(layer: Image.Image) -> None:
        if not visible:
            return
        if layer.size != rgba.size:
            return  # mismatched neighbour; never misalign the ghost
        scaled = layer.resize((scaled_w, scaled_h), resample)
        canvas.alpha_composite(scaled.crop(crop_box), dest=(dest_left, dest_top))

    for ghost_image, tint, opacity in onion:
        composite(_onion_ghost(ghost_image, tint, opacity))
    composite(rgba)

    guide_draw = ImageDraw.Draw(canvas)
    if not stage:
        # Frame bounds marker (stage mode shows bounds through the backdrop).
        guide_draw.rectangle(
            [dest_left, dest_top, right - 1, bottom - 1],
            outline=_hex_to_rgba("#4C8DFF", 90),
            width=1,
        )
    if ground_y is not None:
        line_y = top + round(ground_y * scale)
        if 0 <= line_y < height:
            guide_draw.line(
                [(dest_left, line_y), (right - 1, line_y)],
                fill=_GROUND_LINE_COLOR,
                width=1,
            )
    if grid:
        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        line_color = _hex_to_rgba("#E7EDF5", 46)
        if pixel_perfect and scale >= 4:
            # Pixel grid aligned to source pixels when they are large enough.
            step_x = step_y = scale
            origin_x, origin_y = left % scale, top % scale
        else:
            step_x = step_y = 32
            origin_x = origin_y = 0
        x = origin_x
        while x <= width:
            overlay_draw.line([(round(x), 0), (round(x), height - 1)], fill=line_color)
            x += step_x
        y = origin_y
        while y <= height:
            overlay_draw.line([(0, round(y)), (width - 1, round(y))], fill=line_color)
            y += step_y
        if stage and visible:
            mask = Image.new("L", (width, height), 0)
            ImageDraw.Draw(mask).rectangle([dest_left, dest_top, right - 1, bottom - 1], fill=255)
            clipped = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            clipped.paste(overlay, (0, 0), mask)
            overlay = clipped
        canvas.alpha_composite(overlay)

    buffer = io.BytesIO()
    # Fast PNG compression: these bytes go straight to the preview widget at
    # playback rate, so encoding speed matters more than size.
    canvas.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


def ground_row(images: Sequence[Image.Image], *, alpha_threshold: int = 16) -> int | None:
    """Lowest opaque row (exclusive) across ``images``: the contact line."""
    lowest: int | None = None
    for image in images:
        alpha = image.convert("RGBA").getchannel("A")
        box = alpha.point(lambda value: 255 if value > alpha_threshold else 0).getbbox()
        if box is not None and (lowest is None or box[3] > lowest):
            lowest = box[3]
    return lowest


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
