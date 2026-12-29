"""Optional background removal for extracted frames.

Color keying removes only background-coloured pixels connected to the image
border, so enclosed areas that happen to share the background colour (eyes,
markings) stay intact. Fully opaque pixels are the only candidates, which keeps
anti-aliased / semi-transparent outline pixels untouched. AI removal uses the
optional ``rembg`` extra and never modifies any file on disk.
"""

from __future__ import annotations

import io
import math
import threading
from collections import Counter

import cv2
import numpy as np
from PIL import Image

from .errors import BackgroundRemovalError, ProcessingCancelled

_MAX_RGB_DISTANCE = math.sqrt(3.0 * 255.0 * 255.0)


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Convert ``#RGB`` / ``#RRGGBB`` to an ``(r, g, b)`` tuple."""
    cleaned = value.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(char * 2 for char in cleaned)
    if len(cleaned) != 6:
        raise BackgroundRemovalError("Background color must be a hex value such as #FFFFFF.")
    try:
        return (
            int(cleaned[0:2], 16),
            int(cleaned[2:4], 16),
            int(cleaned[4:6], 16),
        )
    except ValueError as exc:
        raise BackgroundRemovalError(
            "Background color must be a hex value such as #FFFFFF."
        ) from exc


def format_hex_color(rgb: tuple[int, int, int]) -> str:
    red, green, blue = (max(0, min(255, int(channel))) for channel in rgb)
    return f"#{red:02X}{green:02X}{blue:02X}"


def _rgba_image(image: Image.Image) -> Image.Image:
    return image if image.mode == "RGBA" else image.convert("RGBA")


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def sample_border_color(image: Image.Image) -> str:
    """Return the most common opaque colour on the image border as hex.

    Backgrounds in AI sprite sheets usually touch at least one border; the
    modal border colour is a reliable starting point that the user can edit.
    """
    rgba = np.asarray(_rgba_image(image), dtype=np.uint8)
    if rgba.size == 0:
        raise BackgroundRemovalError("Cannot sample a background colour from an empty image.")
    border = np.concatenate(
        [rgba[0, :, :], rgba[-1, :, :], rgba[:, 0, :], rgba[:, -1, :]], axis=0
    )
    opaque = border[border[:, 3] == 255]
    if opaque.shape[0] == 0:
        raise BackgroundRemovalError(
            "No opaque border pixels were found to sample a background colour."
        )
    counts = Counter(map(tuple, opaque[:, :3].tolist()))
    return format_hex_color(counts.most_common(1)[0][0])


def remove_background_color(
    image: Image.Image,
    color: str,
    *,
    tolerance: int = 12,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Remove border-connected background pixels close to ``color``.

    ``tolerance`` is 0..100 percent of the maximum RGB distance. Only fully
    opaque pixels are eligible; transparent and semi-transparent pixels are
    preserved exactly. Enclosed regions of the same colour are kept because
    only components touching the outer border are removed.
    """
    _check_cancel(cancel_event)
    if tolerance < 0 or tolerance > 100:
        raise BackgroundRemovalError("Tolerance must be between 0 and 100.")
    target = np.array(parse_hex_color(color), dtype=np.int32)
    rgba_image = _rgba_image(image)
    rgba = np.asarray(rgba_image, dtype=np.uint8)
    if rgba.size == 0:
        raise BackgroundRemovalError("Cannot remove the background of an empty image.")

    alpha = rgba[..., 3]
    difference = rgba[..., :3].astype(np.int32) - target
    distance = np.sqrt(np.sum(difference * difference, axis=2))
    threshold = (tolerance / 100.0) * _MAX_RGB_DISTANCE
    candidates = (alpha == 255) & (distance <= threshold + 1e-9)
    if not candidates.any():
        return rgba_image.copy()

    _check_cancel(cancel_event)
    component_count, labels = cv2.connectedComponents(
        candidates.astype(np.uint8), connectivity=4
    )
    if component_count <= 1:
        return rgba_image.copy()
    border_labels = set(
        int(label)
        for label in np.concatenate(
            [labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]
        )
        if label != 0
    )
    if not border_labels:
        return rgba_image.copy()

    remove_mask = np.isin(labels, np.fromiter(border_labels, dtype=labels.dtype)) & candidates
    out = rgba.copy()
    out[remove_mask, 3] = 0
    out[remove_mask, :3] = 0
    _check_cancel(cancel_event)
    return Image.fromarray(out, mode="RGBA")


def remove_green_screen(
    image: Image.Image,
    *,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Key out a flat green screen everywhere, including enclosed gaps.

    A pixel's transparency comes from how much greener it is than red or blue,
    so anti-aliased edges get partial alpha. Green spill on the remaining
    pixels is pulled back, and specks smaller than 200 pixels are dropped.
    """
    _check_cancel(cancel_event)
    rgba = np.asarray(_rgba_image(image), dtype=np.uint8)
    if rgba.size == 0:
        raise BackgroundRemovalError("Cannot remove the background of an empty image.")
    r, g, b = (rgba[..., i].astype(np.int16) for i in range(3))
    others = np.maximum(r, b)
    greenness = g - others
    # Fully opaque at greenness <= 30, fully clear at >= 120.
    alpha = (np.clip((120 - greenness) / 90.0, 0.0, 1.0) * 255).astype(np.uint8)
    alpha = np.minimum(alpha, rgba[..., 3])
    _check_cancel(cancel_event)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (alpha > 0).astype(np.uint8), connectivity=8
    )
    keep = np.zeros(count, dtype=bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= 200
    alpha[~keep[labels]] = 0
    green = np.where(alpha == 255, np.minimum(g, others + 12), np.minimum(g, others))
    out = np.dstack([r, green, b, alpha]).clip(0, 255).astype(np.uint8)
    out[alpha == 0, :3] = 0
    return Image.fromarray(out, mode="RGBA")


def remove_background_rembg(
    image: Image.Image,
    *,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Remove the background with the optional ``rembg`` engine."""
    _check_cancel(cancel_event)
    try:
        from rembg import remove as rembg_remove
    except ImportError as exc:
        raise BackgroundRemovalError(
            "AI background removal (rembg) is not installed. "
            "Run 'uv sync --extra rembg' to enable it, or use color keying."
        ) from exc

    source = image.convert("RGBA")
    buffer = io.BytesIO()
    source.save(buffer, format="PNG")
    try:
        result = rembg_remove(buffer.getvalue())
    except Exception as exc:  # rembg/model-load boundary
        raise BackgroundRemovalError(f"AI background removal failed: {exc}") from exc
    _check_cancel(cancel_event)

    if isinstance(result, (bytes, bytearray)):
        with Image.open(io.BytesIO(result)) as decoded:
            decoded.load()
            foreground = decoded.convert("RGBA")
    elif isinstance(result, Image.Image):
        foreground = result.convert("RGBA")
    else:
        raise BackgroundRemovalError("AI background removal returned an unexpected result.")
    if foreground.size != source.size:
        foreground = foreground.resize(source.size, Image.Resampling.LANCZOS)

    original_alpha = np.asarray(source.getchannel("A"), dtype=np.uint8)
    new_alpha = np.asarray(foreground.getchannel("A"), dtype=np.uint8)
    combined_alpha = np.minimum(original_alpha, new_alpha)
    foreground.putalpha(Image.fromarray(combined_alpha, mode="L"))
    pixels = np.asarray(foreground, dtype=np.uint8).copy()
    pixels[pixels[..., 3] == 0, :3] = 0
    return Image.fromarray(pixels, mode="RGBA")


def apply_background_removal(
    image: Image.Image,
    *,
    mode: str,
    color: str = "#FFFFFF",
    tolerance: int = 12,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Apply the configured background mode to one RGBA frame."""
    _check_cancel(cancel_event)
    if mode == "none":
        return _rgba_image(image).copy()
    if mode == "color":
        return remove_background_color(
            image, color, tolerance=tolerance, cancel_event=cancel_event
        )
    if mode == "green_screen":
        return remove_green_screen(image, cancel_event=cancel_event)
    if mode == "rembg":
        return remove_background_rembg(image, cancel_event=cancel_event)
    raise BackgroundRemovalError(f"Unknown background removal mode: '{mode}'.")


__all__ = [
    "apply_background_removal",
    "format_hex_color",
    "parse_hex_color",
    "remove_background_color",
    "remove_background_rembg",
    "remove_green_screen",
    "sample_border_color",
]
