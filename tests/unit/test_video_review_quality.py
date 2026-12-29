"""Review-video fidelity: GIF timing, stable palette, scaling, MP4 sizing."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from animation_factory.core import video_export_service
from animation_factory.core.project_manager import ProjectValidationError
from animation_factory.core.video_export_service import (
    VideoExportOptions,
    repeated_sequence,
    suggest_video_scale,
)
from animation_factory.processing.errors import VideoExportError
from animation_factory.processing.video import (
    encode_video,
    gif_frame_durations,
    output_size,
)


def _sprite(index: int, size: tuple[int, int] = (16, 16)) -> Image.Image:
    """Small pixel-art frame: a 1-px outlined block that moves each frame."""
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    x = 2 + index % 4
    draw.rectangle([x, 4, x + 6, 12], fill=(230, 180, 60, 255), outline=(20, 20, 30, 255))
    return image


def _gif_durations(data: bytes) -> list[int]:
    gif = Image.open(io.BytesIO(data))
    durations = []
    for index in range(gif.n_frames):
        gif.seek(index)
        durations.append(gif.info["duration"])
    return durations


@pytest.mark.parametrize("fps", [1, 6, 8, 12, 15, 18, 24, 30, 60])
def test_gif_durations_keep_exact_cumulative_timing(fps: int) -> None:
    count = 36
    durations = gif_frame_durations(count, fps)
    assert len(durations) == count
    assert all(value % 10 == 0 and value >= 20 for value in durations)
    # Every frame boundary sits within half a centisecond of the ideal time
    # (as long as the rate is representable at all; 60 fps is clamped).
    if fps <= 50:
        elapsed = 0
        for index, value in enumerate(durations, start=1):
            elapsed += value
            assert abs(elapsed - index * 1000 / fps) <= 5


def test_gif_frame_durations_edge_cases() -> None:
    assert gif_frame_durations(0, 12) == []
    with pytest.raises(VideoExportError):
        gif_frame_durations(3, 0)


def test_gif_at_18_fps_plays_at_18_fps_not_20() -> None:
    frames = [_sprite(index) for index in range(12)]
    data = encode_video(frames, fmt="gif", fps=18)
    durations = _gif_durations(data)
    assert len(durations) == 12
    # 12 frames at 18 fps = 666.7 ms; uniform 50 ms frames would give 600 ms.
    assert sum(durations) in (660, 670)
    assert set(durations) <= {50, 60}


def test_gif_uses_one_palette_so_flat_colours_do_not_flicker() -> None:
    # Frames with very different colour content: per-frame quantization would
    # map the shared background/body colour to slightly different values.
    frames = []
    for index in range(6):
        image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle([4, 4, 27, 27], fill=(200, 120, 80, 255))
        for step in range(40):
            hue = (index * 40 + step * 6) % 255
            draw.point((step % 32, 30), fill=(hue, 255 - hue, (hue * 3) % 255, 255))
        frames.append(image)
    data = encode_video(frames, fmt="gif", fps=12, background="color", background_color="#102030")
    gif = Image.open(io.BytesIO(data))
    body, background = set(), set()
    for index in range(gif.n_frames):
        gif.seek(index)
        rgb = gif.convert("RGB")
        body.add(rgb.getpixel((15, 15)))
        background.add(rgb.getpixel((1, 1)))
    assert len(body) == 1
    assert len(background) == 1


def test_scale_enlarges_with_crisp_whole_pixels() -> None:
    frames = [_sprite(index) for index in range(3)]
    data = encode_video(
        frames, fmt="gif", fps=12, scale=4, background="color", background_color="#000000"
    )
    gif = Image.open(io.BytesIO(data))
    assert gif.size == (64, 64)
    gif.seek(0)
    scaled = np.asarray(gif.convert("RGB"))
    source = np.asarray(
        Image.alpha_composite(Image.new("RGBA", (16, 16), (0, 0, 0, 255)), frames[0]).convert("RGB")
    )
    # Nearest-neighbour: each source pixel becomes an exact 4×4 block.
    assert np.array_equal(scaled[::4, ::4], source)
    assert np.array_equal(scaled[3::4, 3::4], source)


def test_output_size_pads_odd_dimensions_for_video() -> None:
    assert output_size((127, 129)) == (127, 129)
    assert output_size((127, 129), even=True) == (128, 130)
    assert output_size((127, 129), 2, even=True) == (254, 258)


def test_mp4_keeps_every_pixel_of_odd_sized_frames() -> None:
    frames = []
    for index in range(4):
        image = Image.new("RGBA", (31, 17), (0, 0, 0, 0))
        # Bright marker in the last column/row, which encoders used to crop.
        image.putpixel((30, 16), (255, 255, 255, 255))
        image.putpixel((30, 0), (255, 255, 255, 255))
        frames.append(image)
    data = encode_video(frames, fmt="mp4", fps=12, background="color", background_color="#000000", scale=2)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "clip.mp4"
        path.write_bytes(data)
        capture = cv2.VideoCapture(str(path))
        try:
            ok, array = capture.read()
        finally:
            capture.release()
    assert ok
    height, width = array.shape[:2]
    assert (width, height) == (62, 34)
    # The scaled marker block at the right edge survived encoding.
    assert array[32, 60].mean() > 120


def test_encode_video_rejects_invalid_scale() -> None:
    frames = [_sprite(0)]
    for scale in (0, 9, 2.0, True):
        with pytest.raises(VideoExportError):
            encode_video(frames, fmt="gif", fps=12, scale=scale)  # type: ignore[arg-type]


def test_repeated_sequence_does_not_double_the_seam_frame() -> None:
    assert repeated_sequence([0, 1, 2, 3], 2) == [0, 1, 2, 3, 0, 1, 2, 3]
    # Play-once ping-pong ends where it starts.
    assert repeated_sequence([0, 1, 2, 1, 0], 3) == [0, 1, 2, 1, 0, 1, 2, 1, 0, 1, 2, 1, 0]
    assert repeated_sequence([0], 3) == [0, 0, 0]
    assert repeated_sequence([], 3) == []
    assert repeated_sequence([0, 1], 0) == []


def test_suggest_video_scale_targets_review_size() -> None:
    assert suggest_video_scale(128, 128) == 4
    assert suggest_video_scale(64, 48) == 8
    assert suggest_video_scale(200, 100) == 2
    assert suggest_video_scale(640, 512) == 1
    assert suggest_video_scale(2000, 2000) == 1


def test_validate_options_checks_scale() -> None:
    assert video_export_service.validate_options(VideoExportOptions(scale=4)).scale == 4
    for scale in (0, 9, 1.5, True):
        with pytest.raises(ProjectValidationError):
            video_export_service.validate_options(VideoExportOptions(scale=scale))  # type: ignore[arg-type]
