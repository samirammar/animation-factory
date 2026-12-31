"""Clip recipes kept inside a project.

The New clip screen saves each recipe as
``recipes/<character>/<animation>.json`` with paths relative to the project
folder, so the same file can be rebuilt later from the app or with
``komaya build``. Pose guides, videos and sprite sheets are copied into the
character's source folder; originals are never touched.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from ..processing.image_loader import ImageLoadError, inspect_image
from ..processing.sheet_cutter import SHEET_IMAGE_TYPES
from ..utils.files import atomic_write_json, slugify, unique_path
from .character_service import get_character
from .constants import SOURCES_DIR
from .models import Project
from .pipeline_service import VIDEO_FILE_TYPES, ClipRecipe
from .project_manager import ProjectStorageError, ProjectValidationError

RECIPES_DIR = "recipes"


@dataclass(frozen=True)
class SavedRecipe:
    path: Path
    recipe: ClipRecipe


def _project_dir(project: Project) -> Path:
    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    return Path(project.directory)


def recipe_path(project: Project, character: str, animation: str) -> Path:
    return (
        _project_dir(project)
        / RECIPES_DIR
        / slugify(character, fallback="character")
        / f"{slugify(animation, fallback='clip')}.json"
    )


def save_recipe(project: Project, recipe: ClipRecipe) -> Path:
    """Write the recipe atomically; returns its path."""
    path = recipe_path(project, recipe.character, recipe.animation)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, recipe.model_dump(mode="json", exclude_defaults=False))
    except OSError as exc:
        raise ProjectStorageError(f"Could not save the clip recipe: {exc}") from exc
    return path


def list_recipes(project: Project) -> list[SavedRecipe]:
    """Recipes saved in the project, newest first. Unreadable files are skipped."""
    root = _project_dir(project) / RECIPES_DIR
    if not root.is_dir():
        return []
    found: list[SavedRecipe] = []
    for path in sorted(root.glob("*/*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            recipe = ClipRecipe.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, ValidationError):
            continue
        found.append(SavedRecipe(path, recipe))
    return found


def import_pose_guide(project: Project, character_id: str, source: str | Path) -> str:
    """Copy a pose guide image into the character's folder; returns its project-relative path."""
    project_dir = _project_dir(project).resolve()
    character = get_character(project, character_id)
    try:
        info = inspect_image(Path(source).expanduser())
    except ImageLoadError as exc:
        raise ProjectValidationError(f"Pose guide rejected: {exc}") from exc
    folder = project_dir / SOURCES_DIR / "characters" / character.id / "poses"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        destination = unique_path(folder, info.path.name)
        shutil.copy2(info.path, destination)
    except OSError as exc:
        raise ProjectStorageError(f"Could not copy the pose guide: {exc}") from exc
    return destination.relative_to(project_dir).as_posix()


def import_video(project: Project, character_id: str, source: str | Path) -> str:
    """Copy a video file into the character's folder; returns its project-relative path."""
    project_dir = _project_dir(project).resolve()
    character = get_character(project, character_id)
    path = Path(source).expanduser()
    if path.suffix.lower() not in VIDEO_FILE_TYPES:
        raise ProjectValidationError("Choose an .mp4, .mov, .m4v or .webm video.")
    if not path.is_file():
        raise ProjectValidationError(f"Video not found: {path}")
    folder = project_dir / SOURCES_DIR / "characters" / character.id / "videos"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        destination = unique_path(folder, path.name)
        shutil.copy2(path, destination)
    except OSError as exc:
        raise ProjectStorageError(f"Could not copy the video: {exc}") from exc
    return destination.relative_to(project_dir).as_posix()


def import_sheet(project: Project, character_id: str, source: str | Path) -> str:
    """Copy a sprite sheet image into the character's folder; returns its project-relative path."""
    project_dir = _project_dir(project).resolve()
    character = get_character(project, character_id)
    path = Path(source).expanduser()
    if path.suffix.lower() not in SHEET_IMAGE_TYPES:
        raise ProjectValidationError("Choose a .png, .jpg, .jpeg or .webp sprite sheet.")
    try:
        inspect_image(path)
    except ImageLoadError as exc:
        raise ProjectValidationError(str(exc)) from exc
    folder = project_dir / SOURCES_DIR / "characters" / character.id / "sheets"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        destination = unique_path(folder, path.name)
        shutil.copy2(path, destination)
    except OSError as exc:
        raise ProjectStorageError(f"Could not copy the sheet: {exc}") from exc
    return destination.relative_to(project_dir).as_posix()


__all__ = [
    "RECIPES_DIR",
    "SavedRecipe",
    "import_pose_guide",
    "import_sheet",
    "import_video",
    "list_recipes",
    "recipe_path",
    "save_recipe",
]
