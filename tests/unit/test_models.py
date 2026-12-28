from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from animation_factory.core.constants import (
    DEFAULT_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    PROJECT_SCHEMA_VERSION,
)
from animation_factory.core.models import (
    Animation,
    AppSettings,
    Character,
    ExportFormat,
    ExportRecord,
    JobStatus,
    PivotConfig,
    PivotMode,
    PlaybackDirection,
    ProcessingJob,
    Project,
    TargetEngine,
    utcnow,
)


def test_project_defaults() -> None:
    project = Project(name="  Ahmose  ")

    assert project.name == "Ahmose"
    assert project.schema_version == PROJECT_SCHEMA_VERSION
    assert project.target_engine is TargetEngine.GODOT_4
    assert project.target_engine.label == "Godot 4"
    assert project.frame_width == DEFAULT_FRAME_WIDTH
    assert project.frame_height == DEFAULT_FRAME_HEIGHT
    assert project.default_fps == DEFAULT_FPS
    assert project.default_export_format is ExportFormat.SPRITE_SHEETS
    assert project.created_at.tzinfo is not None
    assert project.directory is None
    assert project.character_count == 0
    assert project.animation_count == 0
    assert project.processed_frame_count == 0
    assert project.pending_jobs == []


@pytest.mark.parametrize("bad_name", ["", "   ", "x" * 81])
def test_project_name_validation(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        Project(name=bad_name)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("frame_width", 7),
        ("frame_width", 4097),
        ("frame_height", 0),
        ("default_fps", 0),
        ("default_fps", 121),
    ],
)
def test_project_numeric_bounds(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Project(name="Hero", **{field: value})


def test_unknown_project_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Project.model_validate({"name": "Hero", "mystery": True})


def test_project_rejects_future_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema version"):
        Project.model_validate({"name": "Hero", "schema_version": PROJECT_SCHEMA_VERSION + 1})


def test_duplicate_character_ids_and_names_rejected() -> None:
    with pytest.raises(ValidationError, match="Duplicate character ID"):
        Project(name="P", characters=[Character(id="same", name="A"), Character(id="same", name="B")])

    with pytest.raises(ValidationError, match="Duplicate character name"):
        Project(name="P", characters=[Character(name="Ahmose"), Character(name="ahmose")])


def test_pivot_config_modes() -> None:
    assert PivotConfig().mode is PivotMode.BOTTOM_CENTER
    center = PivotConfig(mode=PivotMode.CENTER)
    assert center.x is None

    custom = PivotConfig(mode=PivotMode.CUSTOM, x=0.5, y=1.0)
    assert custom.x == 0.5

    with pytest.raises(ValidationError, match="Custom pivot"):
        PivotConfig(mode=PivotMode.CUSTOM)
    with pytest.raises(ValidationError):
        PivotConfig(mode=PivotMode.CUSTOM, x=1.5, y=0.5)


def test_animation_validation() -> None:
    animation = Animation(name=" Walk ", frames=[" f1 ", "f2"])
    assert animation.name == "Walk"
    assert animation.fps == DEFAULT_FPS
    assert animation.loop is True
    assert animation.playback_direction is PlaybackDirection.FORWARD
    assert animation.frames == ["f1", "f2"]

    reverse = Animation(name="Run", fps=24, loop=False, playback_direction=PlaybackDirection.REVERSE)
    assert reverse.playback_direction.label == "Reverse"

    with pytest.raises(ValidationError):
        Animation(name="Walk", fps=0)
    with pytest.raises(ValidationError):
        Animation(name="Walk", fps=121)
    with pytest.raises(ValidationError, match="unique"):
        Animation(name="Walk", frames=["a", "a"])
    with pytest.raises(ValidationError, match="blank"):
        Animation(name="Walk", frames=["a", "  "])


def test_character_validation() -> None:
    character = Character(
        name="Ahmose",
        frame_width=96,
        frame_height=96,
        animations=[Animation(name="Idle"), Animation(name="Walk")],
    )
    assert character.pivot.mode is PivotMode.BOTTOM_CENTER
    assert len(character.animations) == 2

    with pytest.raises(ValidationError, match="set together"):
        Character(name="Ahmose", frame_width=96)
    with pytest.raises(ValidationError, match="Duplicate animation name"):
        Character(name="Ahmose", animations=[Animation(name="Idle"), Animation(name="idle")])
    with pytest.raises(ValidationError, match="Duplicate animation ID"):
        Character(
            name="Ahmose",
            animations=[Animation(id="dup", name="Idle"), Animation(id="dup", name="Walk")],
        )


def test_processing_job_and_export_record() -> None:
    job = ProcessingJob(label="Normalize Walk", stage="normalization")
    assert job.status is JobStatus.PENDING
    assert job.progress == 0.0

    record = ExportRecord(
        format=ExportFormat.PNG_FRAMES,
        destination="exports/godot",
        character_names=["Ahmose"],
        animation_count=2,
        frame_count=12,
    )
    assert record.format.label == "Individual PNG frames"


def test_project_stats_and_recent_exports() -> None:
    base_time = utcnow()
    first = ExportRecord(
        destination="a", animation_count=1, frame_count=4, created_at=base_time
    )
    second = ExportRecord(
        destination="b", animation_count=2, frame_count=8, created_at=base_time + timedelta(minutes=5)
    )
    project = Project(
        name="Demo",
        characters=[
            Character(
                name="Ahmose",
                animations=[Animation(name="Idle", frames=["f1", "f2"]), Animation(name="Walk")],
            ),
            Character(name="Anubis", animations=[Animation(name="Idle", frames=["f3"])]),
        ],
        export_history=[first, second],
        processing_jobs=[
            ProcessingJob(label="Job A", stage="extraction"),
            ProcessingJob(label="Job B", stage="normalization", status=JobStatus.COMPLETED),
        ],
    )

    assert project.character_count == 2
    assert project.animation_count == 3
    assert project.processed_frame_count == 3
    assert project.pending_job_count == 1
    assert [job.label for job in project.pending_jobs] == ["Job A"]
    assert [export.destination for export in project.recent_exports()] == ["b", "a"]
    assert [export.destination for export in project.recent_exports(limit=1)] == ["b"]


def test_project_json_roundtrip_excludes_directory() -> None:
    project = Project(
        name="Roundtrip",
        directory=Path("/tmp/whatever"),
        characters=[Character(name="Ahmose", animations=[Animation(name="Idle")])],
    )
    payload = project.model_dump(mode="json")

    assert "directory" not in payload
    restored = Project.model_validate(payload)
    assert restored == project.model_copy(update={"directory": None})


def test_app_settings_paths_and_defaults() -> None:
    settings = AppSettings()
    assert settings.default_projects_root == Path.home() / "AnimationFactoryProjects"
    assert settings.recent_projects == []
    assert settings.restore_last_project is True

    expanded = AppSettings(default_projects_root=Path("~/custom-projects"))
    assert expanded.default_projects_root == Path.home().expanduser() / "custom-projects"
