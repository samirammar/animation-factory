"""Frame boundary detection for sprite sheets.

Three independent strategies are provided so uneven AI-generated sheets are
never forced into a uniform grid assumption:

* uniform grid detection from foreground projection (with optional overrides),
* connected-component detection from the foreground mask (alpha or background),
* explicitly supplied manual regions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from .errors import FrameDetectionError

DEFAULT_ALPHA_THRESHOLD = 16
DEFAULT_BACKGROUND_TOLERANCE = 18


@dataclass(frozen=True)
class FrameRegion:
    """A rectangular frame area in source-image pixel coordinates."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.x < 0 or self.y < 0:
            raise ValueError("Frame region coordinates cannot be negative.")
        if self.width < 1 or self.height < 1:
            raise ValueError("Frame region width and height must be at least 1.")

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def as_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class GridSpec:
    """Uniform grid parameters used for extraction.

    Cells are laid out row by row starting at the top-left margin:
    ``x = margin_left + column * (cell_width + spacing_x)``.
    """

    columns: int
    rows: int
    cell_width: int
    cell_height: int
    spacing_x: int = 0
    spacing_y: int = 0
    margin_left: int = 0
    margin_top: int = 0
    margin_right: int = 0
    margin_bottom: int = 0

    def regions(self, image_width: int, image_height: int) -> list[FrameRegion]:
        if self.columns < 1 or self.rows < 1:
            raise FrameDetectionError("Grid columns and rows must both be at least 1.")
        if self.cell_width < 1 or self.cell_height < 1:
            raise FrameDetectionError("Grid cell width and height must both be at least 1.")
        if self.spacing_x < 0 or self.spacing_y < 0:
            raise FrameDetectionError("Grid spacing cannot be negative.")
        if min(self.margin_left, self.margin_top, self.margin_right, self.margin_bottom) < 0:
            raise FrameDetectionError("Grid margins cannot be negative.")

        needed_width = (
            self.margin_left
            + self.columns * self.cell_width
            + (self.columns - 1) * self.spacing_x
            + self.margin_right
        )
        needed_height = (
            self.margin_top
            + self.rows * self.cell_height
            + (self.rows - 1) * self.spacing_y
            + self.margin_bottom
        )
        if needed_width > image_width:
            raise FrameDetectionError(
                f"Grid does not fit horizontally: needs {needed_width}px but the image is "
                f"{image_width}px wide."
            )
        if needed_height > image_height:
            raise FrameDetectionError(
                f"Grid does not fit vertically: needs {needed_height}px but the image is "
                f"{image_height}px tall."
            )

        regions: list[FrameRegion] = []
        for row in range(self.rows):
            for column in range(self.columns):
                x = self.margin_left + column * (self.cell_width + self.spacing_x)
                y = self.margin_top + row * (self.cell_height + self.spacing_y)
                regions.append(FrameRegion(x, y, self.cell_width, self.cell_height))
        return regions


def foreground_mask(
    image: Image.Image,
    *,
    alpha_threshold: int = DEFAULT_ALPHA_THRESHOLD,
    bg_tolerance: int = DEFAULT_BACKGROUND_TOLERANCE,
) -> np.ndarray:
    """Boolean mask of pixels that belong to the artwork.

    Transparent images use the alpha channel. Fully opaque images (for example
    JPEG sheets) are compared with the median colour of the image border.
    """
    rgba = np.asarray(image.convert("RGBA"))
    alpha = rgba[..., 3]
    if (alpha < 255).any():
        return alpha > max(0, int(alpha_threshold))

    rgb16 = rgba[..., :3].astype(np.int16)
    border = np.concatenate(
        [rgb16[0, :, :], rgb16[-1, :, :], rgb16[:, 0, :], rgb16[:, -1, :]],
        axis=0,
    )
    background = np.median(border, axis=0)
    distance = np.max(np.abs(rgb16 - background), axis=2)
    return distance > max(0, int(bg_tolerance))


def _bands(occupied: np.ndarray) -> list[tuple[int, int]]:
    """Return ``(start, end_exclusive)`` runs of True values."""
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate(occupied.tolist()):
        if value and start is None:
            start = index
        elif not value and start is not None:
            bands.append((start, index))
            start = None
    if start is not None:
        bands.append((start, len(occupied)))
    return bands


def _axis_grid(
    bands: list[tuple[int, int]], length: int, axis_label: str
) -> tuple[int, int, int, int, int]:
    """Derive ``(count, cell_size, margin_start, margin_end, spacing)`` for one axis."""
    count = len(bands)
    if count == 1:
        return 1, length, 0, 0, 0

    centers = [(start + end) / 2.0 for start, end in bands]
    pitch = (centers[-1] - centers[0]) / (count - 1)
    cell = int(round(pitch))
    if cell < 1:
        cell = 1

    margin = int(round(centers[0] - cell / 2.0))
    margin = max(0, min(margin, length - count * cell)) if count * cell <= length else 0

    if count * cell > length:
        cell = length // count
        margin = 0
    if cell < 1:
        raise FrameDetectionError(
            f"Could not derive a valid {axis_label} grid from the content bands."
        )

    for index, (start, end) in enumerate(bands):
        cell_left = margin + index * cell
        if start < cell_left or end > cell_left + cell:
            raise FrameDetectionError(
                f"Sheet content does not fit a uniform {count}-{axis_label} grid. "
                "Use manual grid overrides, connected components, or manual regions."
            )

    margin_end = length - (margin + count * cell)
    return count, cell, margin, max(0, margin_end), 0


def detect_grid(
    image: Image.Image,
    *,
    alpha_threshold: int = DEFAULT_ALPHA_THRESHOLD,
    bg_tolerance: int = DEFAULT_BACKGROUND_TOLERANCE,
) -> GridSpec:
    """Automatically detect a uniform grid from content projection bands."""
    if image.width < 1 or image.height < 1:
        raise FrameDetectionError("Cannot detect a grid in an empty image.")
    mask = foreground_mask(image, alpha_threshold=alpha_threshold, bg_tolerance=bg_tolerance)
    if not mask.any():
        raise FrameDetectionError("No visible content found to detect a frame grid.")

    column_bands = _bands(mask.any(axis=0))
    row_bands = _bands(mask.any(axis=1))

    columns, cell_width, margin_left, margin_right, spacing_x = _axis_grid(
        column_bands, image.width, "column"
    )
    rows, cell_height, margin_top, margin_bottom, spacing_y = _axis_grid(
        row_bands, image.height, "row"
    )
    spec = GridSpec(
        columns=columns,
        rows=rows,
        cell_width=cell_width,
        cell_height=cell_height,
        spacing_x=spacing_x,
        spacing_y=spacing_y,
        margin_left=margin_left,
        margin_top=margin_top,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
    )
    spec.regions(image.width, image.height)  # final bounds check
    return spec


# --------------------------------------------------------------- components


def _boxes_close(a: FrameRegion, b: FrameRegion, gap: int) -> bool:
    dx = max(0, max(a.x - b.right, b.x - a.right))
    dy = max(0, max(a.y - b.bottom, b.y - a.bottom))
    return dx <= gap and dy <= gap


def _merge_boxes(boxes: list[FrameRegion], gap: int) -> list[FrameRegion]:
    if len(boxes) <= 1 or gap < 0:
        return list(boxes)
    parents = list(range(len(boxes)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parents[root_right] = root_left

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if _boxes_close(boxes[i], boxes[j], gap):
                union(i, j)

    groups: dict[int, list[FrameRegion]] = {}
    for index, box in enumerate(boxes):
        groups.setdefault(find(index), []).append(box)

    merged: list[FrameRegion] = []
    for group in groups.values():
        x = min(box.x for box in group)
        y = min(box.y for box in group)
        right = max(box.right for box in group)
        bottom = max(box.bottom for box in group)
        merged.append(FrameRegion(x, y, right - x, bottom - y))
    return merged


def _reading_order(boxes: list[FrameRegion]) -> list[FrameRegion]:
    """Order boxes row by row (top to bottom), left to right within a row."""
    ordered = sorted(boxes, key=lambda box: (box.y + box.height / 2.0, box.x))
    rows: list[list[FrameRegion]] = []
    row_tops: list[float] = []
    row_bottoms: list[float] = []

    for box in ordered:
        placed = False
        for index in range(len(rows) - 1, -1, -1):
            top, bottom = row_tops[index], row_bottoms[index]
            overlap = min(bottom, box.bottom) - max(top, box.y)
            smaller_height = min(bottom - top, box.height)
            if smaller_height > 0 and overlap >= 0.5 * smaller_height:
                rows[index].append(box)
                row_tops[index] = min(top, box.y)
                row_bottoms[index] = max(bottom, box.bottom)
                placed = True
                break
        if not placed:
            rows.append([box])
            row_tops.append(box.y)
            row_bottoms.append(box.bottom)

    result: list[FrameRegion] = []
    for index in sorted(range(len(rows)), key=lambda i: row_tops[i]):
        result.extend(sorted(rows[index], key=lambda box: box.x))
    return result


def detect_components(
    image: Image.Image,
    *,
    alpha_threshold: int = DEFAULT_ALPHA_THRESHOLD,
    bg_tolerance: int = DEFAULT_BACKGROUND_TOLERANCE,
    min_area: int = 4,
    merge_gap: int = 2,
) -> list[FrameRegion]:
    """Detect frame regions from connected foreground components."""
    if min_area < 1:
        raise FrameDetectionError("Minimum area must be at least 1 pixel.")
    if merge_gap < 0:
        raise FrameDetectionError("Merge gap cannot be negative.")

    mask = foreground_mask(image, alpha_threshold=alpha_threshold, bg_tolerance=bg_tolerance)
    if not mask.any():
        raise FrameDetectionError("No visible content found to detect frames.")

    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), connectivity=8
    )
    boxes: list[FrameRegion] = []
    for label in range(1, count):
        x, y, width, height, area = (int(value) for value in stats[label])
        if area >= min_area and width > 0 and height > 0:
            boxes.append(FrameRegion(x, y, width, height))

    if not boxes:
        raise FrameDetectionError(
            "No connected regions were found. Lower the minimum area or adjust the thresholds."
        )
    merged = _merge_boxes(boxes, merge_gap)
    return _reading_order(merged)


# ------------------------------------------------------------- manual input


def parse_manual_regions(
    text: str, image_width: int, image_height: int
) -> list[FrameRegion]:
    """Parse manual regions written as ``x, y, width, height`` lines.

    Blank lines and ``#`` comments are ignored. Region order is preserved.
    """
    regions: list[FrameRegion] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [part for part in re.split(r"[,\s]+", line) if part]
        if len(parts) != 4:
            raise FrameDetectionError(
                f"Line {line_number}: expected 'x, y, width, height' (four numbers)."
            )
        try:
            x, y, width, height = (int(part) for part in parts)
        except ValueError:
            raise FrameDetectionError(
                f"Line {line_number}: coordinates and sizes must be whole numbers."
            ) from None
        if x < 0 or y < 0 or width < 1 or height < 1:
            raise FrameDetectionError(
                f"Line {line_number}: x/y must be 0 or greater and width/height must be at least 1."
            )
        if x + width > image_width or y + height > image_height:
            raise FrameDetectionError(
                f"Line {line_number}: region ({x}, {y}, {width}, {height}) exceeds image "
                f"bounds {image_width}×{image_height}."
            )
        regions.append(FrameRegion(x, y, width, height))

    if not regions:
        raise FrameDetectionError("Enter at least one region like '0, 0, 64, 64'.")
    return regions
