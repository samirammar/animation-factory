"""Project creation, persistence, duplication, import, and recent-project tracking."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..utils.files import atomic_write_json, read_json, slugify
from .config import SettingsStore
from .constants import (
    DEFAULT_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    PROJECT_FILE_NAME,
    PROJECT_SCHEMA_VERSION,
    PROJECT_SUBDIRS,
    WORKING_DIR,
)
from .events import AppEvent, EventBus
from .models import (
    Character,
    ExportFormat,
    ExportRecord,
    FrameMeta,
    JobStatus,
    ProcessingJob,
    Project,
    TargetEngine,
    new_id,
    utcnow,
)


logger = logging.getLogger(__name__)


class ProjectError(Exception):
    """Base class for expected project operation failures."""


class ProjectNotFoundError(ProjectError):
    """The requested project file or folder does not exist."""


class ProjectValidationError(ProjectError):
    """Project data failed validation."""


class ProjectStorageError(ProjectError):
    """Reading or writing project files failed."""


def format_validation_error(exc: ValidationError) -> str:
    messages: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"]
        messages.append(f"{location}: {message}" if location else message)
    return "; ".join(messages) or "Invalid project data."


class ProjectManager:
    """Coordinates project workspaces on disk and recent-project bookkeeping."""

    def __init__(self, settings_store: SettingsStore, event_bus: EventBus | None = None) -> None:
        self._settings_store = settings_store
        self._events = event_bus

    @property
    def settings_store(self) -> SettingsStore:
        return self._settings_store

    # ------------------------------------------------------------------ create

    def create_project(
        self,
        name: str,
        *,
        parent_dir: str | Path | None = None,
        description: str = "",
        target_engine: TargetEngine = TargetEngine.GODOT_4,
        frame_width: int = DEFAULT_FRAME_WIDTH,
        frame_height: int = DEFAULT_FRAME_HEIGHT,
        default_fps: int = DEFAULT_FPS,
        default_export_format: ExportFormat = ExportFormat.SPRITE_SHEETS,
    ) -> Project:
        """Create a new project folder, its workspace layout, and ``project.json``."""
        try:
            project = Project(
                name=name,
                description=description,
                target_engine=target_engine,
                frame_width=frame_width,
                frame_height=frame_height,
                default_fps=default_fps,
                default_export_format=default_export_format,
            )
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc

        if parent_dir is None:
            root = Path(self._settings_store.settings.default_projects_root).expanduser()
        else:
            root = Path(parent_dir).expanduser()

        directory = self._allocate_project_dir(root, project.name)
        project.directory = directory
        try:
            self._ensure_layout(directory)
            self._write_project_file(project, touch=False)
        except ProjectError:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        except OSError as exc:
            shutil.rmtree(directory, ignore_errors=True)
            raise ProjectStorageError(
                f"Could not create project in '{directory}': {exc}"
            ) from exc

        self._settings_store.record_recent_project(directory, project.name)
        self._emit(AppEvent.RECENTS_CHANGED)
        self._emit(AppEvent.PROJECT_OPENED, project)
        return project

    # -------------------------------------------------------------- open/import

    def open_project(self, path: str | Path) -> Project:
        """Load a project from a ``project.json`` file or its folder."""
        project_file = self._resolve_project_file(path)
        try:
            data: Any = read_json(project_file)
        except FileNotFoundError as exc:
            raise ProjectNotFoundError(f"Project file not found: {project_file}") from exc
        except OSError as exc:
            raise ProjectStorageError(f"Could not read project file '{project_file}': {exc}") from exc
        except ValueError as exc:
            raise ProjectValidationError(
                f"Project file '{project_file}' is not valid JSON: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise ProjectValidationError(
                f"Project file '{project_file}' does not contain a project object."
            )
        try:
            project = Project.model_validate(data)
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc

        directory = project_file.parent.resolve()
        project.directory = directory
        try:
            self._ensure_layout(directory)
        except OSError as exc:
            raise ProjectStorageError(
                f"Could not prepare project folders in '{directory}': {exc}"
            ) from exc

        migrated = self._migrate_project(project)
        if migrated or self._mark_interrupted_jobs(project):
            self._write_project_file(project, touch=False)

        self._settings_store.record_recent_project(directory, project.name)
        self._emit(AppEvent.RECENTS_CHANGED)
        self._emit(AppEvent.PROJECT_OPENED, project)
        return project

    def import_project(self, path: str | Path) -> Project:
        """Bring an existing project from anywhere into the workspace and recents.

        An imported project keeps its original folder; only the recent-project
        list is updated, so files are never copied or modified unexpectedly.
        """
        return self.open_project(path)

    # -------------------------------------------------------------------- save

    def save_project(self, project: Project) -> None:
        """Validate and atomically persist ``project.json``."""
        if project.directory is None:
            raise ProjectStorageError("Project is not bound to a folder.")
        if not project.directory.is_dir():
            raise ProjectStorageError(f"Project folder does not exist: {project.directory}")
        self._write_project_file(project)
        # Keep the display name in sync for recent-project entries.
        entry = next(
            (
                recent
                for recent in self._settings_store.settings.recent_projects
                if self._same_path(recent.path, project.directory)
            ),
            None,
        )
        if entry is not None and entry.name != project.name:
            self._settings_store.record_recent_project(project.directory, project.name)
        self._emit(AppEvent.PROJECT_SAVED, project)

    # --------------------------------------------------------------- duplicate

    def duplicate_project(
        self,
        project: Project,
        *,
        new_name: str | None = None,
        parent_dir: str | Path | None = None,
    ) -> Project:
        """Copy a project workspace under a new name, id, and folder."""
        if project.directory is None:
            raise ProjectStorageError("Only a saved project can be duplicated.")
        source = project.directory.resolve()
        if not source.is_dir():
            raise ProjectStorageError(f"Project folder does not exist: {source}")

        proposed_name = new_name if new_name is not None else f"{project.name} Copy"
        try:
            name = Project(name=proposed_name).name
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc

        parent = Path(parent_dir).expanduser() if parent_dir is not None else source.parent
        resolved_parent = parent.resolve()
        if resolved_parent == source or source in resolved_parent.parents:
            raise ProjectStorageError("Cannot duplicate a project inside its own folder.")

        target = self._allocate_project_dir(parent, name)
        try:
            shutil.copytree(source, target, dirs_exist_ok=True)
            duplicate = project.model_copy(deep=True)
            duplicate.id = new_id()
            duplicate.name = name
            now = utcnow()
            duplicate.created_at = now
            duplicate.updated_at = now
            duplicate.processing_jobs = []
            duplicate.export_history = []
            duplicate.directory = target
            self._write_project_file(duplicate, touch=False)
        except ProjectError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        except (OSError, ValueError) as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise ProjectStorageError(f"Could not duplicate project '{project.name}': {exc}") from exc

        self._settings_store.record_recent_project(target, duplicate.name)
        self._emit(AppEvent.RECENTS_CHANGED)
        self._emit(AppEvent.PROJECT_OPENED, duplicate)
        return duplicate

    # ----------------------------------------------------------------- recents

    def remove_recent(self, path: str | Path) -> None:
        """Forget a recent entry without touching the project folder."""
        self._settings_store.remove_recent_project(path)
        self._emit(AppEvent.RECENTS_CHANGED)

    # ---------------------------------------------------------------- internals

    def _emit(self, event: AppEvent, payload: Any = None) -> None:
        if self._events is not None:
            self._events.emit(event, payload)

    @staticmethod
    def _same_path(left: Path, right: Path) -> bool:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()

    @staticmethod
    def _resolve_project_file(path: str | Path) -> Path:
        candidate = Path(path).expanduser()
        if candidate.is_dir() or candidate.suffix.lower() != ".json":
            candidate = candidate / PROJECT_FILE_NAME
        if not candidate.is_file():
            raise ProjectNotFoundError(f"No project found at: {candidate}")
        return candidate.resolve()

    @staticmethod
    def _allocate_project_dir(parent: Path, project_name: str) -> Path:
        base = slugify(project_name)
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ProjectStorageError(
                f"Could not create projects folder '{parent}': {exc}"
            ) from exc
        index = 1
        while True:
            candidate = parent / (base if index == 1 else f"{base}-{index}")
            try:
                candidate.mkdir(exist_ok=False)
            except FileExistsError:
                index += 1
                continue
            except OSError as exc:
                raise ProjectStorageError(
                    f"Could not create project folder '{candidate}': {exc}"
                ) from exc
            return candidate.resolve()

    @staticmethod
    def _migrate_project(project: Project) -> bool:
        """Upgrade older project files in memory; returns True when changed.

        Schema 1 stored only ordered frame ids. Schema 2 adds ``frame_meta``
        populated from the extracted frame manifest when available; files that
        are absent simply get default metadata so old projects never fail to open.
        """
        if project.schema_version >= PROJECT_SCHEMA_VERSION:
            return False
        if project.schema_version < 2:
            for character in project.characters:
                for animation in character.animations:
                    manifest_entries: dict[str, dict[str, Any]] = {}
                    extracted_relative = (
                        f"{WORKING_DIR}/{character.id}/{animation.id}/extracted"
                    )
                    if project.directory is not None:
                        manifest_file = (
                            project.directory / extracted_relative / "manifest.json"
                        )
                        if manifest_file.is_file():
                            try:
                                data = read_json(manifest_file)
                            except (OSError, ValueError) as exc:
                                logger.warning(
                                    "Could not read frame manifest during migration '%s': %s",
                                    manifest_file,
                                    exc,
                                )
                                data = None
                            if isinstance(data, dict) and isinstance(
                                data.get("frames"), list
                            ):
                                for entry in data["frames"]:
                                    if isinstance(entry, dict) and isinstance(
                                        entry.get("id"), str
                                    ):
                                        manifest_entries[entry["id"]] = entry
                    migrated_meta: dict[str, FrameMeta] = {}
                    for frame_id in animation.frames:
                        existing = animation.frame_meta.get(frame_id)
                        if existing is not None:
                            migrated_meta[frame_id] = existing
                            continue
                        entry = manifest_entries.get(frame_id)
                        if entry is not None and isinstance(entry.get("file"), str):
                            width = entry.get("width")
                            height = entry.get("height")
                            source_file = entry.get("source_file")
                            migrated_meta[frame_id] = FrameMeta(
                                source_path=(
                                    source_file if isinstance(source_file, str) else None
                                ),
                                extracted_path=(
                                    f"{extracted_relative}/{entry['file']}"
                                ),
                                width=width if isinstance(width, int) else None,
                                height=height if isinstance(height, int) else None,
                            )
                        else:
                            migrated_meta[frame_id] = FrameMeta()
                    animation.frame_meta = migrated_meta
            project.schema_version = 2
        project.schema_version = PROJECT_SCHEMA_VERSION
        return True

    @staticmethod
    def _ensure_layout(directory: Path) -> None:
        for subdir in PROJECT_SUBDIRS:
            (directory / subdir).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _mark_interrupted_jobs(project: Project) -> bool:
        changed = False
        for job in project.processing_jobs:
            if job.status is JobStatus.RUNNING:
                job.status = JobStatus.INTERRUPTED
                job.error = (
                    job.error
                    or "Interrupted: the application closed while this job was running."
                )
                job.updated_at = utcnow()
                changed = True
        return changed

    def _write_project_file(self, project: Project, *, touch: bool = True) -> None:
        if project.directory is None:
            raise ProjectStorageError("Project is not bound to a folder.")
        if not project.directory.is_dir():
            raise ProjectStorageError(f"Project folder does not exist: {project.directory}")
        payload = project.model_dump(mode="json", exclude={"directory"})
        if touch:
            payload["updated_at"] = utcnow().isoformat()
        try:
            normalized = Project.model_validate(payload)
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc
        try:
            atomic_write_json(
                project.directory / PROJECT_FILE_NAME,
                normalized.model_dump(mode="json", exclude={"directory"}),
            )
        except OSError as exc:
            raise ProjectStorageError(
                f"Could not write project file for '{project.name}': {exc}"
            ) from exc
        if touch:
            # Keep in-memory objects in sync with what was written. Only replace a
            # list when it contained raw values; valid model objects keep identity so
            # callers holding a Character/Animation reference stay current.
            if any(not isinstance(item, Character) for item in project.characters):
                project.characters = normalized.characters
            if any(not isinstance(item, ExportRecord) for item in project.export_history):
                project.export_history = normalized.export_history
            if any(not isinstance(item, ProcessingJob) for item in project.processing_jobs):
                project.processing_jobs = normalized.processing_jobs
            project.updated_at = normalized.updated_at
