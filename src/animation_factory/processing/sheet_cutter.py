"""Cut an AI-drawn sprite sheet into its frames.

An image model asked for "8 poses in a 4 by 2 grid" rarely draws a neat
grid: figures drift, rows bend, a sword or a dust cloud floats loose and two
figures sometimes touch. The cutter therefore works from the drawing, not
from a grid:

1. find the backdrop (a screen colour, another flat colour, or transparency)
   and the figures on it;
2. **figures**: every separate shape the size of a figure is one frame; loose
   bits (a weapon, dust, speed lines) are joined to the figure next to them,
   far-away specks are dropped;
3. **gaps**: when figures touch, each row is split at the emptiest columns
   near where the layout says the cuts should be. A cut that would go through
   the middle of a body means the sheet has fewer poses than asked for, and
   the cut is refused instead of guessed.

Frames come out on the sheet's own backdrop (or transparent), cropped to the
figure, so the normal processing stages key, scale and align them like any
other frames.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .background import (
    SCREEN_COLORS,
    _screen_alpha,
    parse_hex_color,
    remove_background_color,
    sample_border_color,
)
from .errors import FrameDetectionError
from .frame_detector import FrameRegion, _reading_order
from .video_frames import detect_screen_color

SHEET_IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
MIN_SHEET_FRAMES = 2
MAX_SHEET_FRAMES = 16
MAX_COLUMNS = 5

# A shape is a figure when it has at least this share of an average frame's ink.
_FIGURE_SHARE = 0.2
# Loose bits further than this (in figure heights) from every figure are specks.
_ATTACH_REACH = 0.35
# A gap cut may cross at most this share of a figure's thickest column.
_GAP_DENSITY = 0.3


def sheet_layout(count: int) -> tuple[int, int]:
    """Columns and rows to ask for: no empty cells if possible, at most 5 wide, near square."""
    if not MIN_SHEET_FRAMES <= count <= MAX_SHEET_FRAMES:
        raise FrameDetectionError(
            f"A sprite sheet holds {MIN_SHEET_FRAMES} to {MAX_SHEET_FRAMES} frames, not {count}."
        )
    best: tuple[tuple[bool, int, int], tuple[int, int]] | None = None
    for rows in range(1, count + 1):
        columns = math.ceil(count / rows)
        if columns < rows:
            break
        key = (columns > MAX_COLUMNS, columns * rows - count, columns - rows)
        if best is None or key < best[0]:
            best = (key, (columns, rows))
    assert best is not None
    return best[1]


@dataclass
class SheetCut:
    """The frames found in one sheet, in reading order."""

    frames: list[Image.Image]
    regions: list[FrameRegion]
    method: str  # "figures" or "gaps"
    # The backdrop colour the frames sit on; None when the sheet is transparent.
    backdrop: str | None
    screen: bool  # the backdrop is one of the screen colours
    joined: int = 0  # loose bits joined to a figure
    dropped: int = 0  # specks too far from every figure
    notes: list[str] = field(default_factory=list)

    def describe(self) -> str:
        how = (
            "each pose stood apart"
            if self.method == "figures"
            else "some poses touched, so they were split at the gaps between them"
        )
        text = f"Cut {len(self.frames)} frames from the sheet: {how}."
        if self.joined:
            text += f" {self.joined} loose {'bit was' if self.joined == 1 else 'bits were'} joined to a pose."
        if self.dropped:
            text += f" {self.dropped} {'speck was' if self.dropped == 1 else 'specks were'} left out."
        return text


# ------------------------------------------------------------- backdrop


@dataclass
class _Ink:
    mask: np.ndarray  # bool, True on the drawing
    pixels: np.ndarray  # HxWx3 (opaque) or HxWx4 (transparent)
    backdrop: str | None
    screen: bool


def _find_ink(image: Image.Image) -> _Ink:
    rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8)
    alpha = rgba[..., 3]
    if (alpha < 128).mean() > 0.05:
        return _Ink(alpha > 127, rgba, None, False)
    rgb = np.ascontiguousarray(rgba[..., :3])
    screen = detect_screen_color([rgb])
    if screen is not None:
        key, _, _ = _screen_alpha(rgb, screen)
        mask = key > 127
        backdrop = screen
    else:
        opaque = Image.fromarray(rgb, "RGB").convert("RGBA")
        backdrop = sample_border_color(opaque)
        keyed = remove_background_color(opaque, backdrop, tolerance=24)
        mask = np.asarray(keyed)[..., 3] > 127
    # Drop single-pixel noise (JPEG grain, dithering) before looking for shapes.
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    return _Ink(mask, rgb, backdrop, screen is not None)


# -------------------------------------------------------------- figures


@dataclass
class _Piece:
    x: int
    y: int
    w: int
    h: int
    area: int
    labels: list[int]

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def gap(self, other: _Piece) -> float:
        dx = max(0, max(self.x - other.right, other.x - self.right))
        dy = max(0, max(self.y - other.bottom, other.y - self.bottom))
        return math.hypot(dx, dy)

    def absorb(self, other: _Piece) -> None:
        right, bottom = max(self.right, other.right), max(self.bottom, other.bottom)
        self.x, self.y = min(self.x, other.x), min(self.y, other.y)
        self.w, self.h = right - self.x, bottom - self.y
        self.area += other.area
        self.labels += other.labels

    def region(self) -> FrameRegion:
        return FrameRegion(self.x, self.y, self.w, self.h)


def _pieces(mask: np.ndarray) -> tuple[list[_Piece], np.ndarray]:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    min_area = max(12, int(mask.size * 0.00003))
    pieces = [
        _Piece(*(int(v) for v in stats[label, :5]), labels=[label])
        for label in range(1, count)
        if stats[label, cv2.CC_STAT_AREA] >= min_area
    ]
    return pieces, labels


def _by_figures(mask: np.ndarray, expected: int) -> tuple[list[_Piece], np.ndarray, int, int] | None:
    pieces, labels = _pieces(mask)
    if not pieces:
        raise FrameDetectionError("The sheet is empty: no drawing was found on its backdrop.")
    total = sum(p.area for p in pieces)
    figures = [p for p in pieces if p.area >= _FIGURE_SHARE * total / expected]
    bits = [p for p in pieces if p.area < _FIGURE_SHARE * total / expected]
    if len(figures) < expected:
        return None
    # Too many figure-sized shapes: a big prop or a split figure. Join the
    # smallest to its nearest neighbour until the count is right.
    while len(figures) > expected:
        figures.sort(key=lambda p: p.area)
        small = figures.pop(0)
        nearest = min(figures, key=small.gap)
        nearest.absorb(small)
    # Two touching poses look like one wide shape while a loose prop makes up
    # the count; such a set is not trusted.
    widths = sorted(p.w for p in figures)
    heights = sorted(p.h for p in figures)
    median_w, median_h = widths[len(widths) // 2], heights[len(heights) // 2]
    if any(p.w > 1.9 * median_w or p.h > 1.9 * median_h for p in figures):
        return None
    reach = _ATTACH_REACH * median_h
    joined = dropped = 0
    for bit in sorted(bits, key=lambda p: -p.area):
        nearest = min(figures, key=bit.gap)
        if bit.gap(nearest) <= reach:
            nearest.absorb(bit)
            joined += 1
        else:
            dropped += 1
    return figures, labels, joined, dropped


# ----------------------------------------------------------------- gaps


def _smooth(values: np.ndarray, size: int) -> np.ndarray:
    size = max(1, size | 1)
    return np.convolve(values, np.ones(size) / size, mode="same")


def _split(profile: np.ndarray, start: int, end: int, parts: int, what: str) -> list[int]:
    """Cut positions between ``start`` and ``end`` at the emptiest places near even spacing."""
    if parts <= 1:
        return [start, end]
    cell = (end - start) / parts
    smooth = _smooth(profile.astype(float), max(3, int(cell * 0.05)))
    peak = float(smooth[start:end].max()) or 1.0
    cuts = [start]
    for k in range(1, parts):
        aim = start + k * cell
        low, high = int(aim - 0.3 * cell), int(aim + 0.3 * cell) + 1
        low, high = max(cuts[-1] + 1, low), min(end - 1, high)
        if high <= low:
            raise FrameDetectionError(f"The sheet's {what} are too close together to cut apart.")
        window = smooth[low:high]
        cut = low + int(np.argmin(window))
        if smooth[cut] > _GAP_DENSITY * peak:
            raise FrameDetectionError(
                f"Found fewer poses than asked for: one {what[:-1]} has no gap where a cut should go."
            )
        cuts.append(cut)
    cuts.append(end)
    return cuts


def _rows(mask: np.ndarray, rows: int) -> list[tuple[int, int]]:
    ys = np.flatnonzero(mask.any(axis=1))
    top, bottom = int(ys[0]), int(ys[-1]) + 1
    occupied = mask.any(axis=1)
    bands: list[tuple[int, int]] = []
    start = None
    for y in range(top, bottom + 1):
        filled = y < bottom and occupied[y]
        if filled and start is None:
            start = y
        elif not filled and start is not None:
            bands.append((start, y))
            start = None
    # Ignore thin slivers (a stray dot above a row).
    tall = max(b - a for a, b in bands)
    bands = [(a, b) for a, b in bands if b - a >= 0.2 * tall]
    if len(bands) == rows:
        return bands
    cuts = _split(mask.sum(axis=1), top, bottom, rows, "rows")
    return list(zip(cuts[:-1], cuts[1:]))


def _by_gaps(mask: np.ndarray, expected: int, columns: int, rows: int) -> list[FrameRegion]:
    regions: list[FrameRegion] = []
    bands = _rows(mask, rows)
    for row, (y0, y1) in enumerate(bands):
        count = columns if row < rows - 1 else expected - columns * (rows - 1)
        band = mask[y0:y1]
        xs = np.flatnonzero(band.any(axis=0))
        if xs.size == 0:
            raise FrameDetectionError(f"Row {row + 1} of the sheet is empty.")
        cuts = _split(band.sum(axis=0), int(xs[0]), int(xs[-1]) + 1, count, "columns")
        for x0, x1 in zip(cuts[:-1], cuts[1:]):
            cell = band[:, x0:x1]
            ys_c, xs_c = np.nonzero(cell)
            if ys_c.size == 0:
                raise FrameDetectionError(f"A pose in row {row + 1} is empty.")
            regions.append(
                FrameRegion(
                    x0 + int(xs_c.min()),
                    y0 + int(ys_c.min()),
                    int(xs_c.max() - xs_c.min()) + 1,
                    int(ys_c.max() - ys_c.min()) + 1,
                )
            )
    return regions


# ---------------------------------------------------------------- output


def _crop(ink: _Ink, keep: np.ndarray, region: FrameRegion) -> Image.Image:
    """The figure on the sheet's backdrop, with only its own pixels kept."""
    height, width = keep.shape
    pad = max(3, round(0.05 * max(region.width, region.height)))
    x0, y0 = max(0, region.x - pad), max(0, region.y - pad)
    x1, y1 = min(width, region.right + pad), min(height, region.bottom + pad)
    # Grow the kept area a little so anti-aliased edges stay with the figure.
    grown = cv2.dilate(keep[y0:y1, x0:x1].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    pixels = ink.pixels[y0:y1, x0:x1].copy()
    if ink.backdrop is None:
        pixels[~grown, 3] = 0
        return Image.fromarray(pixels, "RGBA")
    pixels[~grown] = parse_hex_color(ink.backdrop)
    return Image.fromarray(pixels, "RGB")


def cut_sheet(image: Image.Image, expected: int, *, columns: int | None = None, rows: int | None = None) -> SheetCut:
    """Find ``expected`` poses on ``image``; raises :class:`FrameDetectionError` if they are not there."""
    if not MIN_SHEET_FRAMES <= expected <= MAX_SHEET_FRAMES:
        raise FrameDetectionError(
            f"A sprite sheet holds {MIN_SHEET_FRAMES} to {MAX_SHEET_FRAMES} frames, not {expected}."
        )
    if columns is None or rows is None:
        columns, rows = sheet_layout(expected)
    ink = _find_ink(image)
    if not ink.mask.any():
        raise FrameDetectionError("The sheet is empty: no drawing was found on its backdrop.")
    found = _by_figures(ink.mask, expected)
    if found is not None:
        figures, labels, joined, dropped = found
        order = _reading_order([f.region() for f in figures])
        figures = sorted(figures, key=lambda f: order.index(f.region()))
        frames = [_crop(ink, np.isin(labels, f.labels), f.region()) for f in figures]
        regions = [f.region() for f in figures]
        return SheetCut(frames, regions, "figures", ink.backdrop, ink.screen, joined, dropped)
    try:
        regions = _by_gaps(ink.mask, expected, columns, rows)
    except FrameDetectionError as exc:
        seen = _count(ink.mask)
        if seen and seen != expected:
            raise FrameDetectionError(
                f"The sheet shows {seen} poses, but {expected} were asked for."
            ) from exc
        raise
    frames = []
    for region in regions:
        keep = np.zeros_like(ink.mask)
        keep[region.y : region.bottom, region.x : region.right] = ink.mask[
            region.y : region.bottom, region.x : region.right
        ]
        frames.append(_crop(ink, keep, region))
    return SheetCut(frames, regions, "gaps", ink.backdrop, ink.screen)


def _count(mask: np.ndarray) -> int:
    pieces, _ = _pieces(mask)
    if not pieces:
        return 0
    biggest = max(p.area for p in pieces)
    return sum(1 for p in pieces if p.area >= 0.25 * biggest)


def count_poses(image: Image.Image) -> int:
    """How many separate figure-sized shapes the sheet has (for error messages)."""
    return _count(_find_ink(image).mask)


def mark_sheet(image: Image.Image, regions: list[FrameRegion]) -> Image.Image:
    """A copy of the sheet with every cut boxed and numbered in reading order."""
    marked = image.convert("RGB")
    draw = ImageDraw.Draw(marked)
    size = max(14, round(min(marked.size) / 28))
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    line = max(2, round(min(marked.size) / 300))
    for number, region in enumerate(regions, start=1):
        box = (region.x, region.y, region.right - 1, region.bottom - 1)
        draw.rectangle(box, outline=(20, 20, 24), width=line + 2)
        draw.rectangle(box, outline=(255, 255, 255), width=line)
        label = str(number)
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
        tag = (region.x, region.y, region.x + right - left + 10, region.y + bottom - top + 8)
        draw.rectangle(tag, fill=(20, 20, 24))
        draw.text((region.x + 5 - left, region.y + 4 - top), label, fill=(255, 255, 255), font=font)
    return marked


__all__ = [
    "MAX_SHEET_FRAMES",
    "MIN_SHEET_FRAMES",
    "SCREEN_COLORS",
    "SHEET_IMAGE_TYPES",
    "SheetCut",
    "count_poses",
    "cut_sheet",
    "mark_sheet",
    "sheet_layout",
]
