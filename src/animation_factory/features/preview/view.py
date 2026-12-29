"""Animation Studio: real-time preview of final processed frames."""

from __future__ import annotations

import asyncio
import logging
import threading
import types
from functools import partial
from typing import TYPE_CHECKING

import flet as ft

from ...core import processing_service, quality_service
from ...core.models import Animation, Character, normalize_hex_color
from ...core.project_manager import ProjectError
from ...core.quality_service import QualityState
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...ui.components.primitives import (
    badge,
    card,
    empty_state,
    keycap,
    page_header,
    primary_button,
    secondary_button,
    segmented_control,
    styled_dropdown,
    styled_text_field,
    toggle_chip,
)
from ...ui.components.thumbnails import (
    ONION_NEXT_TINT,
    ONION_PREVIOUS_TINT,
    ground_row,
    render_studio_frame,
    render_thumbnail,
)
from ...ui.theme import COLORS
from .controller import PreviewController, onion_neighbours, shortcut_action
from .state import (
    MAX_ONION_SKIN,
    ONION_SKIN_OPTIONS,
    PreviewPreferences,
    default_pixel_perfect,
)
from .video_dialog import VideoExportDialog

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

PREVIEW_WIDTH = 820
PREVIEW_HEIGHT = 500
STAGE_HEIGHT = 580
INSPECTOR_WIDTH = 318
# Exposure strip: every playback step gets one fixed-width cell, so x
# position maps straight to a step when scrubbing.
STRIP_STEP_WIDTH = 64
STRIP_THUMB_SIZE = 48
TIMELINE_THUMB_SIZE = STRIP_THUMB_SIZE
MAX_RENDER_CACHE = 96
MAX_PREFETCH_FRAMES = 384

SPEED_OPTIONS: tuple[tuple[float, str], ...] = (
    (0.25, "¼×"),
    (0.5, "½×"),
    (0.75, "¾×"),
    (1.0, "1×"),
    (1.25, "1¼"),
    (1.5, "1½"),
    (2.0, "2×"),
)
ZOOM_OPTIONS: tuple[tuple[float, str], ...] = (
    (0.5, "½"),
    (0.75, "¾"),
    (1.0, "Fit"),
    (1.5, "1½"),
    (2.0, "2×"),
    (3.0, "3×"),
)
FPS_PRESETS: tuple[int, ...] = (12, 18, 24, 30)


def _option_key(value: float) -> str:
    return f"{value:g}"


def _format_seconds(seconds: float) -> str:
    return f"{seconds:.2f} s" if seconds < 10 else f"{seconds:.1f} s"


def _choice(event: object) -> str | None:
    """Selected value of a segmented control (or a dropdown's value)."""
    control = getattr(event, "control", None)
    selected = getattr(control, "selected", None)
    if isinstance(selected, (list, tuple, set)):
        return next(iter(selected), None)
    value = getattr(control, "value", None)
    return value if isinstance(value, str) else None


def _toggled(event: object) -> bool:
    """New state of a toggle chip or checkbox."""
    control = getattr(event, "control", None)
    selected = getattr(control, "selected", None)
    if isinstance(selected, bool):
        return selected
    return bool(getattr(control, "value", False))


RenderParams = tuple[str, str, float, bool, bool, int, bool, bool]
"""background, background colour, zoom, grid, pixel-perfect, onion depth,
ground line, loop (only meaningful for onion wrap-around)."""


class AnimationStudioView:
    """Stateful controller for the Animation Studio section."""

    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.character: Character | None = None
        self.animation: Animation | None = None
        self.prefs: PreviewPreferences | None = None
        self.frames: list[processing_service.FinalFrame] | None = None
        self.controller: PreviewController | None = None
        self._disposed = False
        self._load_token = 0
        self._load_cancel: threading.Event | None = None
        self._play_token = 0
        self._render_cache: dict[tuple[object, ...], bytes] = {}
        self._render_lock = threading.Lock()
        self._render_limit = MAX_RENDER_CACHE
        self._prefetch_token = 0
        self._preview_image: ft.Image | None = None
        self._highlighted = -1
        self._preview_host = ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            content=self._placeholder("Loading frames…"),
        )
        # Timecode in the floating transport: big current frame, small total,
        # and where that frame sits in time within the cycle.
        self._tc_frame = ft.Text(
            "–", size=26, weight=ft.FontWeight.W_300, color=COLORS.text
        )
        self._tc_total = ft.Text("/ –", size=13, color=COLORS.text_muted)
        self._tc_time = ft.Text("", size=12, color=COLORS.playhead)
        self._timeline_info = ft.Text("", size=12, color=COLORS.text_muted)
        self._warning_text = ft.Text(
            "", size=11, color=COLORS.warning, visible=False, max_lines=3
        )
        self._source_badge = badge(
            "Loading…", color=COLORS.text_muted, bgcolor=COLORS.surface_alt
        )
        self._approval_badge = badge(
            "Quality not reviewed", color=COLORS.text_muted, bgcolor=COLORS.surface_alt
        )
        self._timeline_host = ft.Container(
            content=self._placeholder("The timeline appears once frames load.")
        )
        self._strip_cells: list[ft.Container] = []
        self._strip_times: list[ft.Text] = []
        self._strip_marks: list[ft.Container] = []
        self._strip_row: ft.Row | None = None
        self._loading = False
        self._ground_y: int | None = None
        self._frame_size: tuple[int, int] | None = None
        self._text_input_focused = False
        self._keyboard_installed = False
        self._previous_keyboard_handler: object = None

    # ------------------------------------------------------------------ build

    @staticmethod
    def _placeholder(message: str, *, color: str = COLORS.text_muted) -> ft.Control:
        return ft.Container(
            padding=18,
            alignment=ft.Alignment.CENTER,
            content=ft.Text(
                message,
                size=12,
                color=color,
                text_align=ft.TextAlign.CENTER,
            ),
        )

    def _resolve_selection(self) -> tuple[Character | None, Animation | None]:
        project = self.project
        if project is None or not project.characters:
            return None, None
        character = next(
            (
                item
                for item in project.characters
                if item.id == self.app.selected_character_id
            ),
            project.characters[0],
        )
        if self.app.selected_character_id != character.id:
            self.app.selected_character_id = character.id
            self.app.selected_animation_id = None
        if not character.animations:
            return character, None
        animation = next(
            (
                item
                for item in character.animations
                if item.id == self.app.selected_animation_id
            ),
            character.animations[0],
        )
        if self.app.selected_animation_id != animation.id:
            self.app.selected_animation_id = animation.id
        return character, animation

    def _build_selectors(
        self, character: Character, animation: Animation | None
    ) -> ft.Control:
        characters = self.project.characters if self.project is not None else []
        char_dropdown = styled_dropdown(
            label="Character",
            value=character.id,
            options=[
                ft.DropdownOption(key=item.id, text=item.name)
                for item in characters
            ],
            on_select=self._on_character_select,
            expand=True,
        )
        anim_dropdown = styled_dropdown(
            label="Animation",
            value=animation.id if animation is not None else None,
            options=[
                ft.DropdownOption(
                    key=item.id,
                    text=f"{item.name} ({len(item.frames)} frame{'s' if len(item.frames) != 1 else ''})",
                )
                for item in character.animations
            ],
            on_select=self._on_animation_select,
            expand=True,
            hint_text="No animations yet",
        )
        controls: list[ft.Control] = [
            ft.Container(content=char_dropdown, width=240),
            ft.Container(content=anim_dropdown, width=300),
        ]
        if animation is not None:
            saved = (
                f"Saved as {animation.fps} fps, "
                f"{'looping' if animation.loop else 'plays once'}, "
                f"{animation.playback_direction.label.lower()}"
            )
            controls.append(ft.Text(saved, size=12, color=COLORS.text_muted))
        return ft.Row(
            controls=controls,
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def build(self) -> ft.Control:
        header = page_header(
            "Animation Studio",
            "Preview the animation using the same processed frames that will be exported.",
        )
        project = self.project
        if project is None:
            return ft.Column(
                controls=[
                    header,
                    card(
                        empty_state(
                            icon=ft.Icons.MOVIE_OUTLINED,
                            title="No project open",
                            message="Create or open a project to preview animations.",
                            actions=[
                                primary_button(
                                    "New Project",
                                    icon=ft.Icons.ADD,
                                    on_click=self.app.request_new_project,
                                ),
                                secondary_button(
                                    "Open Project",
                                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                    on_click=self.app.request_open_project,
                                ),
                            ],
                        ),
                        padding=24,
                    ),
                ],
                spacing=18,
                tight=True,
            )
        character, animation = self._resolve_selection()
        if character is None:
            return ft.Column(
                controls=[
                    header,
                    card(
                        empty_state(
                            icon=ft.Icons.GROUPS_OUTLINED,
                            title="No characters yet",
                            message=(
                                "Create a character and import an animation in Characters "
                                "before opening the Animation Studio."
                            ),
                            actions=[
                                primary_button(
                                    "New Character",
                                    icon=ft.Icons.ADD,
                                    on_click=self.app.request_new_character,
                                ),
                                secondary_button(
                                    "Go to Characters",
                                    icon=ft.Icons.GROUPS_OUTLINED,
                                    on_click=self._go_characters,
                                ),
                            ],
                        ),
                        padding=24,
                    ),
                ],
                spacing=18,
                tight=True,
            )
        self.character = character
        self.animation = animation
        selectors = self._build_selectors(character, animation)
        if animation is None:
            return ft.Column(
                controls=[
                    header,
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.ANIMATION_OUTLINED,
                            title="No animations yet",
                            message=(
                                "Create an animation or import frames to start previewing."
                            ),
                            actions=[
                                primary_button(
                                    "New Animation",
                                    icon=ft.Icons.ADD,
                                    on_click=partial(
                                        self.app.request_new_animation, character.id
                                    ),
                                ),
                                secondary_button(
                                    "Go to Characters",
                                    icon=ft.Icons.GROUPS_OUTLINED,
                                    on_click=self._go_characters,
                                ),
                            ],
                        ),
                        padding=24,
                    ),
                ],
                spacing=16,
                tight=True,
            )
        if not animation.frames:
            return ft.Column(
                controls=[
                    header,
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.MOVIE_OUTLINED,
                            title="No frames to preview",
                            message=(
                                f"'{animation.name}' has no extracted frames yet. Import a "
                                "sprite sheet or individual frame images first."
                            ),
                            actions=[
                                primary_button(
                                    "Import Frames",
                                    icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                                    on_click=partial(
                                        self.app.request_import_frames,
                                        character.id,
                                        animation.id,
                                    ),
                                ),
                                secondary_button(
                                    "Go to Characters",
                                    icon=ft.Icons.GROUPS_OUTLINED,
                                    on_click=self._go_characters,
                                ),
                            ],
                        ),
                        padding=24,
                    ),
                ],
                spacing=16,
                tight=True,
            )

        try:
            self.prefs = self.app.get_preview_preferences(character.id, animation.id)
        except ProjectError:
            self.prefs = PreviewPreferences(
                fps=animation.fps,
                loop=animation.loop,
                animation_fps=animation.fps,
                animation_loop=animation.loop,
            )
        self._update_approval_badge(character, animation)
        self._build_controls()
        self.export_video_button = primary_button(
            "Export video",
            icon=ft.Icons.MOVIE_OUTLINED,
            on_click=self._on_export_video,
            tooltip="Save the final animation as an MP4 or GIF for review",
        )
        header.controls.append(
            ft.Row(controls=[self.export_video_button], spacing=8, tight=True)
        )
        root = ft.Column(
            controls=[
                header,
                selectors,
                ft.Row(
                    controls=[self._build_screening_room(), self._build_inspector()],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=16,
            tight=True,
        )
        self._schedule_load()
        return root

    def _build_controls(self) -> None:
        assert self.animation is not None and self.prefs is not None
        prefs = self.prefs

        def transport(icon: ft.IconData, tooltip: str, handler: object) -> ft.IconButton:
            return ft.IconButton(
                icon=icon,
                tooltip=tooltip,
                icon_size=22,
                icon_color=COLORS.text,
                disabled_color=COLORS.text_dim,
                on_click=handler,
                disabled=True,
            )

        self.first_button = transport(ft.Icons.FIRST_PAGE_ROUNDED, "First frame (Home)", self._on_first)
        self.prev_button = transport(ft.Icons.CHEVRON_LEFT_ROUNDED, "Previous frame (←)", self._on_previous)
        self.next_button = transport(ft.Icons.CHEVRON_RIGHT_ROUNDED, "Next frame (→)", self._on_next)
        self.last_button = transport(ft.Icons.LAST_PAGE_ROUNDED, "Last frame (End)", self._on_last)
        self.play_button = ft.IconButton(
            icon=ft.Icons.PLAY_ARROW_ROUNDED,
            tooltip="Play (Space)",
            icon_size=30,
            icon_color="#FFFFFF",
            bgcolor=COLORS.accent,
            disabled_color=COLORS.text_dim,
            width=54,
            height=54,
            on_click=self._on_toggle_play,
            disabled=True,
        )
        self.stop_button = self.first_button  # Stop = back to the first frame
        self.loop_button = ft.IconButton(
            icon=ft.Icons.REPEAT_ROUNDED,
            selected_icon=ft.Icons.REPEAT_ROUNDED,
            selected=prefs.loop,
            icon_color=COLORS.text_dim,
            selected_icon_color=COLORS.accent,
            tooltip="Loop preview",
            icon_size=20,
            on_click=self._on_loop_toggle,
        )
        self._hud_fps = ft.Text(f"{prefs.fps} fps", size=12, color=COLORS.text_muted)

        # Frame rate: big readout, slider, and the rates animators actually use.
        self._fps_label = ft.Text(
            f"{prefs.fps}", size=30, weight=ft.FontWeight.W_300, color=COLORS.text
        )
        self.fps_slider = ft.Slider(
            min=1,
            max=120,
            divisions=119,
            value=float(prefs.fps),
            label="{value} fps",
            active_color=COLORS.accent,
            inactive_color=COLORS.border_strong,
            on_change=self._on_fps_slider,
        )
        presets = list(FPS_PRESETS)
        if self.animation.fps not in presets:
            presets.append(self.animation.fps)
        self._fps_presets: dict[int, ft.Container] = {}
        for rate in sorted(presets):
            label = f"{rate}"
            if rate == self.animation.fps:
                label += " saved"
            self._fps_presets[rate] = ft.Container(
                content=ft.Text(label, size=12, color=COLORS.text),
                padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                border_radius=7,
                border=ft.Border.all(1, COLORS.border_strong),
                on_click=partial(self._on_fps_preset, rate),
                tooltip=f"Preview at {rate} fps",
            )
        self._sync_fps_presets()
        self.speed_dropdown = segmented_control(
            options=[(_option_key(value), label) for value, label in SPEED_OPTIONS],
            selected=next(
                (
                    _option_key(value)
                    for value, _label in SPEED_OPTIONS
                    if abs(value - prefs.speed) < 1e-6
                ),
                _option_key(1.0),
            ),
            on_change=self._on_speed_changed,
            tooltip="Playback speed",
            expand=True,
        )
        self.background_dropdown = segmented_control(
            options=[("checker", "Checkerboard"), ("color", "Solid colour")],
            selected=prefs.background,
            on_change=self._on_background_changed,
            expand=True,
        )
        self.bg_color_field = styled_text_field(
            label="Background colour",
            value=prefs.background_color,
            on_change=self._on_bg_color_changed,
            expand=True,
            dense=True,
        )
        self.bg_color_field.on_focus = self._on_text_focus
        self.bg_color_field.on_blur = self._on_text_blur
        self.bg_swatch = ft.Container(
            width=36,
            height=36,
            bgcolor=prefs.background_color,
            border=ft.Border.all(1, COLORS.border_strong),
            border_radius=8,
        )
        self.bg_color_row = ft.Row(
            controls=[self.bg_color_field, self.bg_swatch],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=prefs.background == "color",
        )
        self.zoom_dropdown = segmented_control(
            options=[(_option_key(value), label) for value, label in ZOOM_OPTIONS],
            selected=next(
                (
                    _option_key(value)
                    for value, _label in ZOOM_OPTIONS
                    if abs(value - prefs.zoom) < 1e-6
                ),
                _option_key(1.0),
            ),
            on_change=self._on_zoom_changed,
            tooltip="Zoom relative to fitting the stage",
            expand=True,
        )
        self.pixel_checkbox = toggle_chip(
            "Sharp pixels",
            selected=bool(prefs.pixel_perfect),
            icon=ft.Icons.GRID_4X4_ROUNDED,
            on_select=self._on_pixel_changed,
            tooltip="Enlarge by whole pixels with no smoothing (P)",
        )
        self.grid_checkbox = toggle_chip(
            "Grid",
            selected=prefs.grid,
            icon=ft.Icons.GRID_ON_ROUNDED,
            on_select=self._on_grid_changed,
            tooltip="Grid overlay; follows source pixels when they are large",
        )
        self.ground_checkbox = toggle_chip(
            "Ground",
            selected=prefs.ground_line,
            icon=ft.Icons.HORIZONTAL_RULE_ROUNDED,
            on_select=self._on_ground_changed,
            tooltip="Line at the lowest point of all frames: spots sliding and floating (G)",
        )
        self.onion_dropdown = segmented_control(
            options=[(str(depth), label) for depth, label in (
                (0, "Off"), (1, "1 each side"), (2, "2 each side"),
            )],
            selected=str(prefs.onion_skin),
            on_change=self._on_onion_changed,
            tooltip="Onion skin: show neighbouring frames (O)",
            expand=True,
        )

        def swatch(color: str) -> ft.Container:
            return ft.Container(width=10, height=10, border_radius=3, bgcolor=color)

        self.onion_legend = ft.Row(
            controls=[
                swatch(COLORS.onion_previous),
                ft.Text("earlier", size=11, color=COLORS.text_muted),
                ft.Container(width=6),
                swatch(COLORS.onion_next),
                ft.Text("later", size=11, color=COLORS.text_muted),
            ],
            spacing=5,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=prefs.onion_skin > 0,
        )

    def _sync_fps_presets(self) -> None:
        fps = self.prefs.fps if self.prefs is not None else 0
        for rate, chip in self._fps_presets.items():
            active = rate == fps
            chip.bgcolor = COLORS.accent_soft if active else None
            chip.border = ft.Border.all(1, COLORS.accent if active else COLORS.border_strong)

    def _build_hud(self) -> ft.Control:
        divider_v = ft.Container(width=1, height=28, bgcolor=COLORS.border_strong)
        timecode = ft.Row(
            controls=[
                self._tc_frame,
                ft.Column(
                    controls=[self._tc_total, self._tc_time],
                    spacing=0,
                    tight=True,
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            tight=True,
        )
        return ft.Container(
            content=ft.Row(
                controls=[
                    self.first_button,
                    self.prev_button,
                    self.play_button,
                    self.next_button,
                    self.last_button,
                    divider_v,
                    ft.Container(content=timecode, width=104),
                    divider_v,
                    self._hud_fps,
                    self.loop_button,
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=COLORS.hud,
            blur=ft.Blur(14, 14),
            border=ft.Border.all(1, COLORS.border),
            border_radius=40,
            padding=ft.Padding.only(left=10, right=10, top=6, bottom=6),
            shadow=ft.BoxShadow(blur_radius=24, color="#80000000", offset=ft.Offset(0, 8)),
        )

    def _build_screening_room(self) -> ft.Control:
        """Stage (preview + floating transport) joined to the exposure strip."""
        stage = ft.Container(
            height=STAGE_HEIGHT,
            gradient=ft.RadialGradient(
                center=ft.Alignment(0, 0.55),
                radius=0.95,
                colors=[COLORS.stage_glow, COLORS.stage],
            ),
            border_radius=ft.BorderRadius.only(top_left=14, top_right=14),
            content=ft.Stack(
                controls=[
                    ft.Container(
                        content=self._preview_host,
                        left=0,
                        right=0,
                        top=0,
                        bottom=64,
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Container(
                        content=ft.Row(
                            controls=[self._approval_badge, self._source_badge],
                            spacing=6,
                            tight=True,
                        ),
                        left=16,
                        top=14,
                    ),
                    ft.Container(
                        content=self._warning_text,
                        right=16,
                        top=14,
                        width=320,
                    ),
                    ft.Container(
                        content=ft.Row(
                            controls=[self._build_hud()],
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                        left=0,
                        right=0,
                        bottom=14,
                    ),
                ],
                expand=True,
            ),
        )
        strip = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text(
                                "Timeline",
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text,
                            ),
                            ft.Container(expand=True),
                            self._timeline_info,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._timeline_host,
                ],
                spacing=8,
                tight=True,
            ),
            bgcolor=COLORS.surface,
            padding=ft.Padding.only(left=16, right=16, top=12, bottom=14),
            border_radius=ft.BorderRadius.only(bottom_left=14, bottom_right=14),
            border=ft.Border.only(top=ft.BorderSide(1, COLORS.border)),
        )
        return ft.Container(
            content=ft.Column(controls=[stage, strip], spacing=0, tight=True),
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            expand=True,
        )

    @staticmethod
    def _section(title: str, *controls: ft.Control, note: str | None = None) -> ft.Control:
        items: list[ft.Control] = [
            ft.Text(title, size=13, weight=ft.FontWeight.W_600, color=COLORS.text)
        ]
        items.extend(controls)
        if note:
            items.append(ft.Text(note, size=11, color=COLORS.text_dim))
        return ft.Column(controls=items, spacing=8, tight=True)

    def _build_inspector(self) -> ft.Control:
        assert self.animation is not None
        shortcuts = [
            (["Space"], "play / pause"),
            (["←", "→"], "step (Shift: 10)"),
            (["Home", "End"], "first / last"),
            (["O"], "onion skin"),
            (["G"], "ground line"),
            (["P"], "sharp pixels"),
        ]
        shortcut_rows = [
            ft.Row(
                controls=[
                    ft.Row(controls=[keycap(key) for key in keys], spacing=4, width=96),
                    ft.Text(text, size=11, color=COLORS.text_muted),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            for keys, text in shortcuts
        ]
        spacer = ft.Container(height=0)
        return ft.Container(
            width=INSPECTOR_WIDTH,
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=18,
            content=ft.Column(
                controls=[
                    self._section(
                        "Frame rate",
                        ft.Row(
                            controls=[
                                self._fps_label,
                                ft.Text("fps", size=13, color=COLORS.text_muted),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.END,
                        ),
                        ft.Row(controls=list(self._fps_presets.values()), spacing=6, wrap=False),
                        ft.Container(content=self.fps_slider, margin=ft.Margin.only(left=-12, right=-12)),
                    ),
                    self._section("Speed", ft.Row(controls=[self.speed_dropdown])),
                    spacer,
                    self._section(
                        "Stage",
                        ft.Row(controls=[self.zoom_dropdown]),
                        ft.Row(controls=[self.background_dropdown]),
                        self.bg_color_row,
                    ),
                    spacer,
                    self._section(
                        "Guides",
                        ft.Row(
                            controls=[self.pixel_checkbox, self.grid_checkbox, self.ground_checkbox],
                            spacing=6,
                            run_spacing=6,
                            wrap=True,
                        ),
                    ),
                    spacer,
                    self._section(
                        "Onion skin",
                        ft.Row(controls=[self.onion_dropdown]),
                        self.onion_legend,
                    ),
                    spacer,
                    self._section(
                        "Keys",
                        *shortcut_rows,
                        note=(
                            "Preview settings only. The saved animation keeps "
                            f"{self.animation.fps} fps, "
                            f"{'looping' if self.animation.loop else 'playing once'}, "
                            f"{self.animation.playback_direction.label.lower()}."
                        ),
                    ),
                ],
                spacing=14,
                tight=True,
            ),
        )

    def _update_approval_badge(
        self, character: Character, animation: Animation
    ) -> None:
        try:
            state = quality_service.animation_quality_state(
                self.project, character.id, animation.id
            )
        except ProjectError:
            state = QualityState.UNREVIEWED
        colors = {
            QualityState.UNREVIEWED: (COLORS.text_muted, COLORS.surface_alt),
            QualityState.STALE: (COLORS.warning, COLORS.warning_soft),
            QualityState.ERRORS: (COLORS.error, COLORS.error_soft),
            QualityState.APPROVED: (COLORS.success, COLORS.success_soft),
            QualityState.WARNINGS: (COLORS.warning, COLORS.warning_soft),
            QualityState.CLEAN: (COLORS.info, COLORS.info_soft),
        }
        color, bgcolor = colors[state]
        self._set_badge(self._approval_badge, state.label, color, bgcolor)

    def _go_characters(self, _event: object = None) -> None:
        self.app.navigate("characters")

    def _on_export_video(self, _event: object = None) -> None:
        if self._disposed or self.character is None or self.animation is None:
            return
        prefs = self.prefs
        try:
            dialog = VideoExportDialog(
                self.app,
                self.character.id,
                self.animation.id,
                default_fps=prefs.fps if prefs is not None else self.animation.fps,
                background=prefs.background if prefs is not None else "checker",
                background_color=(
                    prefs.background_color if prefs is not None else "#1B2430"
                ),
                frame_size=self._frame_size,
            )
        except ProjectError as exc:
            self.app.show_snack(str(exc), kind="error")
            return
        dialog.open()

    def _on_character_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value:
            return
        if value == self.app.selected_character_id:
            return
        self.app.selected_character_id = value
        self.app.selected_animation_id = None
        self.app.refresh()

    def _on_animation_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_animation_id:
            return
        self.app.selected_animation_id = value
        self.app.refresh()

    # --------------------------------------------------------------- loading

    def _schedule_load(self) -> None:
        if self._disposed or self.project is None or self.character is None or self.animation is None:
            return
        if self._load_cancel is not None:
            self._load_cancel.set()
        self._load_token += 1
        token = self._load_token
        cancel = threading.Event()
        self._load_cancel = cancel
        self._loading = True
        self.app.page.run_task(self._load_frames_task, token, cancel)

    async def _load_frames_task(
        self, token: int, cancel: threading.Event
    ) -> None:
        try:
            result = await asyncio.to_thread(
                processing_service.load_final_frames,
                self.project,
                self.character.id,
                self.animation.id,
                cancel_event=cancel,
            )
        except ProcessingCancelled:
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            if self._disposed or token != self._load_token:
                return
            self._handle_load_error(str(exc))
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Animation Studio frame load failed")
            if self._disposed or token != self._load_token:
                return
            self._handle_load_error(f"Unexpected preview error: {exc}")
            return
        if self._disposed or token != self._load_token:
            return
        self._loading = False
        self.frames = result.frames
        prefs = self.prefs
        assert prefs is not None
        if not self.frames:
            self._handle_load_error("This animation has no frames to preview.")
            return
        prefs.frame_index = max(0, min(prefs.frame_index, len(self.frames) - 1))
        if prefs.pixel_perfect is None:
            prefs.pixel_perfect = default_pixel_perfect(result.width, result.height)
        self.pixel_checkbox.selected = bool(prefs.pixel_perfect)
        self._frame_size = (result.width, result.height)
        images = [frame.image for frame in self.frames]
        try:
            ground_y = await asyncio.to_thread(ground_row, images)
        except Exception:  # guide only; never block the preview on it
            logger.exception("Ground line detection failed")
            ground_y = None
        if self._disposed or token != self._load_token:
            return
        self._ground_y = ground_y
        self.controller = PreviewController(
            len(self.frames),
            fps=prefs.fps,
            speed=prefs.speed,
            loop=prefs.loop,
            direction=self.animation.playback_direction,
        )
        self.controller.set_current_frame(prefs.frame_index)
        self._preview_image = None
        self._render_limit = max(
            MAX_RENDER_CACHE, min(len(self.frames), MAX_PREFETCH_FRAMES)
        )
        self._clear_render_cache()
        if result.used_stage_outputs:
            self._set_badge(
                self._source_badge,
                "Saved stage outputs",
                COLORS.success,
                COLORS.success_soft,
            )
        else:
            self._set_badge(
                self._source_badge,
                "Live preview — run stages to save",
                COLORS.warning,
                COLORS.warning_soft,
            )
        self._warning_text.value = " ".join(result.warnings)
        self._warning_text.visible = bool(result.warnings)
        self._build_timeline()
        self._display_frame(self.controller.current_frame)
        self._start_prefetch()
        self._update_playback_buttons()
        self._install_keyboard()
        self.app.page.update()

    @staticmethod
    def _set_badge(
        control: ft.Container, text: str, color: str, bgcolor: str
    ) -> None:
        control.content.value = text
        control.content.color = color
        control.bgcolor = bgcolor

    def _handle_load_error(self, message: str) -> None:
        self._loading = False
        self.frames = None
        self.controller = None
        self._preview_image = None
        self._prefetch_token += 1
        self._set_badge(
            self._source_badge, "Preview unavailable", COLORS.error, COLORS.error_soft
        )
        self._warning_text.visible = False
        self._preview_host.content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.ERROR_OUTLINE, color=COLORS.error, size=30),
                ft.Text(
                    message,
                    size=12,
                    color=COLORS.text_muted,
                    text_align=ft.TextAlign.CENTER,
                ),
                secondary_button(
                    "Retry", icon=ft.Icons.REFRESH, on_click=self._on_retry
                ),
            ],
            spacing=10,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._strip_cells, self._strip_times, self._strip_marks = [], [], []
        self._strip_row = None
        self._highlighted = -1
        self._timeline_info.value = ""
        self._timeline_host.content = self._placeholder(
            "The timeline returns once frames load."
        )
        self._tc_frame.value, self._tc_total.value, self._tc_time.value = "–", "/ –", ""
        self._update_playback_buttons()
        self.app.page.update()

    def _on_retry(self, _event: object = None) -> None:
        self.app.refresh()

    # --------------------------------------------------------------- timeline

    def _build_timeline(self) -> None:
        """Exposure strip: one cell per playback step, in playback order.

        Ping-pong return steps are drawn faded (the same drawing shown again),
        each cell is labelled with the time it appears, and the strip ends
        with the loop point and total cycle time. Cells have a fixed width so
        a drag across the strip maps directly to a step.
        """
        if not self.frames or self.controller is None:
            return
        sequence = self.controller.sequence
        thumbs = {
            index: render_thumbnail(
                self.frames[index].image, size=STRIP_THUMB_SIZE, checkerboard=True
            )
            for index in sorted(set(sequence))
        }
        seen: set[int] = set()
        cells: list[ft.Control] = []
        self._strip_cells, self._strip_times, self._strip_marks = [], [], []
        self._highlighted = -1
        for step, index in enumerate(sequence):
            repeat = index in seen
            seen.add(index)
            mark = ft.Container(width=22, height=3, border_radius=2, bgcolor=None)
            time_text = ft.Text("", size=10, color=COLORS.text_dim)
            cell = ft.Container(
                width=STRIP_THUMB_SIZE + 6,
                height=STRIP_THUMB_SIZE + 6,
                padding=2,
                border_radius=7,
                border=ft.Border.all(1, COLORS.border),
                opacity=0.45 if repeat else 1.0,
                content=ft.Image(
                    src=thumbs[index],
                    width=STRIP_THUMB_SIZE,
                    height=STRIP_THUMB_SIZE,
                    fit=ft.BoxFit.CONTAIN,
                    border_radius=5,
                ),
                tooltip=(
                    f"Frame {index + 1}" + (" (shown again on the way back)" if repeat else "")
                ),
            )
            cells.append(
                ft.Container(
                    width=STRIP_STEP_WIDTH,
                    content=ft.Column(
                        controls=[
                            mark,
                            time_text,
                            cell,
                            ft.Text(
                                f"{index + 1}",
                                size=11,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text_dim if repeat else COLORS.text_muted,
                            ),
                        ],
                        spacing=3,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
            self._strip_cells.append(cell)
            self._strip_times.append(time_text)
            self._strip_marks.append(mark)
        self._loop_marker_text = ft.Text("", size=11, color=COLORS.text_muted)
        cells.append(
            ft.Container(
                padding=ft.Padding.only(left=6, top=18),
                content=ft.Column(
                    controls=[
                        ft.Icon(
                            ft.Icons.REPEAT_ROUNDED if self.controller.loop else ft.Icons.STOP_ROUNDED,
                            size=18,
                            color=COLORS.accent if self.controller.loop else COLORS.text_dim,
                        ),
                        self._loop_marker_text,
                    ],
                    spacing=2,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
        row = ft.Row(controls=cells, spacing=0, tight=True)
        self._strip_row = row
        self._timeline_host.content = ft.Row(
            controls=[
                ft.GestureDetector(
                    content=row,
                    mouse_cursor=ft.MouseCursor.CLICK,
                    on_tap_down=self._on_strip_tap,
                    on_horizontal_drag_start=self._on_strip_drag,
                    on_horizontal_drag_update=self._on_strip_drag,
                    drag_interval=16,
                )
            ],
            scroll=ft.ScrollMode.AUTO,
        )
        self._update_timeline_info()

    def _update_timeline_info(self) -> None:
        """Cycle summary plus per-step start times at the current preview rate."""
        controller = self.controller
        if not self.frames or controller is None or not controller.sequence:
            return
        steps = len(controller.sequence)
        rate = controller.rate
        cycle = steps / rate
        kind = "loop" if controller.loop else "play-through"
        count = len(self.frames)
        self._timeline_info.value = (
            f"{count} drawing{'s' if count != 1 else ''}, {steps} steps, "
            f"{_format_seconds(cycle)} {kind} at {rate:g} fps"
        )
        for step, text in enumerate(self._strip_times):
            text.value = f"{round(step * 1000 / rate)} ms"
        marker = getattr(self, "_loop_marker_text", None)
        if marker is not None:
            marker.value = _format_seconds(cycle)

    def _step_from_x(self, x: float) -> int | None:
        if not self._strip_cells:
            return None
        step = int(x // STRIP_STEP_WIDTH)
        return max(0, min(len(self._strip_cells) - 1, step))

    def _scrub_to_step(self, step: int | None) -> None:
        if step is None or self.controller is None or self._disposed:
            return
        sequence = self.controller.sequence
        if not sequence:
            return
        if self.controller.is_playing:
            self.controller.pause(self._now())
        self._play_token += 1
        self.controller.set_step(step)
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()

    def _on_strip_tap(self, event: ft.TapEvent) -> None:
        position = getattr(event, "local_position", None)
        if position is not None:
            self._scrub_to_step(self._step_from_x(position.x))

    def _on_strip_drag(self, event: object) -> None:
        position = getattr(event, "local_position", None)
        if position is not None:
            self._scrub_to_step(self._step_from_x(position.x))

    def _on_timeline_click(self, index: int, _event: object = None) -> None:
        """Jump to drawing ``index`` (kept for callers that address frames)."""
        self._jump_to(index)

    def _render_params(self) -> RenderParams:
        prefs = self.prefs
        assert prefs is not None
        return (
            prefs.background,
            prefs.background_color if prefs.background == "color" else "",
            prefs.zoom,
            prefs.grid,
            bool(prefs.pixel_perfect),
            prefs.onion_skin,
            prefs.ground_line,
            # Loop only changes the picture when onion ghosts wrap around.
            prefs.loop if prefs.onion_skin > 0 else True,
        )

    @staticmethod
    def _render_key(index: int, params: RenderParams) -> tuple[object, ...]:
        return (index, *params)

    def _render_frame(
        self,
        frames: list[processing_service.FinalFrame],
        index: int,
        params: RenderParams,
        ground_y: int | None,
    ) -> bytes:
        """Render one Studio frame; safe to call from the prefetch thread."""
        background, background_color, zoom, grid, pixel, onion, ground, loop = params
        ghosts = [
            (
                frames[target].image,
                ONION_PREVIOUS_TINT if offset < 0 else ONION_NEXT_TINT,
                opacity,
            )
            for target, offset, opacity in onion_neighbours(
                index, len(frames), depth=onion, loop=loop
            )
        ]
        return render_studio_frame(
            frames[index].image,
            width=PREVIEW_WIDTH,
            height=PREVIEW_HEIGHT,
            background=background,
            background_color=background_color or "#1B2430",
            zoom=zoom,
            grid=grid,
            pixel_perfect=pixel,
            onion=ghosts,
            ground_y=ground_y if ground else None,
            stage=True,
        )

    def _store_render_locked(
        self, key: tuple[object, ...], data: bytes
    ) -> None:
        if key not in self._render_cache and len(self._render_cache) >= self._render_limit:
            self._render_cache.pop(next(iter(self._render_cache)))
        self._render_cache[key] = data

    def _display_frame(self, index: int) -> None:
        if not self.frames or self.prefs is None or self.controller is None:
            return
        count = len(self.frames)
        index = max(0, min(count - 1, index))
        prefs = self.prefs
        prefs.frame_index = index
        params = self._render_params()
        key = self._render_key(index, params)
        with self._render_lock:
            data = self._render_cache.get(key)
        if data is None:
            data = self._render_frame(self.frames, index, params, self._ground_y)
            with self._render_lock:
                self._store_render_locked(key, data)
        # Reuse one Image control so Flet only patches its source bytes
        # instead of recreating the widget (and blanking the preview) per frame.
        image = self._preview_image
        if image is None:
            image = ft.Image(
                src=data,
                width=PREVIEW_WIDTH,
                height=PREVIEW_HEIGHT,
                fit=ft.BoxFit.CONTAIN,
                border_radius=6,
                gapless_playback=True,
            )
            self._preview_image = image
            self._preview_host.content = image
        else:
            image.src = data
        step = self.controller.position
        self._tc_frame.value = f"{index + 1}"
        self._tc_total.value = f"/ {count}"
        self._tc_time.value = f"{step * 1000 / self.controller.rate:.0f} ms"
        if self._highlighted != step:
            self._set_step_highlight(self._highlighted, False)
            self._set_step_highlight(step, True)
            self._highlighted = step

    def _set_step_highlight(self, step: int, on: bool) -> None:
        if not 0 <= step < len(self._strip_cells):
            return
        self._strip_cells[step].border = ft.Border.all(
            2 if on else 1, COLORS.playhead if on else COLORS.border
        )
        self._strip_cells[step].bgcolor = COLORS.playhead_soft if on else None
        self._strip_marks[step].bgcolor = COLORS.playhead if on else None
        self._strip_times[step].color = COLORS.playhead if on else COLORS.text_dim
        self._strip_times[step].weight = ft.FontWeight.W_600 if on else None

    # --------------------------------------------------------------- playback

    def _update_playback_buttons(self) -> None:
        ready = self.controller is not None and bool(self.frames)
        playing = bool(self.controller and self.controller.is_playing)
        self.play_button.disabled = not ready
        self.play_button.icon = ft.Icons.PAUSE_ROUNDED if playing else ft.Icons.PLAY_ARROW_ROUNDED
        self.play_button.tooltip = "Pause (Space)" if playing else "Play (Space)"
        for button in (self.first_button, self.prev_button, self.next_button, self.last_button):
            button.disabled = not ready

    def _on_toggle_play(self, _event: object = None) -> None:
        if self.controller is not None and self.controller.is_playing:
            self._on_pause()
        else:
            self._on_play()

    def _on_first(self, _event: object = None) -> None:
        self._jump_to(0)

    def _on_last(self, _event: object = None) -> None:
        if self.controller is not None:
            self._jump_to(self.controller.frame_count - 1)

    def _on_loop_toggle(self, _event: object = None) -> None:
        if self.prefs is None:
            return
        self._apply_loop(not self.prefs.loop)

    def _on_play(self, _event: object = None) -> None:
        if self._disposed or self.controller is None or self.controller.is_playing:
            return
        assert self.prefs is not None and self.animation is not None
        now = asyncio.get_running_loop().time()
        self.controller.configure(
            fps=self.prefs.fps,
            speed=self.prefs.speed,
            loop=self.prefs.loop,
            direction=self.animation.playback_direction,
            now=now,
        )
        self.controller.play(now)
        self._play_token += 1
        token = self._play_token
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()
        self.app.page.run_task(self._play_loop, token)

    async def _play_loop(self, token: int) -> None:
        loop = asyncio.get_running_loop()
        last_displayed = self.controller.current_frame if self.controller else -1
        while (
            not self._disposed
            and token == self._play_token
            and self.controller is not None
            and self.controller.is_playing
        ):
            frame = self.controller.update(loop.time())
            if frame != last_displayed:
                self._display_frame(frame)
                last_displayed = frame
                self.app.page.update()
            if not self.controller.is_playing:
                break
            # Sleep until the next frame boundary on the controller clock.
            # Polling on a fixed interval makes the displayed cadence depend on
            # UI update cost, alternating short and long frame durations.
            delay = self.controller.time_to_next_frame(loop.time())
            if delay is None:
                break
            await asyncio.sleep(delay)
        if not self._disposed and token == self._play_token:
            self._update_playback_buttons()
            self.app.page.update()

    def _on_pause(self, _event: object = None) -> None:
        if self.controller is None or not self.controller.is_playing:
            return
        now = asyncio.get_running_loop().time()
        self.controller.pause(now)
        self._play_token += 1
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()

    def _on_stop(self, _event: object = None) -> None:
        if self.controller is None:
            return
        self.controller.stop()
        self._play_token += 1
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()

    def _restart_play_loop(self) -> None:
        """Wake playback after a rate change.

        The loop sleeps until the next frame boundary computed at the old
        rate; at 1 fps that is up to a second before a new FPS takes effect.
        Starting a fresh loop (and retiring the old one by token) applies the
        new timing immediately.
        """
        if self._disposed or self.controller is None or not self.controller.is_playing:
            return
        self._play_token += 1
        self.app.page.run_task(self._play_loop, self._play_token)

    def _jump_to(self, index: int) -> None:
        if self.controller is None or self._disposed:
            return
        if self.controller.is_playing:
            self.controller.pause(self._now())
        self._play_token += 1
        self.controller.set_current_frame(index)
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()

    def _on_previous(self, _event: object = None) -> None:
        self._step(-1)

    def _on_next(self, _event: object = None) -> None:
        self._step(1)

    def _step(self, delta: int) -> None:
        if self.controller is None or self._disposed:
            return
        now = asyncio.get_running_loop().time()
        if self.controller.is_playing:
            self.controller.pause(now)
        self._play_token += 1
        frame = self.controller.step(delta)
        self._display_frame(frame)
        self._update_playback_buttons()
        self.app.page.update()

    # ------------------------------------------------------------ pref events

    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    def _clear_render_cache(self) -> None:
        self._prefetch_token += 1
        with self._render_lock:
            self._render_cache.clear()

    def _prefetch_order(self, frame_count: int) -> list[int]:
        sequence: list[int]
        if self.controller is not None and self.controller.sequence:
            sequence = list(self.controller.sequence)
            current = self.controller.current_frame
            start = sequence.index(current) if current in sequence else 0
            sequence = sequence[start:] + sequence[:start]
        else:
            sequence = list(range(frame_count))
        order: list[int] = []
        seen: set[int] = set()
        for index in sequence:
            if 0 <= index < frame_count and index not in seen:
                seen.add(index)
                order.append(index)
        return order[: self._render_limit]

    def _start_prefetch(self) -> None:
        if self._disposed or not self.frames or self.prefs is None:
            return
        self._prefetch_token += 1
        token = self._prefetch_token
        frames = list(self.frames)
        params = self._render_params()
        order = self._prefetch_order(len(frames))
        thread = threading.Thread(
            target=self._prefetch_worker,
            args=(token, frames, order, params, self._ground_y),
            name="studio-preview-prefetch",
            daemon=True,
        )
        thread.start()

    def _prefetch_worker(
        self,
        token: int,
        frames: list[processing_service.FinalFrame],
        order: list[int],
        params: RenderParams,
        ground_y: int | None,
    ) -> None:
        for index in order:
            if self._disposed or token != self._prefetch_token:
                return
            key = self._render_key(index, params)
            with self._render_lock:
                if key in self._render_cache:
                    continue
            try:
                data = self._render_frame(frames, index, params, ground_y)
            except Exception:  # background prefetch must never crash the view
                logger.exception("Preview prefetch failed for frame %s", index)
                continue
            with self._render_lock:
                if self._disposed or token != self._prefetch_token:
                    return
                self._store_render_locked(key, data)

    def _on_fps_slider(self, event: ft.Event[ft.Slider]) -> None:
        if self.prefs is None:
            return
        value = int(round(float(event.control.value)))
        if value == self.prefs.fps:
            return
        self.prefs.fps = value
        self._fps_label.value = f"{value}"
        self._hud_fps.value = f"{value} fps"
        self._sync_fps_presets()
        if self.controller is not None:
            self.controller.configure(fps=value, now=self._now())
            self._restart_play_loop()
        self._update_timeline_info()
        self.app.page.update()

    def _on_fps_preset(self, rate: int, _event: object = None) -> None:
        if self.prefs is None or rate == self.prefs.fps:
            return
        self.fps_slider.value = float(rate)
        self._on_fps_slider(types.SimpleNamespace(control=self.fps_slider))

    def _on_speed_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = _choice(event)
        if self.prefs is None or not value:
            return
        try:
            speed = float(value)
        except ValueError:
            return
        self.prefs.speed = speed
        if self.controller is not None:
            self.controller.configure(speed=speed, now=self._now())
            self._restart_play_loop()
        self._update_timeline_info()
        self.app.page.update()

    def _on_loop_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        self._apply_loop(_toggled(event))

    def _apply_loop(self, loop: bool) -> None:
        if self.prefs is None:
            return
        self.prefs.loop = loop
        self.loop_button.selected = loop
        if self.controller is not None:
            self.controller.configure(loop=loop, now=self._now())
            self._restart_play_loop()
            if self.prefs.onion_skin > 0:
                # Ghost wrap-around at the ends depends on looping.
                self._refresh_render()
            # Ping-pong sequences differ between looping and playing once.
            self._build_timeline()
            self._highlighted = -1
            self._display_frame(self.controller.current_frame)
        self._update_timeline_info()
        self._update_playback_buttons()
        self.app.page.update()

    def _on_background_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = _choice(event)
        if self.prefs is None or not value:
            return
        self.prefs.background = value
        self.bg_color_row.visible = self.prefs.background == "color"
        self._clear_render_cache()
        if self.controller is not None:
            self._display_frame(self.controller.current_frame)
            self._start_prefetch()
        self.app.page.update()

    def _on_bg_color_changed(self, _event: object = None) -> None:
        if self.prefs is None:
            return
        raw = self.bg_color_field.value or ""
        try:
            normalized = normalize_hex_color(raw)
        except ValueError:
            self.bg_color_field.error = "Use #RRGGBB."
            self.app.page.update()
            return
        self.bg_color_field.error = None
        self.bg_swatch.bgcolor = normalized
        self.prefs.background_color = normalized
        self._clear_render_cache()
        if self.controller is not None:
            self._display_frame(self.controller.current_frame)
            self._start_prefetch()
        self.app.page.update()

    def _on_zoom_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = _choice(event)
        if self.prefs is None or not value:
            return
        try:
            zoom = float(value)
        except ValueError:
            return
        self.prefs.zoom = zoom
        self._clear_render_cache()
        if self.controller is not None:
            self._display_frame(self.controller.current_frame)
            self._start_prefetch()
        self.app.page.update()

    def _on_grid_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.prefs is None:
            return
        self.prefs.grid = _toggled(event)
        self._clear_render_cache()
        if self.controller is not None:
            self._display_frame(self.controller.current_frame)
            self._start_prefetch()
        self.app.page.update()

    def _refresh_render(self) -> None:
        self._clear_render_cache()
        if self.controller is not None:
            self._display_frame(self.controller.current_frame)
            self._start_prefetch()

    def _on_pixel_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.prefs is None:
            return
        self.prefs.pixel_perfect = _toggled(event)
        self._refresh_render()
        self.app.page.update()

    def _on_onion_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = _choice(event)
        if self.prefs is None or not value:
            return
        try:
            depth = int(value)
        except ValueError:
            return
        self.prefs.onion_skin = max(0, min(MAX_ONION_SKIN, depth))
        self.onion_legend.visible = self.prefs.onion_skin > 0
        self._refresh_render()
        self.app.page.update()

    def _on_ground_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.prefs is None:
            return
        self.prefs.ground_line = _toggled(event)
        self._refresh_render()
        self.app.page.update()

    # -------------------------------------------------------------- keyboard

    def _on_text_focus(self, _event: object = None) -> None:
        self._text_input_focused = True

    def _on_text_blur(self, _event: object = None) -> None:
        self._text_input_focused = False

    def _install_keyboard(self) -> None:
        if self._keyboard_installed or self._disposed:
            return
        page = self.app.page
        self._previous_keyboard_handler = page.on_keyboard_event
        page.on_keyboard_event = self._on_keyboard
        self._keyboard_installed = True

    def _uninstall_keyboard(self) -> None:
        if not self._keyboard_installed:
            return
        self._keyboard_installed = False
        try:
            page = self.app.page
            if page.on_keyboard_event == self._on_keyboard:
                page.on_keyboard_event = self._previous_keyboard_handler
        except Exception:  # cleanup must never raise
            logger.debug("Could not restore keyboard handler", exc_info=True)

    def _dialog_open(self) -> bool:
        try:
            dialogs = self.app.page._dialogs.controls  # noqa: SLF001 - Flet 1.x
        except AttributeError:
            return False
        return any(getattr(dialog, "open", False) for dialog in dialogs)

    def _on_keyboard(self, event: ft.KeyboardEvent) -> None:
        if (
            self._disposed
            or self.controller is None
            or self.prefs is None
            or self._text_input_focused
            or self._dialog_open()
        ):
            return
        action = shortcut_action(
            event.key,
            shift=event.shift,
            ctrl=event.ctrl,
            alt=event.alt,
            meta=event.meta,
        )
        if action is None:
            return
        if action == "toggle_play":
            if self.controller.is_playing:
                self._on_pause()
            else:
                self._on_play()
        elif action == "previous":
            self._step(-10 if event.shift else -1)
        elif action == "next":
            self._step(10 if event.shift else 1)
        elif action == "first":
            self._jump_to(0)
        elif action == "last":
            self._jump_to(self.controller.frame_count - 1)
        elif action == "onion":
            depth = 0 if self.prefs.onion_skin else 1
            self.prefs.onion_skin = depth
            self.onion_dropdown.selected = [str(depth)]
            self.onion_legend.visible = depth > 0
            self._refresh_render()
            self.app.page.update()
        elif action == "ground":
            self.prefs.ground_line = not self.prefs.ground_line
            self.ground_checkbox.selected = self.prefs.ground_line
            self._refresh_render()
            self.app.page.update()
        elif action == "pixel":
            self.prefs.pixel_perfect = not self.prefs.pixel_perfect
            self.pixel_checkbox.selected = self.prefs.pixel_perfect
            self._refresh_render()
            self.app.page.update()

    # --------------------------------------------------------------- lifecycle

    def dispose(self) -> None:
        self._uninstall_keyboard()
        self._disposed = True
        self._load_token += 1
        self._play_token += 1
        self._prefetch_token += 1
        if self._load_cancel is not None:
            self._load_cancel.set()
            self._load_cancel = None
        if self.controller is not None:
            self.controller.stop()


__all__ = ["AnimationStudioView"]
