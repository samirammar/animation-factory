"""Godot 4 export orchestration: planning, staging, atomic publish, history."""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..processing.errors import ExportError, ProcessingCancelled
from ..processing.godot_resources import (
    EditorScriptResource,
    GodotAnimationSpec,
    GodotFrameSpec,
    build_editor_script,
    build_export_readme,
    build_sprite_frames_tres,
)
from ..processing.godot_validation import (
    ExportValidationResult,
    validate_export,
)
from ..utils.files import unique_slug_map
from . import character_service, processing_service, quality_service, sprite_service
from .constants import EXPORTS_DIR
from .models import (
    Animation,
    Character,
    ExportFormat,
    ExportRecord,
    GodotExportMethod,
    Project,
    utcnow,
)
from .project_manager import ProjectStorageError

ProgressCallback = Callable[[float], None]

EXPORT_GODOT_SUBDIR = "godot"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExportTarget:
    character_id: str
    animation_id: str


@dataclass(frozen=True)
class ExportedAnimationSummary:
    character_id: str
    character_name: str
    animation_id: str
    animation_name: str
    frame_count: int
    individual_frames: tuple[str, ...]
    sprite_sheet: str | None
    sprite_metadata: str | None


@dataclass(frozen=True)
class ExportedCharacterSummary:
    character_id: str
    character_name: str
    character_slug: str
    sprite_frames: str
    animations: tuple[ExportedAnimationSummary, ...]


@dataclass(frozen=True)
class ExportResult:
    target_dir: Path
    method: GodotExportMethod
    characters: tuple[ExportedCharacterSummary, ...]
    animation_count: int
    frame_count: int
    files: tuple[str, ...]
    validation: ExportValidationResult
    record: ExportRecord
    metadata: dict[str, Any]

    @property
    def sprite_frames_resources(self) -> tuple[str, ...]:
        return tuple(character.sprite_frames for character in self.characters)


@dataclass(frozen=True)
class _AnimationPlan:
    animation: Animation
    slug: str


@dataclass(frozen=True)
class _CharacterPlan:
    character: Character
    slug: str
    animations: tuple[_AnimationPlan, ...]


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Export cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def _require_directory(project: Project) -> Path:
    if project.directory is None:
        raise ProjectStorageError("The project is not bound to a folder.")
    return project.directory.resolve()


def export_root_for(project: Project) -> Path:
    """Absolute ``exports/godot`` path for a bound project."""
    return _require_directory(project) / EXPORTS_DIR / EXPORT_GODOT_SUBDIR


def _normalize_targets(
    project: Project, targets: Sequence[ExportTarget | tuple[str, str]]
) -> list[_CharacterPlan]:
    if not targets:
        raise ExportError("Select at least one animation to export.")
    ordered: list[tuple[Character, list[Animation]]] = []
    by_character: dict[str, tuple[Character, list[Animation]]] = {}
    seen_animations: set[tuple[str, str]] = set()
    for raw in targets:
        if isinstance(raw, ExportTarget):
            character_id, animation_id = raw.character_id, raw.animation_id
        elif isinstance(raw, (tuple, list)) and len(raw) == 2:
            character_id, animation_id = str(raw[0]), str(raw[1])
        else:
            raise ExportError("Export targets must be ExportTarget(character_id, animation_id).")
        character = character_service.get_character(project, character_id)
        animation = character_service.get_animation(character, animation_id)
        key = (character_id, animation_id)
        if key in seen_animations:
            continue
        if not animation.frames:
            raise ExportError(
                f"Animation '{animation.name}' in '{character.name}' has no frames to export."
            )
        seen_animations.add(key)
        entry = by_character.get(character_id)
        if entry is None:
            entry = (character, [])
            by_character[character_id] = entry
            ordered.append(entry)
        entry[1].append(animation)

    char_slugs = unique_slug_map(
        [(character.id, character.name) for character, _ in ordered],
        fallback="character",
    )
    plans: list[_CharacterPlan] = []
    for character, animations in ordered:
        anim_slugs = unique_slug_map(
            [(animation.id, animation.name) for animation in animations],
            fallback="animation",
        )
        plans.append(
            _CharacterPlan(
                character=character,
                slug=char_slugs[character.id],
                animations=tuple(
                    _AnimationPlan(animation=animation, slug=anim_slugs[animation.id])
                    for animation in animations
                ),
            )
        )
    return plans


def _validate_method(method: GodotExportMethod | str) -> GodotExportMethod:
    try:
        resolved = (
            method
            if isinstance(method, GodotExportMethod)
            else GodotExportMethod(str(method))
        )
    except ValueError as exc:
        raise ExportError(f"Unknown Godot export method: '{method}'.") from exc
    return resolved


def _character_paths(character_slug: str) -> tuple[str, str]:
    char_dir = f"characters/{character_slug}"
    return char_dir, f"{char_dir}/{character_slug}_sprite_frames.tres"


def planned_export_paths(
    project: Project,
    targets: Sequence[ExportTarget | tuple[str, str]],
    method: GodotExportMethod | str,
) -> tuple[str, ...]:
    """Deterministic list of relative files an export would create (no disk writes)."""
    resolved = _validate_method(method)
    plans = _normalize_targets(project, targets)
    include_individual = resolved in (
        GodotExportMethod.INDIVIDUAL_FRAMES,
        GodotExportMethod.BOTH,
    )
    include_sheets = resolved in (GodotExportMethod.SPRITE_SHEETS, GodotExportMethod.BOTH)
    files: list[str] = ["README.md", "metadata.json", "tools/setup_animations.gd"]
    for plan in plans:
        _char_dir, tres = _character_paths(plan.slug)
        files.append(tres)
        for animation_plan in plan.animations:
            char_dir = f"characters/{plan.slug}"
            if include_individual:
                for index in range(len(animation_plan.animation.frames)):
                    files.append(
                        f"{char_dir}/animations/{animation_plan.slug}/frame_{index:04d}.png"
                    )
            if include_sheets:
                files.append(f"{char_dir}/spritesheets/{animation_plan.slug}.png")
                files.append(f"{char_dir}/spritesheets/{animation_plan.slug}.json")
    return tuple(files)


def _png_bytes(image: Any) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGBA").save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _frame_entries(
    animation: Animation,
    final_frames: Sequence[Any],
    rects: Sequence[Any] | None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for index, frame in enumerate(final_frames):
        meta = animation.frame_meta.get(frame.id)
        source_file = meta.source_path if meta is not None else None
        filename: str | None = None
        if meta is not None:
            for candidate in (meta.source_path, meta.extracted_path):
                if candidate:
                    filename = Path(candidate).name
                    break
        entry: dict[str, Any] = {
            "index": index,
            "frame_id": frame.id,
            "source_file": source_file,
            "filename": filename,
            "width": frame.image.width,
            "height": frame.image.height,
        }
        if rects is not None:
            rect = rects[index]
            entry.update({"x": rect.x, "y": rect.y, "w": rect.w, "h": rect.h})
        else:
            entry.update({"x": 0, "y": 0, "w": frame.image.width, "h": frame.image.height})
        entries.append(entry)
    return entries


def _quality_payload(project: Project, character_id: str, animation: Animation) -> dict[str, Any]:
    state = quality_service.animation_quality_state(project, character_id, animation.id)
    report = animation.quality_report
    approved = bool(report is not None and report.approved and state.value == "approved")
    return {"state": state.value, "approved": approved}


def export_godot(
    project: Project,
    targets: Sequence[ExportTarget | tuple[str, str]],
    method: GodotExportMethod | str = GodotExportMethod.BOTH,
    *,
    validate_with_godot: bool = False,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    timeout: int = 60,
) -> ExportResult:
    """Export selected animations into ``exports/godot`` atomically.

    Work is staged under ``exports/.godot_staging_*``, validated structurally
    (and optionally with headless Godot), then swapped into ``exports/godot``.
    Any failure removes the staging folder and leaves a previous export intact.
    """
    _check_cancel(cancel_event)
    resolved_method = _validate_method(method)
    plans = _normalize_targets(project, targets)
    project_dir = _require_directory(project)
    exports_dir = project_dir / EXPORTS_DIR
    target_dir = exports_dir / EXPORT_GODOT_SUBDIR
    try:
        exports_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProjectStorageError(f"Could not prepare export folder: {exc}") from exc
    if target_dir.exists() and not target_dir.is_dir():
        raise ExportError(f"Export destination exists and is not a folder: {target_dir}")

    include_individual = resolved_method in (
        GodotExportMethod.INDIVIDUAL_FRAMES,
        GodotExportMethod.BOTH,
    )
    include_sheets = resolved_method in (GodotExportMethod.SPRITE_SHEETS, GodotExportMethod.BOTH)
    total_frames = sum(
        len(animation_plan.animation.frames)
        for plan in plans
        for animation_plan in plan.animations
    )
    total_animations = sum(len(plan.animations) for plan in plans)
    completed_frames = 0
    last_progress = 0.0

    def emit(value: float) -> None:
        nonlocal last_progress
        clamped = max(0.0, min(1.0, value))
        if clamped <= last_progress:
            return
        last_progress = clamped
        _report(progress, clamped)

    staging = Path(tempfile.mkdtemp(prefix=".godot_staging_", dir=exports_dir))
    backup = exports_dir / f".godot_old_{uuid.uuid4().hex}"
    files: list[str] = []

    def cancel_check() -> None:
        _check_cancel(cancel_event)

    try:
        emit(0.02)
        export_characters: list[dict[str, Any]] = []
        summary_characters: list[ExportedCharacterSummary] = []
        script_resources: list[EditorScriptResource] = []
        all_names: list[str] = []
        all_resources: list[str] = []
        record_animation_count = 0
        record_frame_count = 0

        total_targets = max(1, total_animations)
        target_index = 0
        for plan in plans:
            cancel_check()
            character = plan.character
            char_dir, tres_rel = _character_paths(plan.slug)
            tres_animations: list[GodotAnimationSpec] = []
            animation_metas: list[dict[str, Any]] = []
            animation_summaries: list[ExportedAnimationSummary] = []

            for animation_plan in plan.animations:
                cancel_check()
                animation = animation_plan.animation
                anim_slug = animation_plan.slug
                frames_dir = f"{char_dir}/animations/{anim_slug}"
                sheets_dir = f"{char_dir}/spritesheets"
                individual_paths: list[str] = []
                sheet_rel: str | None = None
                sheet_meta_rel: str | None = None
                sheet_build: sprite_service.SheetBuild | None = None
                layout_info = None

                def on_frames_progress(value: float, *, _index: int = target_index) -> None:
                    base = (_index + 0.55 * max(0.0, min(1.0, value))) / total_targets
                    emit(0.03 + 0.72 * base)

                final = processing_service.load_final_frames(
                    project,
                    character.id,
                    animation.id,
                    progress=on_frames_progress,
                    cancel_event=cancel_event,
                )
                cancel_check()
                if len(final.frames) != len(animation.frames):
                    raise ExportError(
                        f"Loaded {len(final.frames)} frames for '{animation.name}', "
                        f"expected {len(animation.frames)}."
                    )

                if include_sheets:
                    sheet_rel = f"{sheets_dir}/{anim_slug}.png"
                    sheet_meta_rel = f"{sheets_dir}/{anim_slug}.json"
                    sheet_build = sprite_service.build_sheet_from_final(
                        project,
                        character,
                        animation,
                        final,
                        config=animation.sheet_config,
                        png_relative=sheet_rel,
                        metadata_relative=sheet_meta_rel,
                    )
                    layout_info = sheet_build.layout
                    cancel_check()
                    _write_bytes(staging / sheet_rel, sheet_build.png_bytes)
                    files.append(sheet_rel)
                    _write_text(
                        staging / sheet_meta_rel,
                        json.dumps(sheet_build.metadata, indent=2, ensure_ascii=False) + "\n",
                    )
                    files.append(sheet_meta_rel)

                if include_individual:
                    for index, frame in enumerate(final.frames):
                        cancel_check()
                        frame_rel = f"{frames_dir}/frame_{index:04d}.png"
                        _write_bytes(staging / frame_rel, _png_bytes(frame.image))
                        individual_paths.append(frame_rel)
                        files.append(frame_rel)
                        completed_frames += 1
                        frame_fraction = (
                            completed_frames / max(1, total_frames)
                        )
                        emit(0.03 + 0.72 * min(1.0, frame_fraction * 0.85 + target_index / total_targets * 0.15))
                else:
                    completed_frames += len(final.frames)

                rects = layout_info.rects if layout_info is not None else None
                entries = _frame_entries(animation, final.frames, rects)
                methods = []
                if include_individual:
                    methods.append("individual_frames")
                if include_sheets:
                    methods.append("sprite_sheets")
                if include_sheets and sheet_rel is not None:
                    godot_frames = tuple(
                        GodotFrameSpec(
                            texture_path=f"res://{sheet_rel}",
                            region=(rect.x, rect.y, rect.w, rect.h),
                        )
                        for rect in (layout_info.rects if layout_info else ())
                    )
                else:
                    godot_frames = tuple(
                        GodotFrameSpec(texture_path=f"res://{path}")
                        for path in individual_paths
                    )
                tres_animations.append(
                    GodotAnimationSpec(
                        name=animation.name,
                        fps=float(animation.fps),
                        loop=animation.loop,
                        frames=godot_frames,
                    )
                )
                animation_metas.append(
                    {
                        "animation_id": animation.id,
                        "animation_name": animation.name,
                        "animation_slug": anim_slug,
                        "fps": animation.fps,
                        "loop": animation.loop,
                        "playback_direction": animation.playback_direction.value,
                        "frame_count": len(final.frames),
                        "frame_width": final.width,
                        "frame_height": final.height,
                        "frames_source": "stage" if final.used_stage_outputs else "preview",
                        "pivot": sprite_service.pivot_metadata(
                            animation, final.width, final.height
                        ),
                        "methods": methods,
                        "individual_frames": individual_paths,
                        "sprite_sheet": sheet_rel,
                        "sprite_metadata": sheet_meta_rel,
                        "sheet_width": layout_info.width if layout_info else None,
                        "sheet_height": layout_info.height if layout_info else None,
                        "layout": sheet_build.metadata["layout"] if sheet_build else None,
                        "frames": entries,
                        "quality": _quality_payload(project, character.id, animation),
                    }
                )
                animation_summaries.append(
                    ExportedAnimationSummary(
                        character_id=character.id,
                        character_name=character.name,
                        animation_id=animation.id,
                        animation_name=animation.name,
                        frame_count=len(final.frames),
                        individual_frames=tuple(individual_paths),
                        sprite_sheet=sheet_rel,
                        sprite_metadata=sheet_meta_rel,
                    )
                )
                record_animation_count += 1
                record_frame_count += len(final.frames)
                target_index += 1
                cancel_check()
                emit(0.03 + 0.72 * (target_index / total_targets))

            if not tres_animations:
                continue
            tres_text = build_sprite_frames_tres(tres_animations)
            _write_text(staging / tres_rel, tres_text)
            files.append(tres_rel)
            export_characters.append(
                {
                    "character_id": character.id,
                    "character_name": character.name,
                    "character_slug": plan.slug,
                    "sprite_frames": tres_rel,
                    "animations": animation_metas,
                }
            )
            summary_characters.append(
                ExportedCharacterSummary(
                    character_id=character.id,
                    character_name=character.name,
                    character_slug=plan.slug,
                    sprite_frames=tres_rel,
                    animations=tuple(animation_summaries),
                )
            )
            all_names.append(character.name)
            all_resources.append(f"res://{tres_rel}")
            script_resources.append(
                EditorScriptResource(
                    character_name=character.name,
                    sprite_frames_res_path=f"res://{tres_rel}",
                    default_animation=plan.animations[0].animation.name,
                )
            )

        cancel_check()
        emit(0.78)
        script_text = build_editor_script(script_resources)
        _write_text(staging / "tools" / "setup_animations.gd", script_text)
        files.append("tools/setup_animations.gd")
        readme_text = build_export_readme(
            project.name,
            method_label=resolved_method.label,
            character_names=all_names,
            sprite_frames_resources=all_resources,
        )
        _write_text(staging / "README.md", readme_text)
        files.append("README.md")

        metadata: dict[str, Any] = {
            "schema_version": 1,
            "generator": "Animation Factory",
            "generated_at": utcnow().isoformat(),
            "project": {"id": project.id, "name": project.name},
            "target_engine": "godot_4",
            "method": resolved_method.value,
            "characters": export_characters,
            "tools": {
                "editor_script": "tools/setup_animations.gd",
                "readme": "README.md",
                "sprite_frames": [f"res://{path}" for path in all_resources],
            },
            "animation_count": record_animation_count,
            "frame_count": record_frame_count,
        }
        _write_text(
            staging / "metadata.json",
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
        )
        files.append("metadata.json")
        cancel_check()
        emit(0.82)

        validation = validate_export(
            staging, run_godot=validate_with_godot, timeout=timeout
        )
        if not validation.structural.ok:
            details = "; ".join(
                f"{issue.path}: {issue.message}"
                for issue in validation.structural.errors[:5]
            )
            raise ExportError(f"Export validation failed: {details}")
        if validation.godot.status == "failed":
            raise ExportError(
                f"Godot validation failed: {validation.godot.message}"
                + (f"\n{validation.godot.output}" if validation.godot.output else "")
            )
        cancel_check()
        emit(0.94)

        # Atomic publish: move any previous export aside, swap staging in, then
        # remove the backup. Any failure restores the previous export.
        if target_dir.exists():
            os.replace(target_dir, backup)
        try:
            os.replace(staging, target_dir)
        except BaseException:
            if backup.exists() and not target_dir.exists():
                os.replace(backup, target_dir)
            raise
        else:
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)

        record = ExportRecord(
            format=(
                ExportFormat.PNG_FRAMES
                if resolved_method is GodotExportMethod.INDIVIDUAL_FRAMES
                else ExportFormat.SPRITE_SHEETS
            ),
            destination=f"{EXPORTS_DIR}/{EXPORT_GODOT_SUBDIR}",
            character_names=all_names,
            animation_count=record_animation_count,
            frame_count=record_frame_count,
        )
        project.export_history.append(record)
        if resolved_method is not None and project.godot_export_method != resolved_method:
            project.godot_export_method = resolved_method
        emit(1.0)
        return ExportResult(
            target_dir=target_dir,
            method=resolved_method,
            characters=tuple(summary_characters),
            animation_count=record_animation_count,
            frame_count=record_frame_count,
            files=tuple(sorted(set(files))),
            validation=validation,
            record=record,
            metadata=metadata,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        if backup.exists() and not target_dir.exists():
            try:
                os.replace(backup, target_dir)
            except OSError as restore_exc:
                logger.error(
                    "Could not restore previous Godot export '%s': %s",
                    target_dir,
                    restore_exc,
                )
        elif backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        raise


__all__ = [
    "EXPORT_GODOT_SUBDIR",
    "ExportResult",
    "ExportTarget",
    "ExportedAnimationSummary",
    "ExportedCharacterSummary",
    "export_godot",
    "export_root_for",
    "planned_export_paths",
]
