"""Recipe-driven clip pipeline: generate, import, process, check, regenerate, export."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from animation_factory.core import pipeline_service, recipe_service
from animation_factory.core.generation_service import GenerationError
from animation_factory.core.models import default_top_margin
from animation_factory.core.project_manager import ProjectValidationError

GREEN = (0, 255, 0, 255)


def _frame_png(index: int, *, empty: bool = False) -> bytes:
    """A 'drawing' on flat green: a figure whose arm swings with the index."""
    image = Image.new("RGBA", (160, 160), GREEN)
    if not empty:
        draw = ImageDraw.Draw(image)
        draw.rectangle((66, 40, 94, 140), fill=(120, 60, 30, 255))  # body
        draw.ellipse((64, 14, 96, 46), fill=(200, 150, 100, 255))  # head
        swing = [(-30, 0), (-10, -20), (10, -30), (30, -10)][index % 4]
        draw.line((80, 60, 80 + swing[0], 100 + swing[1]), fill=(30, 30, 160, 255), width=8)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class FakeGenerator:
    """Returns an empty frame the first time frame 2 is asked for."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def generate(self, request) -> bytes:
        self.calls.append(request.prompt)
        index = int(re.search(r"frame (\d+)", request.prompt).group(1)) - 1
        first_try_of_frame_2 = index == 1 and sum("frame 2" in c for c in self.calls) == 1
        return _frame_png(index, empty=first_try_of_frame_2)


def _recipe(tmp_path: Path, **overrides) -> Path:
    ref = tmp_path / "model_sheet.png"
    ref.write_bytes(_frame_png(0))
    data = {
        "character": "Ahmose",
        "animation": "Wave",
        "fps": 8,
        "frame_width": 64,
        "frame_height": 64,
        "style_prompt": "Side view, flat green background.",
        "references": ["model_sheet.png"],
        "frames": [{"prompt": f"frame {i + 1}: arm position {i + 1}"} for i in range(4)],
        **overrides,
    }
    path = tmp_path / "wave.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _project(manager, tmp_path):
    return manager.create_project("Clip test", parent_dir=tmp_path / "projects")


def test_full_clip_regenerates_the_flagged_frame_and_exports(manager, tmp_path: Path) -> None:
    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path))
    project = _project(manager, tmp_path)
    generator = FakeGenerator()
    lines: list[str] = []
    result = pipeline_service.run_pipeline(
        manager, project, recipe, base, generator, attempts=3, log=lines.append
    )
    # 4 frames + 1 regeneration of the empty frame 2.
    assert len(generator.calls) == 5
    assert result.generated == 5 and result.rounds == 2
    assert result.errors == 0 and result.unresolved_frames == []
    assert any("Frame 2 was flagged" in line for line in lines)
    # References are named as look only, then style, then the pose.
    for call in generator.calls:
        assert call.startswith("Generate an image. The first attached images are the character's model sheet.")
        assert "Do not copy their pose" in call
        assert call.index("Side view, flat green background.") < call.index("Pose: frame")
    # The rejected try is kept beside its replacement.
    folder = pipeline_service.generated_dir(project, recipe)
    assert (folder / "frame_0002.try1.png").is_file()
    character = project.characters[0]
    animation = character.animations[0]
    assert (character.name, animation.name, animation.fps, len(animation.frames)) == ("Ahmose", "Wave", 8, 4)
    assert animation.quality_report is not None and not animation.quality_report.approved
    assert result.sheet_png is not None and result.sheet_png.is_file()
    assert result.export_dir is not None and (result.export_dir / "metadata.json").is_file()
    assert result.preview is not None and result.preview.stat().st_size > 0
    assert "Not approved" in result.summary()


def test_rerun_reuses_frames_and_rebuilds_the_animation(manager, tmp_path: Path) -> None:
    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path))
    project = _project(manager, tmp_path)
    pipeline_service.run_pipeline(manager, project, recipe, base, FakeGenerator(), export=False)
    again = pipeline_service.run_pipeline(manager, project, recipe, base, None, export=False)
    assert again.generated == 0 and again.reused == 4
    animations = project.characters[0].animations
    assert len(animations) == 1 and len(animations[0].frames) == 4


def test_missing_frames_without_a_generator_stop_with_a_clear_message(manager, tmp_path: Path) -> None:
    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path))
    with pytest.raises(GenerationError, match="not been generated"):
        pipeline_service.run_pipeline(manager, _project(manager, tmp_path), recipe, base, None)


def test_given_images_are_used_as_is(manager, tmp_path: Path) -> None:
    for i in range(2):
        (tmp_path / f"drawn_{i}.png").write_bytes(_frame_png(i))
    recipe, base = pipeline_service.load_recipe(
        _recipe(tmp_path, frames=[{"image": "drawn_0.png"}, {"image": "drawn_1.png"}])
    )
    result = pipeline_service.run_pipeline(
        manager, _project(manager, tmp_path), recipe, base, None, export=False
    )
    assert result.reused == 2 and result.generated == 0


def test_recipe_errors_name_the_problem(tmp_path: Path) -> None:
    with pytest.raises(ProjectValidationError, match="missing files"):
        pipeline_service.load_recipe(_recipe(tmp_path, references=["nope.png"]))
    with pytest.raises(ProjectValidationError, match="prompt or an image"):
        pipeline_service.load_recipe(_recipe(tmp_path, frames=[{"prompt": " "}]))
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(ProjectValidationError, match="not valid JSON"):
        pipeline_service.load_recipe(bad)


def test_auto_screen_color_avoids_a_green_character(manager, tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    path = _recipe(tmp_path)
    green = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(green).rectangle((16, 8, 48, 60), fill=(40, 210, 70, 255))
    green.save(tmp_path / "model_sheet.png")
    recipe, base = pipeline_service.load_recipe(path)
    resolved = pipeline_service.resolve_screen_color(recipe, base, log=lambda _m: None)
    assert resolved.background.color in ("#FF00FF", "#0000FF")
    assert "green" not in pipeline_service.screen_prompt(resolved.background.color)


def test_reference_prompt_names_what_each_image_is_for() -> None:
    assert pipeline_service.reference_prompt(False, False) == "Generate an image."
    both = pipeline_service.reference_prompt(True, True)
    assert "Do not copy their pose" in both and both.endswith("Match its pose exactly.")
    assert "model sheet" not in pipeline_service.reference_prompt(False, True)


def test_fixed_screen_color_is_used_in_prompts(manager, tmp_path: Path) -> None:
    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path, screen_color="#ff00ff"))
    resolved = pipeline_service.resolve_screen_color(recipe, base)
    assert resolved.background.color == "#FF00FF"
    assert "magenta #FF00FF" in pipeline_service.screen_prompt("#FF00FF")


def test_frames_are_reported_as_they_arrive(manager, tmp_path: Path) -> None:
    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path))
    project = _project(manager, tmp_path)
    seen: list[int] = []
    pipeline_service.run_pipeline(
        manager, project, recipe, base, FakeGenerator(), export=False,
        log=lambda _m: None, on_frame=lambda index, path: seen.append(index),
    )
    # Four first tries, then frame 2 again after the check.
    assert seen == [0, 1, 2, 3, 1]


def test_stop_keeps_frames_made_so_far(manager, tmp_path: Path) -> None:
    import threading

    recipe, base = pipeline_service.load_recipe(_recipe(tmp_path))
    project = _project(manager, tmp_path)
    stop = threading.Event()

    def on_frame(index: int, _path: Path) -> None:
        if index == 1:
            stop.set()

    with pytest.raises(pipeline_service.PipelineCancelled):
        pipeline_service.run_pipeline(
            manager, project, recipe, base, FakeGenerator(), export=False,
            log=lambda _m: None, on_frame=on_frame, cancel_event=stop,
        )
    folder = pipeline_service.generated_dir(project, recipe)
    assert sorted(p.name for p in folder.glob("frame_*.png")) == ["frame_0001.png", "frame_0002.png"]


# ------------------------------------------------------------- video clips

from test_video_frames import runner_frame, write_video  # noqa: E402


class FakeVideoGenerator:
    """Returns a runner video: a still lead-in, then five 10-frame strides."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.requests: list = []

    def generate_video(self, request) -> bytes:
        self.requests.append(request)
        frames = [runner_frame(0.0) for _ in range(8)] + [runner_frame(t / 10) for t in range(50)]
        return write_video(self.tmp_path / f"made{len(self.requests)}.mp4", frames, 24.0).read_bytes()


class NoVideo:
    def generate_video(self, request) -> bytes:
        raise AssertionError("no new video should be made")


def _video_recipe(tmp_path: Path, **video) -> pipeline_service.ClipRecipe:
    sheet = Image.new("RGBA", (120, 240), (0, 0, 0, 0))
    ImageDraw.Draw(sheet).rectangle((40, 20, 80, 230), fill=(150, 90, 60, 255))
    sheet.save(tmp_path / "sheet.png")
    return pipeline_service.ClipRecipe(
        character="Ahmose",
        animation="Run",
        fps=12,
        frame_width=64,
        frame_height=64,
        references=["sheet.png"],
        video=pipeline_service.VideoRecipe(motion="running at full speed", frame_count=5, **video),
    )


def test_recipes_saved_in_a_project_rebuild_from_the_command_line(manager, tmp_path: Path) -> None:
    # The New clip screen saves recipes in <project>/recipes/ with paths from
    # the project folder; komaya build must still find the files.
    project = _project(manager, tmp_path)
    ref = project.directory / "sources" / "tock.png"
    ref.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (16, 32), (200, 150, 60, 255)).save(ref)
    recipe = pipeline_service.ClipRecipe(
        character="Tock", animation="Run", references=["sources/tock.png"],
        video=pipeline_service.VideoRecipe(motion="running"),
    )
    path = recipe_service.save_recipe(project, recipe)
    loaded, base = pipeline_service.load_recipe(path)
    assert base == project.directory.resolve() and loaded.references == ["sources/tock.png"]
    # Paths next to the recipe file still win when they exist there.
    (path.parent / "sources").mkdir()
    Image.new("RGBA", (16, 32)).save(path.parent / "sources" / "tock.png")
    assert pipeline_service.load_recipe(path)[1] == path.parent


def test_a_video_clip_is_cut_from_one_clean_stride(manager, tmp_path: Path) -> None:
    project = _project(manager, tmp_path)
    recipe = _video_recipe(tmp_path)
    maker = FakeVideoGenerator(tmp_path)
    seen: list[int] = []
    result = pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, None, video_generator=maker,
        on_frame=lambda i, _p: seen.append(i), log=lambda _m: None,
    )
    folder = pipeline_service.generated_dir(project, recipe)
    # The video and the image it started from are kept next to the frames.
    assert (folder / "source.mp4").is_file() and (folder / "start_frame.png").is_file()
    with Image.open(folder / "start_frame.png") as start:
        assert start.size == (1280, 720)
    request = maker.requests[0]
    assert request.image == folder / "start_frame.png" and request.duration_s == 8
    assert "running at full speed" in request.prompt and "treadmill" in request.prompt
    assert "green #00FF00" in request.prompt
    # One stride is 10 video frames; 5 frames are cut from it, 2 apart.
    cut = result.video
    assert cut is not None and cut.origin == "generated"
    assert cut.cycle_period == 10 and cut.match_percent >= 90
    assert [b - a for a, b in zip(cut.indices, cut.indices[1:])] == [2, 2, 2, 2]
    assert seen == [0, 1, 2, 3, 4]
    assert [p.name for p in result.frames] == [f"frame_000{i}.png" for i in range(1, 6)]
    info = json.loads((folder / "cut.json").read_text())
    assert info["indices"] == cut.indices and info["cycle"]["period"] == 10
    assert info["background"]["mode"] == "screen"
    animation = project.characters[0].animations[0]
    assert (animation.name, animation.fps, len(animation.frames)) == ("Run", 12, 5)
    # Headroom above the tallest frame, so no frame touches the top edge.
    margin = animation.processing.normalization.top_margin
    assert margin == default_top_margin(animation.processing.normalization.height) and margin >= 2
    assert result.sheet_png is not None and result.sheet_png.is_file()
    assert "cut from a video (made this run)" in result.summary()


def test_a_rerun_reuses_the_video_instead_of_paying_again(manager, tmp_path: Path) -> None:
    project = _project(manager, tmp_path)
    recipe = _video_recipe(tmp_path)
    pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, None, video_generator=FakeVideoGenerator(tmp_path), export=False
    )
    again = pipeline_service.run_pipeline(
        manager, project, recipe.model_copy(update={"video": recipe.video.model_copy(update={"frame_count": 10})}),
        tmp_path, None, video_generator=NoVideo(), export=False,
    )
    assert again.video is not None and again.video.origin == "earlier"
    assert len(again.frames) == 10 and len(project.characters[0].animations[0].frames) == 10
    assert not (pipeline_service.generated_dir(project, recipe) / "frame_0011.png").exists()


def test_the_users_own_video_file_works_without_a_video_maker(manager, tmp_path: Path) -> None:
    project = _project(manager, tmp_path)
    frames = [runner_frame(t / 10, background=(255, 0, 255)) for t in range(40)]
    write_video(tmp_path / "take.mp4", frames, 24.0)
    recipe = _video_recipe(tmp_path, file="take.mp4")
    result = pipeline_service.run_pipeline(manager, project, recipe, tmp_path, None, export=False)
    assert result.video is not None and result.video.origin == "file"
    assert result.video.path.name == "source.mp4"
    info = json.loads((pipeline_service.generated_dir(project, recipe) / "cut.json").read_text())
    assert info["background"] == {"mode": "screen", "color": "#FF00FF", "tolerance": 35}


def test_play_once_spreads_frames_over_the_whole_movement(manager, tmp_path: Path) -> None:
    project = _project(manager, tmp_path)
    recipe = _video_recipe(tmp_path).model_copy(update={"loop": False})
    result = pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, None, video_generator=FakeVideoGenerator(tmp_path), export=False
    )
    cut = result.video
    assert cut is not None and cut.cycle_period is None
    assert cut.indices[0] <= 8 and cut.indices[-1] >= 45  # first move to the end


def test_a_video_needs_a_reference_image_to_start_from(manager, tmp_path: Path) -> None:
    project = _project(manager, tmp_path)
    recipe = _video_recipe(tmp_path).model_copy(update={"references": []})
    with pytest.raises(GenerationError, match="reference image"):
        pipeline_service.run_pipeline(
            manager, project, recipe, tmp_path, None, video_generator=FakeVideoGenerator(tmp_path)
        )


def test_video_recipes_are_checked() -> None:
    with pytest.raises(ValidationError, match="a sprite sheet or at least one frame"):
        pipeline_service.ClipRecipe(character="A", animation="Run")
    with pytest.raises(ValidationError, match="motion description or a video file"):
        pipeline_service.VideoRecipe()
    with pytest.raises(ValidationError, match="4, 6 or 8"):
        pipeline_service.VideoRecipe(motion="run", duration_s=10)
    with pytest.raises(ValidationError, match=r"\.mp4"):
        pipeline_service.VideoRecipe(file="take.gif")
    assert pipeline_service.VideoRecipe(file="take.MOV").file == "take.MOV"


def test_a_flagged_frame_is_swapped_for_its_neighbour_in_the_video() -> None:
    cut = pipeline_service.VideoCut(Path("v.mp4"), 24.0, [10, 12, 14, 16, 18], total=60, cycle_start=10, cycle_period=10)
    assert pipeline_service._neighbour(cut, 1, 60, set()) == 13
    assert pipeline_service._neighbour(cut, 4, 60, {19}) == 17
    edge = pipeline_service.VideoCut(Path("v.mp4"), 24.0, [10, 11, 12], total=60, cycle_start=10, cycle_period=3)
    assert pipeline_service._neighbour(edge, 1, 60, set()) is None  # nothing left inside the cycle


def test_video_prompt_reads_naturally(tmp_path: Path) -> None:
    recipe = _video_recipe(tmp_path).model_copy(update={"style_prompt": "Crisp outlines"})
    prompt = pipeline_service.video_prompt(recipe, "#FF00FF")
    assert prompt.startswith("Generate a video. Animate this exact character: running at full speed.")
    assert "magenta #FF00FF" in prompt and "Crisp outlines." in prompt
    once = pipeline_service.video_prompt(recipe.model_copy(update={"loop": False}), "#00FF00")
    assert "whole movement once" in once and "treadmill" not in once


# ----------------------------------------------------------- sprite sheets

from test_sheet_cutter import _sheet  # noqa: E402


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class FakeSheetGenerator:
    """Hands out the given sheets in turn and records every request."""

    def __init__(self, *sheets: Image.Image) -> None:
        self.sheets = list(sheets)
        self.requests: list = []

    def generate(self, request) -> bytes:
        self.requests.append(request)
        return _png(self.sheets[min(len(self.requests), len(self.sheets)) - 1])


def _sheet_recipe(tmp_path: Path, **sheet) -> pipeline_service.ClipRecipe:
    ref = Image.new("RGBA", (120, 240), (0, 0, 0, 0))
    ImageDraw.Draw(ref).rectangle((40, 20, 80, 230), fill=(150, 90, 60, 255))
    ref.save(tmp_path / "ref.png")
    return pipeline_service.ClipRecipe(
        character="Tock",
        animation="Run",
        fps=12,
        frame_width=64,
        frame_height=64,
        screen_color="#00FF00",
        references=["ref.png"],
        sheet=pipeline_service.SheetRecipe(motion="running at full speed", **sheet),
    )


def test_a_sheet_clip_draws_one_sheet_cuts_it_and_keeps_it(manager, tmp_path: Path) -> None:
    recipe = _sheet_recipe(tmp_path)
    project = _project(manager, tmp_path)
    generator = FakeSheetGenerator(_sheet())
    lines: list[str] = []
    ready: list[int] = []
    result = pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, generator, attempts=3, export=False,
        log=lines.append, on_frame=lambda i, _p: ready.append(i),
    )
    assert len(generator.requests) == 1
    request = generator.requests[0]
    assert "4 columns and 2 rows" in request.prompt and "#00FF00" in request.prompt
    assert request.images == (tmp_path / "ref.png",)
    folder = pipeline_service.generated_dir(project, recipe)
    for name in ("sheet.png", "sheet_cut.png", "sheet_cut.json"):
        assert (folder / name).is_file()
    assert len(result.frames) == 8 and all(p.is_file() for p in result.frames)
    assert ready == list(range(8))
    info = json.loads((folder / "sheet_cut.json").read_text())
    assert info["layout"] == {"columns": 4, "rows": 2} and len(info["regions"]) == 8
    assert info["background"]["mode"] == "screen"
    assert result.sheet is not None and result.sheet.origin == "generated" and result.sheet.tries == 1
    assert result.generated == 8
    animation = project.characters[0].animations[0]
    assert len(animation.frames) == 8 and animation.processing.background.color == "#00FF00"
    assert any(line.startswith("Cut 8 frames from the sheet") for line in lines)
    assert "sprite sheet" in result.summary()


def test_a_sheet_with_the_wrong_pose_count_is_drawn_again(manager, tmp_path: Path) -> None:
    recipe = _sheet_recipe(tmp_path)
    project = _project(manager, tmp_path)
    generator = FakeSheetGenerator(_sheet(skip=3), _sheet())
    lines: list[str] = []
    result = pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, generator, attempts=3, export=False, log=lines.append
    )
    assert len(generator.requests) == 2
    assert any("shows 7 poses, but 8 were asked for" in line and "new sheet" in line for line in lines)
    folder = pipeline_service.generated_dir(project, recipe)
    assert (folder / "sheet.try1.png").is_file()  # the first sheet is kept for a look
    assert result.sheet is not None and result.sheet.tries == 2 and result.sheet.kept == 2


def test_the_sheet_with_fewer_problems_is_kept(manager, tmp_path: Path, monkeypatch) -> None:
    recipe = _sheet_recipe(tmp_path)
    project = _project(manager, tmp_path)
    first, second = _sheet(), _sheet(sword_gap=10)
    generator = FakeSheetGenerator(first, second)
    flags = iter([[0], [0, 1], [0]])  # sheet 1, sheet 2, sheet 1 again
    monkeypatch.setattr(pipeline_service, "_flagged", lambda _recipe, _report: next(flags))
    lines: list[str] = []
    result = pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, generator, attempts=2, export=False, log=lines.append
    )
    assert len(generator.requests) == 2
    assert "Going back to sheet 1: it had fewer problems." in lines
    folder = pipeline_service.generated_dir(project, recipe)
    assert (folder / "sheet.png").read_bytes() == _png(first)
    assert not (folder / "sheet.best.png").exists()
    assert result.sheet is not None and (result.sheet.tries, result.sheet.kept) == (2, 1)
    assert result.unresolved_frames == [0]
    assert "used sheet 1" in result.sheet.describe()


def test_a_sheet_reruns_from_disk_without_drawing(manager, tmp_path: Path) -> None:
    recipe = _sheet_recipe(tmp_path)
    project = _project(manager, tmp_path)
    pipeline_service.run_pipeline(
        manager, project, recipe, tmp_path, FakeSheetGenerator(_sheet()), export=False
    )
    result = pipeline_service.run_pipeline(manager, project, recipe, tmp_path, None, export=False)
    assert result.sheet is not None and result.sheet.origin == "earlier"
    assert len(result.frames) == 8


def test_your_own_sheet_is_cut_without_any_model(manager, tmp_path: Path) -> None:
    _sheet(6, 3, background=(0, 0, 0, 0), mode="RGBA").save(tmp_path / "mine.png")
    recipe = _sheet_recipe(tmp_path, file="mine.png", frame_count=6)
    project = _project(manager, tmp_path)
    result = pipeline_service.run_pipeline(manager, project, recipe, tmp_path, None, export=False)
    assert result.sheet is not None and result.sheet.origin == "file"
    assert len(result.frames) == 6
    animation = project.characters[0].animations[0]
    assert animation.processing.background.mode.value == "none"


def test_your_own_sheet_with_a_different_count_explains_what_to_change(manager, tmp_path: Path) -> None:
    _sheet(6, 3).save(tmp_path / "mine.png")
    recipe = _sheet_recipe(tmp_path, file="mine.png", frame_count=8)
    project = _project(manager, tmp_path)
    with pytest.raises(GenerationError, match="shows 6 poses, but 8.*Set the frame count"):
        pipeline_service.run_pipeline(manager, project, recipe, tmp_path, None, export=False)


def test_sheet_recipes_are_checked(tmp_path: Path) -> None:
    sheet = pipeline_service.SheetRecipe(motion="running")
    video = pipeline_service.VideoRecipe(motion="running")
    with pytest.raises(ValidationError, match="cannot also have a video"):
        pipeline_service.ClipRecipe(character="A", animation="Run", sheet=sheet, video=video)
    with pytest.raises(ValidationError):
        pipeline_service.SheetRecipe(motion="running", frame_count=17)
    with pytest.raises(ValidationError, match="png"):
        pipeline_service.SheetRecipe(file="sheet.gif")
    with pytest.raises(ValidationError, match="motion description or a sheet image"):
        pipeline_service.SheetRecipe()
    path = tmp_path / "run.json"
    path.write_text(json.dumps({"character": "A", "animation": "Run", "sheet": {"file": "gone.png"}}))
    with pytest.raises(ProjectValidationError, match="gone.png"):
        pipeline_service.load_recipe(path)


def test_sheet_prompt_names_the_layout_the_cycle_and_the_screen(tmp_path: Path) -> None:
    recipe = _sheet_recipe(tmp_path, frame_count=7)
    prompt = pipeline_service.sheet_prompt(recipe, "#FF00FF")
    assert "7 animation frames" in prompt
    assert "4 columns and 2 rows" in prompt and "leave the last cell empty" in prompt
    assert "leads smoothly back into the first" in prompt
    assert "magenta #FF00FF" in prompt
    once = recipe.model_copy(update={"loop": False})
    assert "from start to finish" in pipeline_service.sheet_prompt(once, "#00FF00")
