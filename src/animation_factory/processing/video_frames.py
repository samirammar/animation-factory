"""Cut sprite frames out of a generated video.

A video model moves a character far more naturally than a series of
separately drawn images, but its output is one long shot. This module turns
that shot into frames:

1. ``read_video`` decodes it (capped frame rate and length),
2. ``detect_screen_color`` finds the flat screen colour it was drawn on,
3. ``frame_features`` keys every frame and lines the character up by its
   feet, so travel across the shot and camera drift do not matter,
4. ``find_cycle`` finds the repeating stretch (one stride of a run) by
   comparing each frame with the frames that follow it, colours included,
   so the near and far leg are told apart,
5. ``pick_frames`` spreads the wanted number of frames evenly over it.

``make_start_frame`` prepares the image a video model starts from: the
character on the screen colour with room around it, in the video's shape.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .background import (
    SCREEN_COLORS,
    _screen_alpha,
    parse_hex_color,
    remove_background_color,
    sample_border_color,
)
from .errors import VideoFramesError

FEATURE_SIZE = 64
_ANALYSIS_WIDTH = 320


@dataclass(frozen=True)
class VideoFrames:
    frames: list[np.ndarray]  # RGB uint8, full size
    fps: float
    source_fps: float
    source_count: int


@dataclass(frozen=True)
class Cycle:
    """A repeating stretch: frames ``start`` .. ``start + period - 1``."""

    start: int
    period: int
    mismatch: float  # 0 = the stretch ends exactly where it starts
    fps: float
    typical: float = 0.0  # how different two frames of the shot usually are

    @property
    def seconds(self) -> float:
        return self.period / self.fps

    @property
    def match_percent(self) -> int:
        """How closely the loop closes, compared with ordinary frame-to-frame change."""
        if self.typical <= 0:
            return 100 if self.mismatch == 0 else 0
        return max(0, min(100, round((1.0 - self.mismatch / self.typical) * 100)))


def read_video(path: str | Path, *, max_fps: float = 30.0, max_seconds: float = 20.0) -> VideoFrames:
    """Decode ``path`` into RGB frames, keeping at most ``max_fps`` per second."""
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise VideoFramesError(f"Could not open the video {Path(path).name}.")
    try:
        source_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(source_fps) or source_fps <= 0:
            source_fps = 24.0
        step = max(1, round(source_fps / max_fps)) if source_fps > max_fps else 1
        limit = int(max_seconds * source_fps)
        frames: list[np.ndarray] = []
        index = 0
        while index < limit:
            ok, bgr = capture.read()
            if not ok:
                break
            if index % step == 0:
                frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            index += 1
    finally:
        capture.release()
    if len(frames) < 4:
        raise VideoFramesError(f"The video {Path(path).name} has too few frames to use.")
    return VideoFrames(frames, source_fps / step, source_fps, index)


def _border(rgb: np.ndarray) -> np.ndarray:
    return np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]], axis=0)


def detect_screen_color(frames: Sequence[np.ndarray]) -> str | None:
    """The screen colour the shot was drawn on, or ``None`` for another backdrop."""
    if not frames:
        return None
    picks = [frames[i] for i in np.linspace(0, len(frames) - 1, min(8, len(frames))).astype(int)]
    border = np.concatenate([_border(f) for f in picks], axis=0)[None, ...]
    best, best_strength = None, 0.0
    for color in SCREEN_COLORS:
        _, strength, _ = _screen_alpha(border, color)
        median = float(np.median(strength))
        if median > best_strength:
            best, best_strength = color, median
    return best if best_strength >= 60 else None


def _small(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    if w <= _ANALYSIS_WIDTH:
        return rgb
    scale = _ANALYSIS_WIDTH / w
    return cv2.resize(rgb, (_ANALYSIS_WIDTH, max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def key_frame(rgb: np.ndarray, color: str | None) -> np.ndarray:
    """Return an RGBA frame with the backdrop made transparent (for analysis)."""
    if color is not None:
        alpha, _, _ = _screen_alpha(rgb, color)
    else:
        image = Image.fromarray(rgb, "RGB").convert("RGBA")
        keyed = remove_background_color(image, sample_border_color(image), tolerance=12)
        alpha = np.asarray(keyed)[..., 3]
    alpha = alpha.copy()
    # Keep only the largest blob: the character, not noise or a stray prop.
    count, labels, stats, _ = cv2.connectedComponentsWithStats((alpha > 127).astype(np.uint8), connectivity=8)
    if count > 2:
        biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        x, y, w, h = (int(v) for v in stats[biggest, :4])
        pad = max(4, h // 10)
        keep = np.zeros_like(alpha, dtype=bool)
        keep[max(0, y - pad): y + h + pad, max(0, x - pad): x + w + pad] = True
        alpha[~keep] = 0
    return np.dstack([rgb, alpha])


def frame_features(frames: Sequence[np.ndarray], color: str | None) -> tuple[np.ndarray, list[tuple[int, int, int, int] | None]]:
    """Small, feet-aligned RGBA copies of every frame plus each character box.

    All frames share one scale, so a character that crouches is smaller in
    its feature, as it should be.
    """
    keyed = [key_frame(_small(f), color) for f in frames]
    boxes: list[tuple[int, int, int, int] | None] = []
    for rgba in keyed:
        ys, xs = np.nonzero(rgba[..., 3] > 127)
        boxes.append(None if len(xs) == 0 else (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
    sizes = [max(b[2] - b[0], b[3] - b[1]) for b in boxes if b]
    if not sizes:
        raise VideoFramesError("No character was found in the video.")
    scale = (FEATURE_SIZE * 0.9) / max(sizes)
    features = np.zeros((len(frames), FEATURE_SIZE, FEATURE_SIZE, 4), dtype=np.float32)
    for i, (rgba, box) in enumerate(zip(keyed, boxes)):
        if box is None:
            continue
        crop = rgba[box[1]: box[3], box[0]: box[2]]
        w = max(1, round(crop.shape[1] * scale))
        h = max(1, round(crop.shape[0] * scale))
        small = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        x0 = (FEATURE_SIZE - w) // 2
        y0 = FEATURE_SIZE - h - 1
        canvas = features[i]
        xa, ya = max(0, x0), max(0, y0)
        xb, yb = min(FEATURE_SIZE, x0 + w), min(FEATURE_SIZE, y0 + h)
        canvas[ya:yb, xa:xb] = small[ya - y0: yb - y0, xa - x0: xb - x0]
    # Colour counts only where the character is.
    features[..., :3] *= features[..., 3:4]
    return features, boxes


def distance_matrix(features: np.ndarray) -> np.ndarray:
    """Mean absolute difference between every pair of frame features (0..1)."""
    flat = features.reshape(len(features), -1)
    n = len(flat)
    out = np.zeros((n, n), dtype=np.float32)
    for i in range(n):
        out[i] = np.abs(flat - flat[i]).mean(axis=1)
    return out


def moving_range(distances: np.ndarray, *, still: float = 0.004) -> tuple[int, int]:
    """First and last frame of the stretch where the character actually moves.

    Video models often hold the start image for a moment and may freeze at
    the end; those frames would make the cycle stutter.
    """
    n = len(distances)
    steps = np.array([distances[i, i + 1] for i in range(n - 1)]) if n > 1 else np.zeros(0)
    moving = np.nonzero(steps > still)[0]
    if len(moving) == 0:
        return 0, n - 1
    return int(moving[0]), int(moving[-1]) + 1


def find_cycle(
    distances: np.ndarray,
    fps: float,
    *,
    min_seconds: float = 0.25,
    max_seconds: float = 2.0,
    max_mismatch: float = 0.35,
) -> Cycle | None:
    """Find the repeating stretch that loops best.

    For every candidate length the frames are compared with the frames that
    length later; the shortest length that loops about as well as the best
    one wins, so two strides are not taken for one. Returns ``None`` when
    nothing repeats: the shot is too short, or the movement does not loop.
    """
    first, last = moving_range(distances)
    span = last - first
    low = max(3, round(min_seconds * fps))
    high = min(round(max_seconds * fps), span - 1)
    if high < low:
        return None
    scores: dict[int, float] = {}
    for period in range(low, high + 1):
        pairs = [distances[t, t + period] for t in range(first, last - period + 1)]
        if len(pairs) >= 2:
            # A loop must close where it starts, and the frames in between must
            # repeat too: average over every frame of the stretch.
            scores[period] = float(np.mean(pairs))
    if not scores:
        return None
    best = min(scores.values())
    # A real repeat brings the frames back far closer than frames usually are
    # to each other; otherwise the shot never repeats (too short, or no loop).
    stretch = distances[first: last + 1, first: last + 1]
    typical = float(stretch[np.triu_indices(len(stretch), k=1)].mean()) if len(stretch) > 1 else 0.0
    if typical <= 0 or best > max_mismatch * typical:
        return None
    # Local minima close to the best; the shortest of those is the cycle.
    periods = sorted(scores)
    minima = [
        p for i, p in enumerate(periods)
        if (i == 0 or scores[p] <= scores[periods[i - 1]])
        and (i == len(periods) - 1 or scores[p] <= scores[periods[i + 1]])
    ]
    tolerance = best * 1.12 + 0.002
    period = min((p for p in minima if scores[p] <= tolerance), default=min(scores, key=scores.get))
    # Start where this cycle closes most cleanly.
    starts = range(first, last - period + 1)
    start = min(starts, key=lambda t: distances[t, t + period])
    return Cycle(
        start=start, period=period, mismatch=float(distances[start, start + period]), fps=fps, typical=typical
    )


def pick_frames(start: int, length: int, count: int) -> list[int]:
    """``count`` frame indexes spread evenly over ``length`` frames from ``start``.

    For a loop pass the cycle period as ``length``: the frame one period on
    would equal the first and is left out.
    """
    if count < 1:
        raise VideoFramesError("Ask for at least one frame.")
    if length < 1:
        raise VideoFramesError("The video stretch is empty.")
    count = min(count, length)
    return [start + int(math.floor(k * length / count + 1e-9)) for k in range(count)]


def make_start_frame(
    reference: Image.Image,
    color: str,
    *,
    size: tuple[int, int] = (1280, 720),
    height_share: float = 0.6,
) -> Image.Image:
    """The character standing on ``color``, centred, with room to move.

    ``reference`` may be transparent or sit on a plain backdrop, which is
    keyed out first. The result has the video's shape, so the model does not
    crop or pad it on its own.
    """
    rgba = reference.convert("RGBA")
    if rgba.getchannel("A").getextrema()[0] == 255:
        array = np.asarray(rgba)[..., :3]
        screen = detect_screen_color([array])
        rgba = Image.fromarray(key_frame(array, screen), "RGBA") if screen else remove_background_color(
            rgba, sample_border_color(rgba), tolerance=12
        )
    box = rgba.getchannel("A").point(lambda a: 255 if a > 127 else 0).getbbox()
    if box is None:
        raise VideoFramesError("The reference image is empty.")
    figure = rgba.crop(box)
    width, height = size
    scale = min(height * height_share / figure.height, width * 0.5 / figure.width)
    figure = figure.resize((max(1, round(figure.width * scale)), max(1, round(figure.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", size, (*parse_hex_color(color), 255))
    x = (width - figure.width) // 2
    y = round(height * 0.82) - figure.height
    # Flatten the edges onto the screen colour so no other colour rings them.
    canvas.alpha_composite(figure, (x, max(0, y)))
    return canvas.convert("RGB")
