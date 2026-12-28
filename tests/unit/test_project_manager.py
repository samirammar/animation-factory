from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from animation_factory.core.config import SettingsStore
from animation_factory.core.constants import (
    PROJECT_FILE_NAME,
    PROJECT_SCHEMA_VERSION,
    PROJECT_SUBDIRS,
)
from animation_factory.core.events import AppEvent, EventBus
from animation_factory.core.models import (
    Animation,
    Character,
    ExportFormat,
    ExportRecord,
    JobStatus,
    ProcessingJob,
    Project,
)
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectNotFoundError,
    ProjectStorageError,
    ProjectValidationError,
)


def test_create_project_builds_workspace_and_recent_entry(
    manager: ProjectManager, settings_store: SettingsStore, tmp_path: Path
) -> None:
    project = manager.create_project(
        "Ahmose Demo",
        description="Hero sprite set",
        frame_width=96,
        frame_height=64,
        default_fps=15,
        default_export_format=ExportFormat.PNG_FRAMES,
    )

    expected_dir = (tmp_path / "projects" / "ahmose-demo").resolve()
    assert project.directory == expected_dir
    assert expected_dir.is_dir()
    for subdir in PROJECT_SUBDIRS:
        assert (expected_dir / subdir).is_dir()

    project_file = expected_dir / PROJECT_FILE_NAME
    assert project_file.is_file()
    stored = json.loads(project_file.read_text(encoding="utf-8"))
    assert stored["name"] == "Ahmose Demo"
    assert stored["schema_version"] == PROJECT_SCHEMA_VERSION
    assert stored["frame_width"] == 96
    assert stored["frame_height"] == 64
    assert stored["default_fps"] == 15
    assert stored["default_export_format"] == "png_frames"
    assert "directory" not in stored

    recent = settings_store.settings.recent_projects
    assert len(recent) == 1
    assert recent[0].path == expected_dir
    assert recent[0].name == "Ahmose Demo"
    assert settings_store.settings.last_project_path == expected_dir


def test_create_project_avoids_directory_collisions(
    manager: ProjectManager, tmp_path: Path
) -> None:
    root = tmp_path / "custom-root"
    first = manager.create_project("Hero", parent_dir=root)
    second = manager.create_project("Hero", parent_dir=root)
    third = manager.create_project("hero!", parent_dir=root)

    assert first.directory == (root / "hero").resolve()
    assert second.directory == (root / "hero-2").resolve()
    assert third.directory == (root / "hero-3").resolve()

    # Independent project files.
    assert json.loads((second.directory / PROJECT_FILE_NAME).read_text())["id"] != first.id
    assert json.loads((third.directory / PROJECT_FILE_NAME).read_text())["id"] != second.id


def test_create_project_uses_settings_root(
    manager: ProjectManager, settings_store: SettingsStore, tmp_path: Path
) -> None:
    settings_store.settings.default_projects_root = tmp_path / "workspace-root"
    project = manager.create_project("From Settings")
    assert project.directory is not None
    assert project.directory.parent == (tmp_path / "workspace-root").resolve()


def test_create_project_validation_error_creates_nothing(
    manager: ProjectManager, tmp_path: Path
) -> None:
    root = tmp_path / "should-not-exist"
    with pytest.raises(ProjectValidationError):
        manager.create_project("   ", parent_dir=root)
    with pytest.raises(ProjectValidationError):
        manager.create_project("Hero", parent_dir=root, default_fps=0)

    assert not root.exists()


def test_create_project_when_parent_is_a_file_raises_storage_error(
    manager: ProjectManager, tmp_path: Path
) -> None:
    parent_file = tmp_path / "not-a-dir"
    parent_file.write_text("x", encoding="utf-8")

    with pytest.raises(ProjectStorageError):
        manager.create_project("Hero", parent_dir=parent_file)


def test_save_and_open_roundtrip(manager: ProjectManager, tmp_path: Path) -> None:
    project = manager.create_project("Roundtrip")
    assert project.directory is not None
    project.characters.append(
        Character(
            name="Ahmose",
            description="Spear wielder",
            art_style="pixel art",
            animations=[
                Animation(name="Idle", fps=8, frames=["f1", "f2"]),
                Animation(name="Attack", fps=12, loop=False),
            ],
        )
    )
    project.export_history.append(
        ExportRecord(destination="exports/godot", character_names=["Ahmose"], animation_count=2)
    )

    manager.save_project(project)
    assert project.updated_at.tzinfo is not None
    stored = json.loads((project.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8"))
    assert datetime.fromisoformat(stored["updated_at"]) == project.updated_at
    assert len(stored["characters"]) == 1
    assert stored["characters"][0]["animations"][0]["name"] == "Idle"

    opened_from_dir = manager.open_project(project.directory)
    opened_from_file = manager.open_project(project.directory / PROJECT_FILE_NAME)
    for opened in (opened_from_dir, opened_from_file):
        assert opened.directory == project.directory.resolve()
        assert opened.characters == project.characters
        assert opened.export_history == project.export_history
        assert opened.updated_at == project.updated_at
        assert opened.created_at == project.created_at


def test_open_recreates_missing_workspace_subdirs(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project = manager.create_project("Layout Recovery")
    assert project.directory is not None
    for subdir in PROJECT_SUBDIRS:
        (project.directory / subdir).rmdir()

    opened = manager.open_project(project.directory)

    assert opened.directory is not None
    for subdir in PROJECT_SUBDIRS:
        assert (opened.directory / subdir).is_dir()


def test_open_missing_project_raises_not_found(
    manager: ProjectManager, tmp_path: Path
) -> None:
    with pytest.raises(ProjectNotFoundError):
        manager.open_project(tmp_path / "nowhere")
    with pytest.raises(ProjectNotFoundError):
        manager.open_project(tmp_path / "nowhere" / PROJECT_FILE_NAME)


def test_open_invalid_project_files_raise_validation_errors(
    manager: ProjectManager, tmp_path: Path
) -> None:
    bad_json = tmp_path / "bad-json"
    bad_json.mkdir()
    (bad_json / PROJECT_FILE_NAME).write_text("{ broken", encoding="utf-8")
    with pytest.raises(ProjectValidationError, match="not valid JSON"):
        manager.open_project(bad_json)

    not_object = tmp_path / "list"
    not_object.mkdir()
    (not_object / PROJECT_FILE_NAME).write_text("[]", encoding="utf-8")
    with pytest.raises(ProjectValidationError, match="project object"):
        manager.open_project(not_object)

    invalid = tmp_path / "invalid"
    invalid.mkdir()
    (invalid / PROJECT_FILE_NAME).write_text(
        json.dumps({"name": "", "unexpected": 1}), encoding="utf-8"
    )
    with pytest.raises(ProjectValidationError):
        manager.open_project(invalid)


def test_open_marks_running_jobs_interrupted(manager: ProjectManager) -> None:
    project = manager.create_project("Job Recovery")
    assert project.directory is not None
    running = ProcessingJob(
        label="Normalize Walk", stage="normalization", status=JobStatus.RUNNING, progress=0.4
    )
    pending = ProcessingJob(label="Export Idle", stage="godot_export")
    project.processing_jobs.extend([running, pending])
    manager.save_project(project)

    reopened = manager.open_project(project.directory)

    assert reopened.processing_jobs[0].status is JobStatus.INTERRUPTED
    assert reopened.processing_jobs[0].error is not None
    assert "interrupted" in reopened.processing_jobs[0].error.lower()
    assert reopened.processing_jobs[1].status is JobStatus.PENDING
    stored = json.loads((project.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8"))
    assert stored["processing_jobs"][0]["status"] == "interrupted"


def test_save_rejects_invalid_nested_data_and_keeps_existing_file(
    manager: ProjectManager,
) -> None:
    project = manager.create_project("Valid Project")
    assert project.directory is not None
    project_file = project.directory / PROJECT_FILE_NAME
    original = project_file.read_text(encoding="utf-8")

    project.characters.append({"name": "   "})  # type: ignore[arg-type]
    with pytest.raises(ProjectValidationError):
        manager.save_project(project)

    assert project_file.read_text(encoding="utf-8") == original
    assert sorted(path.name for path in project.directory.glob("*.tmp")) == []
    assert sorted(path.name for path in project.directory.glob(".*.tmp")) == []


def test_save_storage_failure_preserves_project_file(
    manager: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = manager.create_project("Protected")
    assert project.directory is not None
    project_file = project.directory / PROJECT_FILE_NAME
    original = project_file.read_text(encoding="utf-8")

    def failing_replace(src: object, dst: object) -> None:
        raise OSError("read-only filesystem")

    from animation_factory.utils import files as file_utils

    monkeypatch.setattr(file_utils.os, "replace", failing_replace)
    project.description = "Changed"
    with pytest.raises(ProjectStorageError, match="Could not write project file"):
        manager.save_project(project)

    monkeypatch.undo()
    assert project_file.read_text(encoding="utf-8") == original


def test_duplicate_project_creates_independent_copy(
    manager: ProjectManager, settings_store: SettingsStore
) -> None:
    original = manager.create_project("Hero")
    assert original.directory is not None
    original.characters.append(Character(name="Ahmose", animations=[Animation(name="Idle")]))
    original.processing_jobs.append(ProcessingJob(label="Old job", stage="extraction"))
    original.export_history.append(ExportRecord(destination="exports/old"))
    manager.save_project(original)

    source_asset = original.directory / "sources" / "hero.png"
    source_asset.write_bytes(b"fake-png")
    source_snapshot = (original.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8")

    duplicate = manager.duplicate_project(original, new_name="Hero Variant")

    assert duplicate.directory is not None
    assert duplicate.directory == (original.directory.parent / "hero-variant").resolve()
    assert duplicate.id != original.id
    assert duplicate.name == "Hero Variant"
    assert duplicate.characters == original.characters
    assert duplicate.processing_jobs == []
    assert duplicate.export_history == []
    assert (duplicate.directory / "sources" / "hero.png").read_bytes() == b"fake-png"

    # The copy and the original are independent.
    (original.directory / "sources" / "hero.png").write_bytes(b"changed")
    assert (duplicate.directory / "sources" / "hero.png").read_bytes() == b"fake-png"
    assert (original.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8") == source_snapshot

    stored = json.loads((duplicate.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8"))
    assert stored["id"] == duplicate.id
    assert stored["name"] == "Hero Variant"
    assert stored["export_history"] == []
    assert stored["processing_jobs"] == []
    assert settings_store.settings.recent_projects[0].path == duplicate.directory
    assert settings_store.settings.recent_projects[0].name == "Hero Variant"


def test_duplicate_project_default_name_and_collision(manager: ProjectManager) -> None:
    original = manager.create_project("Hero")
    first_copy = manager.duplicate_project(original)
    second_copy = manager.duplicate_project(original)

    assert first_copy.name == "Hero Copy"
    assert second_copy.name == "Hero Copy"
    assert first_copy.directory != second_copy.directory
    assert first_copy.directory is not None and first_copy.directory.name == "hero-copy"
    assert second_copy.directory is not None and second_copy.directory.name == "hero-copy-2"


def test_duplicate_project_rejects_copy_inside_source(manager: ProjectManager) -> None:
    project = manager.create_project("Hero")
    assert project.directory is not None
    with pytest.raises(ProjectStorageError, match="inside its own folder"):
        manager.duplicate_project(project, parent_dir=project.directory)
    with pytest.raises(ProjectStorageError, match="inside its own folder"):
        manager.duplicate_project(project, parent_dir=project.directory / "sources")


def test_duplicate_project_requires_saved_project(manager: ProjectManager) -> None:
    with pytest.raises(ProjectStorageError):
        manager.duplicate_project(Project(name="Unsaved"))


def test_duplicate_rejects_invalid_new_name(manager: ProjectManager) -> None:
    project = manager.create_project("Hero")
    with pytest.raises(ProjectValidationError):
        manager.duplicate_project(project, new_name="   ")


def test_import_project_registers_external_project(
    manager: ProjectManager,
    settings_store: SettingsStore,
    tmp_path: Path,
) -> None:
    external_dir = tmp_path / "external" / "imported-hero"
    external_dir.mkdir(parents=True)
    external_project = Project(name="Imported Hero")
    (external_dir / PROJECT_FILE_NAME).write_text(
        external_project.model_dump_json(indent=2), encoding="utf-8"
    )

    imported = manager.import_project(external_dir / PROJECT_FILE_NAME)

    assert imported.id == external_project.id
    assert imported.directory == external_dir.resolve()
    assert settings_store.settings.recent_projects[0].path == external_dir.resolve()
    # Importing adds workspace folders inside the imported project.
    assert (external_dir / "sources").is_dir()


def test_remove_recent_does_not_delete_project_folder(
    manager: ProjectManager, settings_store: SettingsStore
) -> None:
    project = manager.create_project("Keep Me")
    assert project.directory is not None

    manager.remove_recent(project.directory)

    assert settings_store.settings.recent_projects == []
    assert (project.directory / PROJECT_FILE_NAME).is_file()


def test_events_emitted_on_project_lifecycle(
    manager: ProjectManager, event_bus: EventBus
) -> None:
    seen: list[tuple[AppEvent, object]] = []
    for event in AppEvent:
        event_bus.subscribe(event, lambda payload, ev=event: seen.append((ev, payload)))

    project = manager.create_project("Live Events")
    manager.save_project(project)
    manager.open_project(project.directory)
    manager.duplicate_project(project)
    manager.remove_recent(project.directory)

    events = [event for event, _ in seen]
    assert events.count(AppEvent.PROJECT_OPENED) == 3
    assert events.count(AppEvent.PROJECT_SAVED) == 1
    assert events.count(AppEvent.RECENTS_CHANGED) == 4
    assert all(isinstance(payload, Project) for event, payload in seen if event is AppEvent.PROJECT_OPENED)


def test_rename_through_save_updates_recent_display_name(
    manager: ProjectManager, settings_store: SettingsStore
) -> None:
    project = manager.create_project("Old Name")
    project.name = "New Name"
    manager.save_project(project)

    assert settings_store.settings.recent_projects[0].name == "New Name"
