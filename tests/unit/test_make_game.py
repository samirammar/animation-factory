"""Make a game: the plan from one sentence, the level, the hero's frames, and the Godot project."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import character_service, game_plan, game_service, godot_engine, map_service
from animation_factory.core.game_plan import GamePlan, plan_game
from animation_factory.processing import godot_game

from test_map_service import FakeGenerator
from test_scenery import far_drawing, middle_drawing, props_drawing
from test_tile_maker import drawing

# ------------------------------------------------------------------- plan


def test_plan_picks_the_hero_and_a_ready_place() -> None:
    plan = plan_game("An Egyptian warrior with a blue shield and a gold sword runs and jumps through an old temple.")
    assert plan.place_label == "Temple"
    assert plan.hero_look == "An Egyptian warrior with a blue shield and a gold sword"
    assert plan.hero_name == "Warrior"  # no name given: the hero's main word
    assert "pyramids" in plan.far and "wall torch" in plan.props


def test_plan_keeps_what_the_hero_wears() -> None:
    plan = plan_game("A small fox in a red scarf explores a misty forest.")
    assert plan.hero_look == "A small fox in a red scarf" and plan.hero_name == "Fox"
    knight = plan_game("A brave knight in silver armour")
    assert knight.hero_look == "A brave knight in silver armour" and knight.hero_name == "Knight"
    assert plan_game("A knight in a castle").hero_look == "A knight"


def test_plan_uses_a_name_the_user_gave() -> None:
    assert plan_game("Ahmose, a young warrior, explores a dark tomb").hero_name == "Ahmose"
    plan = plan_game("A fox named Rusty explores a misty forest")
    assert plan.hero_name == "Rusty" and plan.place_label == "Forest"
    assert plan.title == "Rusty and the Forest"


def test_plan_without_a_ready_place_uses_the_words_given() -> None:
    plan = plan_game("A robot cat races across a neon rooftop city at night")
    assert plan.place_label == "Level"
    assert plan.place == "a neon rooftop city at night"
    assert plan.hero_look == "A robot cat"
    assert plan.far == "" and plan.props == ""


def test_plan_needs_words() -> None:
    with pytest.raises(ValueError, match="Describe your game"):
        plan_game("   ")
    for example in game_plan.EXAMPLES:
        assert plan_game(example).place_label != "Level"


# ------------------------------------------------------------------ level


def test_level_fills_the_screen_and_puts_things_on_the_ground() -> None:
    layout = godot_game.level_rows(32)
    assert layout.height >= godot_game.VIEW_HEIGHT
    assert all(len(row) == len(layout.rows[0]) for row in layout.rows)
    rows = layout.rows
    spawn_col, spawn_row = layout.spawn[0] // 32, layout.spawn[1] // 32
    assert rows[spawn_row][spawn_col] in "789" and rows[spawn_row - 1][spawn_col] == "."
    for x, y in layout.props:
        assert rows[y // 32][x // 32] in "789" and rows[y // 32 - 1][x // 32] == "."
    small = godot_game.level_rows(16)
    assert small.height >= godot_game.VIEW_HEIGHT and len(small.rows[0]) == len(rows[0])
    with pytest.raises(ValueError):
        godot_game.level_rows(0)


def test_scenes_hold_the_hero_blocks_background_and_props() -> None:
    layout = godot_game.level_rows(32)
    props = (godot_game.PlacedProp("res://t/props/vase.tscn", 100, 500), godot_game.PlacedProp("res://t/props/vase.tscn", 300, 500))
    text = godot_game.level_scene(
        layout, "res://t/t.tres", title="Test", background_path="res://t/background/background.tscn", props=props
    )
    assert text.count('path="res://t/props/vase.tscn"') == 1 and text.count('instance=ExtResource("p1_prop")') == 2
    assert '[node name="Background" parent="." instance=ExtResource("4_background")]' in text
    assert f"level_height = {layout.height}" in text and "block = 32.0" in text
    hero = godot_game.hero_scene(
        "res://characters/hero/hero_frames.tres", godot_game.HeroShape(128, 125, 30, 104)
    )
    assert "position = Vector2(0, -61)" in hero and "size = Vector2(30, 104)" in hero
    assert 'config/name="My Game"' in godot_game.project_file("My Game")


# ------------------------------------------------------------------ frames


def _pose(height: int, *, canvas: int = 128, bottom: int = 127, width: int = 30) -> Image.Image:
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle([(canvas - width) // 2, bottom - height + 1, (canvas + width) // 2, bottom], fill=(200, 120, 60, 255))
    return image


@pytest.fixture
def project(manager, tmp_path: Path):
    project = manager.create_project("Game", parent_dir=tmp_path / "projects")
    character_service.add_character(project, name="Hero")
    return project


@pytest.fixture(autouse=True)
def _no_engine(monkeypatch) -> None:
    """Tests never run the real engine program, installed or not."""
    monkeypatch.setattr(godot_engine, "find", lambda: None)


def _fake_frames(monkeypatch, moves: dict[str, list[Image.Image]]) -> None:
    monkeypatch.setattr(game_service, "_frames", lambda _project, _character, name: moves.get(name, []))
    monkeypatch.setattr(game_service, "_find_animation", lambda _character, _name: None)


def test_hero_frames_match_heights_and_feet(monkeypatch, project) -> None:
    jump = [_pose(h, bottom=100) for h in (80, 90, 100, 95, 100, 110, 80, 120)]  # last pose stands
    _fake_frames(monkeypatch, {"Idle": [_pose(110, bottom=124)] * 4, "Run": [_pose(108, bottom=124)] * 8, "Jump": jump})
    frames = game_service.hero_frames(project, project.characters[0])
    assert list(frames.animations) == ["idle", "run", "jump", "peak", "fall", "land"]
    assert frames.shape.feet_row == 125 and frames.shape.body_height == round(110 * 0.89)
    land = frames.animations["land"][0][1]  # the standing pose, scaled to idle's height
    assert abs(game_service._height(land) - 110) <= 2
    assert game_service._ink(land)[3] == 125
    assert game_service._height(frames.animations["run"][0][0]) == 108  # close enough: not scaled


def test_hero_frames_need_a_standing_move(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Jump": [_pose(100)] * 8})
    with pytest.raises(Exception, match="Idle or a Run"):
        game_service.hero_frames(project, project.characters[0])


# ------------------------------------------------------------------- game


def _game(**changes) -> game_plan.GameSpec:
    spec = game_plan.spec_from_plan(plan_game("A knight runs through an old temple"))
    spec = spec.model_copy(update={"hero_name": "Hero", "title": "Knight Quest", **changes})
    spec.levels[0] = spec.levels[0].model_copy(update={"props": "torch, statue, vase, palm"})
    return spec


def _make_maps(project, game) -> None:
    for level in game.levels:
        recipe = game_service.map_recipe_for(level, game.style, project, None)
        recipe = recipe.model_copy(update={"screen_color": "#00FF00"})
        map_service.run_map(project, recipe, FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing()))


def test_write_game_makes_a_godot_project(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4, "Run": [_pose(108)] * 8})
    game = _game()
    game.levels.append(game_plan.plan_level("A dark cave with glowing crystals", game))
    _make_maps(project, game)
    recipe = game_service.map_recipe_for(game.levels[0], game.style, project, None)
    assert recipe.tile_size == 32 and recipe.prop_height == 4
    result = game_service.write_game(project, project.characters[0], game)
    folder = result.folder
    assert folder.name == "Project files" and folder.parent.name == "knight-quest" and result.project_file.is_file()
    assert 'run/main_scene="res://menu.tscn"' in result.project_file.read_text()
    assert result.animations == {"idle": 4, "run": 8}
    assert any("no jump" in note for note in result.notes)
    assert [level.name for level in result.levels] == ["Temple", "Dark Cave"]
    first = (folder / "levels" / "level_01.tscn").read_text()
    second = (folder / "levels" / "level_02.tscn").read_text()
    assert 'next_level = "res://levels/level_02.tscn"' in first and 'next_level = ""' in second
    assert "res://tilesets/temple/temple.tres" in first and "background/background.tscn" in first
    assert "res://tilesets/dark-cave/dark-cave.tres" in second
    assert first.count('parent="Props"') == len(godot_game.level_rows(32).props)
    assert first.split("tile_map_data")[1][:200] != second.split("tile_map_data")[1][:200]  # different shapes
    menu = (folder / "menu.tscn").read_text()
    assert "PackedStringArray" not in menu  # packing drops lists set on a scene; they live in the script
    script = (folder / "scripts" / "menu.gd").read_text()
    assert 'const LEVELS := ["res://levels/level_01.tscn", "res://levels/level_02.tscn"]' in script
    assert 'const NAMES := ["Temple", "Dark Cave"]' in script
    assert (folder / "tilesets" / "temple" / "props" / "torch.tscn").is_file()
    assert (folder / "characters" / "hero" / "run" / "run_08.png").is_file()
    assert "Double-click Knight Quest" in (folder / "README.txt").read_text()
    # Writing again rebuilds Komaya's folders and keeps the rest.
    (folder / "my_notes.txt").write_text("mine")
    game_service.write_game(project, project.characters[0], game)
    assert (folder / "my_notes.txt").read_text() == "mine"


def test_write_game_needs_every_level_made(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)]})
    with pytest.raises(Exception, match="has not been made"):
        game_service.write_game(project, project.characters[0], _game())


def _with_picture(project) -> None:
    ref = project.directory / "look.png"
    _pose(110).save(ref)
    character_service.import_reference_images(project, project.characters[0].id, [ref])


def test_make_game_skips_what_is_made_and_draws_the_rest(monkeypatch, manager, project) -> None:
    _with_picture(project)
    made: list[str] = []

    def fake_pipeline(_manager, _project, recipe, _base, _generator, **_kwargs):
        made.append(recipe.animation)
        assert "looks exactly as in the attached image" in recipe.sheet.motion
        assert recipe.sheet.frame_count == {"Idle": 4, "Run": 8, "Jump": 8}[recipe.animation]

    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)], "Run": [_pose(110)]}.get(name, []))
    plan = GamePlan(**{**plan_game("A knight runs through an old temple").model_dump(), "hero_name": "Hero"})
    generator = FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing())
    lines: list[str] = []
    result = game_service.make_game(manager, project, plan, generator, log=lines.append)
    assert made == ["Idle", "Run", "Jump"]
    assert "Hero: using Hero's picture." in lines
    assert result.project_file.is_file() and result.preview is not None
    saved = game_service.load_game(project)
    assert saved is not None and saved.hero_name == "Hero" and len(saved.levels) == 1
    # Again: the level is reused, nothing is drawn.
    again = FakeGenerator()
    game_service.make_game(manager, project, plan, again, log=lines.append)
    assert again.requests == [] and "World: level 1, Temple, already made." in lines


def test_add_level_makes_only_the_new_level(monkeypatch, manager, project) -> None:
    _with_picture(project)
    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", lambda *a, **k: None)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)]}.get(name, []))
    with pytest.raises(Exception, match="Make the game first"):
        game_service.add_level(manager, project, "a cave", FakeGenerator())
    game = _game()
    game_service.save_game(project, game)
    _make_maps(project, game)
    generator = FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing())
    lines: list[str] = []
    result = game_service.add_level(manager, project, "A frozen forest at night", generator, log=lines.append)
    assert len(generator.requests) == 4  # blocks, two layers, props: the new level only
    assert [level.name for level in result.levels] == ["Temple", "Frozen Forest"]
    assert "World: adding level 2, Frozen Forest." in lines
    saved = game_service.load_game(project)
    assert [level.seed for level in saved.levels] == [0, 1]


def test_a_stopped_add_level_carries_on_with_the_same_level(monkeypatch, manager, project) -> None:
    from animation_factory.core.generation_service import GenerationBlocked

    _with_picture(project)
    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", lambda *a, **k: None)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)]}.get(name, []))
    game = _game()
    game_service.save_game(project, game)
    _make_maps(project, game)

    class Blocked:
        def generate(self, request):
            raise GenerationBlocked("check")

    with pytest.raises(GenerationBlocked):
        game_service.add_level(manager, project, "A dark cave", Blocked())
    saved = game_service.load_game(project)
    assert [level.name for level in saved.levels] == ["Temple", "Dark Cave"]
    # Carrying on (Make my game with the saved game) finishes the same level.
    generator = FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing())
    result = game_service.make_game(manager, project, saved, generator)
    assert len(result.levels) == 2


def test_plan_level_names_each_level_once() -> None:
    game = _game()
    cave = game_plan.plan_level("A dark cave with glowing blue crystals", game)
    assert cave.name == "Dark Cave" and cave.place == "A dark cave with glowing blue crystals" and cave.props == ""
    assert cave.seed == 1
    game.levels.append(cave)
    forest = game_plan.plan_level("a forest", game)
    assert forest.name == "Forest" and "wall torch" not in forest.props and forest.props
    game.levels.append(forest)
    assert game_plan.plan_level("forest", game).name == "Forest 2"
    with pytest.raises(ValueError, match="Describe the new level"):
        game_plan.plan_level(" ", game)


def test_new_level_shapes_can_always_be_jumped() -> None:
    for seed in range(1, 60):
        plan = godot_game.make_level_plan(seed)
        assert plan == godot_game.make_level_plan(seed)  # same number, same level
        pieces = sorted(plan.ground)
        for (a_first, a_last, a_top), (b_first, _b_last, b_top) in zip(pieces, pieces[1:]):
            gap = b_first - a_last - 1
            rise = a_top - b_top  # rows are counted from the top
            assert rise <= godot_game.MAX_RISE and -rise <= 3
            step = next((p for p in plan.platforms if a_last < p[0] and p[1] < b_first), None)
            if step is None:
                assert gap <= (3 if rise > 0 else godot_game.MAX_GAP), (seed, a_last, b_first, rise)
            else:  # a wide pit: short hops on and off a platform at least 4 blocks wide
                assert step[1] - step[0] >= 3 and step[2] == a_top == b_top
                assert step[0] - a_last - 1 <= 2 and b_first - step[1] - 1 <= 2
        for first, last, row in plan.platforms:
            over = plan.ground_top(first)
            if over is not None:  # a bonus platform: off the ends of its ground
                piece = next(g for g in plan.ground if g[0] <= first <= g[1])
                assert first - piece[0] >= 2 and piece[1] - last >= 8
        layout = godot_game.level_rows(32, plan)
        assert layout.goal[0] < layout.width and len(layout.props) >= 3
    assert godot_game.make_level_plan(0) is godot_game.FIRST_LEVEL


# ------------------------------------------------------------------ screen


def test_screen_steps_follow_the_log() -> None:
    from animation_factory.features.make_game.view import GameJob, step_for

    assert step_for("Hero: drawing Rusty…") == "hero"
    assert step_for("World: Background (far): asking for the drawing…") == "world"
    assert step_for("Something else") is None
    job = GameJob("Rusty", "game")
    for line in ("Hero: Rusty is drawn.", "Idle: drawing 4 poses…", "Idle: done.", "Run: already made.", "Jump: drawing 8 poses…"):
        job.log(line)
    assert job.step == "jump" and job.done == {"hero", "idle", "run"}


def test_screen_keeps_the_open_project_only_for_its_own_hero(project) -> None:
    from animation_factory.features.make_game.view import project_for

    plan = plan_game("A fox named Hero explores a forest")
    assert project_for(project, plan) is project
    assert project_for(project, plan_game("A fox named Rusty explores a forest")) is None
    assert project_for(None, plan) is None


def test_make_game_tries_a_failed_drawing_once_more(monkeypatch, manager, project) -> None:
    from animation_factory.core.generation_service import GenerationError

    character = project.characters[0]
    ref = project.directory / "look.png"
    _pose(110).save(ref)
    character_service.import_reference_images(project, character.id, [ref])
    calls: list[str] = []

    def flaky(_manager, _project, recipe, _base, _generator, **_kwargs):
        calls.append(recipe.animation)
        if calls.count(recipe.animation) == 1 and recipe.animation == "Run":
            raise GenerationError("Gemini's prompt box did not appear.")

    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", flaky)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)]}.get(name, []))
    plan = GamePlan(**{**plan_game("A knight runs through an old temple").model_dump(), "hero_name": "Hero"})
    lines: list[str] = []
    game_service.make_game(manager, project, plan, FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing()), log=lines.append)
    assert calls == ["Idle", "Run", "Run", "Jump"]
    assert any(line.startswith("Run: the drawing failed") for line in lines)


def test_progress_is_told_in_plain_words() -> None:
    from animation_factory.features.make_game.view import GameJob, friendly

    assert friendly("Run: drawing 8 poses…", "Rusty") == "Drawing Rusty running…"
    assert friendly("Run: Asking for the sprite sheet (8 poses, 4 × 2)…", "Rusty") is None
    assert friendly("World: drawing level 2, Dark Cave: blocks, background and props…", "Rusty").startswith(
        "Building level 2, Dark Cave"
    )
    assert friendly("Idle: the drawing failed (x). Trying once more…", "Rusty").startswith("That drawing didn't work")
    job = GameJob("Rusty", "level")
    job.log("Run: drawing 8 poses…")
    job.log("Run: Asking for the sprite sheet (8 poses, 4 × 2)…")
    assert job.status == "Drawing Rusty running…" and "sprite sheet" in job.detail
    job.log("World: level 1, Temple, already made.")
    assert "world" not in job.done  # later levels may still be drawn
    job.log("World: done.")
    assert "world" in job.done


# ------------------------------------------------------------------ engine


def test_make_game_packs_a_game_to_double_click(monkeypatch, manager, project) -> None:
    _with_picture(project)
    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", lambda *a, **k: None)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)]}.get(name, []))
    packed: list[tuple[Path, Path, str]] = []

    def fake_build(project_dir, folder, title, *, log=None):
        packed.append((project_dir, folder, title))
        log("Game: packing the game…")
        app = folder / f"{title}.app"
        app.mkdir()
        return app

    monkeypatch.setattr(godot_engine, "build_playable", fake_build)
    lines: list[str] = []
    result = game_service.make_game(
        manager, project, GamePlan(**{**plan_game("A knight runs through an old temple").model_dump(), "hero_name": "Hero"}),
        FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing()), log=lines.append,
    )
    assert packed == [(result.folder, result.folder.parent, result.title)]
    assert result.playable is not None and result.playable.parent == result.folder.parent
    assert lines[-1] == "Game: ready to play."
    assert game_service.playable(project, game_service.load_game(project)) == result.playable


def test_a_failed_pack_keeps_the_project(monkeypatch, manager, project) -> None:
    _with_picture(project)
    monkeypatch.setattr(game_service.pipeline_service, "run_pipeline", lambda *a, **k: None)
    monkeypatch.setattr(game_service, "_frames", lambda _p, _c, name: {"Idle": [_pose(110)]}.get(name, []))

    def broken(*_a, **_k):
        raise godot_engine.BuildError("Packing the game failed.")

    monkeypatch.setattr(godot_engine, "build_playable", broken)
    result = game_service.make_game(
        manager, project, GamePlan(**{**plan_game("A knight runs through an old temple").model_dump(), "hero_name": "Hero"}),
        FakeGenerator(drawing(), far_drawing(), middle_drawing(), props_drawing()),
    )
    assert result.project_file.is_file() and result.playable is None
    assert any("double-click" in note for note in result.notes)


def test_engine_file_names_are_safe() -> None:
    assert godot_engine.file_name('Fox: the "Return"/2') == "Fox- the -Return--2"
    assert godot_engine.file_name("  ..  ") == "Game"


def test_other_systems_get_the_player_and_its_pack(monkeypatch, tmp_path) -> None:
    player = tmp_path / "engine"
    player.write_bytes(b"player")
    pack = tmp_path / "out" / ".game.pck"
    pack.parent.mkdir()
    pack.write_bytes(b"game")
    monkeypatch.setattr(godot_engine.sys, "platform", "linux")
    target = godot_engine.playable_path(pack.parent, "Fox v1.2")
    godot_engine._build_other(str(player), pack, target)
    assert target.read_bytes() == b"player" and (pack.parent / "Fox v1.2.pck").read_bytes() == b"game"


def test_play_starts_nothing_without_a_game(tmp_path) -> None:
    assert godot_engine.play(tmp_path / "missing.app") is False


# ----------------------------------------------------------------- feeling


def test_sounds_and_music_are_made_from_numbers() -> None:
    import io
    import wave

    from animation_factory.processing import sound

    made = sound.game_sounds()
    for data in (*made.steps, made.jump, made.land):
        with wave.open(io.BytesIO(data)) as clip:
            assert clip.getframerate() == sound.RATE and 0.05 < clip.getnframes() / sound.RATE < 0.3
    assert sound.mood_for("An old sandstone temple") == "ancient"
    assert sound.mood_for("A dark cave with crystals") == "dark"
    assert sound.mood_for("A misty forest") == "bright"
    assert sound.mood_for("A floating city") == "calm"
    music = sound.tune("ancient", 1)
    assert 20 < len(music) / sound.RATE < 60 and abs(music).max() <= 0.61
    assert (sound.tune("ancient", 1) == music).all() and not (sound.tune("ancient", 2)[: len(music)] == music).all()


def test_write_game_adds_the_feeling(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4})
    game = _game()
    _make_maps(project, game)
    lines: list[str] = []
    result = game_service.write_game(project, project.characters[0], game, log=lines.append)
    folder = result.folder
    for name in ("step_1", "step_2", "jump", "land", "music"):
        assert (folder / "sounds" / f"{name}.wav").is_file()
    assert (folder / "effects" / "dust.png").is_file()
    feel = (folder / "scripts" / "feel.gd").read_text()
    assert "const SOUNDS := true" in feel and "const MUSIC := true" in feel
    assert 'Feel="*res://scripts/feel.gd"' in result.project_file.read_text()
    assert "dust_color = Color(" in (folder / "levels" / "level_01.tscn").read_text()
    assert "Feeling: adding sounds, music and effects…" in lines
    # Switched off: the files go and the script says so.
    game.feel = game.feel.model_copy(update={"music": False, "sounds": False})
    game_service.write_game(project, project.characters[0], game)
    assert not (folder / "sounds").exists()
    assert "const MUSIC := false" in (folder / "scripts" / "feel.gd").read_text()


def test_update_feel_rewrites_the_game_without_drawing(monkeypatch, manager, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4})
    game = _game()
    game_service.save_game(project, game)
    assert game_service.update_feel(manager, project, {"effects": False}) is None  # not made yet: only saved
    assert game_service.load_game(project).feel.effects is False
    _make_maps(project, game)
    result = game_service.update_feel(manager, project, {"tune": 3})
    assert result is not None and game_service.load_game(project).feel.tune == 3
    assert "const EFFECTS := false" in (result.folder / "scripts" / "feel.gd").read_text()


def test_feeling_words_are_plain() -> None:
    from animation_factory.features.make_game.view import friendly

    assert friendly("Feeling: adding sounds, music and effects…", "Rusty") == "Adding sounds, music and effects…"


def test_fine_tuned_feeling_reaches_the_game(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4})
    game = _game()
    _make_maps(project, game)
    game.feel = game.feel.model_copy(
        update={"sound_volume": 100, "music_volume": 0, "shake_strength": 100, "flames": False, "music_style": "dark"}
    )
    folder = game_service.write_game(project, project.characters[0], game).folder
    feel = (folder / "scripts" / "feel.gd").read_text()
    assert "const SOUND_VOLUME_DB := 5.0" in feel
    assert "const MUSIC := false" in feel  # volume 0 is silent: no tune is made
    assert not (folder / "sounds" / "music.wav").exists()
    assert "const SHAKE_STRENGTH := 14.0" in feel and "const FLAMES := false" in feel and "const DUST := true" in feel
    assert "__" not in feel
    assert game_service.music_mood(game) == "dark"
    game.feel = game.feel.model_copy(update={"music_style": "place"})
    assert game_service.music_mood(game) == game_service.place_mood(game)


def test_default_feeling_matches_the_first_version() -> None:
    from animation_factory.core.game_plan import FeelSpec

    feel = FeelSpec.model_validate({"sounds": True, "music": False, "effects": True, "tune": 2})  # an older game.json
    assert feel.sound_volume == 80 and feel.music_style == "place" and feel.dust and feel.shake and feel.flames
    assert game_service.sound_volume_db(feel.sound_volume) == 0.0
    assert game_service.music_volume_db(feel.music_volume) == -10.0
    assert game_service.shake_pixels(feel.shake_strength) == 7.0


def test_listen_plays_each_sound_at_its_game_volume() -> None:
    import io
    import wave

    import numpy as np

    from animation_factory.processing import sound

    game = _game()

    def loudness(data: bytes) -> float:
        with wave.open(io.BytesIO(data)) as clip:
            return float(np.abs(np.frombuffer(clip.readframes(clip.getnframes()), "<i2")).max())

    for what in ("step", "jump", "land", "music"):
        assert loudness(game_service.listen(game, what)) > 0
    with pytest.raises(ValueError, match="not made yet"):
        game_service.listen(game, "voice_win")  # only the AI makes voices
    loud = game.model_copy(deep=True)
    loud.feel = loud.feel.model_copy(update={"sound_volume": 100})
    assert loudness(game_service.listen(loud, "jump")) > loudness(game_service.listen(game, "jump"))
    assert len(sound.tune("calm", 1, speed=1.3)) < len(sound.tune("calm", 1))
    with pytest.raises(ValueError):
        game_service.listen(game, "roar")


# ----------------------------------------------------------------- AI audio


class _FakeAudio:
    """Stands in for the ElevenLabs client: a tone per request, and a record of what was asked."""

    def __init__(self) -> None:
        import types

        self.asked: list[dict] = []
        self.text_to_sound_effects = types.SimpleNamespace(convert=self._sound)
        self.music = types.SimpleNamespace(compose=self._music)

    def _tone(self, seconds: float) -> list[bytes]:
        import numpy as np

        from animation_factory.processing import sound

        t = np.arange(int(seconds * sound.RATE)) / sound.RATE
        return [(np.sin(2 * np.pi * 330 * t) * 12000).astype("<i2").tobytes()]

    def _sound(self, **kwargs):
        self.asked.append(kwargs)
        return iter(self._tone(kwargs["duration_seconds"]))

    def _music(self, **kwargs):
        self.asked.append(kwargs)
        return iter(self._tone(kwargs["music_length_ms"] / 1000))


def test_ai_makes_sounds_voice_and_music(monkeypatch, manager, project) -> None:
    from animation_factory.core import audio_generation

    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4})
    game = _game()
    game_service.save_game(project, game)
    _make_maps(project, game)
    fake = _FakeAudio()
    monkeypatch.setattr(audio_generation, "make_client", lambda env=None: fake)
    lines: list[str] = []
    result = game_service.make_ai_audio(
        manager, project, {"parts": ["sounds", "voice", "music"], "changes": {"sound_volume": 60}}, log=lines.append
    )
    assert result is not None
    saved = game_service.load_game(project).feel
    assert saved.sound_source == "ai" and saved.music_source == "ai" and saved.voice and saved.sound_volume == 60
    assert game_service.ai_made(project, game_service.load_game(project)) == {"sounds", "voice", "music"}
    sounds = result.folder / "sounds"
    ai = game_service.ai_audio_folder(project, game.title)
    for name in ("step_1", "step_2", "jump", "land", "voice_jump", "voice_land", "voice_win", "music"):
        assert (sounds / f"{name}.wav").read_bytes() == (ai / f"{name}.wav").read_bytes()
    assert "const VOICE := true" in (result.folder / "scripts" / "feel.gd").read_text()
    # The right models, raw audio at Komaya's rate, instrumental music, words about this game.
    effects = [a for a in fake.asked if "text" in a]
    music = [a for a in fake.asked if "prompt" in a]
    assert len(effects) == 7 and len(music) == 1
    assert {a["model_id"] for a in effects} == {audio_generation.SOUND_MODEL} == {"eleven_text_to_sound_v3"}
    assert music[0]["model_id"] == "music_v2_5" and music[0]["force_instrumental"] is True
    assert all(a["output_format"] == "pcm_22050" for a in fake.asked)
    assert any(game.hero_name in a["text"] for a in effects)
    assert "Feeling: asking the AI for footsteps…" in lines
    # Listening plays the AI's version.
    assert game_service.listen(game_service.load_game(project), "voice_win", ai)
    # Rebuilding later reuses the kept files: no new requests.
    asked = len(fake.asked)
    game_service.update_feel(manager, project, {"music_volume": 40})
    assert len(fake.asked) == asked


def test_ai_sounds_not_made_yet_fall_back_to_komaya(monkeypatch, project) -> None:
    _fake_frames(monkeypatch, {"Idle": [_pose(110)] * 4})
    game = _game()
    _make_maps(project, game)
    game.feel = game.feel.model_copy(update={"sound_source": "ai", "music_source": "ai", "voice": True})
    lines: list[str] = []
    folder = game_service.write_game(project, project.characters[0], game, log=lines.append).folder
    assert (folder / "sounds" / "jump.wav").is_file() and (folder / "sounds" / "music.wav").is_file()
    assert not (folder / "sounds" / "voice_jump.wav").exists()
    assert "const VOICE := false" in (folder / "scripts" / "feel.gd").read_text()
    assert any("not made yet" in line for line in lines)


def test_ai_audio_needs_a_key_and_explains_problems(monkeypatch) -> None:
    from elevenlabs.core import ApiError

    from animation_factory.core import audio_generation
    from animation_factory.core.generation_service import GenerationError, GenerationSetupError

    with pytest.raises(GenerationSetupError, match="ElevenLabs key"):
        audio_generation.make_client({})
    assert audio_generation.api_key({"ELEVENLABS_API_KEY": " k "}) == "k"

    class Refusing(_FakeAudio):
        def _sound(self, **kwargs):
            raise ApiError(status_code=401, body={"detail": "bad key"})

    with pytest.raises(GenerationSetupError, match="did not accept the key"):
        audio_generation.make_sound(Refusing(), "a thud", 0.5)

    class Empty(_FakeAudio):
        def _sound(self, **kwargs):
            return iter([b""])

    with pytest.raises(GenerationError, match="no sound"):
        audio_generation.make_sound(Empty(), "a thud", 0.5)


def test_ai_prompts_describe_this_game() -> None:
    game = _game()
    prompts = game_service.ai_prompts(game)
    place = game.levels[0].place.rstrip(".")
    assert place in prompts["step_1"][0] and place in prompts["land"][0]
    assert all(game.hero_name in prompts[name][0] for name in ("voice_jump", "voice_land", "voice_win"))
    assert all(0.5 <= seconds <= 30 for _text, seconds in prompts.values())
    music = game_service.ai_music_prompt(game)
    assert "no vocals" in music and "beats per minute" in music
