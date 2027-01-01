"""New clip screen logic that does not need Flet running."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from animation_factory.core import character_service, recipe_service
from animation_factory.core.models import GenerationRoute, GenerationSettings, VideoSource
from animation_factory.core.pipeline_service import ClipRecipe, FrameRecipe, VideoCut
from animation_factory.features.new_clip.view import (
    ClipDraft,
    draft_for,
    draft_to_recipe,
    image_route_description,
    phase_for,
    recipe_to_draft,
    route_description,
    sheet_layout_text,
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
        name="Run",
        motion="running at full speed",
    )
    for key, value in changes.items():
        setattr(draft, key, value)
    return draft


def test_draft_becomes_a_video_recipe_with_the_characters_references(project) -> None:
    recipe = draft_to_recipe(
        project, _draft(project, fps=18, loop=False, screen="#FF00FF", frame_count=10, duration=6)
    )
    assert recipe.character == "Ahmose" and recipe.animation == "Run"
    assert recipe.fps == 18 and recipe.loop is False and recipe.screen_color == "#FF00FF"
    assert recipe.references == project.characters[0].reference_images
    assert recipe.frames == []
    assert recipe.video is not None
    assert (recipe.video.motion, recipe.video.frame_count, recipe.video.duration_s) == (
        "running at full speed",
        10,
        6,
    )
    assert recipe.video.file is None


def test_problems_are_explained_in_plain_words(project, manager, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="name"):
        draft_to_recipe(project, _draft(project, name="  "))
    with pytest.raises(ValueError, match="Describe what the character does"):
        draft_to_recipe(project, _draft(project, motion=""))
    with pytest.raises(ValueError, match="Choose the video file"):
        draft_to_recipe(project, _draft(project, source="file"))
    bare = manager.create_project("Bare", parent_dir=tmp_path / "bare")
    character_service.add_character(bare, name="Nobody")
    with pytest.raises(ValueError, match="no reference image yet"):
        draft_to_recipe(bare, ClipDraft(character_id=bare.characters[0].id, name="Run", motion="run"))


def test_a_video_file_needs_no_motion_or_reference(project, tmp_path: Path) -> None:
    clip = tmp_path / "take.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    relative = recipe_service.import_video(project, project.characters[0].id, clip)
    assert relative.startswith("sources/characters/") and relative.endswith("take.mp4")
    assert (Path(project.directory) / relative).is_file() and clip.is_file()
    recipe = draft_to_recipe(project, _draft(project, motion="", source="file", video_file=relative))
    assert recipe.video is not None and recipe.video.file == relative
    with pytest.raises(Exception, match="mp4"):
        recipe_service.import_video(project, project.characters[0].id, tmp_path / "notes.txt")


def test_saved_recipe_loads_back_into_the_same_draft(project) -> None:
    draft = _draft(project, frame_count=12, duration=4, style="Crisp outlines")
    path = recipe_service.save_recipe(project, draft_to_recipe(project, draft))
    assert path == recipe_service.recipe_path(project, "Ahmose", "Run")
    saved = recipe_service.list_recipes(project)
    assert [item.path for item in saved] == [path]
    loaded = recipe_to_draft(project, saved[0].recipe)
    assert (loaded.name, loaded.motion, loaded.frame_count, loaded.duration, loaded.style) == (
        "Run",
        "running at full speed",
        12,
        4,
        "Crisp outlines",
    )
    assert loaded.source == "generate" and loaded.character_id == project.characters[0].id


def test_an_older_frame_by_frame_clip_opens_as_a_motion(project) -> None:
    old = ClipRecipe(
        character="Ahmose",
        animation="Wave",
        frames=[FrameRecipe(prompt="Arm down."), FrameRecipe(prompt="Arm up.")],
    )
    draft = recipe_to_draft(project, old)
    assert draft.motion == "Arm down; Arm up"
    assert draft.frame_count == 2 and draft.source == "generate"


def test_route_description_is_plain() -> None:
    assert route_description(GenerationSettings()).startswith("Gemini website (Veo), in a visible Chrome window")
    assert "Google AI plan" in route_description(GenerationSettings())
    api = GenerationSettings(route=GenerationRoute.API, video_model="veo-3.1-fast-generate-preview")
    assert route_description(api) == "Veo API, veo-3.1-fast-generate-preview"
    fal = GenerationSettings(video_source=VideoSource.FAL, video_model="kling/v4.5-preview/image-to-video")
    assert route_description(fal) == "fal.ai, kling/v4.5-preview/image-to-video"
    mcp = GenerationSettings(video_source=VideoSource.MCP, mcp_server="npx -y video-mcp", mcp_tool="i2v")
    assert route_description(mcp) == "MCP server npx -y video-mcp, tool i2v"


def test_log_lines_move_the_step_tracker() -> None:
    assert phase_for("Asking for the video (8 seconds)…") == "video"
    assert phase_for("Using the video take.mp4.") == "video"
    assert phase_for("Reading the video and looking for a clean cycle…") == "cycle"
    assert phase_for("Found a repeating cycle of 0.67 s (12 video frames, 100% loop match) and cut 8 frames from it.") == "frames"
    assert phase_for("Processing and checking (round 1)…") == "check"
    assert phase_for("Building the sprite sheet…") is None


def test_cut_description_reads_well() -> None:
    cut = VideoCut(Path("source.mp4"), 24.0, [10, 13, 16], total=192, cycle_start=10, cycle_period=9, match_percent=97)
    assert cut.describe() == (
        "Found a repeating cycle of 0.38 s (9 video frames, 97% loop match) and cut 3 frames from it."
    )
    spread = VideoCut(Path("source.mp4"), 24.0, [0, 50, 100])
    assert spread.describe().startswith("No clean repeat was found")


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


def test_a_new_draft_starts_from_the_project_and_character(project) -> None:
    project.default_fps = 18
    project.characters[0].art_style = "flat cartoon"
    draft = draft_for(project)
    assert draft.fps == 18
    assert draft.style == "flat cartoon"
    assert draft.character_id == project.characters[0].id


# ----------------------------------------------------------- sprite sheets


def test_a_sheet_draft_becomes_a_sheet_recipe(project) -> None:
    recipe = draft_to_recipe(project, _draft(project, source="sheet", frame_count=6))
    assert recipe.video is None and recipe.sheet is not None
    assert (recipe.sheet.motion, recipe.sheet.frame_count, recipe.sheet.file) == ("running at full speed", 6, None)
    assert recipe.references == project.characters[0].reference_images


def test_sheet_drafts_explain_their_limits(project) -> None:
    with pytest.raises(ValueError, match="2 to 16 poses; make a video for longer clips"):
        draft_to_recipe(project, _draft(project, source="sheet", frame_count=24))
    with pytest.raises(ValueError, match="Choose the sprite sheet"):
        draft_to_recipe(project, _draft(project, source="sheet_file"))
    character_service.add_character(project, name="Nobody")
    bare = _draft(project, source="sheet", character_id=project.characters[1].id)
    with pytest.raises(ValueError, match="The sheet is drawn from it"):
        draft_to_recipe(project, bare)


def test_your_own_sheet_is_copied_in_and_needs_no_motion(project, tmp_path: Path) -> None:
    source = tmp_path / "mine.png"
    Image.new("RGB", (64, 32), (0, 255, 0)).save(source)
    relative = recipe_service.import_sheet(project, project.characters[0].id, source)
    assert relative.endswith("sheets/mine.png") and (Path(project.directory) / relative).is_file()
    recipe = draft_to_recipe(project, _draft(project, source="sheet_file", sheet_file=relative, motion=""))
    assert recipe.sheet is not None and recipe.sheet.file == relative


def test_a_saved_sheet_recipe_loads_back_into_the_same_draft(project) -> None:
    draft = _draft(project, source="sheet", frame_count=12, fps=10)
    back = recipe_to_draft(project, draft_to_recipe(project, draft))
    assert (back.source, back.frame_count, back.motion, back.fps) == ("sheet", 12, draft.motion, 10)


def test_sheet_log_lines_move_the_step_tracker() -> None:
    assert phase_for("Asking for the sprite sheet (8 poses, 4 × 2)…") == "sheet"
    assert phase_for("Reusing the sprite sheet drawn earlier.") == "sheet"
    assert phase_for("Cutting the sheet into its poses…") == "cut"
    assert phase_for("Cut 8 frames from the sheet: each pose stood apart.") == "frames"
    assert phase_for("2 frames were flagged; drawing a new sheet and keeping the better one…") == "sheet"
    assert phase_for("Processing and checking (round 1)…") == "check"


def test_sheet_maker_and_layout_are_described_plainly() -> None:
    browser = GenerationSettings()
    assert image_route_description(browser).startswith("Gemini website") and "free account" in image_route_description(browser)
    api = GenerationSettings(route=GenerationRoute.API, model="gemini-2.5-flash-image")
    assert image_route_description(api) == "Google Gemini API, gemini-2.5-flash-image"
    assert sheet_layout_text(8) == "Drawn as 4 × 2 on one image."
    assert "2 to 16" in sheet_layout_text(30)
