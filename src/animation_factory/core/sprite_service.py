"""Build and persist per-animation sprite sheets and their metadata."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from ..processing.alignment import target_point
from ..processing.errors import ProcessingCancelled, SpriteSheetError
from ..processing.sprite_builder import (
    SheetFrameInput,
    SheetLayoutInfo,
    SpriteSheetSpec,
    build_sprite_sheet,
)
from ..utils.files import atomic_write_bytes, atomic_write_json, unique_slug_map
from . import character_service, processing_service
from .constants import SPRITESHEETS_DIR
from .models import Animation, Character, Project, SpriteSheetConfig
from .project_manager import ProjectStorageError

ProgressCallback = Callable[[float], None]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SheetBuild:
    character_id: str
    animation_id: str
    png_relative: str
    metadata_relative: str
    png_bytes: bytes
    metadata: dict[str, Any]
    image: Image.Image
    layout: SheetLayoutInfo
    used_stage_outputs: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class SavedSheet:
    build: SheetBuild
    png_path: Path
    metadata_path: Path


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def sheet_relative_paths(
    project: Project, character_id: str, animation_id: str
) -> tuple[str, str]:
    """Return project-relative ``(png, json)`` paths for an animation sheet."""
    char_slugs = unique_slug_map(
        [(character.id, character.name) for character in project.characters],
        fallback="character",
    )
    character = character_service.get_character(project, character_id)
    animation = character_service.get_animation(character, animation_id)
    anim_slugs = unique_slug_map(
        [(item.id, item.name) for item in character.animations],
        fallback="animation",
    )
    folder = f"{SPRITESHEETS_DIR}/{char_slugs[character.id]}"
    stem = anim_slugs[animation.id]
    return f"{folder}/{stem}.png", f"{folder}/{stem}.json"


def spec_from_config(config: SpriteSheetConfig) -> SpriteSheetSpec:
    return SpriteSheetSpec(
        layout=config.layout.value,
        max_columns=config.max_columns,
        spacing_x=config.spacing_x,
        spacing_y=config.spacing_y,
        margin_left=config.margin_left,
        margin_top=config.margin_top,
        margin_right=config.margin_right,
        margin_bottom=config.margin_bottom,
        power_of_two=config.power_of_two,
    )


def _frame_filename(animation: Animation, frame_id: str) -> tuple[str | None, str | None]:
    meta = animation.frame_meta.get(frame_id)
    if meta is None:
        return None, None
    source = meta.source_path
    extracted = meta.extracted_path
    filename: str | None = None
    for candidate in (source, extracted):
        if candidate:
            filename = Path(candidate).name
            break
    return source, filename


def pivot_metadata(animation: Animation, frame_width: int, frame_height: int) -> dict[str, Any]:
    """Normalized and pixel pivot coordinates for the animation canvas."""
    alignment = processing_service.alignment_spec(animation.processing)
    pivot_x, pivot_y = target_point(alignment)
    return {
        "mode": animation.processing.alignment.pivot.mode.value,
        "x": pivot_x / frame_width if frame_width else 0.0,
        "y": pivot_y / frame_height if frame_height else 0.0,
        "pixel_x": pivot_x,
        "pixel_y": pivot_y,
    }


def _build_metadata(
    project: Project,
    character: Character,
    animation: Animation,
    layout: SheetLayoutInfo,
    frame_ids: list[str],
    *,
    png_relative: str,
    metadata_relative: str,
    frame_width: int,
    frame_height: int,
    used_stage_outputs: bool,
    config: SpriteSheetConfig,
) -> dict[str, Any]:
    frame_entries: list[dict[str, Any]] = []
    for index, (frame_id, rect) in enumerate(zip(frame_ids, layout.rects)):
        source_file, filename = _frame_filename(animation, frame_id)
        frame_entries.append(
            {
                "index": index,
                "frame_id": frame_id,
                "source_file": source_file,
                "filename": filename,
                "x": rect.x,
                "y": rect.y,
                "w": rect.w,
                "h": rect.h,
            }
        )
    return {
        "schema_version": 1,
        "generator": "Animation Factory",
        "character_id": character.id,
        "character_name": character.name,
        "character_slug": png_relative.split("/")[1],
        "animation_id": animation.id,
        "animation_name": animation.name,
        "animation_slug": Path(png_relative).stem,
        "frame_count": len(frame_entries),
        "fps": animation.fps,
        "loop": animation.loop,
        "playback_direction": animation.playback_direction.value,
        "frame_width": frame_width,
        "frame_height": frame_height,
        "frames_source": "stage" if used_stage_outputs else "preview",
        "pivot": pivot_metadata(animation, frame_width, frame_height),
        "sheet_file": png_relative,
        "metadata_file": metadata_relative,
        "sheet_width": layout.width,
        "sheet_height": layout.height,
        "layout": {
            "type": layout.layout,
            "columns": layout.columns,
            "rows": layout.rows,
            "cell_width": layout.cell_width,
            "cell_height": layout.cell_height,
            "base_width": layout.base_width,
            "base_height": layout.base_height,
            "width": layout.width,
            "height": layout.height,
            "max_columns": config.max_columns,
            "spacing_x": config.spacing_x,
            "spacing_y": config.spacing_y,
            "margin_left": config.margin_left,
            "margin_top": config.margin_top,
            "margin_right": config.margin_right,
            "margin_bottom": config.margin_bottom,
            "power_of_two": config.power_of_two,
            "power_of_two_applied": layout.power_of_two_applied,
        },
        "frame_order": frame_ids,
        "frames": frame_entries,
    }


def build_animation_sheet(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    config: SpriteSheetConfig | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SheetBuild:
    """Compose one animation's final frames into a sprite sheet in memory."""
    _check_cancel(cancel_event)
    character = character_service.get_character(project, character_id)
    animation = character_service.get_animation(character, animation_id)
    if not animation.frames:
        raise SpriteSheetError(
            f"Animation '{animation.name}' has no frames to build a sprite sheet."
        )
    effective_config = config if config is not None else animation.sheet_config
    png_relative, metadata_relative = sheet_relative_paths(
        project, character_id, animation_id
    )

    def on_frame_progress(value: float) -> None:
        _report(progress, 0.80 * value)

    final = processing_service.load_final_frames(
        project,
        character_id,
        animation_id,
        progress=on_frame_progress,
        cancel_event=cancel_event,
    )
    _check_cancel(cancel_event)
    _report(progress, 0.84)
    build = build_sheet_from_final(
        project,
        character,
        animation,
        final,
        config=effective_config,
        png_relative=png_relative,
        metadata_relative=metadata_relative,
    )
    _check_cancel(cancel_event)
    _report(progress, 1.0)
    return build


def build_sheet_from_final(
    project: Project,
    character: Character,
    animation: Animation,
    final: processing_service.FinalFrameSet,
    *,
    config: SpriteSheetConfig | None = None,
    png_relative: str | None = None,
    metadata_relative: str | None = None,
) -> SheetBuild:
    """Compose a sheet from already loaded final frames (used by Godot export)."""
    effective_config = config if config is not None else animation.sheet_config
    if png_relative is None or metadata_relative is None:
        default_png, default_meta = sheet_relative_paths(
            project, character.id, animation.id
        )
        png_relative = png_relative or default_png
        metadata_relative = metadata_relative or default_meta
    if len(final.frames) != len(animation.frames):
        raise SpriteSheetError(
            f"Loaded {len(final.frames)} frames for '{animation.name}', "
            f"expected {len(animation.frames)}."
        )
    inputs = [
        SheetFrameInput(frame_id=frame.id, image=frame.image) for frame in final.frames
    ]
    built = build_sprite_sheet(inputs, spec_from_config(effective_config))
    buffer = io.BytesIO()
    built.image.save(buffer, format="PNG", optimize=False)
    png_bytes = buffer.getvalue()
    metadata = _build_metadata(
        project,
        character,
        animation,
        built.layout,
        [frame.id for frame in final.frames],
        png_relative=png_relative,
        metadata_relative=metadata_relative,
        frame_width=final.width,
        frame_height=final.height,
        used_stage_outputs=final.used_stage_outputs,
        config=effective_config,
    )
    return SheetBuild(
        character_id=character.id,
        animation_id=animation.id,
        png_relative=png_relative,
        metadata_relative=metadata_relative,
        png_bytes=png_bytes,
        metadata=metadata,
        image=built.image,
        layout=built.layout,
        used_stage_outputs=final.used_stage_outputs,
        warnings=final.warnings,
    )


def _publish_sheet_pair(
    png_path: Path,
    metadata_path: Path,
    png_bytes: bytes,
    metadata: dict[str, Any],
) -> None:
    """Publish PNG + JSON as one logical artifact, restoring old files on failure."""
    try:
        png_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise
    token = uuid.uuid4().hex
    temp_png = png_path.with_name(f".{png_path.name}.{token}.tmp")
    temp_json = metadata_path.with_name(f".{metadata_path.name}.{token}.tmp")
    backup_png = png_path.with_name(f".{png_path.name}.{token}.old")
    backup_json = metadata_path.with_name(f".{metadata_path.name}.{token}.old")
    had_png = png_path.is_file()
    had_json = metadata_path.is_file()
    png_moved = False
    json_moved = False
    new_png = False
    new_json = False
    try:
        atomic_write_bytes(temp_png, png_bytes)
        atomic_write_json(temp_json, metadata)
        if had_png:
            os.replace(png_path, backup_png)
            png_moved = True
        if had_json:
            os.replace(metadata_path, backup_json)
            json_moved = True
        os.replace(temp_png, png_path)
        new_png = True
        os.replace(temp_json, metadata_path)
        new_json = True
    except BaseException:
        if new_png and not png_moved:
            with contextlib.suppress(OSError):
                png_path.unlink()
        if new_json and not json_moved:
            with contextlib.suppress(OSError):
                metadata_path.unlink()
        if png_moved and backup_png.exists():
            try:
                os.replace(backup_png, png_path)
            except OSError as exc:
                logger.error("Could not restore sprite sheet PNG '%s': %s", png_path, exc)
        if json_moved and backup_json.exists():
            try:
                os.replace(backup_json, metadata_path)
            except OSError as exc:
                logger.error(
                    "Could not restore sprite sheet metadata '%s': %s",
                    metadata_path,
                    exc,
                )
        for leftover in (temp_png, temp_json, backup_png, backup_json):
            with contextlib.suppress(OSError):
                leftover.unlink()
        raise
    for leftover in (temp_png, temp_json, backup_png, backup_json):
        with contextlib.suppress(OSError):
            if leftover.exists():
                leftover.unlink()


def generate_sprite_sheet(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    config: SpriteSheetConfig | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SavedSheet:
    """Build and atomically write ``spritesheets/<character>/<animation>.png/.json``."""
    if project.directory is None:
        raise ProjectStorageError("The project is not bound to a folder.")
    build = build_animation_sheet(
        project,
        character_id,
        animation_id,
        config=config,
        progress=progress,
        cancel_event=cancel_event,
    )
    _check_cancel(cancel_event)
    character = character_service.get_character(project, character_id)
    animation = character_service.get_animation(character, animation_id)
    project_dir = project.directory.resolve()
    png_path = project_dir / build.png_relative
    metadata_path = project_dir / build.metadata_relative
    try:
        _publish_sheet_pair(
            png_path, metadata_path, build.png_bytes, build.metadata
        )
    except OSError as exc:
        raise ProjectStorageError(
            f"Could not write sprite sheet for '{animation.name}': {exc}"
        ) from exc
    if config is not None:
        animation.sheet_config = config
    return SavedSheet(build=build, png_path=png_path, metadata_path=metadata_path)


__all__ = [
    "SavedSheet",
    "SheetBuild",
    "build_animation_sheet",
    "build_sheet_from_final",
    "generate_sprite_sheet",
    "pivot_metadata",
    "sheet_relative_paths",
    "spec_from_config",
]
