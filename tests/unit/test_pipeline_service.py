"""Recipe-driven clip pipeline: generate, import, process, check, regenerate, export."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import pipeline_service
from animation_factory.core.generation_service import GenerationError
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
