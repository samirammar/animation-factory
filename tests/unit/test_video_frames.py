"""Cutting frames out of a video: decoding, screen color, cycle finding, picking."""

from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from animation_factory.processing import video_frames as vf
from animation_factory.processing.errors import VideoFramesError

GREEN = (0, 255, 0)


def runner_frame(phase: float, *, size=(320, 240), background=GREEN, x_shift: int = 0) -> np.ndarray:
    """A simple runner: legs and arms swing with ``phase`` (0..1 is one full stride).

    The near leg is darker than the far leg, as in real art, so one stride
    (both legs) differs from half a stride (legs swapped).
    """
    w, h = size
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    hip = (w // 2 + x_shift, int(h * 0.55 - 6 * abs(math.sin(2 * math.pi * phase))))
    swing = math.sin(2 * math.pi * phase)
    for sign, color in ((-1, (120, 80, 60)), (1, (200, 150, 110))):  # far leg, near leg
        angle = sign * 0.7 * swing
        knee = (hip[0] + int(40 * math.sin(angle)), hip[1] + int(40 * math.cos(angle)))
        foot = (knee[0] + int(35 * math.sin(angle - 0.4 * abs(swing))), knee[1] + 35)
        draw.line([hip, knee, foot], fill=color, width=10)
    shoulder = (hip[0], hip[1] - 60)
    draw.line([hip, shoulder], fill=(60, 90, 200), width=18)
    for sign, color in ((1, (110, 70, 50)), (-1, (210, 160, 120))):  # arms swing against legs
        angle = sign * 0.8 * swing
        hand = (shoulder[0] + int(38 * math.sin(angle)), shoulder[1] + int(38 * math.cos(angle)))
        draw.line([shoulder, hand], fill=color, width=8)
    draw.ellipse((shoulder[0] - 14, shoulder[1] - 34, shoulder[0] + 14, shoulder[1] - 6), fill=(230, 190, 150))
    return np.asarray(image)


def write_video(path: Path, frames: list[np.ndarray], fps: float) -> Path:
    h, w = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for frame in frames:
        writer.write(cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
    writer.release()
    return path


def running_video(tmp_path: Path, *, period: int = 10, cycles: int = 5, hold: int = 8, fps: float = 24.0) -> Path:
    """Holds the first pose (as video models do), then runs; drifts slowly sideways."""
    frames = [runner_frame(0.0) for _ in range(hold)]
    frames += [
        runner_frame(t / period, x_shift=t // 6) for t in range(period * cycles)
    ]
    return write_video(tmp_path / "run.mp4", frames, fps)


def test_finds_one_full_stride_after_the_still_lead_in(tmp_path: Path) -> None:
    video = vf.read_video(running_video(tmp_path))
    assert video.fps == pytest.approx(24.0, abs=0.5) and len(video.frames) == 58
    screen = vf.detect_screen_color(video.frames)
    assert screen == "#00FF00"
    features, boxes = vf.frame_features(video.frames, screen)
    assert all(box is not None for box in boxes)
    distances = vf.distance_matrix(features)
    first, _last = vf.moving_range(distances)
    assert 6 <= first <= 9  # the held frames are skipped
    cycle = vf.find_cycle(distances, video.fps)
    assert cycle is not None
    assert cycle.period == 10  # a full stride, not half of one, not two
    assert cycle.start >= first
    assert cycle.match_percent >= 90
    assert cycle.seconds == pytest.approx(10 / 24, abs=0.01)


def test_frames_are_spread_evenly_and_never_repeat_the_first() -> None:
    assert vf.pick_frames(20, 10, 5) == [20, 22, 24, 26, 28]
    assert vf.pick_frames(0, 12, 8) == [0, 1, 3, 4, 6, 7, 9, 10]
    assert vf.pick_frames(5, 3, 8) == [5, 6, 7]  # never more frames than the stretch has
    with pytest.raises(VideoFramesError):
        vf.pick_frames(0, 10, 0)


def test_too_short_a_shot_has_no_cycle(tmp_path: Path) -> None:
    frames = [runner_frame(t / 40) for t in range(12)]
    video = vf.read_video(write_video(tmp_path / "short.mp4", frames, 24.0))
    features, _ = vf.frame_features(video.frames, vf.detect_screen_color(video.frames))
    assert vf.find_cycle(vf.distance_matrix(features), video.fps) is None


def test_other_backdrops_are_not_mistaken_for_a_screen(tmp_path: Path) -> None:
    grey = [runner_frame(t / 10, background=(40, 44, 60)) for t in range(30)]
    assert vf.detect_screen_color(grey) is None
    magenta = [runner_frame(t / 10, background=(255, 0, 255)) for t in range(4)]
    assert vf.detect_screen_color(magenta) == "#FF00FF"
    features, boxes = vf.frame_features(grey, None)  # border-color key still finds the runner
    assert all(box is not None for box in boxes)
    cycle = vf.find_cycle(vf.distance_matrix(features), 24.0, min_seconds=0.2)
    assert cycle is not None and cycle.period == 10


def test_unreadable_or_tiny_videos_are_explained(tmp_path: Path) -> None:
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    with pytest.raises(VideoFramesError):
        vf.read_video(junk)
    tiny = write_video(tmp_path / "tiny.mp4", [runner_frame(0.0)] * 2, 24.0)
    with pytest.raises(VideoFramesError, match="too few frames"):
        vf.read_video(tiny)


def test_high_frame_rates_are_thinned(tmp_path: Path) -> None:
    path = write_video(tmp_path / "fast.mp4", [runner_frame(t / 20) for t in range(60)], 60.0)
    video = vf.read_video(path, max_fps=30)
    assert video.fps == pytest.approx(30.0, abs=0.5) and len(video.frames) == 30
    assert video.source_fps == pytest.approx(60.0, abs=0.5)


def test_start_frame_puts_the_character_on_the_screen_with_room(tmp_path: Path) -> None:
    figure = Image.new("RGBA", (100, 300), (0, 0, 0, 0))
    ImageDraw.Draw(figure).rectangle((30, 20, 70, 290), fill=(150, 90, 60, 255))
    start = vf.make_start_frame(figure, "#FF00FF")
    assert start.size == (1280, 720) and start.mode == "RGB"
    assert start.getpixel((5, 5)) == (255, 0, 255)
    array = np.asarray(start)
    body = np.nonzero((array != (255, 0, 255)).any(axis=2))
    top, bottom = body[0].min(), body[0].max()
    assert 0.5 * 720 <= bottom - top <= 0.65 * 720  # about 60% of the height
    assert 0.75 * 720 <= bottom <= 0.85 * 720  # feet above the bottom edge
    left, right = body[1].min(), body[1].max()
    assert abs((left + right) / 2 - 640) < 4  # centred

    # An opaque reference on a plain backdrop is keyed out first.
    opaque = Image.new("RGB", (200, 300), (250, 250, 250))
    ImageDraw.Draw(opaque).rectangle((80, 20, 120, 280), fill=(40, 40, 160))
    again = np.asarray(vf.make_start_frame(opaque, "#00FF00"))
    assert not ((again == (250, 250, 250)).all(axis=2)).any()  # no white box left
