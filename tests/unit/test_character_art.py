"""Designing a character with the image route: prompt, keying, adding it as a reference."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import character_art_service as art_service
from animation_factory.core import character_service
from animation_factory.core.generation_service import GenerationError
from animation_factory.core.project_manager import ProjectValidationError


class FakeDrawer:
    """Draws a brown figure on whatever screen color the prompt asks for."""

    def __init__(self, *, empty: bool = False) -> None:
        self.prompts: list[str] = []
        self.empty = empty

    def generate(self, request) -> bytes:
        self.prompts.append(request.prompt)
        color = (255, 0, 255) if "magenta #FF00FF" in request.prompt else (0, 255, 0)
        image = Image.new("RGB", (600, 800), color)
        if not self.empty:
            ImageDraw.Draw(image).rectangle((250, 150, 350, 700), fill=(150, 90, 60))
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()


@pytest.fixture
def project(manager, tmp_path: Path):
    project = manager.create_project("Design", parent_dir=tmp_path / "projects")
    character_service.add_character(project, name="Nefer")
    return project


def test_the_screen_color_avoids_colors_the_text_names() -> None:
    assert art_service.pick_screen_color("A knight in silver armor") == "#00FF00"
    assert art_service.pick_screen_color("A goblin with a green hood") == "#FF00FF"
    assert art_service.pick_screen_color("A green frog wizard in a pink robe") == "#0000FF"
    assert art_service.pick_screen_color("Green, pink and blue jester") == "#00FF00"  # nothing is safe


def test_the_prompt_asks_for_a_standing_side_view_on_the_screen() -> None:
    prompt = art_service.character_prompt("A desert ranger with a bow.", "Bold outlines", "#FF00FF")
    assert prompt.startswith("Generate an image. A 2D game character: A desert ranger with a bow.")
    assert "side and facing right" in prompt and "standing" in prompt
    assert "Art style: Bold outlines." in prompt
    assert "magenta #FF00FF" in prompt and "Do not use magenta anywhere on the character" in prompt


def test_a_drawing_is_keyed_trimmed_and_kept_with_its_original(project) -> None:
    drawer = FakeDrawer()
    character = project.characters[0]
    art = art_service.generate_character_art(project, character.id, "A goblin scout in a green hood", drawer)
    assert art.color == "#FF00FF" and "magenta" in drawer.prompts[0]
    assert art.original.is_file() and art.transparent.is_file()
    assert art.original.parent.name == "generated"
    with Image.open(art.original) as original:
        assert original.size == (600, 800) and original.getpixel((5, 5))[:3] == (255, 0, 255)
    with Image.open(art.transparent) as keyed:
        keyed = keyed.convert("RGBA")
        assert keyed.getpixel((2, 2))[3] == 0
        assert keyed.width < 200 and keyed.height < 620  # trimmed to the figure plus a margin
    assert character.reference_images == []  # nothing changes until the user accepts it


def test_accepting_a_drawing_makes_it_the_first_reference(project, tmp_path: Path) -> None:
    character = project.characters[0]
    old = tmp_path / "old.png"
    Image.new("RGBA", (20, 20), (9, 9, 9, 255)).save(old)
    character_service.import_reference_images(project, character.id, [old])
    art = art_service.generate_character_art(project, character.id, "A ranger", FakeDrawer(), screen_color="#00FF00")
    relative = art_service.use_character_art(project, character.id, art)
    refs = character_service.get_character(project, character.id).reference_images
    assert refs[0] == relative and len(refs) == 2  # the new drawing leads; the old one follows
    second = art_service.generate_character_art(project, character.id, "A ranger", FakeDrawer())
    art_service.use_character_art(project, character.id, second, replace=True)
    assert len(character_service.get_character(project, character.id).reference_images) == 1


def test_empty_drawings_and_missing_words_are_explained(project) -> None:
    character = project.characters[0]
    with pytest.raises(GenerationError, match="without a clear character"):
        art_service.generate_character_art(project, character.id, "A ranger", FakeDrawer(empty=True))
    with pytest.raises(ProjectValidationError, match="Describe the character"):
        art_service.generate_character_art(project, character.id, "  ", FakeDrawer())
    with pytest.raises(ProjectValidationError, match="green, magenta or blue"):
        art_service.generate_character_art(project, character.id, "A ranger", FakeDrawer(), screen_color="#FFFFFF")
