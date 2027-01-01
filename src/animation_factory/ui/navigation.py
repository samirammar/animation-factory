"""Section registry for the main navigation."""

from __future__ import annotations

from dataclasses import dataclass

import flet as ft


@dataclass(frozen=True)
class NavSection:
    id: str
    label: str
    icon: ft.IconData
    selected_icon: ft.IconData
    description: str
    milestone: str
    available: bool
    capabilities: tuple[str, ...] = ()


NAV_SECTIONS: tuple[NavSection, ...] = (
    NavSection(
        id="make_game",
        label="Make a game",
        icon=ft.Icons.SPORTS_ESPORTS_OUTLINED,
        selected_icon=ft.Icons.SPORTS_ESPORTS,
        description="Say what your game is about; Komaya makes it, ready to play.",
        milestone="Generation",
        available=True,
    ),
    NavSection(
        id="dashboard",
        label="Dashboard",
        icon=ft.Icons.DASHBOARD_OUTLINED,
        selected_icon=ft.Icons.DASHBOARD,
        description="Production overview for your animation projects.",
        milestone="Milestone 1",
        available=True,
    ),
    NavSection(
        id="characters",
        label="Characters",
        icon=ft.Icons.GROUPS_OUTLINED,
        selected_icon=ft.Icons.GROUPS,
        description="Character workspaces, reference art, and animation lists.",
        milestone="Milestone 2",
        available=True,
    ),
    NavSection(
        id="new_clip",
        label="New clip",
        icon=ft.Icons.AUTO_AWESOME_OUTLINED,
        selected_icon=ft.Icons.AUTO_AWESOME,
        description="Describe each pose and generate the frames.",
        milestone="Generation",
        available=True,
    ),
    NavSection(
        id="new_map",
        label="New map",
        icon=ft.Icons.LANDSCAPE_OUTLINED,
        selected_icon=ft.Icons.LANDSCAPE,
        description="Describe a place and make its building blocks for Godot.",
        milestone="Generation",
        available=True,
    ),
    NavSection(
        id="feeling",
        label="Feeling",
        icon=ft.Icons.MUSIC_NOTE_OUTLINED,
        selected_icon=ft.Icons.MUSIC_NOTE,
        description="Fine-tune your game's sounds, music and small effects.",
        milestone="Generation",
        available=True,
    ),
    NavSection(
        id="animation_studio",
        label="Animation Studio",
        icon=ft.Icons.MOVIE_OUTLINED,
        selected_icon=ft.Icons.MOVIE,
        description="Timeline, real-time playback, and per-animation configuration.",
        milestone="Milestone 4",
        available=True,
    ),
    NavSection(
        id="frame_editor",
        label="Frame Editor",
        icon=ft.Icons.VIEW_MODULE_OUTLINED,
        selected_icon=ft.Icons.VIEW_MODULE,
        description="Visual frame management and manual correction.",
        milestone="Milestone 4",
        available=True,
    ),
    NavSection(
        id="quality_control",
        label="Quality Control",
        icon=ft.Icons.FACT_CHECK_OUTLINED,
        selected_icon=ft.Icons.FACT_CHECK,
        description="Automated checks, reports, and manual approval.",
        milestone="Milestone 5",
        available=True,
    ),
    NavSection(
        id="spritesheets",
        label="Sprite Sheets",
        icon=ft.Icons.GRID_ON_OUTLINED,
        selected_icon=ft.Icons.GRID_ON,
        description="Build one optimized sprite sheet per animation.",
        milestone="Milestone 6",
        available=True,
        capabilities=(
            "Horizontal, vertical, and grid layouts with column limits",
            "Configurable spacing, margins, and transparent background",
            "Optional power-of-two output dimensions",
            "PNG output plus JSON metadata with frame rectangles and pivot",
        ),
    ),
    NavSection(
        id="godot_export",
        label="Godot Export",
        icon=ft.Icons.ROCKET_LAUNCH_OUTLINED,
        selected_icon=ft.Icons.ROCKET_LAUNCH,
        description="Export frames or sprite sheets with Godot 4 resources.",
        milestone="Milestone 6",
        available=True,
        capabilities=(
            "Export method A: one PNG per frame in per-animation folders",
            "Export method B: one sprite sheet PNG per animation",
            "Generate validated Godot 4 SpriteFrames resources and an editor script",
            "Preserve animation names, FPS, loop settings, and frame order",
        ),
    ),
    NavSection(
        id="settings",
        label="Settings",
        icon=ft.Icons.SETTINGS_OUTLINED,
        selected_icon=ft.Icons.SETTINGS,
        description="Application preferences and project defaults.",
        milestone="Milestone 1",
        available=True,
    ),
)

_SECTIONS_BY_ID = {section.id: section for section in NAV_SECTIONS}


def get_section(section_id: str) -> NavSection:
    return _SECTIONS_BY_ID.get(section_id, NAV_SECTIONS[0])
