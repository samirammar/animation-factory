"""Session-scoped preferences for one Animation Studio preview."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PreviewPreferences:
    fps: int = 12
    speed: float = 1.0
    loop: bool = True
    background: str = "checker"  # "checker" | "color"
    background_color: str = "#221E26"
    zoom: float = 1.0
    grid: bool = False
    # None = decide from the frame size once frames load (small sprites get
    # crisp whole-pixel scaling, large paintings get smooth scaling).
    pixel_perfect: bool | None = None
    onion_skin: int = 0  # neighbouring frames drawn on each side (0 = off)
    ground_line: bool = False
    frame_index: int = 0
    # Last saved animation settings these defaults were derived from. Used to
    # refresh the preview when the animation's FPS/loop changed in another view,
    # without discarding a manual preview-only override while they stay equal.
    animation_fps: int | None = None
    animation_loop: bool | None = None

    def sync_animation(self, *, fps: int, loop: bool) -> None:
        if self.animation_fps != fps:
            if self.animation_fps is not None:
                self.fps = fps
            self.animation_fps = fps
        if self.animation_loop != loop:
            if self.animation_loop is not None:
                self.loop = loop
            self.animation_loop = loop


ONION_SKIN_OPTIONS: tuple[tuple[int, str], ...] = (
    (0, "Off"),
    (1, "1 frame each side"),
    (2, "2 frames each side"),
)
MAX_ONION_SKIN = ONION_SKIN_OPTIONS[-1][0]
# Frames whose longest side is at or below this are treated as pixel art.
PIXEL_ART_MAX_SIDE = 256


def default_pixel_perfect(width: int, height: int) -> bool:
    """Whole-pixel scaling suits small sprites; big artwork looks better smooth."""
    return max(width, height) <= PIXEL_ART_MAX_SIDE


__all__ = [
    "MAX_ONION_SKIN",
    "ONION_SKIN_OPTIONS",
    "PIXEL_ART_MAX_SIDE",
    "PreviewPreferences",
    "default_pixel_perfect",
]
