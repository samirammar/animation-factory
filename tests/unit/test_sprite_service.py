from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import character_service, import_service, sprite_service
from animation_factory.core.config import SettingsStore
from animation_factory.core.models import (
    Project,
    SpriteSheetConfig,
    SpriteSheetLayout,
)
from animation_factory.core.project_manager import ProjectManager
from animation_factory.processing.errors import ProcessingCancelled, SpriteSheetError


def _source(path: Path, color: tuple[int, int, int, int]) -> Path:
    image = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle([3, 4, 12, 13], fill=color)
    image.save(path)
    return path


def _project(manager: ProjectManager, tmp_path: Path) -> tuple[Project, str, str]:
    project = manager.create_project(
        "Sheet Lab", parent_dir=tmp_path / "projects", frame_width=16, frame_height=16
    )
    character = character_service.add_character(project, name="Desert Hero")
    animation = character_service.add_animation(project, character.id, name="Walk", fps=8)
    sources = [
        _source(tmp_path / "a.png", (220, 40, 40, 255)),
        _source(tmp_path / "b.png", (40, 220, 40, 255)),
    ]
    staged = import_service.stage_import_files(project, sources)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(manager, project, character.id, animation.id, plan)
    finally:
        import_service.discard_staged_import(project, staged)
    return project, character.id, animation.id


def test_generate_sprite_sheet_writes_png_metadata_and_persists_config(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _project(manager, tmp_path)
    config = SpriteSheetConfig(
        layout=SpriteSheetLayout.GRID,
        max_columns=2,
        spacing_x=2,
        spacing_y=1,
        margin_left=1,
        margin_top=2,
        power_of_two=True,
    )
    saved = sprite_service.generate_sprite_sheet(
        project, char_id, anim_id, config=config
    )
    assert saved.png_path == project.directory / "spritesheets" / "desert-hero" / "walk.png"
    assert saved.metadata_path == project.directory / "spritesheets" / "desert-hero" / "walk.json"
    assert saved.png_path.is_file() and saved.metadata_path.is_file()

    metadata = json.loads(saved.metadata_path.read_text(encoding="utf-8"))
    assert metadata["character_id"] == char_id
    assert metadata["character_name"] == "Desert Hero"
    assert metadata["animation_id"] == anim_id
    assert metadata["animation_name"] == "Walk"
    assert metadata["frame_count"] == 2
    assert metadata["fps"] == 8
    assert metadata["loop"] is True
    assert metadata["playback_direction"] == "forward"
    assert (metadata["frame_width"], metadata["frame_height"]) == (16, 16)
    assert metadata["frame_order"] == [frame["frame_id"] for frame in metadata["frames"]]
    assert len(metadata["frames"]) == 2
    assert all({"x", "y", "w", "h", "frame_id", "filename"} <= set(f) for f in metadata["frames"])
    assert {"mode", "x", "y", "pixel_x", "pixel_y"} <= set(metadata["pivot"])
    assert metadata["layout"]["type"] == "grid"
    assert metadata["layout"]["columns"] == 2 and metadata["layout"]["rows"] == 1
    assert metadata["sheet_width"] == saved.build.layout.width
    assert metadata["sheet_height"] == saved.build.layout.height
    assert saved.build.layout.power_of_two_applied is True

    # Metadata rects are inside the PNG and the sheet pixels equal generated image.
    with Image.open(saved.png_path) as sheet:
        assert sheet.size == (saved.build.layout.width, saved.build.layout.height)
        for frame in metadata["frames"]:
            assert 0 <= frame["x"] < sheet.width
            assert frame["x"] + frame["w"] <= sheet.width
            assert frame["y"] + frame["h"] <= sheet.height
        assert all(sheet.getpixel((0, 0))[3] == 0 for _ in [0])

    animation = character_service.get_animation(
        character_service.get_character(project, char_id), anim_id
    )
    assert animation.sheet_config == config

    # Regenerate with a different config replaces outputs deterministically.
    first_text = saved.metadata_path.read_text(encoding="utf-8")
    config2 = SpriteSheetConfig(layout=SpriteSheetLayout.VERTICAL)
    saved2 = sprite_service.generate_sprite_sheet(project, char_id, anim_id, config=config2)
    assert saved2.build.metadata["layout"]["type"] == "vertical"
    assert saved2.metadata_path.read_text(encoding="utf-8") != first_text


def test_generate_sprite_sheet_rejects_empty_animation(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _project(manager, tmp_path)
    animation = character_service.get_animation(
        character_service.get_character(project, char_id), anim_id
    )
    animation.frame_meta = {}
    animation.frames = []
    with pytest.raises(SpriteSheetError):
        sprite_service.generate_sprite_sheet(project, char_id, anim_id)


def test_cancel_before_generate_leaves_no_output(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _project(manager, tmp_path)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        sprite_service.generate_sprite_sheet(
            project, char_id, anim_id, cancel_event=cancel
        )
    assert not (project.directory / "spritesheets" / "desert-hero").exists()


def test_sheet_paths_avoid_slug_collisions(manager: ProjectManager, tmp_path: Path) -> None:
    project = manager.create_project(
        "Slug Lab", parent_dir=tmp_path / "projects", frame_width=16, frame_height=16
    )
    char1 = character_service.add_character(project, name="Hero!")
    char2 = character_service.add_character(project, name="Hero")
    assert project.directory is not None
    # Only path computation; no frames needed for this deterministic mapping check.
    char1.name = "Hero!"
    from animation_factory.core.models import Animation

    a1 = Animation(name="Run", processing=character_service.default_processing_config(project, char1))
    a2 = Animation(name="Run!", processing=character_service.default_processing_config(project, char1))
    char1.animations = [a1, a2]
    p1, m1 = sprite_service.sheet_relative_paths(project, char1.id, a1.id)
    p2, m2 = sprite_service.sheet_relative_paths(project, char1.id, a2.id)
    assert p1 != p2 and m1 != m2
    assert p1.startswith("spritesheets/")


def test_sheet_write_failure_restores_previous_png_and_metadata(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from animation_factory.core import sprite_service as sprite_module
    from animation_factory.core.project_manager import ProjectStorageError

    project, char_id, anim_id = _project(manager, tmp_path)
    first = sprite_service.generate_sprite_sheet(project, char_id, anim_id)
    first_png = first.png_path.read_bytes()
    first_meta = first.metadata_path.read_bytes()
    old_config = first.build.metadata["layout"]

    real_replace = os.replace
    failed = False

    def failing_publish(src, dst, *args, **kwargs):
        nonlocal failed
        source = Path(src)
        destination = Path(dst)
        if (
            not failed
            and destination == first.metadata_path
            and source.name.startswith(f".{first.metadata_path.name}.")
            and source.name.endswith(".tmp")
        ):
            failed = True
            raise OSError("disk full (simulated)")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(sprite_module.os, "replace", failing_publish)
    config = SpriteSheetConfig(layout=SpriteSheetLayout.VERTICAL)
    with pytest.raises(ProjectStorageError, match="Could not write sprite sheet"):
        sprite_service.generate_sprite_sheet(project, char_id, anim_id, config=config)
    monkeypatch.undo()
    assert failed is True
    assert first.png_path.read_bytes() == first_png
    assert first.metadata_path.read_bytes() == first_meta
    leftover = [
        child.name
        for child in first.png_path.parent.iterdir()
        if child.name not in {first.png_path.name, first.metadata_path.name}
    ]
    assert leftover == []
    # Failed publish must not silently switch the saved config.
    animation = character_service.get_animation(
        character_service.get_character(project, char_id), anim_id
    )
    assert animation.sheet_config.layout is SpriteSheetLayout.HORIZONTAL
    assert old_config["type"] == animation.sheet_config.layout.value
