"""New map: recipes, the drawing prompt, the run, and the screen's own logic."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from animation_factory.core import character_service, map_service
from animation_factory.core.generation_service import GenerationError
from animation_factory.core.map_service import MapCancelled, MapRecipe
from animation_factory.features.new_map.view import (
    NO_CHARACTER,
    MapDraft,
    draft_for,
    draft_to_recipe,
    phase_for,
    recipe_to_draft,
    size_note,
    suggested_tile_size,
)
from animation_factory.processing.errors import FrameDetectionError

from test_tile_maker import drawing


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class FakeGenerator:
    """Hands out the given drawings in order and records the requests."""

    def __init__(self, *images: Image.Image) -> None:
        self.images = list(images)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return _png(self.images.pop(0))


@pytest.fixture
def project(manager, tmp_path: Path):
    project = manager.create_project("World", parent_dir=tmp_path / "projects")
    character_service.add_character(project, name="Ahmose")
    ref = tmp_path / "look.png"
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(ref)
    character_service.import_reference_images(project, project.characters[0].id, [ref])
    return project


def _recipe(**changes) -> MapRecipe:
    data = {"name": "Temple", "place": "an ancient sandstone temple", "tile_size": 32}
    data.update(changes)
    return MapRecipe(**data)


# ------------------------------------------------------------------ recipe


def test_recipe_checks() -> None:
    with pytest.raises(ValueError, match="Describe the place"):
        MapRecipe(name="Empty")
    with pytest.raises(ValueError, match="PNG, JPG or WebP"):
        MapRecipe(name="Mine", file="sources/maps/blocks.gif")
    with pytest.raises(ValueError, match="Auto, Green"):
        _recipe(screen_color="#123456")
    with pytest.raises(ValueError):
        _recipe(tile_size=4)
    assert MapRecipe(name="Mine", file="sources/maps/blocks.png").place == ""
    assert _recipe(name="Royal Tomb!").slug == "royal-tomb"


def test_prompt_asks_for_a_square_block_and_a_platform_on_the_screen_colour() -> None:
    prompt = map_service.tiles_prompt(_recipe(style_prompt="Bold outlines."), "#FF00FF")
    assert "SQUARE block" in prompt and "floating platform" in prompt
    assert "an ancient sandstone temple" in prompt and "Art style: Bold outlines." in prompt
    assert prompt.endswith("Do not use magenta anywhere on the pieces.")
    assert "attached image" not in prompt
    styled = map_service.tiles_prompt(_recipe(style_references=["look.png"]), "#00FF00")
    assert "Match its art style" in styled and "Do not draw the character" in styled


def test_auto_screen_colour_avoids_the_place_colours() -> None:
    assert map_service.screen_color_for(_recipe(place="a green forest with grass")) != "#00FF00"
    assert map_service.screen_color_for(_recipe(screen_color="#0000FF")) == "#0000FF"


def test_saved_maps_are_listed_newest_first(project) -> None:
    map_service.save_recipe(project, _recipe(name="Temple"))
    map_service.save_recipe(project, _recipe(name="Tomb"))
    (Path(project.directory) / "maps" / "broken.json").write_text("{nope", encoding="utf-8")
    names = [m.recipe.name for m in map_service.list_maps(project)]
    assert sorted(names) == ["Temple", "Tomb"]
    assert all(m.sample is None for m in map_service.list_maps(project))


# --------------------------------------------------------------------- run


def test_run_draws_cuts_and_writes_godot_files(project) -> None:
    generator = FakeGenerator(drawing())
    lines: list[str] = []
    recipe = _recipe(style_references=list(project.characters[0].reference_images))
    result = map_service.run_map(project, recipe, generator, log=lines.append)

    assert result.origin == "generated" and result.tries == 1
    assert len(generator.requests) == 1 and len(generator.requests[0].images) == 1
    assert "SQUARE block" in generator.requests[0].prompt
    root = Path(project.directory)
    assert result.drawing == root / "working" / "maps" / "temple" / "drawing.png"
    assert result.marked.is_file() and result.sample.is_file() and len(result.tiles) == 12
    assert result.atlas == root / "exports" / "tilesets" / "temple" / "temple.png"
    assert Image.open(result.atlas).size == (96, 128)
    text = result.tileset.read_text(encoding="utf-8")
    assert 'path="res://tilesets/temple/temple.png"' in text
    assert 'path="res://tilesets/temple/temple.tres"' in result.scene.read_text(encoding="utf-8")
    info = json.loads((result.drawing.parent / "tiles.json").read_text(encoding="utf-8"))
    assert info["tile_size"] == 32 and info["origin"] == "generated"
    assert [phase_for(line) for line in lines if phase_for(line)] == ["draw", "cut", "tiles", "godot", "godot"]


def test_a_drawing_that_cannot_be_cut_is_drawn_again(project) -> None:
    generator = FakeGenerator(drawing(platform=None), drawing())
    lines: list[str] = []
    result = map_service.run_map(project, _recipe(), generator, attempts=3, log=lines.append)
    assert result.tries == 2 and len(generator.requests) == 2
    assert any(line.startswith("That drawing could not be cut") for line in lines)
    assert any("try 2 of 3" in line for line in lines)
    assert (result.drawing.parent / "drawing.try1.png").is_file()
    assert "drawing 2 was the first" in result.summary()


def test_every_drawing_failing_stops_with_the_last_problem(project) -> None:
    generator = FakeGenerator(drawing(platform=None), drawing(platform=None))
    with pytest.raises(FrameDetectionError, match="None of the 2 drawings.*no floating platform"):
        map_service.run_map(project, _recipe(), generator, attempts=2)


def test_rerun_can_reuse_the_earlier_drawing(project) -> None:
    map_service.run_map(project, _recipe(), FakeGenerator(drawing()))
    lines: list[str] = []
    result = map_service.run_map(project, _recipe(tile_size=16), None, fresh=False, log=lines.append)
    assert result.origin == "earlier" and lines[0] == "Reusing the drawing made earlier."
    assert Image.open(result.atlas).size == (48, 64)
    with pytest.raises(GenerationError, match="not been drawn"):
        map_service.run_map(project, _recipe(name="Other"), None)


def test_users_own_drawing(project, tmp_path: Path) -> None:
    mine = tmp_path / "my blocks.png"
    drawing().save(mine)
    relative = map_service.import_drawing(project, mine)
    assert relative == "sources/maps/my blocks.png"
    result = map_service.run_map(project, MapRecipe(name="Mine", file=relative), None)
    assert result.origin == "file" and result.tiles["middle"].is_file()

    bad = tmp_path / "flat.png"
    drawing(platform=None).save(bad)
    with pytest.raises(FrameDetectionError, match="Your drawing needs one square ground block"):
        map_service.run_map(project, MapRecipe(name="Bad", file=map_service.import_drawing(project, bad)), None)


def test_stop_ends_the_run(project) -> None:
    import threading

    stop = threading.Event()
    stop.set()
    with pytest.raises(MapCancelled):
        map_service.run_map(project, _recipe(), FakeGenerator(drawing()), cancel_event=stop)


# ------------------------------------------------------------------ screen


def test_draft_defaults_follow_the_project(project) -> None:
    draft = draft_for(project)
    assert draft.tile_size == suggested_tile_size(project) == 32  # 128 px characters
    assert draft.style_character == project.characters[0].id
    assert "about 4 blocks" in size_note(project, 32)
    assert "about 2.7 blocks" in size_note(project, 48)


def test_draft_and_recipe_round_trip(project) -> None:
    character = project.characters[0]
    draft = MapDraft(name="Temple", place="a sandstone temple", tile_size=48, style_character=character.id)
    recipe = draft_to_recipe(project, draft)
    assert recipe.style_references == character.reference_images[:1]
    back = recipe_to_draft(project, recipe)
    assert (back.name, back.place, back.tile_size, back.style_character, back.source) == (
        "Temple", "a sandstone temple", 48, character.id, "generate"
    )
    plain = draft_to_recipe(project, MapDraft(name="Plain", place="cave", style_character=NO_CHARACTER))
    assert plain.style_references == []


def test_draft_errors_say_what_to_do(project) -> None:
    with pytest.raises(ValueError, match="Give the map a name"):
        draft_to_recipe(project, MapDraft(place="a temple"))
    with pytest.raises(ValueError, match="Describe the place"):
        draft_to_recipe(project, MapDraft(name="Temple"))
    with pytest.raises(ValueError, match="Choose your drawing"):
        draft_to_recipe(project, MapDraft(name="Mine", source="file"))


def test_phases_follow_the_log() -> None:
    assert phase_for("Asking for the building blocks drawing…") == "draw"
    assert phase_for("That drawing could not be cut: x") == "draw"
    assert phase_for("Asking for a new drawing (try 2 of 3)…") == "draw"
    assert phase_for("Cutting the drawing into building blocks…") == "cut"
    assert phase_for("Cut 12 building blocks of 32 × 32 px: 9 from the ground block, 3 from the platform.") == "tiles"
    assert phase_for("Writing the blocks and the Godot files…") == "godot"
    assert phase_for("Something else") is None
