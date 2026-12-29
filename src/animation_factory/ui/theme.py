"""Visual design tokens and Flet theme configuration.

Komaya's palette comes from an animation desk at night: sumi-ink surfaces,
washi-paper text, and the two pencils every key animator keeps at hand. The
blue pencil (gunjō ultramarine) marks what you can act on; the red pencil
(shu vermilion) marks "now" on the timeline. Status colours borrow other
traditional Japanese hues so each one stays distinct from both pencils.
See docs/brand.md.
"""

from __future__ import annotations

from dataclasses import dataclass

import flet as ft

from ..core.config import APP_VERSION
from ..core.constants import APP_NAME


@dataclass(frozen=True)
class Palette:
    # Sumi: warm ink blacks, never pure #000, so line art still reads on them.
    bg: str = "#100E12"
    sidebar: str = "#141116"
    surface: str = "#19161C"
    surface_alt: str = "#211D25"
    surface_hover: str = "#2A252F"
    border: str = "#2F2A35"
    border_strong: str = "#453E4D"
    # Washi: paper-white text with warm greys under it.
    text: str = "#F0E9DE"
    text_muted: str = "#A89F97"
    text_dim: str = "#766E73"
    # Ao-enpitsu (blue pencil), gunjō ultramarine: actions and selection.
    accent: str = "#5A73FF"
    accent_hover: str = "#7A8DFF"
    accent_soft: str = "#1C1D3B"
    # Wakatake (young bamboo): done, approved, fresh.
    success: str = "#5CCB98"
    success_soft: str = "#13271E"
    # Yamabuki (kerria gold): needs a look.
    warning: str = "#F4B63F"
    warning_soft: str = "#2D2311"
    # Beni (safflower crimson): broken. Pinker than shu so it never reads
    # as the playhead.
    error: str = "#F2557F"
    error_soft: str = "#321522"
    # Mizu (water): neutral information.
    info: str = "#5EC4E0"
    info_soft: str = "#10252D"
    # Fuji (wisteria).
    purple: str = "#B08CE6"
    purple_soft: str = "#231B31"
    # Stage: a darker, warmer pool than the workspace so the sprite is the
    # brightest thing on screen, lit softly from below.
    stage: str = "#0A0809"
    stage_glow: str = "#211B24"
    hud: str = "#E6130F16"
    # Aka-enpitsu (red pencil), shu vermilion: "now" on the timeline, and the
    # brand mark. Reserved for time and identity.
    playhead: str = "#FF5B36"
    playhead_soft: str = "#33160F"
    onion_previous: str = "#FF6B6B"
    onion_next: str = "#5CCB98"
    shadow: str = "#80000000"
    # Brand mark colours (the manga-page logo).
    paper: str = "#F0E9DE"
    ink: str = "#100E12"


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
        on_secondary=COLORS.ink,
        secondary_container=COLORS.info_soft,
        on_secondary_container=COLORS.text,
        tertiary=COLORS.purple,
        on_tertiary=COLORS.ink,
        error=COLORS.error,
        on_error=COLORS.ink,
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
    window.icon = "icon.png"  # served from the assets folder (Windows, Linux)


def version_label() -> str:
    return f"v{APP_VERSION}"
