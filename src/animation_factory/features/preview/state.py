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


__all__ = ["PreviewPreferences"]
