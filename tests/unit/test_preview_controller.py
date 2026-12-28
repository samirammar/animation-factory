from __future__ import annotations

import pytest

from animation_factory.core.models import PlaybackDirection
from animation_factory.features.preview.controller import PreviewController
from animation_factory.features.preview.state import PreviewPreferences


def test_forward_loop_schedule_has_no_drift() -> None:
    controller = PreviewController(4, fps=10, speed=1.0, loop=True)
    controller.play(100.0)

    assert controller.frame_at(100.0) == 0
    assert controller.frame_at(100.05) == 0
    assert controller.frame_at(100.11) == 1
    assert controller.frame_at(100.21) == 2
    assert controller.frame_at(100.31) == 3
    assert controller.frame_at(100.41) == 0
    # Jumping far ahead equals the mathematically derived cycle position.
    assert controller.frame_at(100.0 + 1234.37) == int(12343 % 4)

    assert controller.update(100.0) == 0
    assert controller.update(100.11) == 1
    assert controller.update(100.21) == 2
    assert controller.is_playing is True


def test_speed_scales_effective_frame_rate() -> None:
    controller = PreviewController(5, fps=10, speed=2.0, loop=True)
    controller.play(0.0)
    # 20 effective frames per second: 0.05s = 1 frame.
    assert controller.frame_at(0.04) == 0
    assert controller.frame_at(0.051) == 1
    assert controller.frame_at(0.151) == 3

    controller.configure(speed=0.5, now=0.151)
    assert controller.current_frame == 3
    # 5 effective fps now, resuming from frame 3 at 0.151.
    assert controller.frame_at(0.151) == 3
    assert controller.frame_at(0.36) == 4
    assert controller.frame_at(0.56) == 0


def test_non_loop_forward_stops_at_last_frame_and_can_replay() -> None:
    controller = PreviewController(3, fps=10, loop=False)
    controller.play(0.0)
    assert controller.update(0.0) == 0
    assert controller.update(0.11) == 1
    assert controller.update(0.25) == 2
    assert controller.update(0.31) == 2
    assert controller.is_playing is False
    assert controller.current_frame == 2
    # Holding past the end does not wrap or advance.
    assert controller.update(10.0) == 2
    assert controller.frame_at(10.0) == 2

    # Pressing play after finishing restarts from the beginning.
    controller.play(11.0)
    assert controller.is_playing is True
    assert controller.current_frame == 0
    assert controller.update(11.11) == 1


def test_reverse_direction_loops_and_non_loops() -> None:
    looped = PreviewController(
        3, fps=10, loop=True, direction=PlaybackDirection.REVERSE
    )
    assert looped.sequence == (2, 1, 0)
    looped.play(0.0)
    assert [looped.update(t) for t in (0.0, 0.1, 0.2, 0.3)] == [2, 1, 0, 2]

    once = PreviewController(
        3, fps=10, loop=False, direction=PlaybackDirection.REVERSE
    )
    once.play(0.0)
    assert [once.update(t) for t in (0.0, 0.11, 0.21, 0.4)] == [2, 1, 0, 0]
    assert once.is_playing is False
    assert once.current_frame == 0


def test_ping_pong_sequence_and_finish() -> None:
    looped = PreviewController(
        4, fps=10, loop=True, direction=PlaybackDirection.PING_PONG
    )
    assert looped.sequence == (0, 1, 2, 3, 2, 1)
    looped.play(0.0)
    updates = [looped.update(step * 0.1 + 0.01) for step in range(8)]
    assert updates == [0, 1, 2, 3, 2, 1, 0, 1]
    assert looped.is_playing is True

    once = PreviewController(
        4, fps=10, loop=False, direction=PlaybackDirection.PING_PONG
    )
    assert once.sequence == (0, 1, 2, 3, 2, 1, 0)
    once.play(0.0)
    updates = [once.update(step * 0.11) for step in range(8)]
    assert updates == [0, 1, 2, 3, 2, 1, 0, 0]
    assert once.is_playing is False

    single = PreviewController(
        1, fps=10, loop=True, direction=PlaybackDirection.PING_PONG
    )
    assert single.sequence == (0,)
    single.play(0.0)
    assert single.update(1.0) == 0
    assert single.is_playing is True


def test_pause_resume_and_stop() -> None:
    controller = PreviewController(5, fps=10, loop=True)
    controller.play(1.0)
    assert controller.update(1.25) == 2
    controller.pause(1.25)
    assert controller.is_playing is False
    assert controller.current_frame == 2
    assert controller.update(99.0) == 2  # paused: frozen

    controller.play(2.0)
    assert controller.update(2.0) == 2
    assert controller.update(2.1) == 3

    controller.stop()
    assert controller.current_frame == 0
    assert controller.is_playing is False
    assert controller.update(5.0) == 0


def test_step_natural_order_wraps_or_clamps_and_pauses() -> None:
    looped = PreviewController(3, fps=10, loop=True)
    looped.play(0.0)
    # Pause happens at 0.15 (frame 1); step(+1) moves to frame 2.
    assert looped.step(1, now=0.15) == 2
    assert looped.current_frame == 2
    assert looped.is_playing is False
    assert looped.step(1) == 0  # wraps
    assert looped.step(-1) == 2

    clamped = PreviewController(3, fps=10, loop=False)
    clamped.set_current_frame(0)
    assert clamped.step(-1) == 0
    clamped.set_current_frame(2)
    assert clamped.step(1) == 2

    reverse_looped = PreviewController(
        3, fps=10, loop=True, direction=PlaybackDirection.REVERSE
    )
    reverse_looped.set_current_frame(2)
    assert reverse_looped.step(1) == 0


def test_configure_preserves_current_frame_and_set_frame_count_clamps() -> None:
    controller = PreviewController(5, fps=10, loop=True)
    controller.play(0.0)
    controller.update(0.25)  # frame 2
    assert controller.current_frame == 2
    controller.configure(fps=20, now=0.25)
    assert controller.is_playing is True
    assert controller.current_frame == 2
    assert controller.update(0.31) == 3

    controller.configure(direction=PlaybackDirection.REVERSE, now=0.31)
    assert controller.current_frame == 3
    assert controller.update(0.31) == 3
    assert controller.update(0.361) == 2

    controller.stop()
    controller.set_current_frame(3)
    controller.set_frame_count(2)
    assert controller.current_frame == 1
    assert controller.frame_count == 2
    assert controller.sequence == (1, 0)


def test_finished_state_preserved_when_only_fps_changes() -> None:
    controller = PreviewController(2, fps=10, loop=False)
    controller.play(0.0)
    controller.update(0.25)
    assert controller.is_playing is False and controller.current_frame == 1
    controller.configure(fps=5, now=0.25)
    controller.play(1.0)
    assert controller.current_frame == 0
    assert controller.update(1.21) == 1
    assert controller.update(1.41) == 1
    assert controller.is_playing is False


def test_time_to_next_frame_aligns_sleepers_to_frame_boundaries() -> None:
    controller = PreviewController(4, fps=10, speed=1.0, loop=True)
    assert controller.time_to_next_frame(0.0) is None  # not playing yet

    controller.play(100.0)
    assert controller.time_to_next_frame(100.0) == pytest.approx(0.1)
    assert controller.time_to_next_frame(100.03) == pytest.approx(0.07)
    assert controller.time_to_next_frame(100.11) == pytest.approx(0.09)

    controller.configure(speed=2.0, now=100.15)
    assert controller.time_to_next_frame(100.15) == pytest.approx(0.05)

    # Non-loop playback ends at the cursor boundary after the last frame.
    once = PreviewController(2, fps=10, loop=False)
    once.play(0.0)
    assert once.time_to_next_frame(0.0) == pytest.approx(0.1)
    assert once.update(0.25) == 1
    assert once.is_playing is False
    assert once.time_to_next_frame(0.25) is None


def test_preview_preferences_sync_saved_fps_without_clobbering_override() -> None:
    prefs = PreviewPreferences(
        fps=12, loop=True, animation_fps=12, animation_loop=True
    )
    prefs.fps = 20  # manual preview-only override
    prefs.sync_animation(fps=12, loop=True)
    assert prefs.fps == 20
    assert prefs.loop is True

    prefs.sync_animation(fps=30, loop=False)
    assert prefs.fps == 30
    assert prefs.loop is False
    assert prefs.animation_fps == 30
    assert prefs.animation_loop is False

    fresh = PreviewPreferences()
    fresh.sync_animation(fps=24, loop=False)
    assert fresh.fps == 12  # untouched default until initialized from an animation


def test_controller_rejects_invalid_arguments() -> None:
    with pytest.raises(ValueError):
        PreviewController(-1)
    with pytest.raises(ValueError):
        PreviewController(2, fps=0)
    with pytest.raises(ValueError):
        PreviewController(2, speed=0)
    controller = PreviewController(0)
    assert controller.current_frame == 0
    assert controller.update(1.0) == 0
    assert controller.step(1) == 0
