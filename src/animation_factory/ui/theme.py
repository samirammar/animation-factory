"""Visual design tokens and Flet theme configuration.

One dark, low-chroma palette keeps the workspace calm and makes sprite
previews and status colours the only saturated elements on screen.
"""

from __future__ import annotations

from dataclasses import dataclass

import flet as ft

from ..core.config import APP_VERSION
from ..core.constants import APP_NAME


@dataclass(frozen=True)
class Palette:
    bg: str = "#0B0F14"
    sidebar: str = "#0F141B"
    surface: str = "#131A23"
    surface_alt: str = "#18222E"
    surface_hover: str = "#1E2A38"
    border: str = "#223041"
    border_strong: str = "#33465C"
    text: str = "#E7EDF5"
    text_muted: str = "#93A3B8"
    text_dim: str = "#64748B"
    accent: str = "#4C8DFF"
    accent_hover: str = "#6BA1FF"
    accent_soft: str = "#152441"
    success: str = "#34D399"
    success_soft: str = "#10291F"
    warning: str = "#FBBF24"
    warning_soft: str = "#2B2110"
    error: str = "#F87171"
    error_soft: str = "#301619"
    info: str = "#38BDF8"
    info_soft: str = "#10283A"
    purple: str = "#A78BFA"
    purple_soft: str = "#1E1B36"
    # Animation Studio screening room: a darker stage than the workspace so
    # the sprite is the brightest thing on screen, lit softly from below.
    stage: str = "#06090D"
    stage_glow: str = "#121C29"
    hud: str = "#E60B1017"
    # "Now" on the timeline: the only warm colour, reserved for time.
    playhead: str = "#F5B841"
    playhead_soft: str = "#2A2212"
    onion_previous: str = "#FF5C5C"
    onion_next: str = "#48D68C"
    shadow: str = "#80000000"


COLORS = Palette()

SIDEBAR_WIDTH = 236
WINDOW_WIDTH = 1440
WINDOW_HEIGHT = 900
WINDOW_MIN_WIDTH = 1080
WINDOW_MIN_HEIGHT = 700


def build_theme() -> ft.Theme:
    scheme = ft.ColorScheme(
        primary=COLORS.accent,
        on_primary="#FFFFFF",
        primary_container=COLORS.accent_soft,
        on_primary_container=COLORS.text,
        secondary=COLORS.info,
        on_secondary="#04121C",
        secondary_container=COLORS.info_soft,
        on_secondary_container=COLORS.text,
        tertiary=COLORS.purple,
        on_tertiary="#140F2B",
        error=COLORS.error,
        on_error="#2A0C0C",
        error_container=COLORS.error_soft,
        on_error_container=COLORS.error,
        surface=COLORS.surface,
        on_surface=COLORS.text,
        on_surface_variant=COLORS.text_muted,
        outline=COLORS.border,
        outline_variant=COLORS.border,
        shadow="#000000",
        scrim="#000000",
    )
    return ft.Theme(color_scheme=scheme, use_material3=True)


def configure_page(page: ft.Page) -> None:
    page.title = APP_NAME
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = build_theme()
    page.bgcolor = COLORS.bg
    page.padding = 0
    page.spacing = 0

    window = page.window
    window.width = WINDOW_WIDTH
    window.height = WINDOW_HEIGHT
    window.min_width = WINDOW_MIN_WIDTH
    window.min_height = WINDOW_MIN_HEIGHT
    window.bgcolor = COLORS.bg
    window.resizable = True


def version_label() -> str:
    return f"v{APP_VERSION}"
