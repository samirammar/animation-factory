"""Session-scoped preferences for one Animation Studio preview."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PreviewPreferences:
    fps: int = 12
    speed: float = 1.0
    loop: bool = True
    background: str = "checker"  # "checker" | "color"
    background_color: str = "#1B2430"
    zoom: float = 1.0
    grid: bool = False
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


__all__ = ["PreviewPreferences"]
