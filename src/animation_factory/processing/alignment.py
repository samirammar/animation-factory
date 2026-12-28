"""Pivot and foot-contact alignment on a fixed transparent canvas."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from PIL import Image

from .errors import AlignmentError, ProcessingCancelled

_PIVOT_MODES = ("center", "bottom_center", "bottom_left", "bottom_right", "custom")


@dataclass(frozen=True)
class AlignmentSpec:
    width: int
    height: int
    pivot_mode: str = "bottom_center"
    pivot_x: float | None = None
    pivot_y: float | None = None
    foot_contact: bool = False
    offset_x: int = 0
    offset_y: int = 0

    def validate(self) -> None:
        if self.width < 1 or self.height < 1:
            raise AlignmentError("Canvas width and height must be positive.")
        if self.pivot_mode not in _PIVOT_MODES:
            raise AlignmentError(f"Unknown pivot mode: '{self.pivot_mode}'.")
        if self.pivot_mode == "custom":
            if self.pivot_x is None or self.pivot_y is None:
                raise AlignmentError("Custom pivot requires both X and Y coordinates.")
            if not (0.0 <= self.pivot_x <= 1.0 and 0.0 <= self.pivot_y <= 1.0):
                raise AlignmentError("Custom pivot coordinates must be between 0 and 1.")


@dataclass(frozen=True)
class AlignmentOutcome:
    image: Image.Image
    bbox_before: tuple[int, int, int, int] | None
    bbox_after: tuple[int, int, int, int] | None
    shift_x: int
    shift_y: int
    clipped: bool
    empty: bool


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _content_bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    return rgba.getchannel("A").getbbox()


def target_point(spec: AlignmentSpec) -> tuple[float, float]:
    """Canvas pixel where the frame anchor is placed.

    ``foot_contact`` snaps the lowest opaque pixel to the canvas bottom edge
    while the horizontal position still follows the pivot mode (center for
    center / bottom-center / custom, left for bottom-left, right for
    bottom-right). Without ``foot_contact``, custom pivots mark the foot point
    at normalized coordinates ``(pivot_x * width, pivot_y * height)``.
    """
    spec.validate()
    width, height = spec.width, spec.height
    if spec.pivot_mode == "center":
        x, y = width / 2.0, height / 2.0
    elif spec.pivot_mode == "bottom_center":
        x, y = width / 2.0, float(height)
    elif spec.pivot_mode == "bottom_left":
        x, y = 0.0, float(height)
    elif spec.pivot_mode == "bottom_right":
        x, y = float(width), float(height)
    else:
        assert spec.pivot_x is not None and spec.pivot_y is not None
        x, y = spec.pivot_x * width, spec.pivot_y * height
    if spec.foot_contact:
        if spec.pivot_mode == "custom":
            assert spec.pivot_x is not None
            x = spec.pivot_x * width
        y = float(height)
    return x, y


def source_anchor(
    bbox: tuple[int, int, int, int], spec: AlignmentSpec
) -> tuple[float, float]:
    """Point on the opaque bounding box that is moved onto the target point."""
    left, top, right, bottom = bbox
    if spec.pivot_mode == "bottom_left":
        anchor_x = float(left)
    elif spec.pivot_mode == "bottom_right":
        anchor_x = float(right)
    else:
        anchor_x = (left + right) / 2.0

    if spec.pivot_mode == "center" and not spec.foot_contact:
        anchor_y = (top + bottom) / 2.0
    else:
        anchor_y = float(bottom)
    return anchor_x, anchor_y


def _composite_clipped(
    canvas: Image.Image, source: Image.Image, left: int, top: int
) -> None:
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


def align_frame(
    image: Image.Image,
    spec: AlignmentSpec,
    *,
    frame_offset_x: int = 0,
    frame_offset_y: int = 0,
    cancel_event: threading.Event | None = None,
) -> AlignmentOutcome:
    """Shift one normalized frame so its anchor lands on the configured pivot."""
    _check_cancel(cancel_event)
    spec.validate()
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    canvas = Image.new("RGBA", (spec.width, spec.height), (0, 0, 0, 0))
    bbox = _content_bbox(rgba)
    if bbox is None:
        return AlignmentOutcome(
            image=canvas,
            bbox_before=None,
            bbox_after=None,
            shift_x=0,
            shift_y=0,
            clipped=False,
            empty=True,
        )
    if rgba.size != (spec.width, spec.height):
        raise AlignmentError(
            f"Alignment expects a {spec.width}×{spec.height} normalized frame, "
            f"got {rgba.width}×{rgba.height}."
        )

    target_x, target_y = target_point(spec)
    anchor_x, anchor_y = source_anchor(bbox, spec)
    shift_x = round(target_x - anchor_x) + spec.offset_x + frame_offset_x
    shift_y = round(target_y - anchor_y) + spec.offset_y + frame_offset_y

    left, top, right, bottom = bbox
    clipped = (
        left + shift_x < 0
        or top + shift_y < 0
        or right + shift_x > spec.width
        or bottom + shift_y > spec.height
    )
    _composite_clipped(canvas, rgba, shift_x, shift_y)
    after_bbox = _content_bbox(canvas)
    _check_cancel(cancel_event)
    return AlignmentOutcome(
        image=canvas,
        bbox_before=bbox,
        bbox_after=after_bbox,
        shift_x=shift_x,
        shift_y=shift_y,
        clipped=clipped,
        empty=False,
    )


__all__ = [
    "AlignmentOutcome",
    "AlignmentSpec",
    "align_frame",
    "source_anchor",
    "target_point",
]
