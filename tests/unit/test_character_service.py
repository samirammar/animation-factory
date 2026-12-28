from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from animation_factory.core import character_service
from animation_factory.core.models import (
    PivotConfig,
    PivotMode,
    PlaybackDirection,
    Project,
)
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectValidationError,
)


@pytest.fixture
def project(manager: ProjectManager) -> Project:
    return manager.create_project("Library Test")


def test_add_update_and_remove_character(project: Project) -> None:
    character = character_service.add_character(
        project,
        name="  Ahmose  ",
        description="Spear wielder",
        art_style="pixel art",
        frame_width=96,
        frame_height=112,
        pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER),
    )
    assert character.name == "Ahmose"
    assert character.frame_width == 96
    assert project.characters == [character]

    with pytest.raises(ProjectValidationError, match="already exists"):
        character_service.add_character(project, name="ahmose")

    updated = character_service.update_character(
        project,
        character.id,
        name="Ahmose the Bold",
        description="Updated",
        art_style="hand-painted",
        frame_width=None,
        frame_height=None,
        pivot=PivotConfig(mode=PivotMode.CUSTOM, x=0.25, y=0.9),
    )
    assert updated.name == "Ahmose the Bold"
    assert updated.description == "Updated"
    assert updated.art_style == "hand-painted"
    assert updated.frame_width is None and updated.frame_height is None
    assert updated.pivot.mode is PivotMode.CUSTOM
    assert project.characters == [updated]
    assert updated.updated_at >= character.created_at

    other = character_service.add_character(project, name="Anubis")
    with pytest.raises(ProjectValidationError, match="already exists"):
        character_service.update_character(project, character.id, name=other.name)
    with pytest.raises(ProjectValidationError, match="set together"):
        character_service.update_character(project, character.id, frame_width=64, frame_height=None)

    removed = character_service.remove_character(project, other.id)
    assert removed.id == other.id
    assert project.characters == [updated]
    with pytest.raises(ProjectValidationError, match="not found"):
        character_service.get_character(project, other.id)


def test_import_list_and_remove_reference_images(
    project: Project, tmp_path: Path
) -> None:
    character = character_service.add_character(project, name="Ahmose")
    source_a = tmp_path / "hero.png"
    source_b = tmp_path / "pose.png"
    Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(source_a)
    Image.new("RGB", (6, 6), (0, 255, 0)).save(source_b)
    original_a = source_a.read_bytes()
    original_b = source_b.read_bytes()

    added = character_service.import_reference_images(
        project, character.id, [source_a, source_b]
    )

    assert len(added) == 2
    assert all(path.startswith("sources/characters/") for path in added)
    assert character.reference_images == added
    assert source_a.read_bytes() == original_a
    assert source_b.read_bytes() == original_b
    for relative in added:
        copied = character_service.reference_image_path(project, relative)
        assert copied.is_file()

    # A second file with the same name is stored under a unique name.
    second_a = tmp_path / "hero.png"
    Image.new("RGBA", (5, 5), (0, 0, 255, 255)).save(second_a)
    added_again = character_service.import_reference_images(project, character.id, [second_a])
    assert len(added_again) == 1
    assert added_again[0].endswith("/hero-2.png")
    assert character_service.reference_image_path(project, added[0]).read_bytes() == original_a

    # Removing only drops the reference; the copied source file remains.
    character_service.remove_reference_image(project, character.id, added[0])
    assert added[0] not in character.reference_images
    assert character_service.reference_image_path(project, added[0]).is_file()
    with pytest.raises(ProjectValidationError, match="not attached"):
        character_service.remove_reference_image(project, character.id, added[0])


def test_import_reference_images_rejects_invalid_files_without_partial_copies(
    project: Project, tmp_path: Path
) -> None:
    character = character_service.add_character(project, name="Ahmose")
    good = tmp_path / "good.png"
    Image.new("RGBA", (4, 4)).save(good)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")

    with pytest.raises(ProjectValidationError, match="rejected"):
        character_service.import_reference_images(project, character.id, [good, bad])

    assert character.reference_images == []
    reference_dir = project.directory / "sources" / "characters" / character.id / "references"
    assert not reference_dir.exists() or list(reference_dir.iterdir()) == []

    with pytest.raises(ProjectValidationError, match="at least one"):
        character_service.import_reference_images(project, character.id, [])


def test_animation_crud_and_defaults(project: Project) -> None:
    project.default_fps = 18
    character = character_service.add_character(project, name="Ahmose")

    idle = character_service.add_animation(project, character.id, name="Idle")
    assert idle.fps == 18
    assert idle.loop is True
    assert idle.playback_direction is PlaybackDirection.FORWARD

    attack = character_service.add_animation(
        project,
        character.id,
        name=" Attack ",
        fps=24,
        loop=False,
        playback_direction=PlaybackDirection.REVERSE,
    )
    assert attack.name == "Attack"
    assert attack.fps == 24 and attack.loop is False
    assert attack.playback_direction is PlaybackDirection.REVERSE
    assert character.animations == [idle, attack]

    with pytest.raises(ProjectValidationError, match="already exists"):
        character_service.add_animation(project, character.id, name="idle")
    with pytest.raises(ProjectValidationError):
        character_service.add_animation(project, character.id, name="Run", fps=0)
    with pytest.raises(ProjectValidationError, match="Unknown playback"):
        character_service.add_animation(project, character.id, name="Run", playback_direction="sideways")

    updated = character_service.update_animation(
        project,
        character.id,
        idle.id,
        name="Idle Breathe",
        fps=10,
        loop=False,
        playback_direction=PlaybackDirection.PING_PONG,
    )
    assert updated.name == "Idle Breathe"
    assert updated.fps == 10 and updated.loop is False
    assert updated.playback_direction is PlaybackDirection.PING_PONG
    assert character.animations == [updated, attack]

    with pytest.raises(ProjectValidationError, match="already exists"):
        character_service.update_animation(project, character.id, idle.id, name="attack")

    removed = character_service.remove_animation(project, character.id, attack.id)
    assert removed.id == attack.id
    assert character.animations == [updated]
    with pytest.raises(ProjectValidationError, match="not found"):
        character_service.get_animation(character, attack.id)


def test_duplicate_animation_copies_config_and_picks_unique_names(project: Project) -> None:
    character = character_service.add_character(project, name="Ahmose")
    walk = character_service.add_animation(
        project,
        character.id,
        name="Walk",
        fps=15,
        loop=False,
        playback_direction=PlaybackDirection.REVERSE,
    )

    first = character_service.duplicate_animation(project, character.id, walk.id)
    second = character_service.duplicate_animation(project, character.id, walk.id)

    assert first.id != walk.id and second.id not in (walk.id, first.id)
    assert first.name == "Walk Copy"
    assert second.name == "Walk Copy 2"
    assert first.fps == 15 and first.loop is False
    assert first.playback_direction is PlaybackDirection.REVERSE
    assert first.frames == []
    assert character.animations == [walk, first, second]

    explicit = character_service.duplicate_animation(
        project, character.id, walk.id, new_name="Sneak"
    )
    assert explicit.name == "Sneak"
    with pytest.raises(ProjectValidationError, match="already exists"):
        character_service.duplicate_animation(project, character.id, walk.id, new_name="Sneak")
    with pytest.raises(ProjectValidationError, match="cannot be blank"):
        character_service.duplicate_animation(project, character.id, walk.id, new_name="  ")


def test_project_validates_uniqueness_after_service_updates(project: Project) -> None:
    first = character_service.add_character(project, name="One")
    second = character_service.add_character(project, name="Two")
    character_service.add_animation(project, first.id, name="Idle")
    character_service.add_animation(project, second.id, name="Idle")
    # Same animation name across different characters is allowed.
    assert sum(len(character.animations) for character in project.characters) == 2
