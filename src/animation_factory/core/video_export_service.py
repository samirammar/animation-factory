"""Animation video export for reviewing motion (MP4 or animated GIF).

Final frames are resolved through :func:`processing_service.load_final_frames`;
the output uses the animation's saved playback direction and loop semantics.
Written files go to a caller-chosen destination atomically and are not added
to the project schema.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..processing import video as video_processing
from ..processing.errors import ProcessingCancelled
from ..processing.video import BACKGROUNDS, VIDEO_FORMATS
from ..utils.files import atomic_write_bytes, slugify
from . import processing_service
from .character_service import get_animation, get_character
from .constants import MAX_FPS, MIN_FPS
from .models import Project, normalize_hex_color
from .playback import playback_sequence
from .project_manager import ProjectStorageError, ProjectValidationError

ProgressCallback = Callable[[float], None]

MIN_REPEATS = 1
MAX_REPEATS = 20
DEFAULT_REPEATS = 3


@dataclass(frozen=True)
class VideoExportOptions:
    format: str = "mp4"
    fps: int = 12
    background: str = "checker"
    background_color: str = "#1B2430"
    repeats: int = DEFAULT_REPEATS


@dataclass(frozen=True)
class VideoExport:
    data: bytes
    format: str
    fps: int
    width: int
    height: int
    frame_count: int
    source_frame_count: int
    sequence: tuple[int, ...]
    repeats: int
    used_stage_outputs: bool


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Video export cancelled.")


def _scaled_progress(
    progress: ProgressCallback | None, start: float, end: float
) -> ProgressCallback | None:
    if progress is None:
        return None
    span = end - start

    def report(value: float) -> None:
        progress(start + span * max(0.0, min(1.0, value)))

    return report


def validate_options(options: VideoExportOptions) -> VideoExportOptions:
    """Validate options and return them with a normalized background colour."""
    if options.format not in VIDEO_FORMATS:
        raise ProjectValidationError("Choose MP4 or GIF video format.")
    if (
        isinstance(options.fps, bool)
        or not isinstance(options.fps, int)
        or not (MIN_FPS <= options.fps <= MAX_FPS)
    ):
        raise ProjectValidationError(
            f"Video FPS must be a whole number between {MIN_FPS} and {MAX_FPS}."
        )
    if options.background not in BACKGROUNDS:
        raise ProjectValidationError("Choose a checkerboard or solid video background.")
    try:
        color = normalize_hex_color(options.background_color)
    except ValueError as exc:
        raise ProjectValidationError(f"Background color: {exc}") from exc
    if (
        isinstance(options.repeats, bool)
        or not isinstance(options.repeats, int)
        or not (MIN_REPEATS <= options.repeats <= MAX_REPEATS)
    ):
        raise ProjectValidationError(
            f"Repeats must be a whole number between {MIN_REPEATS} and {MAX_REPEATS}."
        )
    return VideoExportOptions(
        format=options.format,
        fps=options.fps,
        background=options.background,
        background_color=color,
        repeats=options.repeats,
    )


def suggest_video_filename(
    character_name: str, animation_name: str, fmt: str = "mp4"
) -> str:
    """Return the default file name for an exported animation video."""
    if fmt not in VIDEO_FORMATS:
        raise ValueError(f"Unsupported video format: {fmt!r}.")
    return (
        f"{slugify(character_name, fallback='character')}-"
        f"{slugify(animation_name, fallback='animation')}.{fmt}"
    )


def build_video(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    options: VideoExportOptions | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> VideoExport:
    """Resolve final frames and encode one video in memory."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    normalized = validate_options(options or VideoExportOptions(fps=animation.fps))
    if not animation.frames:
        raise ProjectValidationError(
            f"Animation '{animation.name}' has no frames to export."
        )
    _check_cancel(cancel_event)
    frameset = processing_service.load_final_frames(
        project,
        character_id,
        animation_id,
        progress=_scaled_progress(progress, 0.0, 0.35),
        cancel_event=cancel_event,
    )
    sequence = tuple(
        playback_sequence(
            len(frameset.frames),
            direction=animation.playback_direction,
            loop=animation.loop,
        )
    )
    if not sequence:
        raise ProjectValidationError(
            f"Animation '{animation.name}' has no frames to export."
        )
    _check_cancel(cancel_event)
    ordered = [
        frameset.frames[index].image
        for _ in range(normalized.repeats)
        for index in sequence
    ]
    data = video_processing.encode_video(
        ordered,
        fmt=normalized.format,
        fps=normalized.fps,
        background=normalized.background,
        background_color=normalized.background_color,
        progress=_scaled_progress(progress, 0.35, 1.0),
        cancel_event=cancel_event,
    )
    return VideoExport(
        data=data,
        format=normalized.format,
        fps=normalized.fps,
        width=frameset.width,
        height=frameset.height,
        frame_count=len(ordered),
        source_frame_count=len(frameset.frames),
        sequence=sequence,
        repeats=normalized.repeats,
        used_stage_outputs=frameset.used_stage_outputs,
    )


def export_video(
    project: Project,
    character_id: str,
    animation_id: str,
    destination: str | Path,
    *,
    options: VideoExportOptions | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Encode the animation video and write it to ``destination`` atomically."""
    result = build_video(
        project,
        character_id,
        animation_id,
        options=options,
        progress=progress,
        cancel_event=cancel_event,
    )
    target = Path(destination).expanduser()
    if not target.suffix:
        target = target.with_suffix(f".{result.format}")
    try:
        atomic_write_bytes(target, result.data)
    except OSError as exc:
        raise ProjectStorageError(f"Could not write the video file: {exc}") from exc
    return target


__all__ = [
    "DEFAULT_REPEATS",
    "MAX_REPEATS",
    "MIN_REPEATS",
    "VideoExport",
    "VideoExportOptions",
    "build_video",
    "export_video",
    "suggest_video_filename",
    "validate_options",
]
