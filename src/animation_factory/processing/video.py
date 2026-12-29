"""Deterministic MP4/GIF encoding of ordered RGBA animation frames.

Pure frame compositing and encoding: callers supply the final canvas size and
the frames in output order. The module has no project, Flet, or UI imports and
is usable from tests and scripts headlessly.
"""

from __future__ import annotations

import io
import tempfile
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .errors import ProcessingCancelled, VideoExportError

ProgressCallback = Callable[[float], None]

VIDEO_FORMATS = ("mp4", "gif")
BACKGROUNDS = ("checker", "color")
CHECKER_DARK = (31, 27, 35, 255)
CHECKER_LIGHT = (44, 39, 49, 255)
MIN_SCALE = 1
MAX_SCALE = 8
# H.264 plays everywhere (browsers, chat apps, QuickTime); MPEG-4 Part 2
# ("mp4v") is the fallback for OpenCV builds without an H.264 encoder.
_MP4_FOURCCS = ("avc1", "mp4v")
# Palette budget for GIF frames; the last slot stays free so Pillow never has
# to drop a colour when it optimises the palette.
_GIF_COLORS = 255
_GIF_PALETTE_SAMPLE = 64


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Video export cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    cleaned = value.lstrip("#")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _background_canvas(
    size: tuple[int, int], background: str, background_color: str
) -> Image.Image:
    width, height = size
    if background == "color":
        return Image.new("RGB", (width, height), _hex_to_rgb(background_color))
    canvas = Image.new("RGB", (width, height), CHECKER_DARK[:3])
    draw = ImageDraw.Draw(canvas)
    cell = max(8, min(width, height) // 22)
    light = CHECKER_LIGHT[:3]
    for y in range(0, height, cell):
        for x in range(0, width, cell):
            if ((x // cell) + (y // cell)) % 2 == 0:
                draw.rectangle(
                    [x, y, min(x + cell, width) - 1, min(y + cell, height) - 1],
                    fill=light,
                )
    return canvas


def output_size(size: tuple[int, int], scale: int = 1, *, even: bool = False) -> tuple[int, int]:
    """Return the encoded canvas size for frames of ``size`` at ``scale``.

    ``even`` pads up to even dimensions, which yuv420p video requires; without
    it encoders silently crop the last pixel row/column of odd-sized frames.
    """
    width, height = size[0] * scale, size[1] * scale
    if even:
        width += width % 2
        height += height % 2
    return width, height


def gif_frame_durations(count: int, fps: int) -> list[int]:
    """Per-frame GIF durations (ms, multiples of 10) that keep exact timing.

    GIF stores delays in centiseconds, so ``1000 / fps`` is usually not
    representable (18 fps would need 55.6 ms). Rounding every frame the same
    way makes the whole animation run fast or slow (18 fps plays at 20 fps).
    Durations here follow the ideal cumulative timeline, alternating between
    the two nearest centisecond values so the total stays exact.
    """
    if count <= 0:
        return []
    if fps < 1:
        raise VideoExportError("Video FPS must be at least 1.")
    durations: list[int] = []
    previous = 0
    for index in range(1, count + 1):
        boundary = round(index * 100 / fps) * 10
        # Browsers clamp delays below 20 ms to 100 ms; never emit them.
        duration = max(20, boundary - previous)
        durations.append(duration)
        previous += duration
    return durations


def _flatten(
    image: Image.Image,
    background: Image.Image,
    size: tuple[int, int],
    scale: int = 1,
) -> Image.Image:
    rgba = image.convert("RGBA")
    if rgba.size != size:
        raise VideoExportError(
            f"Frame size {rgba.width}×{rgba.height} does not match the canvas "
            f"{size[0]}×{size[1]}."
        )
    if scale != 1:
        # Integer nearest-neighbour keeps pixel art crisp and every source
        # pixel the same size; smooth filters would blur sprite edges.
        rgba = rgba.resize(
            (rgba.width * scale, rgba.height * scale), Image.Resampling.NEAREST
        )
    canvas = background.copy()
    canvas.paste(rgba, (0, 0), rgba)
    return canvas


def _open_mp4_writer(path: Path, fps: int, size: tuple[int, int]) -> cv2.VideoWriter:
    for fourcc in _MP4_FOURCCS:
        writer = cv2.VideoWriter(
            str(path), cv2.VideoWriter_fourcc(*fourcc), float(fps), size
        )
        if writer.isOpened():
            return writer
        writer.release()
    raise VideoExportError("The MP4 video encoder could not be started.")


def _encode_mp4(
    frames: Sequence[Image.Image],
    *,
    fps: int,
    background: str,
    background_color: str,
    size: tuple[int, int],
    scale: int,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> bytes:
    canvas_size = output_size(size, scale, even=True)
    background_canvas = _background_canvas(canvas_size, background, background_color)
    total = len(frames)
    with tempfile.TemporaryDirectory(prefix="animation-factory-video-") as tmp:
        path = Path(tmp) / "animation.mp4"
        writer = _open_mp4_writer(path, fps, canvas_size)
        try:
            for index, frame in enumerate(frames):
                _check_cancel(cancel_event)
                flat = _flatten(frame, background_canvas, size, scale)
                bgr = cv2.cvtColor(np.asarray(flat, dtype=np.uint8), cv2.COLOR_RGB2BGR)
                writer.write(bgr)
                _report(progress, (index + 1) / total)
        finally:
            writer.release()
        _check_cancel(cancel_event)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise VideoExportError(f"Could not read the encoded MP4 video: {exc}") from exc
    if not data:
        raise VideoExportError("The MP4 encoder produced an empty video.")
    _report(progress, 1.0)
    return data


def _encode_gif(
    frames: Sequence[Image.Image],
    *,
    fps: int,
    background: str,
    background_color: str,
    size: tuple[int, int],
    scale: int,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> bytes:
    canvas_size = output_size(size, scale)
    background_canvas = _background_canvas(canvas_size, background, background_color)
    total = len(frames)
    # Flatten each distinct source frame once; repeats reuse the same image.
    flattened: dict[int, Image.Image] = {}
    order: list[int] = []
    for index, frame in enumerate(frames):
        _check_cancel(cancel_event)
        key = id(frame)
        if key not in flattened:
            flattened[key] = _flatten(frame, background_canvas, size, scale)
        order.append(key)
        _report(progress, 0.7 * (index + 1) / total)
    _check_cancel(cancel_event)
    palette = _shared_gif_palette(list(flattened.values()))
    quantized = {
        key: image.quantize(palette=palette, dither=Image.Dither.NONE)
        for key, image in flattened.items()
    }
    _check_cancel(cancel_event)
    images = [quantized[key] for key in order]
    _report(progress, 0.85)
    buffer = io.BytesIO()
    try:
        images[0].save(
            buffer,
            format="GIF",
            save_all=True,
            append_images=images[1:],
            duration=gif_frame_durations(len(images), fps),
            loop=0,
            optimize=False,
            disposal=2,
        )
    except (ValueError, OSError) as exc:
        raise VideoExportError(f"Could not encode the GIF: {exc}") from exc
    data = buffer.getvalue()
    if not data:
        raise VideoExportError("The GIF encoder produced an empty video.")
    _report(progress, 1.0)
    return data


def _shared_gif_palette(images: Sequence[Image.Image]) -> Image.Image:
    """Build one palette for every GIF frame.

    Quantizing frames independently gives each its own palette, so flat areas
    (backgrounds, skin, armour) shift colour from frame to frame and the GIF
    flickers. A palette sampled from all distinct frames keeps colours stable.
    """
    if len(images) > _GIF_PALETTE_SAMPLE:
        step = len(images) / _GIF_PALETTE_SAMPLE
        images = [images[int(i * step)] for i in range(_GIF_PALETTE_SAMPLE)]
    width = max(image.width for image in images)
    montage = Image.new("RGB", (width, sum(image.height for image in images)))
    top = 0
    for image in images:
        montage.paste(image, (0, top))
        top += image.height
    return montage.quantize(
        colors=_GIF_COLORS, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
    )


def encode_video(
    frames: Sequence[Image.Image],
    *,
    fmt: str = "mp4",
    fps: int = 12,
    background: str = "checker",
    background_color: str = "#221E26",
    scale: int = 1,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> bytes:
    """Encode already-ordered RGBA frames into MP4 or animated GIF bytes.

    ``scale`` enlarges every frame by a whole-number factor with
    nearest-neighbour sampling, so small sprites stay sharp in review videos.
    """
    if not frames:
        raise VideoExportError("No frames to encode for the video.")
    if fmt not in VIDEO_FORMATS:
        raise VideoExportError(f"Unsupported video format: {fmt!r}.")
    if background not in BACKGROUNDS:
        raise VideoExportError(f"Unsupported video background: {background!r}.")
    if fps < 1:
        raise VideoExportError("Video FPS must be at least 1.")
    if isinstance(scale, bool) or not isinstance(scale, int) or not (
        MIN_SCALE <= scale <= MAX_SCALE
    ):
        raise VideoExportError(
            f"Video scale must be a whole number from {MIN_SCALE} to {MAX_SCALE}."
        )
    size = frames[0].size
    _check_cancel(cancel_event)
    if fmt == "gif":
        return _encode_gif(
            frames,
            fps=fps,
            background=background,
            background_color=background_color,
            size=size,
            scale=scale,
            progress=progress,
            cancel_event=cancel_event,
        )
    return _encode_mp4(
        frames,
        fps=fps,
        background=background,
        background_color=background_color,
        size=size,
        scale=scale,
        progress=progress,
        cancel_event=cancel_event,
    )


__all__ = [
    "BACKGROUNDS",
    "CHECKER_DARK",
    "CHECKER_LIGHT",
    "MAX_SCALE",
    "MIN_SCALE",
    "VIDEO_FORMATS",
    "encode_video",
    "gif_frame_durations",
    "output_size",
]
