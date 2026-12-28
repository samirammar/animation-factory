"""Deterministic sprite sheet layout and composition.

Pure Pillow/NumPy-free (NumPy not needed) image packing: layouts are computed
with integer arithmetic, frames are pasted at exact pixel coordinates without
resampling, and the transparent sheet preserves every source pixel.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PIL import Image

from .errors import SpriteSheetError

LAYOUT_HORIZONTAL = "horizontal"
LAYOUT_VERTICAL = "vertical"
LAYOUT_GRID = "grid"
LAYOUTS = (LAYOUT_HORIZONTAL, LAYOUT_VERTICAL, LAYOUT_GRID)

# Physical safety caps to avoid allocating absurd sheets in memory.
MAX_SHEET_DIMENSION = 32768
MAX_SHEET_PIXELS = 64_000_000
# UI warning threshold for large textures.
WARN_SHEET_DIMENSION = 8192


@dataclass(frozen=True)
class SpriteSheetSpec:
    layout: str = LAYOUT_HORIZONTAL
    max_columns: int = 4
    spacing_x: int = 0
    spacing_y: int = 0
    margin_left: int = 0
    margin_top: int = 0
    margin_right: int = 0
    margin_bottom: int = 0
    power_of_two: bool = False


@dataclass(frozen=True)
class SheetFrameInput:
    frame_id: str
    image: Image.Image


@dataclass(frozen=True)
class SheetFrameRect:
    frame_id: str
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class SheetLayoutInfo:
    layout: str
    columns: int
    rows: int
    cell_width: int
    cell_height: int
    base_width: int
    base_height: int
    width: int
    height: int
    power_of_two_applied: bool
    spacing_x: int
    spacing_y: int
    margin_left: int
    margin_top: int
    margin_right: int
    margin_bottom: int
    rects: tuple[SheetFrameRect, ...]

    @property
    def oversized(self) -> bool:
        return (
            self.width > WARN_SHEET_DIMENSION
            or self.height > WARN_SHEET_DIMENSION
        )


@dataclass(frozen=True)
class SheetBuildResult:
    image: Image.Image
    layout: SheetLayoutInfo


def next_power_of_two(value: int) -> int:
    if value < 1:
        raise SpriteSheetError("Power-of-two input must be positive.")
    return 1 if value == 1 else 1 << (value - 1).bit_length()


def _validate_spec(spec: SpriteSheetSpec) -> None:
    if spec.layout not in LAYOUTS:
        raise SpriteSheetError(f"Unknown sprite sheet layout: '{spec.layout}'.")
    if spec.max_columns < 1:
        raise SpriteSheetError("max_columns must be at least 1.")
    for name in (
        "spacing_x",
        "spacing_y",
        "margin_left",
        "margin_top",
        "margin_right",
        "margin_bottom",
    ):
        if getattr(spec, name) < 0:
            raise SpriteSheetError(f"{name} cannot be negative.")


def compute_sheet_layout(
    frames: Sequence[SheetFrameInput], spec: SpriteSheetSpec
) -> SheetLayoutInfo:
    _validate_spec(spec)
    if not frames:
        raise SpriteSheetError("At least one frame is required to build a sprite sheet.")
    sizes = []
    for frame in frames:
        image = frame.image
        if image.width < 1 or image.height < 1:
            raise SpriteSheetError(f"Frame '{frame.frame_id}' has no pixels.")
        sizes.append((frame.frame_id, image.width, image.height))

    count = len(sizes)
    if spec.layout == LAYOUT_HORIZONTAL:
        columns, rows = count, 1
    elif spec.layout == LAYOUT_VERTICAL:
        columns, rows = 1, count
    else:
        columns = min(count, spec.max_columns)
        rows = (count + columns - 1) // columns

    cell_w = max(width for _fid, width, _height in sizes)
    cell_h = max(height for _fid, _width, height in sizes)

    base_width = (
        spec.margin_left
        + columns * cell_w
        + max(0, columns - 1) * spec.spacing_x
        + spec.margin_right
    )
    base_height = (
        spec.margin_top
        + rows * cell_h
        + max(0, rows - 1) * spec.spacing_y
        + spec.margin_bottom
    )
    if spec.power_of_two:
        width = next_power_of_two(base_width)
        height = next_power_of_two(base_height)
    else:
        width, height = base_width, base_height
    if width > MAX_SHEET_DIMENSION or height > MAX_SHEET_DIMENSION:
        raise SpriteSheetError(
            f"Sprite sheet {width}×{height}px exceeds the safety limit of "
            f"{MAX_SHEET_DIMENSION}px per side."
        )
    if width * height > MAX_SHEET_PIXELS:
        raise SpriteSheetError(
            f"Sprite sheet {width}×{height}px is too large "
            f"({width * height:,} pixels > {MAX_SHEET_PIXELS:,}). "
            "Use a grid layout with fewer columns or smaller frames."
        )

    rects: list[SheetFrameRect] = []
    for index, (frame_id, frame_w, frame_h) in enumerate(sizes):
        if spec.layout == LAYOUT_HORIZONTAL:
            col, row = index, 0
        elif spec.layout == LAYOUT_VERTICAL:
            col, row = 0, index
        else:
            col, row = index % columns, index // columns
        x = spec.margin_left + col * (cell_w + spec.spacing_x)
        y = spec.margin_top + row * (cell_h + spec.spacing_y)
        rects.append(SheetFrameRect(frame_id=frame_id, x=x, y=y, w=frame_w, h=frame_h))

    return SheetLayoutInfo(
        layout=spec.layout,
        columns=columns,
        rows=rows,
        cell_width=cell_w,
        cell_height=cell_h,
        base_width=base_width,
        base_height=base_height,
        width=width,
        height=height,
        power_of_two_applied=spec.power_of_two and (width != base_width or height != base_height),
        spacing_x=spec.spacing_x,
        spacing_y=spec.spacing_y,
        margin_left=spec.margin_left,
        margin_top=spec.margin_top,
        margin_right=spec.margin_right,
        margin_bottom=spec.margin_bottom,
        rects=tuple(rects),
    )


def build_sprite_sheet(
    frames: Sequence[SheetFrameInput], spec: SpriteSheetSpec
) -> SheetBuildResult:
    """Compose frames onto a transparent sheet without resampling."""
    layout = compute_sheet_layout(frames, spec)
    sheet = Image.new("RGBA", (layout.width, layout.height), (0, 0, 0, 0))
    for frame, rect in zip(frames, layout.rects):
        rgba = frame.image if frame.image.mode == "RGBA" else frame.image.convert("RGBA")
        # A direct RGBA paste onto a transparent RGBA sheet preserves every
        # channel exactly (including semi-transparent pixels).
        sheet.paste(rgba, (rect.x, rect.y))
    return SheetBuildResult(image=sheet, layout=layout)


__all__ = [
    "LAYOUTS",
    "LAYOUT_GRID",
    "LAYOUT_HORIZONTAL",
    "LAYOUT_VERTICAL",
    "MAX_SHEET_DIMENSION",
    "MAX_SHEET_PIXELS",
    "WARN_SHEET_DIMENSION",
    "SheetBuildResult",
    "SheetFrameInput",
    "SheetFrameRect",
    "SheetLayoutInfo",
    "SpriteSheetSpec",
    "build_sprite_sheet",
    "compute_sheet_layout",
    "next_power_of_two",
]
