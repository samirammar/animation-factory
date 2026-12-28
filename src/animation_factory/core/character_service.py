"""Character, animation, and reference-image operations on a project.

All functions mutate the in-memory :class:`Project` only after validating the
change. Persisting is the caller's job (typically ``ProjectManager.save_project``
through the UI controller), which keeps multi-step flows transactional.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..processing.errors import ImageLoadError
from ..processing.image_loader import inspect_image
from ..utils.files import atomic_write_json, read_json, unique_path
from .constants import SOURCES_DIR, WORKING_DIR
from .models import (
    AlignmentConfig,
    Animation,
    BackgroundRemovalConfig,
    Character,
    FrameOffset,
    NormalizationConfig,
    PivotConfig,
    PlaybackDirection,
    ProcessingConfig,
    Project,
    new_id,
    utcnow,
)
from .project_manager import (
    ProjectStorageError,
    ProjectValidationError,
    format_validation_error,
)

_UNSET = object()


def _model_error(exc: ValidationError) -> ProjectValidationError:
    return ProjectValidationError(format_validation_error(exc))


def _require_directory(project: Project) -> Path:
    if project.directory is None:
        raise ProjectStorageError("The project is not bound to a folder.")
    return project.directory


def get_character(project: Project, character_id: str) -> Character:
    for character in project.characters:
        if character.id == character_id:
            return character
    raise ProjectValidationError(f"Character not found: '{character_id}'.")


def get_animation(character: Character, animation_id: str) -> Animation:
    for animation in character.animations:
        if animation.id == animation_id:
            return animation
    raise ProjectValidationError(
        f"Animation not found for '{character.name}': '{animation_id}'."
    )


def default_processing_config(project: Project, character: Character) -> ProcessingConfig:
    """Starting processing profile derived from character and project defaults."""
    return ProcessingConfig(
        normalization=NormalizationConfig(
            width=character.frame_width or project.frame_width,
            height=character.frame_height or project.frame_height,
        ),
        alignment=AlignmentConfig(pivot=character.pivot.model_copy(deep=True)),
    )


def _animation_name_taken(
    character: Character, name: str, *, exclude_id: str | None = None
) -> bool:
    wanted = name.casefold()
    return any(
        animation.id != exclude_id and animation.name.casefold() == wanted
        for animation in character.animations
    )


# ----------------------------------------------------------------- characters


def add_character(
    project: Project,
    *,
    name: str,
    description: str = "",
    art_style: str = "",
    frame_width: int | None = None,
    frame_height: int | None = None,
    pivot: PivotConfig | None = None,
) -> Character:
    try:
        character = Character(
            name=name,
            description=description,
            art_style=art_style,
            frame_width=frame_width,
            frame_height=frame_height,
            pivot=pivot if pivot is not None else PivotConfig(),
        )
    except ValidationError as exc:
        raise _model_error(exc) from exc

    if any(existing.name.casefold() == character.name.casefold() for existing in project.characters):
        raise ProjectValidationError(
            f"A character named '{character.name}' already exists in this project."
        )
    project.characters = [*project.characters, character]
    return character


def update_character(
    project: Project,
    character_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    art_style: str | None = None,
    frame_width: int | None | object = _UNSET,
    frame_height: int | None | object = _UNSET,
    pivot: PivotConfig | None = None,
) -> Character:
    current = get_character(project, character_id)
    changes: dict[str, Any] = {}
    if name is not None:
        changes["name"] = name
    if description is not None:
        changes["description"] = description
    if art_style is not None:
        changes["art_style"] = art_style
    if frame_width is not _UNSET:
        changes["frame_width"] = frame_width
    if frame_height is not _UNSET:
        changes["frame_height"] = frame_height
    if pivot is not None:
        changes["pivot"] = pivot

    payload = current.model_dump(mode="json")
    payload.update(changes)
    payload["updated_at"] = utcnow().isoformat()
    try:
        updated = Character.model_validate(payload)
    except ValidationError as exc:
        raise _model_error(exc) from exc

    if updated.name.casefold() != current.name.casefold() and any(
        other.id != current.id and other.name.casefold() == updated.name.casefold()
        for other in project.characters
    ):
        raise ProjectValidationError(
            f"A character named '{updated.name}' already exists in this project."
        )

    project.characters = [
        updated if character.id == current.id else character
        for character in project.characters
    ]
    return updated


def remove_character(project: Project, character_id: str) -> Character:
    """Remove a character definition; files under ``sources/`` stay on disk."""
    character = get_character(project, character_id)
    project.characters = [
        existing for existing in project.characters if existing.id != character_id
    ]
    return character


def reference_image_path(project: Project, relative_path: str) -> Path:
    return _require_directory(project) / relative_path


def import_reference_images(
    project: Project, character_id: str, sources: Sequence[str | Path]
) -> list[str]:
    """Validate and copy reference images into the character's source folder.

    Original files are never modified. Returns newly appended relative paths.
    """
    project_dir = _require_directory(project).resolve()
    character = get_character(project, character_id)
    source_paths = [Path(source).expanduser() for source in sources]
    if not source_paths:
        raise ProjectValidationError("Choose at least one reference image.")

    inspected = []
    for source in source_paths:
        try:
            inspected.append(inspect_image(source))
        except ImageLoadError as exc:
            raise ProjectValidationError(f"Reference image rejected: {exc}") from exc

    reference_dir = project_dir / SOURCES_DIR / "characters" / character.id / "references"
    try:
        reference_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProjectStorageError(
            f"Could not prepare reference folder for '{character.name}': {exc}"
        ) from exc

    copied: list[Path] = []
    added: list[str] = []
    try:
        for info in inspected:
            destination = unique_path(reference_dir, info.path.name)
            shutil.copy2(info.path, destination)
            copied.append(destination)
            relative = destination.relative_to(project_dir).as_posix()
            if relative not in character.reference_images and relative not in added:
                added.append(relative)
    except OSError as exc:
        for path in copied:
            path.unlink(missing_ok=True)
        raise ProjectStorageError(
            f"Could not copy reference image for '{character.name}': {exc}"
        ) from exc

    if added:
        character.reference_images = [*character.reference_images, *added]
        character.updated_at = utcnow()
    return added


def remove_reference_image(project: Project, character_id: str, relative_path: str) -> None:
    """Stop referencing a reference image; the source file itself is retained."""
    character = get_character(project, character_id)
    if relative_path not in character.reference_images:
        raise ProjectValidationError("Reference image is not attached to this character.")
    character.reference_images = [
        path for path in character.reference_images if path != relative_path
    ]
    character.updated_at = utcnow()


# ----------------------------------------------------------------- animations


def add_animation(
    project: Project,
    character_id: str,
    *,
    name: str,
    fps: int | None = None,
    loop: bool = True,
    playback_direction: PlaybackDirection | str = PlaybackDirection.FORWARD,
) -> Animation:
    character = get_character(project, character_id)
    try:
        direction = PlaybackDirection(playback_direction)
        animation = Animation(
            name=name,
            fps=project.default_fps if fps is None else fps,
            loop=loop,
            playback_direction=direction,
            processing=default_processing_config(project, character),
        )
    except ValidationError as exc:
        raise _model_error(exc) from exc
    except ValueError as exc:
        raise ProjectValidationError(f"Unknown playback direction: {exc}") from exc

    if _animation_name_taken(character, animation.name):
        raise ProjectValidationError(
            f"An animation named '{animation.name}' already exists for '{character.name}'."
        )
    character.animations = [*character.animations, animation]
    character.updated_at = utcnow()
    return animation


def update_animation(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    name: str | None = None,
    fps: int | None = None,
    loop: bool | None = None,
    playback_direction: PlaybackDirection | str | None = None,
) -> Animation:
    character = get_character(project, character_id)
    current = get_animation(character, animation_id)
    changes: dict[str, Any] = {}
    if name is not None:
        changes["name"] = name
    if fps is not None:
        changes["fps"] = fps
    if loop is not None:
        changes["loop"] = loop
    if playback_direction is not None:
        try:
            changes["playback_direction"] = PlaybackDirection(playback_direction).value
        except ValueError as exc:
            raise ProjectValidationError(f"Unknown playback direction: {exc}") from exc

    payload = current.model_dump(mode="json")
    payload.update(changes)
    try:
        updated = Animation.model_validate(payload)
    except ValidationError as exc:
        raise _model_error(exc) from exc

    if updated.name.casefold() != current.name.casefold() and _animation_name_taken(
        character, updated.name, exclude_id=current.id
    ):
        raise ProjectValidationError(
            f"An animation named '{updated.name}' already exists for '{character.name}'."
        )

    character.animations = [
        updated if animation.id == current.id else animation
        for animation in character.animations
    ]
    character.updated_at = utcnow()
    return updated


def _clone_animation_frames(
    project: Project, character_id: str, source: Animation, target: Animation
) -> dict[str, str]:
    """Copy extracted frames to a duplicate animation; returns old->new frame id map."""
    base = _require_directory(project) / WORKING_DIR / character_id
    source_dir = base / source.id / "extracted"
    manifest_path = source_dir / "manifest.json"
    if not manifest_path.is_file():
        return {}

    try:
        manifest = read_json(manifest_path)
    except (OSError, ValueError) as exc:
        raise ProjectStorageError(
            f"Could not read frame manifest for '{source.name}': {exc}"
        ) from exc

    entries_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(manifest, dict) and isinstance(manifest.get("frames"), list):
        for entry in manifest["frames"]:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                entries_by_id[entry["id"]] = entry

    dest_dir = base / target.id / "extracted"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProjectStorageError(f"Could not prepare frame folder for '{target.name}': {exc}") from exc

    new_entries: list[dict[str, Any]] = []
    id_map: dict[str, str] = {}
    used_ids: set[str] = set()
    try:
        for old_id in source.frames:
            entry = entries_by_id.get(old_id)
            if entry is None:
                continue
            old_file = entry.get("file")
            if not isinstance(old_file, str):
                continue
            source_file = source_dir / old_file
            if not source_file.is_file():
                continue

            new_frame_id = new_id()
            while new_frame_id in used_ids:
                new_frame_id = new_id()
            used_ids.add(new_frame_id)

            position = len(new_entries)
            while (dest_dir / f"frame_{position:04d}.png").exists():
                position += 1
            new_file = f"frame_{position:04d}.png"
            shutil.copy2(source_file, dest_dir / new_file)

            id_map[old_id] = new_frame_id
            new_entry = dict(entry)
            duplicate_old = entry.get("duplicate_of")
            new_entry.update(
                id=new_frame_id,
                file=new_file,
                index=len(new_entries),
                duplicate_of=id_map.get(duplicate_old) if isinstance(duplicate_old, str) else None,
            )
            new_entries.append(new_entry)

        if new_entries:
            atomic_write_json(
                dest_dir / "manifest.json",
                {
                    "schema_version": 1,
                    "character_id": character_id,
                    "animation_id": target.id,
                    "updated_at": utcnow().isoformat(),
                    "frames": new_entries,
                },
            )
            target.frames = [entry["id"] for entry in new_entries]
        else:
            shutil.rmtree(dest_dir, ignore_errors=True)
    except BaseException as exc:
        shutil.rmtree(dest_dir, ignore_errors=True)
        if isinstance(exc, (OSError, ValueError)):
            raise ProjectStorageError(
                f"Could not copy frames for animation '{source.name}': {exc}"
            ) from exc
        raise
    return id_map


def duplicate_animation(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    new_name: str | None = None,
) -> Animation:
    """Copy an animation's settings and its extracted frames (when present)."""
    character = get_character(project, character_id)
    source = get_animation(character, animation_id)

    if new_name is None:
        candidate = f"{source.name} Copy"
        suffix = 2
        while _animation_name_taken(character, candidate):
            candidate = f"{source.name} Copy {suffix}"
            suffix += 1
    else:
        candidate = new_name

    try:
        duplicate = Animation(
            name=candidate,
            fps=source.fps,
            loop=source.loop,
            playback_direction=source.playback_direction,
        )
    except ValidationError as exc:
        raise _model_error(exc) from exc

    if _animation_name_taken(character, duplicate.name):
        raise ProjectValidationError(
            f"An animation named '{duplicate.name}' already exists for '{character.name}'."
        )

    processing = source.processing.model_copy(deep=True)
    id_map: dict[str, str] = {}
    if source.frames:
        id_map = _clone_animation_frames(project, character.id, source, duplicate)
    processing.alignment.frame_offsets = {
        id_map[old_id]: offset
        for old_id, offset in processing.alignment.frame_offsets.items()
        if old_id in id_map
    }
    duplicate.processing = processing

    character.animations = [*character.animations, duplicate]
    character.updated_at = utcnow()
    return duplicate


def update_animation_processing(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    background: BackgroundRemovalConfig | None = None,
    normalization: NormalizationConfig | None = None,
    alignment: AlignmentConfig | None = None,
) -> Animation:
    """Replace the processing profile of an animation after full model validation."""
    character = get_character(project, character_id)
    current = get_animation(character, animation_id)
    processing = current.processing.model_copy(deep=True)
    if background is not None:
        processing.background = background
    if normalization is not None:
        processing.normalization = normalization
    if alignment is not None:
        processing.alignment = alignment

    payload = current.model_dump(mode="json")
    payload["processing"] = processing.model_dump(mode="json")
    try:
        updated = Animation.model_validate(payload)
    except ValidationError as exc:
        raise _model_error(exc) from exc

    character.animations = [
        updated if animation.id == current.id else animation
        for animation in character.animations
    ]
    character.updated_at = utcnow()
    return updated


def set_frame_offset(
    project: Project,
    character_id: str,
    animation_id: str,
    frame_id: str,
    x: int,
    y: int,
) -> Animation:
    """Set (or clear, for 0,0) the manual alignment offset of one frame."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    if frame_id not in animation.frames:
        raise ProjectValidationError(f"Frame not found in animation: '{frame_id}'.")
    try:
        alignment = animation.processing.alignment.model_copy(deep=True)
        if x == 0 and y == 0:
            alignment.frame_offsets.pop(frame_id, None)
        else:
            alignment.frame_offsets[frame_id] = FrameOffset(x=x, y=y)
    except ValidationError as exc:
        raise _model_error(exc) from exc
    return update_animation_processing(
        project, character_id, animation_id, alignment=alignment
    )


def clear_frame_offsets(
    project: Project, character_id: str, animation_id: str
) -> Animation:
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    alignment = animation.processing.alignment.model_copy(deep=True)
    alignment.frame_offsets = {}
    return update_animation_processing(
        project, character_id, animation_id, alignment=alignment
    )


def remove_animation(project: Project, character_id: str, animation_id: str) -> Animation:
    """Remove an animation definition; generated files stay on disk."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    character.animations = [
        existing for existing in character.animations if existing.id != animation_id
    ]
    character.updated_at = utcnow()
    return animation
