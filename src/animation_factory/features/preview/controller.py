"""Deterministic, clock-injected playback controller for the Animation Studio.

No timer loops live here: the controller converts an absolute monotonic time
(seconds) into a frame index from elapsed time, so playback never accumulates
drift and is fully testable without a UI.
"""

from __future__ import annotations

import math

from ...core.models import PlaybackDirection
from ...core.playback import playback_sequence


class PreviewController:
    """Frame-at-time playback logic with forward/reverse/ping-pong and looping."""

    def __init__(
        self,
        frame_count: int,
        *,
        fps: int = 12,
        speed: float = 1.0,
        loop: bool = True,
        direction: PlaybackDirection | str = PlaybackDirection.FORWARD,
    ) -> None:
        if frame_count < 0:
            raise ValueError("frame_count cannot be negative.")
        if fps < 1:
            raise ValueError("fps must be at least 1.")
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("speed must be a positive number.")
        self._frame_count = frame_count
        self._fps = int(fps)
        self._speed = float(speed)
        self._loop = bool(loop)
        self._direction = PlaybackDirection(direction)
        self._sequence = self._build_sequence()
        self._current_frame = self._sequence[0] if self._sequence else 0
        self._cursor = 0.0
        self._anchor_time: float | None = None
        self._anchor_cursor = 0.0
        self._finished = False

    # ------------------------------------------------------------- properties

    @property
    def frame_count(self) -> int:
        return self._frame_count

    @property
    def fps(self) -> int:
        return self._fps

    @property
    def speed(self) -> float:
        return self._speed

    @property
    def loop(self) -> bool:
        return self._loop

    @property
    def direction(self) -> PlaybackDirection:
        return self._direction

    @property
    def current_frame(self) -> int:
        return self._current_frame

    @property
    def position(self) -> int:
        """Index of the visible step within :attr:`sequence`.

        Differs from :attr:`current_frame` for ping-pong playback, where a
        frame appears twice per cycle (once going forth, once coming back).
        """
        if not self._sequence:
            return 0
        step = int(math.floor(self._cursor))
        if self._loop:
            return step % len(self._sequence)
        return max(0, min(len(self._sequence) - 1, step))

    @property
    def is_playing(self) -> bool:
        return self._anchor_time is not None

    @property
    def sequence(self) -> tuple[int, ...]:
        """The frame order used for one cycle of playback."""
        return tuple(self._sequence)

    @property
    def rate(self) -> float:
        """Effective frames per second (preview FPS × playback speed)."""
        return self._fps * self._speed

    # --------------------------------------------------------------- sequence

    def _build_sequence(self) -> list[int]:
        return playback_sequence(
            self._frame_count, direction=self._direction, loop=self._loop
        )

    def _rebuild_sequence(self) -> None:
        self._sequence = self._build_sequence()
        if not self._sequence:
            self._current_frame = 0
            self._cursor = 0.0
            return
        if self._current_frame not in self._sequence:
            self._current_frame = self._sequence[0]
        self._cursor = float(self._sequence.index(self._current_frame))

    def _cursor_at(self, now: float) -> float:
        if self._anchor_time is None:
            return self._cursor
        elapsed = max(0.0, now - self._anchor_time)
        return self._anchor_cursor + elapsed * self.rate

    @staticmethod
    def _clamp_fraction(value: float) -> float:
        return max(0.0, min(1.0, value))

    # ------------------------------------------------------------------ clock

    def frame_at(self, now: float) -> int:
        """Pure prediction of the frame visible at absolute time ``now``."""
        if not self._sequence:
            return 0
        if self._anchor_time is None:
            return self._current_frame
        cursor = self._cursor_at(now)
        length = len(self._sequence)
        index = int(math.floor(cursor))
        if self._loop:
            return self._sequence[index % length]
        return self._sequence[min(length - 1, max(0, index))]

    def time_to_next_frame(self, now: float) -> float | None:
        """Seconds until the visible frame changes, or ``None`` when not playing.

        Sleepers must wait for this deadline instead of polling on a fixed
        interval: polling couples the frame cadence to UI update cost and makes
        displayed frames alternate between too short and too long.
        """
        if self._anchor_time is None or not self._sequence:
            return None
        cursor = self._cursor_at(now)
        boundary = float(math.floor(cursor) + 1)
        return max(0.0, (boundary - cursor) / self.rate)

    def update(self, now: float) -> int:
        """Advance state to ``now``; non-loop playback stops on the last frame."""
        if not self._sequence:
            return 0
        if self._anchor_time is None:
            return self._current_frame
        cursor = self._cursor_at(now)
        length = len(self._sequence)
        index = int(math.floor(cursor))
        if self._loop:
            self._current_frame = self._sequence[index % length]
            self._cursor = cursor
        elif index >= length:
            self._current_frame = self._sequence[-1]
            self._cursor = float(length - 1)
            self._anchor_cursor = self._cursor
            self._anchor_time = None
            self._finished = True
        else:
            self._current_frame = self._sequence[max(0, index)]
            self._cursor = float(max(0, index))
        return self._current_frame

    def play(self, now: float) -> None:
        if not self._sequence or self._anchor_time is not None:
            return
        if self._finished:
            self._cursor = 0.0
            self._current_frame = self._sequence[0]
            self._finished = False
        self._anchor_cursor = self._cursor
        self._anchor_time = now

    def pause(self, now: float) -> None:
        if self._anchor_time is None:
            return
        self.update(now)
        if self._anchor_time is not None:
            # Still within a cycle: keep fractional cursor for smooth resume.
            self._anchor_cursor = self._cursor
            self._anchor_time = None

    def stop(self) -> None:
        self._anchor_time = None
        self._anchor_cursor = 0.0
        self._cursor = 0.0
        self._finished = False
        self._current_frame = self._sequence[0] if self._sequence else 0

    def step(self, delta: int, *, now: float | None = None) -> int:
        """Move by natural frame index; wraps when looping, clamps otherwise."""
        if not self._sequence:
            return 0
        if self._anchor_time is not None and now is not None:
            self.pause(now)
        elif self._anchor_time is not None:
            self._anchor_time = None
        count = self._frame_count
        target = self._current_frame + delta
        if self._loop:
            target %= count
        else:
            target = max(0, min(count - 1, target))
        self._current_frame = target
        self._cursor = float(self._sequence.index(target))
        self._anchor_cursor = self._cursor
        self._finished = False
        return target

    def set_current_frame(self, index: int, *, now: float | None = None) -> int:
        if not self._sequence:
            return 0
        if self._anchor_time is not None and now is not None:
            self.pause(now)
        elif self._anchor_time is not None:
            self._anchor_time = None
        clamped = max(0, min(self._frame_count - 1, int(index)))
        self._current_frame = clamped
        self._cursor = float(self._sequence.index(clamped))
        self._anchor_cursor = self._cursor
        self._finished = False
        return clamped

    def set_step(self, step: int, *, now: float | None = None) -> int:
        """Show the frame at playback step ``step`` (scrubbing the timeline).

        Unlike :meth:`set_current_frame`, this keeps the exact position for
        frames that appear twice in a ping-pong cycle.
        """
        if not self._sequence:
            return 0
        if self._anchor_time is not None and now is not None:
            self.pause(now)
        elif self._anchor_time is not None:
            self._anchor_time = None
        clamped = max(0, min(len(self._sequence) - 1, int(step)))
        self._current_frame = self._sequence[clamped]
        self._cursor = float(clamped)
        self._anchor_cursor = self._cursor
        self._finished = False
        return self._current_frame

    def configure(
        self,
        *,
        fps: int | None = None,
        speed: float | None = None,
        loop: bool | None = None,
        direction: PlaybackDirection | str | None = None,
        now: float | None = None,
    ) -> None:
        """Change preview settings while preserving the currently visible frame."""
        was_playing = self._anchor_time is not None
        before_loop = self._loop
        before_direction = self._direction
        was_finished = self._finished
        if was_playing:
            if now is not None:
                self.update(now)
            current = self._current_frame
            self._anchor_time = None
        else:
            current = self._current_frame

        if fps is not None:
            if fps < 1:
                raise ValueError("fps must be at least 1.")
            self._fps = int(fps)
        if speed is not None:
            if not math.isfinite(speed) or speed <= 0:
                raise ValueError("speed must be positive.")
            self._speed = float(speed)
        if loop is not None:
            self._loop = bool(loop)
        if direction is not None:
            self._direction = PlaybackDirection(direction)

        self._current_frame = current
        self._rebuild_sequence()
        self._finished = (
            was_finished
            and self._loop == before_loop
            and self._direction == before_direction
        )
        self._anchor_cursor = self._cursor
        if was_playing and now is not None and self._sequence:
            self._anchor_time = now

    def set_frame_count(self, frame_count: int, *, now: float | None = None) -> None:
        if frame_count < 0:
            raise ValueError("frame_count cannot be negative.")
        if frame_count == self._frame_count:
            return
        was_playing = self._anchor_time is not None
        if was_playing and now is not None:
            self.update(now)
        self._frame_count = frame_count
        self._current_frame = max(0, min(self._current_frame, max(0, frame_count - 1)))
        self._anchor_time = None if not was_playing else self._anchor_time
        self._rebuild_sequence()
        if was_playing and now is not None:
            self._anchor_cursor = self._cursor
            self._anchor_time = now


# ------------------------------------------------------------ pure helpers


ONION_OPACITY = (0.42, 0.22)


def onion_neighbours(
    index: int, frame_count: int, *, depth: int, loop: bool
) -> list[tuple[int, int, float]]:
    """Frames to ghost around ``index`` as ``(frame, offset, opacity)``.

    ``offset`` is negative for earlier frames and positive for later ones.
    Looping animations wrap around (frame 1's previous frame is the last one,
    which is exactly what a player sees at the loop seam); play-once
    animations simply have no ghost past either end. Farthest ghosts come
    first so the nearest neighbours are drawn on top.
    """
    if frame_count < 2 or depth < 1:
        return []
    depth = min(depth, len(ONION_OPACITY))
    result: list[tuple[int, int, float]] = []
    seen: set[int] = {index}
    for distance in range(depth, 0, -1):
        opacity = ONION_OPACITY[distance - 1]
        for offset in (-distance, distance):
            target = index + offset
            if loop:
                target %= frame_count
            elif not 0 <= target < frame_count:
                continue
            if target in seen:
                continue
            seen.add(target)
            result.append((target, offset, opacity))
    return result


SHORTCUTS: dict[str, str] = {
    " ": "toggle_play",
    "K": "toggle_play",
    "Arrow Left": "previous",
    ",": "previous",
    "J": "previous",
    "Arrow Right": "next",
    ".": "next",
    "L": "next",
    "Home": "first",
    "End": "last",
    "O": "onion",
    "G": "ground",
    "P": "pixel",
}
"""Studio keyboard shortcuts (Flet key names) mapped to view actions."""


def shortcut_action(
    key: str,
    *,
    shift: bool = False,
    ctrl: bool = False,
    alt: bool = False,
    meta: bool = False,
) -> str | None:
    """Return the Studio action bound to ``key``, ignoring modified chords.

    Chords with Ctrl/Alt/Cmd belong to the app or the OS (copy, quit, …), so
    they never trigger playback actions.
    """
    if ctrl or alt or meta:
        return None
    name = str(key)
    if len(name) == 1:
        name = name.upper()
    return SHORTCUTS.get(name)


__all__ = ["PreviewController", "SHORTCUTS", "onion_neighbours", "shortcut_action"]
