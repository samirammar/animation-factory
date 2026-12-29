"""New clip screen logic that does not need Flet running."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from animation_factory.core import character_service, recipe_service
from animation_factory.core.models import GenerationRoute, GenerationSettings
from animation_factory.features.new_clip.view import (
    ClipDraft,
    FrameDraft,
    draft_to_recipe,
    recipe_to_draft,
    route_description,
)


@pytest.fixture
def project(manager, tmp_path: Path):
    project = manager.create_project("Clips", parent_dir=tmp_path / "projects")
    character_service.add_character(project, name="Ahmose")
    ref = tmp_path / "sheet.png"
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(ref)
    character_service.import_reference_images(project, project.characters[0].id, [ref])
    return project


def _draft(project, **changes) -> ClipDraft:
    draft = ClipDraft(
        character_id=project.characters[0].id,
        name="Run start",
        frames=[FrameDraft("Leaning forward."), FrameDraft("First push.")],
    )
    for key, value in changes.items():
        setattr(draft, key, value)
    return draft


def test_draft_becomes_a_recipe_with_the_characters_references(project) -> None:
    recipe = draft_to_recipe(project, _draft(project, fps=18, loop=False, screen="#FF00FF"))
    assert recipe.character == "Ahmose" and recipe.animation == "Run start"
    assert recipe.fps == 18 and recipe.loop is False and recipe.screen_color == "#FF00FF"
    assert recipe.references == project.characters[0].reference_images
    assert [f.prompt for f in recipe.frames] == ["Leaning forward.", "First push."]


def test_blank_frames_are_skipped_and_problems_are_explained(project) -> None:
    draft = _draft(project)
    draft.frames.append(FrameDraft())
    assert len(draft_to_recipe(project, draft).frames) == 2
    with pytest.raises(ValueError, match="name"):
        draft_to_recipe(project, _draft(project, name="  "))
    with pytest.raises(ValueError, match="at least one frame"):
        draft_to_recipe(project, _draft(project, frames=[FrameDraft()]))
    with pytest.raises(ValueError, match="Frame 1 needs"):
        draft_to_recipe(project, _draft(project, frames=[FrameDraft("", pose="p.png")]))


def test_saved_recipe_loads_back_into_the_same_draft(project, tmp_path: Path) -> None:
    pose = tmp_path / "guide.png"
    Image.new("RGBA", (16, 16), (0, 0, 0, 255)).save(pose)
    relative = recipe_service.import_pose_guide(project, project.characters[0].id, pose)
    assert (Path(project.directory) / relative).is_file() and pose.is_file()
    draft = _draft(project, frames=[FrameDraft("Leaning forward.", pose=relative)])
    path = recipe_service.save_recipe(project, draft_to_recipe(project, draft))
    assert path == recipe_service.recipe_path(project, "Ahmose", "Run start")
    saved = recipe_service.list_recipes(project)
    assert [item.path for item in saved] == [path]
    loaded = recipe_to_draft(project, saved[0].recipe)
    assert loaded.name == "Run start" and loaded.frames[0].pose == relative
    assert loaded.character_id == project.characters[0].id


def test_route_description_is_plain() -> None:
    assert route_description(GenerationSettings()) == "Gemini website, in a visible Chrome window"
    api = GenerationSettings(route=GenerationRoute.API, model="gpt-image-2.5-flare")
    assert route_description(api) == "Gemini API, gpt-image-2.5-flare"


def test_thumbnail_keys_out_a_screen_and_crops(tmp_path: Path) -> None:
    import io

    from PIL import ImageDraw

    from animation_factory.features.new_clip.view import display_thumbnail

    frame = Image.new("RGB", (400, 400), (2, 250, 4))
    ImageDraw.Draw(frame).rectangle((180, 100, 220, 300), fill=(180, 120, 90))
    path = tmp_path / "frame.png"
    frame.save(path)
    thumb = Image.open(io.BytesIO(display_thumbnail(path, 100))).convert("RGBA")
    assert thumb.getpixel((2, 50))[3] == 0  # green is gone
    box = thumb.getchannel("A").getbbox()
    assert box[3] - box[1] >= 98  # the figure fills the tile height
