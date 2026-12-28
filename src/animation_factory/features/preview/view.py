"""Animation Studio: real-time preview of final processed frames."""

from __future__ import annotations

import asyncio
import logging
import threading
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
    card_header,
    divider,
    empty_state,
    icon_button,
    page_header,
    primary_button,
    secondary_button,
    styled_dropdown,
    styled_text_field,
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

PREVIEW_WIDTH = 760
PREVIEW_HEIGHT = 460
PANEL_HEIGHT = 470
TIMELINE_THUMB_SIZE = 70
MAX_RENDER_CACHE = 96
MAX_PREFETCH_FRAMES = 384

SPEED_OPTIONS: tuple[tuple[float, str], ...] = (
    (0.25, "0.25×"),
    (0.5, "0.5×"),
    (0.75, "0.75×"),
    (1.0, "1×"),
    (1.25, "1.25×"),
    (1.5, "1.5×"),
    (2.0, "2×"),
)
ZOOM_OPTIONS: tuple[tuple[float, str], ...] = (
    (0.5, "50%"),
    (0.75, "75%"),
    (1.0, "100%"),
    (1.5, "150%"),
    (2.0, "200%"),
    (3.0, "300%"),
)


def _option_key(value: float) -> str:
    return f"{value:g}"


def _format_seconds(seconds: float) -> str:
    return f"{seconds:.2f} s" if seconds < 10 else f"{seconds:.1f} s"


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
        self._timeline_cards: dict[int, ft.Container] = {}
        self._highlighted = -1
        self._preview_host = ft.Container(
            height=PANEL_HEIGHT,
            alignment=ft.Alignment.CENTER,
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border),
            border_radius=10,
            content=self._placeholder("Loading frames…"),
        )
        self._frame_label = ft.Text(
            "Frame 0 / 0", size=12, weight=ft.FontWeight.W_600, color=COLORS.text
        )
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
            height=118, content=self._placeholder("Timeline appears once frames load.")
        )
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
                    text=f"{item.name} · {len(item.frames)} frame{'s' if len(item.frames) != 1 else ''}",
                )
                for item in character.animations
            ],
            on_select=self._on_animation_select,
            expand=True,
            hint_text="No animations yet",
        )
        meta_controls: list[ft.Control] = []
        if animation is not None:
            meta_controls = [
                badge(
                    f"{animation.fps} FPS · {'Loop' if animation.loop else 'Play once'}",
                    color=COLORS.info,
                    bgcolor=COLORS.info_soft,
                ),
                badge(
                    f"Direction: {animation.playback_direction.label}",
                    color=COLORS.purple,
                    bgcolor=COLORS.purple_soft,
                ),
                badge(
                    f"{len(animation.frames)} frame{'s' if len(animation.frames) != 1 else ''}",
                    color=COLORS.success if animation.frames else COLORS.text_muted,
                    bgcolor=COLORS.success_soft if animation.frames else COLORS.surface_alt,
                ),
            ]
        return card(
            ft.Column(
                controls=[
                    ft.Row(controls=[char_dropdown, anim_dropdown], spacing=10),
                    ft.Row(controls=meta_controls, spacing=6, wrap=False),
                ],
                spacing=10,
                tight=True,
            ),
            padding=14,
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
        self.export_video_button = secondary_button(
            "Export Video",
            icon=ft.Icons.MOVIE_OUTLINED,
            on_click=self._on_export_video,
            tooltip="Save the final animation as an MP4 or GIF video for review",
        )
        header.controls.append(
            ft.Row(controls=[self.export_video_button], spacing=8, tight=True)
        )
        preview_card = card(
            ft.Column(
                controls=[
                    card_header(
                        "Preview",
                        "Final export-equivalent frames · zoom and guides are preview-only.",
                    ),
                    ft.Row(
                        controls=[self._approval_badge, self._source_badge],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._preview_host,
                    self._warning_text,
                ],
                spacing=10,
                tight=True,
            ),
            padding=14,
            expand=True,
        )
        controls_card = self._build_controls_card()
        timeline_card = card(
            ft.Column(
                controls=[
                    card_header(
                        "Timeline",
                        "Click a frame to pause and inspect it.",
                        trailing=self._timeline_info,
                    ),
                    self._timeline_host,
                ],
                spacing=8,
                tight=True,
            ),
            padding=14,
        )
        root = ft.Column(
            controls=[
                header,
                selectors,
                ft.Row(
                    controls=[preview_card, controls_card],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                timeline_card,
            ],
            spacing=16,
            tight=True,
        )
        self._schedule_load()
        return root

    def _build_controls(self) -> None:
        assert self.animation is not None and self.prefs is not None
        prefs = self.prefs
        self.play_button = primary_button(
            "Play",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_play,
            disabled=True,
        )
        self.pause_button = secondary_button(
            "Pause",
            icon=ft.Icons.PAUSE,
            on_click=self._on_pause,
            disabled=True,
        )
        self.stop_button = secondary_button(
            "Stop",
            icon=ft.Icons.STOP,
            on_click=self._on_stop,
            disabled=True,
        )
        self.prev_button = icon_button(
            ft.Icons.SKIP_PREVIOUS,
            tooltip="Previous frame",
            on_click=self._on_previous,
            disabled=True,
        )
        self.next_button = icon_button(
            ft.Icons.SKIP_NEXT,
            tooltip="Next frame",
            on_click=self._on_next,
            disabled=True,
        )
        self._fps_label = ft.Text(
            f"{prefs.fps} fps",
            size=12,
            weight=ft.FontWeight.W_600,
            color=COLORS.text,
        )
        self.fps_slider = ft.Slider(
            min=1,
            max=120,
            divisions=119,
            value=float(prefs.fps),
            label="{value}",
            active_color=COLORS.accent,
            inactive_color=COLORS.border_strong,
            on_change=self._on_fps_slider,
        )
        speed_key = next(
            (
                _option_key(value)
                for value, _label in SPEED_OPTIONS
                if abs(value - prefs.speed) < 1e-6
            ),
            _option_key(1.0),
        )
        self.speed_dropdown = styled_dropdown(
            label="Playback speed",
            value=speed_key,
            options=[
                ft.DropdownOption(key=_option_key(value), text=label)
                for value, label in SPEED_OPTIONS
            ],
            on_select=self._on_speed_changed,
        )
        self.loop_checkbox = ft.Checkbox(
            label="Loop preview",
            value=prefs.loop,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            on_change=self._on_loop_changed,
        )
        self.background_dropdown = styled_dropdown(
            label="Background",
            value=prefs.background,
            options=[
                ft.DropdownOption(
                    key="checker", text="Transparent checkerboard"
                ),
                ft.DropdownOption(key="color", text="Solid colour"),
            ],
            on_select=self._on_background_changed,
        )
        self.bg_color_field = styled_text_field(
            label="Background color",
            value=prefs.background_color,
            on_change=self._on_bg_color_changed,
            expand=True,
        )
        self.bg_swatch = ft.Container(
            width=32,
            height=44,
            bgcolor=prefs.background_color,
            border=ft.Border.all(1, COLORS.border_strong),
            border_radius=8,
        )
        self.bg_color_row = ft.Row(
            controls=[self.bg_color_field, self.bg_swatch],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=prefs.background == "color",
        )
        zoom_key = next(
            (
                _option_key(value)
                for value, _label in ZOOM_OPTIONS
                if abs(value - prefs.zoom) < 1e-6
            ),
            _option_key(1.0),
        )
        self.zoom_dropdown = styled_dropdown(
            label="Zoom",
            value=zoom_key,
            options=[
                ft.DropdownOption(key=_option_key(value), text=label)
                for value, label in ZOOM_OPTIONS
            ],
            on_select=self._on_zoom_changed,
        )
        self.grid_checkbox = ft.Checkbox(
            label="Grid overlay",
            value=prefs.grid,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            on_change=self._on_grid_changed,
        )
        self.bg_color_field.on_focus = self._on_text_focus
        self.bg_color_field.on_blur = self._on_text_blur
        self.pixel_checkbox = ft.Checkbox(
            label="Pixel-perfect scaling",
            value=bool(prefs.pixel_perfect),
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            tooltip=(
                "Enlarge by whole pixels with no smoothing (P). Best for sprites; "
                "turn off for large painted frames."
            ),
            on_change=self._on_pixel_changed,
        )
        self.onion_dropdown = styled_dropdown(
            label="Onion skin",
            value=str(prefs.onion_skin),
            options=[
                ft.DropdownOption(key=str(depth), text=label)
                for depth, label in ONION_SKIN_OPTIONS
            ],
            on_select=self._on_onion_changed,
        )
        self.ground_checkbox = ft.Checkbox(
            label="Ground line",
            value=prefs.ground_line,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            tooltip=(
                "Line at the lowest opaque row of all frames (G): shows foot "
                "sliding, bobbing, and frames that float or sink."
            ),
            on_change=self._on_ground_changed,
        )

        def swatch(rgb: tuple[int, int, int]) -> ft.Container:
            return ft.Container(
                width=10,
                height=10,
                border_radius=2,
                bgcolor="#{:02X}{:02X}{:02X}".format(*rgb),
            )

        self.onion_legend = ft.Row(
            controls=[
                swatch(ONION_PREVIOUS_TINT),
                ft.Text("earlier frames", size=11, color=COLORS.text_dim),
                swatch(ONION_NEXT_TINT),
                ft.Text("later frames", size=11, color=COLORS.text_dim),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=prefs.onion_skin > 0,
        )

    def _build_controls_card(self) -> ft.Control:
        assert self.animation is not None and self.prefs is not None
        return card(
            ft.Column(
                controls=[
                    card_header(
                        "Playback",
                        "Preview-only settings; the animation's saved FPS, loop, and "
                        "direction stay unchanged.",
                    ),
                    ft.Row(
                        controls=[self.play_button, self.pause_button, self.stop_button],
                        spacing=6,
                    ),
                    ft.Row(
                        controls=[
                            self.prev_button,
                            ft.Container(content=self._frame_label, expand=True, alignment=ft.Alignment.CENTER),
                            self.next_button,
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    divider(),
                    ft.Row(
                        controls=[
                            ft.Text("FPS", size=12, color=COLORS.text_muted),
                            ft.Container(expand=True),
                            self._fps_label,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.fps_slider,
                    self.speed_dropdown,
                    self.loop_checkbox,
                    divider(),
                    self.background_dropdown,
                    self.bg_color_row,
                    divider(),
                    self.zoom_dropdown,
                    self.pixel_checkbox,
                    self.grid_checkbox,
                    self.ground_checkbox,
                    self.onion_dropdown,
                    self.onion_legend,
                    ft.Text(
                        f"Animation direction: {self.animation.playback_direction.label}",
                        size=11,
                        color=COLORS.text_dim,
                    ),
                    ft.Text(
                        "Keys: Space play/pause · ←/→ step · Home/End · "
                        "O onion · G ground · P pixels",
                        size=11,
                        color=COLORS.text_dim,
                    ),
                ],
                spacing=8,
                tight=True,
            ),
            padding=14,
            width=342,
        )

    # ------------------------------------------------------------ selection UI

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
        self.pixel_checkbox.value = bool(prefs.pixel_perfect)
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
        self._timeline_cards = {}
        self._highlighted = -1
        self._timeline_info.value = "0 frames"
        self._timeline_host.content = self._placeholder(
            "Timeline is unavailable until frames load."
        )
        self._frame_label.value = "Frame 0 / 0"
        self._update_playback_buttons()
        self.app.page.update()

    def _on_retry(self, _event: object = None) -> None:
        self.app.refresh()

    # --------------------------------------------------------------- timeline

    def _build_timeline(self) -> None:
        if not self.frames:
            return
        cards: list[ft.Control] = []
        self._timeline_cards = {}
        self._highlighted = -1
        for index, frame in enumerate(self.frames):
            thumb = render_thumbnail(
                frame.image, size=TIMELINE_THUMB_SIZE, checkerboard=True
            )
            tile = ft.Container(
                width=88,
                padding=5,
                bgcolor=COLORS.surface_alt,
                border=ft.Border.all(1, COLORS.border),
                border_radius=8,
                on_click=partial(self._on_timeline_click, index),
                content=ft.Column(
                    controls=[
                        ft.Image(
                            src=thumb,
                            width=TIMELINE_THUMB_SIZE,
                            height=TIMELINE_THUMB_SIZE,
                            fit=ft.BoxFit.CONTAIN,
                            border_radius=4,
                        ),
                        ft.Text(
                            f"#{index + 1}",
                            size=10,
                            weight=ft.FontWeight.W_600,
                            color=COLORS.text,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            self._timeline_cards[index] = tile
            cards.append(tile)
        self._update_timeline_info()
        self._timeline_host.content = ft.Row(
            controls=cards,
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
        )

    def _update_timeline_info(self) -> None:
        """Frame count plus real timing of one cycle at the current preview rate."""
        if not self.frames:
            return
        count = len(self.frames)
        text = f"{count} frame{'s' if count != 1 else ''}"
        controller = self.controller
        if controller is not None and controller.sequence:
            steps = len(controller.sequence)
            cycle = steps / controller.rate
            per_frame_ms = 1000 / controller.rate
            label = "cycle" if controller.loop else "play-through"
            text += (
                f" · {_format_seconds(cycle)} per {label} at "
                f"{controller.rate:g} fps ({per_frame_ms:.0f} ms/frame)"
            )
        self._timeline_info.value = text

    def _on_timeline_click(self, index: int, _event: object = None) -> None:
        if self.controller is None or self._disposed:
            return
        now = asyncio.get_running_loop().time()
        if self.controller.is_playing:
            self.controller.pause(now)
        self._play_token += 1
        self.controller.set_current_frame(index)
        self._display_frame(self.controller.current_frame)
        self._update_playback_buttons()
        self.app.page.update()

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
        self._frame_label.value = f"Frame {index + 1} / {count}"
        if self._highlighted != index:
            old = self._timeline_cards.get(self._highlighted)
            if old is not None:
                old.border = ft.Border.all(1, COLORS.border)
            new = self._timeline_cards.get(index)
            if new is not None:
                new.border = ft.Border.all(2, COLORS.accent)
            self._highlighted = index

    # --------------------------------------------------------------- playback

    def _update_playback_buttons(self) -> None:
        ready = self.controller is not None and bool(self.frames)
        playing = bool(self.controller and self.controller.is_playing)
        self.play_button.disabled = not ready or playing
        self.pause_button.disabled = not ready or not playing
        self.stop_button.disabled = not ready
        self.prev_button.disabled = not ready
        self.next_button.disabled = not ready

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
        self._fps_label.value = f"{value} fps"
        if self.controller is not None:
            self.controller.configure(fps=value, now=self._now())
            self._restart_play_loop()
        self._update_timeline_info()
        self.app.page.update()

    def _on_speed_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if self.prefs is None or not event.control.value:
            return
        try:
            speed = float(event.control.value)
        except ValueError:
            return
        self.prefs.speed = speed
        if self.controller is not None:
            self.controller.configure(speed=speed, now=self._now())
            self._restart_play_loop()
        self._update_timeline_info()
        self.app.page.update()

    def _on_loop_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.prefs is None:
            return
        loop = bool(event.control.value)
        self.prefs.loop = loop
        if self.controller is not None:
            self.controller.configure(loop=loop, now=self._now())
            self._restart_play_loop()
            if self.prefs.onion_skin > 0:
                # Ghost wrap-around at the ends depends on looping.
                self._refresh_render()
        self._update_timeline_info()
        self._update_playback_buttons()
        self.app.page.update()

    def _on_background_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if self.prefs is None or not event.control.value:
            return
        self.prefs.background = event.control.value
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
        if self.prefs is None or not event.control.value:
            return
        try:
            zoom = float(event.control.value)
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
        self.prefs.grid = bool(event.control.value)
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
        self.prefs.pixel_perfect = bool(event.control.value)
        self._refresh_render()
        self.app.page.update()

    def _on_onion_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if self.prefs is None or not event.control.value:
            return
        try:
            depth = int(event.control.value)
        except ValueError:
            return
        self.prefs.onion_skin = max(0, min(MAX_ONION_SKIN, depth))
        self.onion_legend.visible = self.prefs.onion_skin > 0
        self._refresh_render()
        self.app.page.update()

    def _on_ground_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.prefs is None:
            return
        self.prefs.ground_line = bool(event.control.value)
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
            self.onion_dropdown.value = str(depth)
            self.onion_legend.visible = depth > 0
            self._refresh_render()
            self.app.page.update()
        elif action == "ground":
            self.prefs.ground_line = not self.prefs.ground_line
            self.ground_checkbox.value = self.prefs.ground_line
            self._refresh_render()
            self.app.page.update()
        elif action == "pixel":
            self.prefs.pixel_perfect = not self.prefs.pixel_perfect
            self.pixel_checkbox.value = self.prefs.pixel_perfect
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
