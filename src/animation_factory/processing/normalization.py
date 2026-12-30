"""Canvas normalization with one shared scale factor per animation.

Every frame of an animation is scaled by the same factor (or not scaled at all)
so characters never appear to pulse in size between frames. Scaled content is
centred on a transparent canvas of the requested dimensions with its aspect
ratio preserved; transparent padding may be cropped, but opaque content is
never cropped in this stage.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PIL import Image

from .errors import NormalizationError, ProcessingCancelled

ProgressCallback = Callable[[float], None]


@dataclass(frozen=True)
class NormalizationSpec:
    width: int
    height: int
    scale_mode: str = "fit"  # "fit" | "match" | "none"
    allow_upscale: bool = False
    # Empty rows kept above the tallest frame, so a jump or a raised arm
    # never touches the top edge. Scaling only; "none" ignores it.
    top_margin: int = 0

    def validate(self) -> None:
        if self.width < 1 or self.height < 1:
            raise NormalizationError("Canvas width and height must be positive.")
        if self.scale_mode not in ("fit", "match", "none"):
            raise NormalizationError(f"Unknown scale mode: '{self.scale_mode}'.")
        if not 0 <= self.top_margin < self.height:
            raise NormalizationError("The top margin must be smaller than the canvas height.")


@dataclass(frozen=True)
class NormalizedBatch:
    images: list[Image.Image]
    scale: float


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def _content_bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    return rgba.getchannel("A").getbbox()


def _composite_clipped(
    canvas: Image.Image, source: Image.Image, left: int, top: int
) -> None:
    """Alpha-composite ``source`` at integer ``left, top``, clipping out-of-bounds parts."""
    destination_left = max(0, left)
    destination_top = max(0, top)
    right = min(canvas.width, left + source.width)
    bottom = min(canvas.height, top + source.height)
    if right <= destination_left or bottom <= destination_top:
        return
    if (
        destination_left == left
        and destination_top == top
        and right == left + source.width
        and bottom == top + source.height
    ):
        canvas.alpha_composite(source, dest=(left, top))
        return
    cropped = source.crop(
        (
            destination_left - left,
            destination_top - top,
            right - left,
            bottom - top,
        )
    )
    canvas.alpha_composite(cropped, dest=(destination_left, destination_top))


def match_character_size(
    frames: Sequence[Image.Image], spec: NormalizationSpec
) -> list[Image.Image]:
    """In "match" mode, resize frames so the character covers the same area in each.

    Image models draw a character at a slightly different size every time.
    Visible area changes little between poses (unlike height, which drops in
    a crouch), so each frame is scaled to the median area. Other modes return
    the frames unchanged.
    """
    spec.validate()
    if spec.scale_mode != "match":
        return list(frames)
    areas = []
    for image in frames:
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        areas.append(sum(rgba.getchannel("A").point(lambda a: 1 if a > 127 else 0).histogram()[1:]))
    present = sorted(a for a in areas if a > 0)
    if not present:
        return list(frames)
    target = present[len(present) // 2]
    out: list[Image.Image] = []
    for image, area in zip(frames, areas):
        factor = (target / area) ** 0.5 if area else 1.0
        if area == 0 or abs(factor - 1.0) < 0.01:
            out.append(image)
            continue
        size = (max(1, round(image.width * factor)), max(1, round(image.height * factor)))
        out.append(image.convert("RGBA").resize(size, Image.Resampling.BICUBIC))
    return out


def compute_shared_scale(
    frames: Sequence[Image.Image], spec: NormalizationSpec
) -> float:
    """Return the single uniform scale factor applied to every frame."""
    spec.validate()
    if spec.scale_mode == "none":
        return 1.0
    max_width = 0
    max_height = 0
    for image in frames:
        bbox = _content_bbox(image)
        if bbox is None:
            continue
        max_width = max(max_width, bbox[2] - bbox[0])
        max_height = max(max_height, bbox[3] - bbox[1])
    if max_width == 0 or max_height == 0:
        return 1.0
    factor = min(spec.width / max_width, (spec.height - spec.top_margin) / max_height)
    if not spec.allow_upscale:
        factor = min(1.0, factor)
    return factor


def normalize_frame(
    image: Image.Image,
    spec: NormalizationSpec,
    *,
    scale: float | None = None,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Place one frame on the normalized transparent canvas."""
    _check_cancel(cancel_event)
    spec.validate()
    if scale is None:
        scale = compute_shared_scale([image], spec)
    if scale <= 0:
        raise NormalizationError("Shared scale factor must be positive.")

    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    canvas = Image.new("RGBA", (spec.width, spec.height), (0, 0, 0, 0))
    original_bbox = _content_bbox(rgba)
    if original_bbox is None:
        return canvas

    content_width = original_bbox[2] - original_bbox[0]
    content_height = original_bbox[3] - original_bbox[1]
    if spec.scale_mode == "none" and (
        content_width > spec.width or content_height > spec.height
    ):
        raise NormalizationError(
            f"Frame content {content_width}×{content_height} does not fit the "
            f"{spec.width}×{spec.height} canvas with scaling disabled. "
            "Enable Fit scaling or increase the canvas size."
        )

    if abs(scale - 1.0) < 1e-9:
        scaled = rgba
    else:
        new_width = max(1, round(rgba.width * scale))
        new_height = max(1, round(rgba.height * scale))
        # Bicubic keeps anti-aliased edges smooth without Lanczos alpha ringing,
        # which would otherwise expand content bounding boxes by several pixels.
        scaled = rgba.resize((new_width, new_height), Image.Resampling.BICUBIC)
    _check_cancel(cancel_event)

    bbox = _content_bbox(scaled)
    if bbox is None:
        return canvas
    content_center_x = (bbox[0] + bbox[2]) / 2.0
    content_center_y = (bbox[1] + bbox[3]) / 2.0
    left = round(spec.width / 2.0 - content_center_x)
    top = round(spec.height / 2.0 - content_center_y)
    _composite_clipped(canvas, scaled, left, top)
    return canvas


def normalize_frames(
    frames: Sequence[Image.Image],
    spec: NormalizationSpec,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> NormalizedBatch:
    """Normalize all frames using a single shared scale factor."""
    spec.validate()
    total = len(frames)
    _check_cancel(cancel_event)
    frames = match_character_size(frames, spec)
    scale = compute_shared_scale(frames, spec)
    normalized: list[Image.Image] = []
    for index, frame in enumerate(frames):
        _check_cancel(cancel_event)
        normalized.append(normalize_frame(frame, spec, scale=scale, cancel_event=cancel_event))
        _report(progress, (index + 1) / total if total else 1.0)
    return NormalizedBatch(images=normalized, scale=scale)


__all__ = [
    "NormalizationSpec",
    "NormalizedBatch",
    "compute_shared_scale",
    "match_character_size",
    "normalize_frame",
    "normalize_frames",
]
