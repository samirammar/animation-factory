"""Frame import orchestration: source staging, extraction plans, and acceptance."""

from __future__ import annotations

import json
import logging
import shutil
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from ..processing.errors import ImageLoadError, ProcessingCancelled
from ..processing.frame_detector import FrameRegion
from ..processing.frame_extractor import (
    ExtractionPlan,
    ProgressCallback,
    plan_frames_from_images,
    plan_frames_from_sheet,
    write_frames,
)
from ..processing.image_loader import (
    ImageInfo,
    inspect_image,
    load_rgba,
)
from ..utils.files import atomic_write_bytes, atomic_write_json, unique_path
from .character_service import get_animation, get_character
from .constants import SOURCES_DIR, WORKING_DIR
from .models import FrameMeta, Project, new_id, utcnow
from .project_manager import (
    ProjectManager,
    ProjectStorageError,
    ProjectValidationError,
)

MANIFEST_SCHEMA_VERSION = 1

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StagedSource:
    original_path: Path
    staged_path: Path
    relative_path: str
    info: ImageInfo


@dataclass
class StagedImport:
    import_id: str
    directory: Path
    sources: list[StagedSource]


def _require_directory(project: Project) -> Path:
    if project.directory is None:
        raise ProjectStorageError("The project is not bound to a folder.")
    return project.directory


def stage_import_files(
    project: Project, source_paths: Sequence[str | Path]
) -> StagedImport:
    """Validate and copy source images into ``sources/imports/<id>/``.

    Originals are inspected read-only and copied with metadata preserved; the
    user's original files are never modified or moved.
    """
    project_dir = _require_directory(project)
    paths = [Path(path).expanduser() for path in source_paths]
    if not paths:
        raise ProjectValidationError("Choose at least one image to import.")

    inspected: list[ImageInfo] = []
    for path in paths:
        try:
            inspected.append(inspect_image(path))
        except ImageLoadError as exc:
            raise ProjectValidationError(str(exc)) from exc

    import_id = new_id()
    imports_root = project_dir / SOURCES_DIR / "imports"
    staged_dir = imports_root / import_id
    try:
        staged_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise ProjectStorageError(f"Could not create import staging folder: {exc}") from exc

    staged_sources: list[StagedSource] = []
    try:
        for info in inspected:
            destination = unique_path(staged_dir, info.path.name)
            shutil.copy2(info.path, destination)
            relative = destination.relative_to(project_dir).as_posix()
            staged_sources.append(
                StagedSource(
                    original_path=info.path.resolve(),
                    staged_path=destination,
                    relative_path=relative,
                    info=info,
                )
            )
    except OSError as exc:
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise ProjectStorageError(f"Could not stage source image: {exc}") from exc

    return StagedImport(import_id=import_id, directory=staged_dir, sources=staged_sources)


def discard_staged_import(project: Project, staged: StagedImport) -> None:
    """Delete only the staged copies created for an import that was never used."""
    try:
        shutil.rmtree(staged.directory)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ProjectStorageError(f"Could not clean up staged import files: {exc}") from exc
    imports_root = staged.directory.parent
    if imports_root.is_dir():
        try:
            imports_root.rmdir()  # succeeds only when no other imports remain
        except OSError:
            logger.debug("Import staging root not empty after cleanup: %s", imports_root)


def build_sheet_plan(
    staged: StagedImport,
    regions: Sequence[FrameRegion],
    *,
    trim_transparent: bool = False,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ExtractionPlan:
    if not staged.sources:
        raise ProjectValidationError("No staged source image is available.")
    source = staged.sources[0]
    try:
        image = load_rgba(source.staged_path)
    except ImageLoadError as exc:
        raise ProjectValidationError(str(exc)) from exc
    return plan_frames_from_sheet(
        image,
        regions,
        source_file=source.relative_path,
        trim_transparent=trim_transparent,
        progress=progress,
        cancel_event=cancel_event,
    )


def build_individual_plan(
    staged: StagedImport,
    *,
    trim_transparent: bool = False,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ExtractionPlan:
    if not staged.sources:
        raise ProjectValidationError("No staged source images are available.")
    loaded: list[tuple[str, Image.Image]] = []
    for source in staged.sources:
        if cancel_event is not None and cancel_event.is_set():
            raise ProcessingCancelled("Operation cancelled.")
        try:
            loaded.append((source.relative_path, load_rgba(source.staged_path)))
        except ImageLoadError as exc:
            raise ProjectValidationError(str(exc)) from exc
    return plan_frames_from_images(
        loaded,
        trim_transparent=trim_transparent,
        progress=progress,
        cancel_event=cancel_event,
    )


def extracted_dir(project: Project, character_id: str, animation_id: str) -> Path:
    return _require_directory(project) / WORKING_DIR / character_id / animation_id / "extracted"


def manifest_path(project: Project, character_id: str, animation_id: str) -> Path:
    return extracted_dir(project, character_id, animation_id) / "manifest.json"


def discard_animation_workspace(project: Project, character_id: str, animation_id: str) -> None:
    """Remove derived working files for an animation (used to roll back new animations)."""
    if project.directory is None:
        return
    shutil.rmtree(project.directory / WORKING_DIR / character_id / animation_id, ignore_errors=True)


def _read_existing_manifest(path: Path) -> tuple[dict, list[dict], bytes | None]:
    if not path.is_file():
        return {}, [], None
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectStorageError(f"Existing frame manifest is unreadable: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("frames", []), list):
        raise ProjectStorageError("Existing frame manifest has an unexpected structure.")
    entries = [entry for entry in data.get("frames", []) if isinstance(entry, dict)]
    return data, entries, raw


def accept_extraction(
    manager: ProjectManager,
    project: Project,
    character_id: str,
    animation_id: str,
    plan: ExtractionPlan,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[str]:
    """Write planned frames, update the manifest, and persist the project atomically.

    Frame files and the manifest are written first; if project persistence
    fails, all new frame files are removed, the manifest is restored, and the
    in-memory animation metadata is rolled back before the error propagates.
    """
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    if not plan.frames:
        raise ProjectValidationError("There are no frames to save.")

    out_dir = extracted_dir(project, character_id, animation_id)
    manifest_file = out_dir / "manifest.json"
    existed_before = out_dir.exists()
    existing_manifest, existing_entries, manifest_backup = _read_existing_manifest(manifest_file)

    used_ids = {
        str(entry.get("id"))
        for entry in existing_entries
        if isinstance(entry.get("id"), str)
    }
    indices = [
        entry["index"]
        for entry in existing_entries
        if isinstance(entry.get("index"), int) and not isinstance(entry.get("index"), bool)
    ]
    start_index = (max(indices) + 1) if indices else len(existing_entries)

    frame_ids: list[str] = []
    for _frame in plan.frames:
        frame_id = new_id()
        while frame_id in used_ids:
            frame_id = new_id()
        used_ids.add(frame_id)
        frame_ids.append(frame_id)

    written = None
    old_frames = list(animation.frames)
    old_frame_meta = dict(animation.frame_meta)
    old_updated_at = character.updated_at
    try:
        def scaled_progress(value: float) -> None:
            if progress is not None:
                progress(0.9 * value)

        written = write_frames(
            plan,
            out_dir,
            frame_ids,
            start_index=start_index,
            progress=scaled_progress,
            cancel_event=cancel_event,
        )
        new_entries = [
            {
                "id": record.id,
                "index": record.index,
                "file": record.file,
                "source_file": record.source_file,
                "source_mode": record.source_mode,
                "region": record.region,
                "width": record.width,
                "height": record.height,
                "is_empty": record.is_empty,
                "duplicate_of": record.duplicate_of,
                "trimmed": record.trimmed,
            }
            for record in written
        ]
        manifest = dict(existing_manifest)
        manifest.update(
            {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "character_id": character_id,
                "animation_id": animation_id,
                "updated_at": utcnow().isoformat(),
                "frames": [*existing_entries, *new_entries],
            }
        )
        try:
            atomic_write_json(manifest_file, manifest)
        except OSError as exc:
            raise ProjectStorageError(f"Could not write frame manifest: {exc}") from exc

        extracted_relative = f"{WORKING_DIR}/{character_id}/{animation_id}/extracted"
        new_meta = {
            record.id: FrameMeta(
                source_path=record.source_file,
                extracted_path=f"{extracted_relative}/{record.file}",
                width=record.width,
                height=record.height,
            )
            for record in written
        }
        animation.frames = [*old_frames, *frame_ids]
        animation.frame_meta = {**old_frame_meta, **new_meta}
        character.updated_at = utcnow()
        manager.save_project(project)
    except BaseException:
        # Roll back in-memory metadata first (remove new meta keys before restoring
        # the old frame id list so the metadata-membership invariant always holds).
        if animation.frame_meta != old_frame_meta:
            animation.frame_meta = old_frame_meta
        if animation.frames != old_frames:
            animation.frames = old_frames
        character.updated_at = old_updated_at
        if written is not None:
            for record in written:
                record.path.unlink(missing_ok=True)
        if existed_before:
            if manifest_backup is not None:
                try:
                    atomic_write_bytes(manifest_file, manifest_backup)
                except OSError as restore_exc:
                    logger.error(
                        "Could not restore previous frame manifest '%s': %s",
                        manifest_file,
                        restore_exc,
                    )
            else:
                manifest_file.unlink(missing_ok=True)
        else:
            shutil.rmtree(out_dir, ignore_errors=True)
        raise

    if progress is not None:
        progress(1.0)
    return frame_ids


__all__ = [
    "StagedImport",
    "StagedSource",
    "accept_extraction",
    "build_individual_plan",
    "build_sheet_plan",
    "discard_animation_workspace",
    "discard_staged_import",
    "extracted_dir",
    "manifest_path",
    "stage_import_files",
]
