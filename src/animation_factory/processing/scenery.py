"""Background layers and props for a level, cut from drawings.

- :func:`far_layer` takes an opaque painting (sky and horizon), scales it to
  the screen height and blends its two ends so it repeats sideways.
- :func:`middle_layer` takes things standing on a flat backdrop (columns,
  trees), removes the backdrop, keeps the band they fill, and cuts both ends
  through an empty gap so it repeats without a join. With no gap the ends
  are blended instead.
- :func:`cut_props` finds separate objects on a flat backdrop, keeps each as
  its own transparent picture and scales them all by one factor, so the
  tallest fits the height asked for and the others keep their sizes.

Pure image work: no Flet, no core imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw

from .errors import FrameDetectionError
from .sheet_cutter import _pieces
from .tile_maker import _keyed, _premultiplied, _straight

MIN_LAYER_HEIGHT = 64
MAX_LAYER_HEIGHT = 2160
MAX_PROPS = 12

_END_BLEND = 0.12  # share of the width blended where a layer meets its own copy
_EMPTY_ALPHA = 16  # a column with no alpha above this is a gap
_GAP_REACH = 0.35  # how far in from each end a gap may be used for the cut
_SPECK_SHARE = 0.03  # pieces smaller than this share of the biggest are dropped
_PART_SHARE = 0.15  # pieces smaller than this share may belong to a nearby object
_PART_REACH = 0.04  # ...if they are this close (share of the drawing's width)


@dataclass
class Layer:
    image: Image.Image  # RGBA
    notes: list[str] = field(default_factory=list)

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size


@dataclass
class Prop:
    image: Image.Image  # RGBA, trimmed
    box: tuple[int, int, int, int]  # where it was in the drawing: x, y, w, h


@dataclass
class PropCut:
    props: list[Prop]
    backdrop: str | None
    notes: list[str] = field(default_factory=list)


def _check_height(height: int) -> None:
    if not MIN_LAYER_HEIGHT <= height <= MAX_LAYER_HEIGHT:
        raise FrameDetectionError(f"Layer height must be {MIN_LAYER_HEIGHT}–{MAX_LAYER_HEIGHT} px, not {height}.")


def _scale_to_height(image: Image.Image, height: int) -> Image.Image:
    width = max(1, round(image.width * height / image.height))
    return image.resize((width, height), Image.Resampling.LANCZOS)


def blend_ends(data: np.ndarray) -> np.ndarray:
    """Fold the right end over the left so the strip repeats sideways.

    ``data`` is premultiplied RGBA, H×W×4. The result is narrower by the
    blend width: its first columns fade from the old right end into the old
    left end, so its last column runs straight into its first.
    """
    width = data.shape[1]
    band = max(1, round(width * _END_BLEND))
    if width < 4 * band:
        raise FrameDetectionError("The layer is too narrow to repeat.")
    out = data[:, : width - band].copy()
    ramp = (np.arange(band, dtype=np.float32) + 0.5) / band
    ramp = (ramp * ramp * (3.0 - 2.0 * ramp)).reshape(1, band, 1)
    out[:, :band] = data[:, width - band :] * (1.0 - ramp) + data[:, :band] * ramp
    return out


def far_layer(image: Image.Image, height: int) -> Layer:
    """The far background: the whole painting, scaled to ``height`` and made to repeat."""
    _check_height(height)
    if image.width < 16 or image.height < 16:
        raise FrameDetectionError("The far background drawing is too small.")
    scaled = _scale_to_height(image.convert("RGBA"), height)
    opaque = Image.new("RGBA", scaled.size, (0, 0, 0, 255))
    opaque.alpha_composite(scaled)  # a far layer covers everything behind it
    layer = _straight(blend_ends(_premultiplied(opaque)))
    return Layer(layer, [f"Far layer {layer.width} × {layer.height} px, its ends blended so it repeats."])


def _runs(empty: np.ndarray) -> list[tuple[int, int]]:
    """Runs of True as (start, end) pairs, end excluded."""
    runs, start = [], None
    for index, value in enumerate(empty):
        if value and start is None:
            start = index
        elif not value and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(empty)))
    return runs


def middle_layer(image: Image.Image, height: int) -> Layer:
    """The middle background: things on a flat backdrop, cut to repeat sideways."""
    _check_height(height)
    keyed, mask, _backdrop = _keyed(image)
    rows = np.flatnonzero(mask.any(axis=1))
    if rows.size == 0:
        raise FrameDetectionError("The middle background drawing is empty: nothing was found on its backdrop.")
    top, bottom = int(rows[0]), int(rows[-1]) + 1
    if (bottom - top) < 0.15 * image.height:
        raise FrameDetectionError("The middle background drawing has almost nothing in it.")
    band = keyed.crop((0, top, keyed.width, bottom))
    layer = _scale_to_height(band, height)
    data = _premultiplied(layer)
    width = data.shape[1]
    empty = (data[..., 3] * 255).max(axis=0) <= _EMPTY_ALPHA
    runs = _runs(empty)
    reach = _GAP_REACH * width
    left = next((r for r in runs if r[0] <= reach), None)
    right = next((r for r in reversed(runs) if r[1] >= width - reach), None)
    if left is not None and right is not None and left != right:
        start = (left[0] + left[1]) // 2
        end = (right[0] + right[1]) // 2
        if end - start >= width // 2:
            cut = _straight(data[:, start:end])
            return Layer(cut, [f"Middle layer {cut.width} × {cut.height} px, cut through gaps so it repeats."])
    blended = _straight(blend_ends(data))
    return Layer(
        blended,
        [f"Middle layer {blended.width} × {blended.height} px. It had no gap near its ends, so they were blended."],
    )


def _ordered(pieces: list) -> list:
    """Left to right, a row at a time, the way the drawing was asked for."""
    if not pieces:
        return []
    typical = float(np.median([p.h for p in pieces]))
    rows: list[list] = []
    for piece in sorted(pieces, key=lambda p: p.y + p.h / 2):
        centre = piece.y + piece.h / 2
        if rows and abs(centre - np.mean([q.y + q.h / 2 for q in rows[-1]])) < typical / 2:
            rows[-1].append(piece)
        else:
            rows.append([piece])
    return [piece for row in rows for piece in sorted(row, key=lambda p: p.x)]


def cut_props(image: Image.Image, tallest: int) -> PropCut:
    """Separate objects on a flat backdrop, each trimmed; the tallest is ``tallest`` px high."""
    if not 8 <= tallest <= 2048:
        raise FrameDetectionError(f"Prop height must be 8–2048 px, not {tallest}.")
    keyed, mask, backdrop = _keyed(image)
    pieces, labels = _pieces(mask)
    if not pieces:
        raise FrameDetectionError("The props drawing is empty: nothing was found on its backdrop.")
    biggest = max(p.area for p in pieces)
    reach = _PART_REACH * image.width
    main = [p for p in pieces if p.area >= _PART_SHARE * biggest]
    for piece in sorted((p for p in pieces if p.area < _PART_SHARE * biggest), key=lambda p: -p.area):
        nearest = min(main, key=piece.gap)
        if piece.gap(nearest) <= reach:
            nearest.absorb(piece)  # a flame above a torch, a lid above a jar
        elif piece.area >= _SPECK_SHARE * biggest:
            main.append(piece)
    notes: list[str] = []
    if len(main) > MAX_PROPS:
        notes.append(f"Kept the {MAX_PROPS} biggest of {len(main)} objects.")
        main = sorted(main, key=lambda p: -p.area)[:MAX_PROPS]
    ordered = _ordered(main)
    scale = tallest / max(p.h for p in ordered)
    props: list[Prop] = []
    for piece in ordered:
        own = np.isin(labels[piece.y : piece.bottom, piece.x : piece.right], piece.labels)
        # Keep the soft edge around the object's own shape, not bits of a neighbour.
        grown = np.zeros_like(own)
        grown[1:-1, 1:-1] = own[:-2, 1:-1] | own[2:, 1:-1] | own[1:-1, :-2] | own[1:-1, 2:] | own[1:-1, 1:-1]
        grown |= own
        crop = np.asarray(keyed.crop((piece.x, piece.y, piece.right, piece.bottom))).copy()
        crop[..., 3] = np.where(grown, crop[..., 3], 0)
        crop[crop[..., 3] == 0, :3] = 0
        picture = Image.fromarray(crop, "RGBA")
        size = (max(1, round(piece.w * scale)), max(1, round(piece.h * scale)))
        props.append(Prop(picture.resize(size, Image.Resampling.LANCZOS), (piece.x, piece.y, piece.w, piece.h)))
    return PropCut(props, backdrop, notes)


def mark_props(image: Image.Image, cut: PropCut) -> Image.Image:
    """The drawing with a numbered box around each prop found."""
    marked = image.convert("RGB")
    draw = ImageDraw.Draw(marked)
    line = max(2, image.width // 300)
    for number, prop in enumerate(cut.props, start=1):
        x, y, w, h = prop.box
        draw.rectangle([x, y, x + w - 1, y + h - 1], outline=(255, 214, 10), width=line)
        draw.text((x + line + 2, y + line + 2), str(number), fill=(255, 214, 10))
    return marked


__all__ = [
    "Layer",
    "MAX_PROPS",
    "Prop",
    "PropCut",
    "blend_ends",
    "cut_props",
    "far_layer",
    "mark_props",
    "middle_layer",
]
