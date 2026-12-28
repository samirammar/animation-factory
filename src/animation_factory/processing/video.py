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
CHECKER_DARK = (24, 33, 44, 255)
CHECKER_LIGHT = (34, 46, 60, 255)
_MP4_FOURCC = "mp4v"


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


def _flatten(
    image: Image.Image, background: Image.Image, size: tuple[int, int]
) -> Image.Image:
    rgba = image.convert("RGBA")
    if rgba.size != size:
        raise VideoExportError(
            f"Frame size {rgba.width}×{rgba.height} does not match the canvas "
            f"{size[0]}×{size[1]}."
        )
    canvas = background.copy()
    canvas.paste(rgba, (0, 0), rgba)
    return canvas


def _encode_mp4(
    frames: Sequence[Image.Image],
    *,
    fps: int,
    background: str,
    background_color: str,
    size: tuple[int, int],
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> bytes:
    background_canvas = _background_canvas(size, background, background_color)
    total = len(frames)
    with tempfile.TemporaryDirectory(prefix="animation-factory-video-") as tmp:
        path = Path(tmp) / "animation.mp4"
        writer = cv2.VideoWriter(
            str(path),
            cv2.VideoWriter_fourcc(*_MP4_FOURCC),
            float(fps),
            size,
        )
        if not writer.isOpened():
            raise VideoExportError("The MP4 video encoder could not be started.")
        try:
            for index, frame in enumerate(frames):
                _check_cancel(cancel_event)
                flat = _flatten(frame, background_canvas, size)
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
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> bytes:
    background_canvas = _background_canvas(size, background, background_color)
    total = len(frames)
    images: list[Image.Image] = []
    for index, frame in enumerate(frames):
        _check_cancel(cancel_event)
        images.append(_flatten(frame, background_canvas, size))
        _report(progress, (index + 1) / total)
    _check_cancel(cancel_event)
    buffer = io.BytesIO()
    duration_ms = max(10, round(1000 / fps))
    try:
        images[0].save(
            buffer,
            format="GIF",
            save_all=True,
            append_images=images[1:],
            duration=duration_ms,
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


def encode_video(
    frames: Sequence[Image.Image],
    *,
    fmt: str = "mp4",
    fps: int = 12,
    background: str = "checker",
    background_color: str = "#1B2430",
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> bytes:
    """Encode already-ordered RGBA frames into MP4 or animated GIF bytes."""
    if not frames:
        raise VideoExportError("No frames to encode for the video.")
    if fmt not in VIDEO_FORMATS:
        raise VideoExportError(f"Unsupported video format: {fmt!r}.")
    if background not in BACKGROUNDS:
        raise VideoExportError(f"Unsupported video background: {background!r}.")
    if fps < 1:
        raise VideoExportError("Video FPS must be at least 1.")
    size = frames[0].size
    _check_cancel(cancel_event)
    if fmt == "gif":
        return _encode_gif(
            frames,
            fps=fps,
            background=background,
            background_color=background_color,
            size=size,
            progress=progress,
            cancel_event=cancel_event,
        )
    return _encode_mp4(
        frames,
        fps=fps,
        background=background,
        background_color=background_color,
        size=size,
        progress=progress,
        cancel_event=cancel_event,
    )


__all__ = [
    "BACKGROUNDS",
    "CHECKER_DARK",
    "CHECKER_LIGHT",
    "VIDEO_FORMATS",
    "encode_video",
]
