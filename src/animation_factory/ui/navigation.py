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
        available=False,
        capabilities=(
            "Create characters with names, descriptions, and art style notes",
            "Import multiple reference images that stay available for every animation",
            "Keep original reference images untouched on disk",
            "Configure per-character frame dimensions and pivot defaults",
            "Create, rename, duplicate, and delete animations from presets or scratch",
        ),
    ),
    NavSection(
        id="animation_studio",
        label="Animation Studio",
        icon=ft.Icons.MOVIE_OUTLINED,
        selected_icon=ft.Icons.MOVIE,
        description="Timeline, real-time playback, and per-animation configuration.",
        milestone="Milestone 4",
        available=False,
        capabilities=(
            "Timeline showing every frame of the selected animation",
            "Real-time preview with play, pause, stop, and frame stepping",
            "FPS, playback speed, loop, and playback direction controls",
            "Transparent checkerboard, background colour, zoom, and grid overlay",
            "Per-animation FPS, loop setting, and frame ordering",
        ),
    ),
    NavSection(
        id="frame_editor",
        label="Frame Editor",
        icon=ft.Icons.VIEW_MODULE_OUTLINED,
        selected_icon=ft.Icons.VIEW_MODULE,
        description="Visual frame management and manual correction.",
        milestone="Milestone 4",
        available=False,
        capabilities=(
            "Thumbnail grid with drag-and-drop reordering",
            "Delete, duplicate, replace, rotate, flip, and crop frames",
            "Per-frame offsets, pivot edits, and batch operations on selected frames",
            "Undo and redo history without touching original source images",
        ),
    ),
    NavSection(
        id="spritesheets",
        label="Sprite Sheet Generator",
        icon=ft.Icons.GRID_ON_OUTLINED,
        selected_icon=ft.Icons.GRID_ON,
        description="Build one optimized sprite sheet per animation.",
        milestone="Milestone 6",
        available=False,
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
        available=False,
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
