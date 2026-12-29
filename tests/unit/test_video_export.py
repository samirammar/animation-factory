from __future__ import annotations

import threading
from pathlib import Path

import cv2
import pytest
from PIL import Image, ImageDraw

from animation_factory.core import (
    character_service,
    import_service,
    processing_service,
    video_export_service,
)
from animation_factory.core.models import (
    AlignmentConfig,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    PlaybackDirection,
    ScaleMode,
)
from animation_factory.core.playback import playback_sequence
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectStorageError,
    ProjectValidationError,
)
from animation_factory.core.video_export_service import VideoExportOptions
from animation_factory.processing.errors import ProcessingCancelled, VideoExportError
from animation_factory.processing.video import CHECKER_DARK, CHECKER_LIGHT, encode_video

_COLORS = ((220, 40, 40, 255), (40, 200, 40, 255), (40, 80, 220, 255))


def _solid_frame(index: int, size: int = 48) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    border = max(4, size // 6)
    draw.rectangle(
        [border, border, size - border - 1, size - border - 1],
        fill=_COLORS[index % len(_COLORS)],
    )
    return image


def _decode_mp4(path: Path) -> list[Image.Image]:
    capture = cv2.VideoCapture(str(path))
    assert capture.isOpened()
    frames: list[Image.Image] = []
    try:
        while True:
            ok, array = capture.read()
            if not ok:
                break
            frames.append(Image.fromarray(cv2.cvtColor(array, cv2.COLOR_BGR2RGB)))
    finally:
        capture.release()
    return frames


def _close_rgb(actual: tuple[int, ...], expected: tuple[int, int, int], tolerance: int) -> bool:
    return all(abs(int(a) - b) <= tolerance for a, b in zip(actual[:3], expected))


def test_encode_mp4_and_gif_preserve_order_and_background(tmp_path: Path) -> None:
    frames = [_solid_frame(0), _solid_frame(1), _solid_frame(2)]

    mp4_path = tmp_path / "clip.mp4"
    mp4_path.write_bytes(
        encode_video(
            frames,
            fmt="mp4",
            fps=6,
            background="color",
            background_color="#102030",
        )
    )
    decoded = _decode_mp4(mp4_path)
    assert len(decoded) == 3
    center = 24
    for frame, expected in zip(decoded, _COLORS):
        assert _close_rgb(frame.getpixel((center, center)), expected[:3], 30)
        assert _close_rgb(frame.getpixel((2, 2)), (0x10, 0x20, 0x30), 30)

    gif_path = tmp_path / "clip.gif"
    gif_path.write_bytes(
        encode_video(
            [_solid_frame(2), _solid_frame(0), _solid_frame(1)],
            fmt="gif",
            fps=10,
            background="checker",
        )
    )
    with Image.open(gif_path) as gif:
        assert gif.n_frames == 3
        for index, expected in zip(range(3), (2, 0, 1)):
            gif.seek(index)
            rgb = gif.convert("RGB")
            assert _close_rgb(rgb.getpixel((center, center)), _COLORS[expected][:3], 12)
            # 48×48 uses an 8 px checker cell: (0,0) light, (8,0) dark.
            corner = rgb.getpixel((0, 0))
            neighbour = rgb.getpixel((8, 0))
            assert _close_rgb(corner, CHECKER_LIGHT[:3], 6)
            assert _close_rgb(neighbour, CHECKER_DARK[:3], 6)


def test_encode_video_reports_progress_and_honours_cancellation() -> None:
    frames = [_solid_frame(0)] * 3
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        encode_video(frames, fmt="mp4", cancel_event=cancel)
    with pytest.raises(ProcessingCancelled):
        encode_video(frames, fmt="gif", cancel_event=cancel)

    progress: list[float] = []
    data = encode_video(frames, fmt="gif", progress=progress.append)
    assert data
    assert progress == sorted(progress) and progress[-1] == 1.0

    with pytest.raises(VideoExportError, match="No frames"):
        encode_video([], fmt="mp4")
    with pytest.raises(VideoExportError, match="Unsupported video format"):
        encode_video(frames, fmt="avi")
    with pytest.raises(VideoExportError, match="Unsupported video background"):
        encode_video(frames, background="gradient")


def test_playback_sequence_matches_preview_semantics() -> None:
    assert playback_sequence(0) == []
    assert playback_sequence(3) == [0, 1, 2]
    assert playback_sequence(3, direction=PlaybackDirection.REVERSE) == [2, 1, 0]
    assert playback_sequence(3, direction="ping_pong", loop=True) == [0, 1, 2, 1]
    assert playback_sequence(3, direction="ping_pong", loop=False) == [0, 1, 2, 1, 0]
    assert playback_sequence(1, direction="ping_pong", loop=False) == [0]


def _prepared_project(
    manager: ProjectManager, tmp_path: Path
) -> tuple[object, str, str, object]:
    project = manager.create_project(
        "Video Lab", parent_dir=tmp_path, frame_width=64, frame_height=64
    )
    character = character_service.add_character(project, name="Hero")
    animation = character_service.add_animation(project, character.id, name="Walk")
    sources = []
    for index in range(3):
        path = tmp_path / f"frame_{index}.png"
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle([8, 8, 55, 55], fill=_COLORS[index % len(_COLORS)])
        image.save(path)
        sources.append(path)
    staged = import_service.stage_import_files(project, sources)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan
        )
    finally:
        import_service.discard_staged_import(project, staged)
    animation = character_service.update_animation_processing(
        project,
        character.id,
        animation.id,
        normalization=NormalizationConfig(
            width=64, height=64, scale_mode=ScaleMode.NONE
        ),
        alignment=AlignmentConfig(pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER)),
    )
    processing_service.run_all_stages(project, character.id, animation.id)
    manager.save_project(project)
    return project, character.id, animation.id, animation


def test_export_video_mp4_and_gif_follow_saved_playback(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, animation = _prepared_project(manager, tmp_path)
    progress: list[float] = []
    result = video_export_service.build_video(
        project,
        char_id,
        anim_id,
        options=VideoExportOptions(
            format="mp4",
            fps=8,
            background="color",
            background_color="#102030",
            repeats=2,
        ),
        progress=progress.append,
    )
    assert result.source_frame_count == 3
    assert result.sequence == (0, 1, 2)
    assert result.frame_count == 6
    assert (result.width, result.height) == (64, 64)
    assert result.used_stage_outputs is True
    assert progress == sorted(progress) and progress[-1] == 1.0

    mp4_dest = tmp_path / "review" / "walk"
    saved_mp4 = video_export_service.export_video(
        project,
        char_id,
        anim_id,
        mp4_dest,
        options=VideoExportOptions(
            format="mp4",
            fps=8,
            background="color",
            background_color="#102030",
            repeats=2,
        ),
    )
    assert saved_mp4 == mp4_dest.with_suffix(".mp4")
    assert len(_decode_mp4(saved_mp4)) == 6

    # Ping-pong looping adds the return trip (0,1,2,1) to the exported cycle.
    animation.playback_direction = PlaybackDirection.PING_PONG
    animation.loop = True
    manager.save_project(project)
    gif_dest = tmp_path / "review" / "walk.gif"
    saved_gif = video_export_service.export_video(
        project,
        char_id,
        anim_id,
        gif_dest,
        options=VideoExportOptions(
            format="gif",
            fps=10,
            background="checker",
            repeats=1,
        ),
    )
    assert saved_gif == gif_dest
    with Image.open(saved_gif) as gif:
        assert gif.n_frames == 4


def test_video_export_validation_cancellation_and_write_errors(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, animation = _prepared_project(manager, tmp_path)
    with pytest.raises(ProjectValidationError, match="format"):
        video_export_service.validate_options(VideoExportOptions(format="avi"))
    with pytest.raises(ProjectValidationError, match="FPS"):
        video_export_service.validate_options(VideoExportOptions(fps=0))
    with pytest.raises(ProjectValidationError, match="FPS"):
        video_export_service.validate_options(VideoExportOptions(fps=121))
    with pytest.raises(ProjectValidationError, match="background"):
        video_export_service.validate_options(VideoExportOptions(background="gradient"))
    with pytest.raises(ProjectValidationError, match="Background color"):
        video_export_service.validate_options(
            VideoExportOptions(background_color="not-a-color")
        )
    with pytest.raises(ProjectValidationError, match="Repeats"):
        video_export_service.validate_options(VideoExportOptions(repeats=0))
    normalized = video_export_service.validate_options(
        VideoExportOptions(background="color", background_color="#abc")
    )
    assert normalized.background_color == "#AABBCC"

    assert (
        video_export_service.suggest_video_filename("Hero One", "Walk Cycle", "gif")
        == "hero-one-walk-cycle.gif"
    )
    with pytest.raises(ValueError):
        video_export_service.suggest_video_filename("Hero", "Walk", "avi")

    cancel = threading.Event()
    cancel.set()
    destination = tmp_path / "cancelled.mp4"
    with pytest.raises(ProcessingCancelled):
        video_export_service.export_video(
            project,
            char_id,
            anim_id,
            destination,
            options=VideoExportOptions(format="mp4", repeats=1),
            cancel_event=cancel,
        )
    assert not destination.exists()

    empty = character_service.add_animation(project, char_id, name="Idle")
    with pytest.raises(ProjectValidationError, match="no frames"):
        video_export_service.export_video(
            project, char_id, empty.id, tmp_path / "idle.mp4"
        )

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(ProjectStorageError, match="Could not write the video file"):
        video_export_service.export_video(
            project,
            char_id,
            anim_id,
            blocker / "walk.mp4",
            options=VideoExportOptions(format="mp4", repeats=1),
        )
