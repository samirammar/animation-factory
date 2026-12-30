"""Processing dialog: non-destructive background removal, normalization, and alignment."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import threading
from functools import partial
from typing import TYPE_CHECKING, Any

import flet as ft
from pydantic import ValidationError

from ...processing.background import SCREEN_COLORS
from ...core import character_service, processing_service
from ...core.constants import MAX_FRAME_SIZE, MIN_FRAME_SIZE
from ...core.models import (
    AlignmentConfig,
    BackgroundRemovalConfig,
    BackgroundRemovalMode,
    FrameOffset,
    JobStatus,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    ProcessingConfig,
    ProcessingJob,
    ProcessingStage,
    Project,
    ScaleMode,
    normalize_hex_color,
    utcnow,
)
from ...core.project_manager import ProjectError, format_validation_error
from ...processing.alignment import target_point
from ...processing.background import sample_border_color
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...processing.image_loader import load_rgba
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    badge,
    card,
    card_header,
    compact_text_button,
    divider,
    form_error_text,
    primary_button,
    secondary_button,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.components.thumbnails import (
    render_guided_preview,
    render_thumbnail,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

PREVIEW_SIZE = 212
STRIP_THUMB_SIZE = 78
OFFSET_LIMIT = 8192


class ProcessingDialog:
    """Modal processing workspace for one animation."""

    def __init__(
        self, app: "FactoryApp", character_id: str, animation_id: str
    ) -> None:
        self.app = app
        self.character_id = character_id
        self.animation_id = animation_id
        project = self._require_project()
        character = character_service.get_character(project, character_id)
        animation = character_service.get_animation(character, animation_id)
        self._frame_ids: list[str] = list(animation.frames)
        self._selected_index = 0
        self._frame_offsets: dict[str, FrameOffset] = {
            frame_id: FrameOffset(x=offset.x, y=offset.y)
            for frame_id, offset in animation.processing.alignment.frame_offsets.items()
            if frame_id in self._frame_ids
        }
        self._preview: processing_service.ProcessingPreview | None = None
        self._preview_token = 0
        self._preview_cancel: threading.Event | None = None
        self._stage_cancel: threading.Event | None = None
        self._preview_busy = False
        self._stage_busy = False
        self._dialog_open = True
        self._stage_label = ""
        self._stage_progress = 0.0
        self._input_controls: list[Any] = []
        self._stage_badges: dict[ProcessingStage, ft.Container] = {}
        self._stage_details: dict[ProcessingStage, ft.Text] = {}
        self._stage_buttons: dict[ProcessingStage, ft.OutlinedButton] = {}

        self._build_controls(animation.processing)
        self._build_dialog(character.name, animation.name)
        self._load_form(animation.processing)
        self._refresh_stage_statuses()

    # --------------------------------------------------------------- lifecycle

    def _require_project(self) -> Project:
        project = self.app.current_project
        if project is None:
            raise ProjectError("Open or create a project first.")
        return project

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)
        self._refresh_stage_statuses()
        self._start_preview_refresh()

    def close(self) -> None:
        if self._stage_busy:
            return
        self._preview_token += 1
        if self._preview_cancel is not None:
            self._preview_cancel.set()
        self._preview_cancel = None
        self._dialog_open = False
        self.app.page.pop_dialog()
        self.app.refresh()

    def _on_close_clicked(self, _event: object = None) -> None:
        self.close()

    # ----------------------------------------------------------------- controls

    def _checkbox(
        self,
        label: str,
        *,
        value: bool,
        on_change: object | None = None,
    ) -> ft.Checkbox:
        checkbox = ft.Checkbox(
            label=label,
            value=value,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            on_change=on_change,
        )
        self._input_controls.append(checkbox)
        return checkbox

    def _build_controls(self, config: ProcessingConfig) -> None:
        background = config.background
        normalization = config.normalization
        alignment = config.alignment

        # Pipeline stage cards.
        self.stage_cards: list[ft.Control] = []
        for stage in processing_service.STAGES:
            stage_badge = badge(
                "Checking…", color=COLORS.text_muted, bgcolor=COLORS.surface_alt
            )
            detail = ft.Text("", size=11, color=COLORS.text_dim, max_lines=2)
            run_button = secondary_button(
                "Run stage",
                icon=ft.Icons.PLAY_ARROW,
                on_click=partial(self._on_run_stage, stage),
            )
            self._stage_badges[stage] = stage_badge
            self._stage_details[stage] = detail
            self._stage_buttons[stage] = run_button
            self._input_controls.append(run_button)
            self.stage_cards.append(
                card(
                    ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Text(
                                        stage.label,
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        color=COLORS.text,
                                        expand=True,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    stage_badge,
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            detail,
                            ft.Row(
                                controls=[run_button],
                                alignment=ft.MainAxisAlignment.END,
                            ),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                    padding=10,
                    width=278,
                )
            )

        # Background removal controls.
        self.bg_mode_dropdown = styled_dropdown(
            label="Background handling",
            value=background.mode.value,
            options=[
                ft.DropdownOption(key=mode.value, text=mode.label)
                for mode in BackgroundRemovalMode
            ],
            on_select=self._on_bg_mode_change,
            expand=True,
        )
        self.bg_color_field = styled_text_field(
            label="Background color",
            hint_text="#FFFFFF",
            value=background.color,
            on_change=self._on_color_changed,
            expand=True,
        )
        self.color_swatch = ft.Container(
            width=34,
            height=48,
            bgcolor=background.color,
            border=ft.Border.all(1, COLORS.border_strong),
            border_radius=8,
        )
        self.sample_color_button = secondary_button(
            "Sample",
            icon=ft.Icons.COLORIZE,
            on_click=self._on_sample_color,
            tooltip="Sample the most common opaque border color from the selected frame",
        )
        self.bg_tolerance_field = styled_text_field(
            label="Tolerance (0–100)",
            value=str(background.tolerance),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            helper="0 = exact color only; higher values match near colors too.",
            expand=True,
        )
        self.bg_color_row = ft.Row(
            controls=[
                self.bg_color_field,
                self.color_swatch,
                self.sample_color_button,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        rembg_installed = importlib.util.find_spec("rembg") is not None
        self.rembg_note = ft.Container(
            visible=background.mode is BackgroundRemovalMode.REMBG,
            content=ft.Text(
                (
                    "rembg is installed. The first run may download a model; "
                    "processing is local and optional."
                    if rembg_installed
                    else "rembg is not installed. Run 'uv sync --extra rembg', "
                    "or use color keying instead."
                ),
                size=11,
                color=COLORS.success if rembg_installed else COLORS.warning,
            ),
        )
        self.bg_note = ft.Text(
            "Only pixels connected to the image border are removed, so enclosed "
            "background-coloured details and semi-transparent pixels are preserved.",
            size=11,
            color=COLORS.text_dim,
        )
        self.bg_section = ft.Column(
            controls=[
                self.bg_mode_dropdown,
                self.bg_color_row,
                self.bg_tolerance_field,
                self.bg_note,
                self.rembg_note,
            ],
            spacing=8,
            tight=True,
        )
        self._input_controls.extend(
            [
                self.bg_mode_dropdown,
                self.bg_color_field,
                self.bg_tolerance_field,
            ]
        )

        # Normalization controls. The top margin has no field; keep its value.
        self._top_margin = normalization.top_margin
        self.width_field = styled_text_field(
            label="Canvas width",
            value=str(normalization.width),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.height_field = styled_text_field(
            label="Canvas height",
            value=str(normalization.height),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.scale_dropdown = styled_dropdown(
            label="Scaling",
            value=normalization.scale_mode.value,
            options=[
                ft.DropdownOption(key=mode.value, text=mode.label)
                for mode in ScaleMode
            ],
            on_select=self._on_field_dropdown_changed,
        )
        self.upscale_checkbox = self._checkbox(
            "Allow upscaling small frames",
            value=normalization.allow_upscale,
            on_change=self._on_field_changed,
        )
        self.norm_note = ft.Text(
            "All frames in the animation share one scale factor, so the character "
            "never pulses in size. Aspect ratio is preserved; transparent padding is added.",
            size=11,
            color=COLORS.text_dim,
        )
        self.norm_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[self.width_field, self.height_field],
                    spacing=8,
                ),
                self.scale_dropdown,
                self.upscale_checkbox,
                self.norm_note,
            ],
            spacing=8,
            tight=True,
        )
        self._input_controls.extend(
            [self.width_field, self.height_field, self.scale_dropdown]
        )

        # Alignment controls.
        self.pivot_dropdown = styled_dropdown(
            label="Pivot mode",
            value=alignment.pivot.mode.value,
            options=[
                ft.DropdownOption(key=mode.value, text=mode.label)
                for mode in PivotMode
            ],
            on_select=self._on_pivot_mode_change,
        )
        self.pivot_x_field = styled_text_field(
            label="Pivot X (0–1)",
            value=f"{alignment.pivot.x:.3f}" if alignment.pivot.x is not None else "0.5",
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.pivot_y_field = styled_text_field(
            label="Pivot Y (0–1)",
            value=f"{alignment.pivot.y:.3f}" if alignment.pivot.y is not None else "0.000",
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.custom_pivot_row = ft.Row(
            controls=[self.pivot_x_field, self.pivot_y_field], spacing=8
        )
        self.foot_contact_checkbox = self._checkbox(
            "Foot-contact alignment (lowest opaque pixel on canvas bottom)",
            value=alignment.foot_contact,
            on_change=self._on_field_changed,
        )
        self.offset_x_field = styled_text_field(
            label="Global offset X",
            value=str(alignment.offset_x),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.offset_y_field = styled_text_field(
            label="Global offset Y",
            value=str(alignment.offset_y),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.global_offset_row = ft.Row(
            controls=[self.offset_x_field, self.offset_y_field], spacing=8
        )
        self.selected_frame_label = ft.Text(
            self._selected_frame_caption(), size=12, color=COLORS.text_muted, expand=True
        )
        self.frame_offset_x_field = styled_text_field(
            label="Frame offset X",
            value="0",
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.frame_offset_y_field = styled_text_field(
            label="Frame offset Y",
            value="0",
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_field_changed,
            expand=True,
        )
        self.frame_offset_row = ft.Row(
            controls=[self.frame_offset_x_field, self.frame_offset_y_field], spacing=8
        )
        self.reset_frame_offset_button = compact_text_button(
            "Reset frame offset",
            icon=ft.Icons.UNDO,
            on_click=self._on_reset_frame_offset,
        )
        self.align_note = ft.Text(
            "Global offsets apply to every frame; per-frame offsets apply to the "
            "selected frame only. Empty frames are kept as transparent frames.",
            size=11,
            color=COLORS.text_dim,
        )
        self.align_section = ft.Column(
            controls=[
                self.pivot_dropdown,
                self.custom_pivot_row,
                self.foot_contact_checkbox,
                self.global_offset_row,
                divider(),
                ft.Row(
                    controls=[self.selected_frame_label],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.frame_offset_row,
                ft.Row(
                    controls=[self.reset_frame_offset_button],
                    alignment=ft.MainAxisAlignment.END,
                ),
                self.align_note,
            ],
            spacing=8,
            tight=True,
        )
        self._input_controls.extend(
            [
                self.pivot_dropdown,
                self.pivot_x_field,
                self.pivot_y_field,
                self.foot_contact_checkbox,
                self.offset_x_field,
                self.offset_y_field,
                self.frame_offset_x_field,
                self.frame_offset_y_field,
                self.reset_frame_offset_button,
            ]
        )

        # Preview controls.
        self.update_preview_button = secondary_button(
            "Update preview",
            icon=ft.Icons.REFRESH,
            on_click=self._on_refresh_preview_clicked,
        )
        self.guides_checkbox = self._checkbox(
            "Guides", value=True, on_change=self._on_guides_toggled
        )
        self.before_host = ft.Container(
            width=PREVIEW_SIZE,
            height=PREVIEW_SIZE,
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border),
            border_radius=8,
            alignment=ft.Alignment.CENTER,
            content=self._placeholder("Original"),
        )
        self.after_host = ft.Container(
            width=PREVIEW_SIZE,
            height=PREVIEW_SIZE,
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border),
            border_radius=8,
            alignment=ft.Alignment.CENTER,
            content=self._placeholder("Processed preview"),
        )
        self.frame_meta_label = ft.Text(
            "No preview yet.", size=11, color=COLORS.text_muted, max_lines=2
        )
        self.preview_summary = ft.Row(controls=[], spacing=6, wrap=True, run_spacing=4)
        self.preview_strip = ft.Row(
            controls=[],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.preview_note = ft.Text(
            "", size=11, color=COLORS.warning, visible=False, max_lines=2
        )
        self.preview_status = ft.Text("", size=11, color=COLORS.text_muted)

        # Form status controls.
        self.progress_bar = ft.ProgressBar(value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt)
        self.progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self.cancel_stage_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel_stage
        )
        self.progress_row = ft.Row(
            controls=[
                ft.Container(content=self.progress_bar, expand=True),
                ft.Container(content=self.progress_label, width=220),
                self.cancel_stage_button,
            ],
            spacing=10,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.error_text = form_error_text()
        self.feedback_text = ft.Text("", size=12, color=COLORS.success, visible=False)

        # Dialog action buttons.
        self.close_button = secondary_button(
            "Close", icon=ft.Icons.CLOSE, on_click=self._on_close_clicked
        )
        self.reset_button = secondary_button(
            "Reset processing",
            icon=ft.Icons.RESTART_ALT,
            on_click=self._on_reset_settings,
            tooltip="Restore default processing settings and clear manual offsets",
        )
        self.run_all_button = primary_button(
            "Run all stages",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_run_all,
        )
        self._input_controls.extend(
            [
                self.update_preview_button,
                self.guides_checkbox,
                self.run_all_button,
                self.reset_button,
            ]
        )

    def _build_dialog(self, character_name: str, animation_name: str) -> None:
        pipeline = ft.Column(
            controls=[
                card_header(
                    "Pipeline",
                    "Each stage is deterministic and can be re-run on its own; "
                    "extracted source frames are never modified.",
                ),
                ft.Row(controls=self.stage_cards, spacing=8),
            ],
            spacing=10,
            tight=True,
        )
        left_column = ft.Column(
            controls=[
                self._section(
                    "Background removal",
                    "Optional: keep transparency, key out a color, or use AI rembg.",
                    self.bg_section,
                ),
                self._section(
                    "Frame normalization",
                    "Fixed output canvas with consistent scaling across all frames.",
                    self.norm_section,
                ),
                self._section(
                    "Pivot & Alignment",
                    "Place each frame relative to its pivot or foot line.",
                    self.align_section,
                ),
            ],
            spacing=10,
            tight=True,
            width=396,
        )

        preview_card = card(
            ft.Column(
                controls=[
                    card_header(
                        "Before and after",
                        "Original vs. processed preview.",
                        trailing=ft.Row(
                            controls=[
                                self.guides_checkbox,
                                self.update_preview_button,
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    ft.Row(
                        controls=[
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        "Original (extracted)",
                                        size=11,
                                        color=COLORS.text_muted,
                                    ),
                                    self.before_host,
                                ],
                                spacing=4,
                                tight=True,
                            ),
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        "Processed result",
                                        size=11,
                                        color=COLORS.text_muted,
                                    ),
                                    self.after_host,
                                ],
                                spacing=4,
                                tight=True,
                            ),
                        ],
                        spacing=10,
                    ),
                    self.frame_meta_label,
                    self.preview_summary,
                    self.preview_note,
                    divider(),
                    ft.Text(
                        "Frames (click one to preview it)",
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                    ),
                    ft.Container(
                        height=112,
                        content=self.preview_strip,
                    ),
                    self.preview_status,
                ],
                spacing=8,
                tight=True,
            ),
            padding=14,
            width=506,
        )
        body = ft.Row(
            controls=[left_column, preview_card],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.scroll_body = ft.Column(
            controls=[
                ft.Container(height=6),
                pipeline,
                body,
            ],
            spacing=12,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        )
        footer = ft.Column(
            controls=[
                self.progress_row,
                self.error_text,
                self.feedback_text,
            ],
            spacing=6,
            tight=True,
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.TUNE,
            title="Process frames",
            subtitle=f"{character_name} / {animation_name}, {len(self._frame_ids)} extracted frames",
            width=980,
            scrollable=False,
            content=ft.Container(
                height=640,
                padding=ft.Padding.only(top=2, right=8),
                content=ft.Column(
                    controls=[
                        ft.Container(expand=True, content=self.scroll_body),
                        footer,
                    ],
                    spacing=6,
                    expand=True,
                ),
            ),
            actions=[self.reset_button, self.close_button, self.run_all_button],
        )

    def _section(self, title: str, subtitle: str, content: ft.Control) -> ft.Control:
        return card(
            ft.Column(
                controls=[
                    card_header(title, subtitle),
                    content,
                ],
                spacing=8,
                tight=True,
            ),
            padding=14,
        )

    @staticmethod
    def _placeholder(message: str) -> ft.Control:
        return ft.Container(
            padding=12,
            alignment=ft.Alignment.CENTER,
            content=ft.Text(
                message,
                size=11,
                color=COLORS.text_muted,
                text_align=ft.TextAlign.CENTER,
            ),
        )

    # --------------------------------------------------------------- form state

    def _selected_frame_caption(self) -> str:
        total = len(self._frame_ids)
        if total == 0:
            return "No frames"
        return f"Selected frame #{self._selected_index + 1} of {total}"

    def _load_form(self, config: ProcessingConfig) -> None:
        self.bg_mode_dropdown.value = config.background.mode.value
        self.bg_color_field.value = config.background.color
        self.bg_color_field.error = None
        self.color_swatch.bgcolor = config.background.color
        self.bg_tolerance_field.value = str(config.background.tolerance)
        self.bg_tolerance_field.error = None

        self._top_margin = config.normalization.top_margin
        self.width_field.value = str(config.normalization.width)
        self.height_field.value = str(config.normalization.height)
        self.scale_dropdown.value = config.normalization.scale_mode.value
        self.upscale_checkbox.value = config.normalization.allow_upscale
        self.width_field.error = None
        self.height_field.error = None

        pivot = config.alignment.pivot
        self.pivot_dropdown.value = pivot.mode.value
        if pivot.x is not None:
            self.pivot_x_field.value = f"{pivot.x:.3f}"
        if pivot.y is not None:
            self.pivot_y_field.value = f"{pivot.y:.3f}"
        self.pivot_x_field.error = None
        self.pivot_y_field.error = None
        self.foot_contact_checkbox.value = config.alignment.foot_contact
        self.offset_x_field.value = str(config.alignment.offset_x)
        self.offset_y_field.value = str(config.alignment.offset_y)
        self.offset_x_field.error = None
        self.offset_y_field.error = None
        self._frame_offsets = {
            frame_id: FrameOffset(x=offset.x, y=offset.y)
            for frame_id, offset in config.alignment.frame_offsets.items()
            if frame_id in self._frame_ids
        }
        self._load_offset_fields_for_selected()
        self._selected_frame_label_update()
        self._update_bg_visibility()
        self._update_pivot_visibility()

    def _selected_frame_label_update(self) -> None:
        self.selected_frame_label.value = self._selected_frame_caption()

    def _load_offset_fields_for_selected(self) -> None:
        offset = (
            self._frame_offsets.get(self._frame_ids[self._selected_index])
            if self._frame_ids
            else None
        )
        self.frame_offset_x_field.value = str(offset.x if offset else 0)
        self.frame_offset_y_field.value = str(offset.y if offset else 0)
        self.frame_offset_x_field.error = None
        self.frame_offset_y_field.error = None

    def _update_bg_visibility(self) -> None:
        mode = self.bg_mode_dropdown.value or BackgroundRemovalMode.NONE.value
        self.bg_color_row.visible = mode in (
            BackgroundRemovalMode.COLOR.value,
            BackgroundRemovalMode.SCREEN.value,
        )
        self.bg_tolerance_field.visible = mode == BackgroundRemovalMode.COLOR.value
        self.bg_note.visible = mode == BackgroundRemovalMode.COLOR.value
        self.rembg_note.visible = mode == BackgroundRemovalMode.REMBG.value

    def _update_pivot_visibility(self) -> None:
        mode = self.pivot_dropdown.value or PivotMode.BOTTOM_CENTER.value
        self.custom_pivot_row.visible = mode == PivotMode.CUSTOM.value

    def _sync_selected_offset(self) -> bool:
        if not self._frame_ids:
            return True
        x = self._parse_offset(self.frame_offset_x_field, "Frame offset X")
        y = self._parse_offset(self.frame_offset_y_field, "Frame offset Y")
        if x is None or y is None:
            return False
        frame_id = self._frame_ids[self._selected_index]
        if x == 0 and y == 0:
            self._frame_offsets.pop(frame_id, None)
        else:
            self._frame_offsets[frame_id] = FrameOffset(x=x, y=y)
        return True

    @staticmethod
    def _parse_offset(field: ft.TextField, label: str) -> int | None:
        raw = (field.value or "").strip()
        try:
            value = int(raw)
        except ValueError:
            field.error = "Whole number required."
            return None
        if value < -OFFSET_LIMIT or value > OFFSET_LIMIT:
            field.error = f"Enter -{OFFSET_LIMIT} to {OFFSET_LIMIT}."
            return None
        field.error = None
        return value

    def _clear_field_errors(self) -> None:
        for field in (
            self.bg_color_field,
            self.bg_tolerance_field,
            self.width_field,
            self.height_field,
            self.pivot_x_field,
            self.pivot_y_field,
            self.offset_x_field,
            self.offset_y_field,
            self.frame_offset_x_field,
            self.frame_offset_y_field,
        ):
            field.error = None

    def _parse_int(
        self,
        field: ft.TextField,
        label: str,
        minimum: int,
        maximum: int,
        errors: list[str],
    ) -> int | None:
        raw = (field.value or "").strip()
        if not raw:
            field.error = "Required"
            errors.append(f"{label}: a value is required.")
            return None
        try:
            value = int(raw)
        except ValueError:
            field.error = "Whole number required."
            errors.append(f"{label}: enter a whole number.")
            return None
        if value < minimum or value > maximum:
            field.error = f"{minimum} to {maximum}"
            errors.append(f"{label}: enter a number between {minimum} and {maximum}.")
            return None
        field.error = None
        return value

    def _parse_float(
        self,
        field: ft.TextField,
        label: str,
        minimum: float,
        maximum: float,
        errors: list[str],
    ) -> float | None:
        raw = (field.value or "").strip()
        if not raw:
            field.error = "Required"
            errors.append(f"{label}: a value is required.")
            return None
        try:
            value = float(raw)
        except ValueError:
            field.error = "Number required."
            errors.append(f"{label}: enter a number.")
            return None
        if value < minimum or value > maximum:
            field.error = f"{minimum:g} to {maximum:g}"
            errors.append(f"{label}: enter a number between {minimum:g} and {maximum:g}.")
            return None
        field.error = None
        return value

    def _read_config(self) -> ProcessingConfig | None:
        self._clear_field_errors()
        errors: list[str] = []

        bg_mode = BackgroundRemovalMode(
            self.bg_mode_dropdown.value or BackgroundRemovalMode.NONE.value
        )
        color = self.bg_color_field.value or ""
        try:
            color = normalize_hex_color(color)
            self.bg_color_field.error = None
        except ValueError as exc:
            self.bg_color_field.error = "Use #RRGGBB."
            errors.append(str(exc))
        tolerance = self._parse_int(
            self.bg_tolerance_field, "Tolerance", 0, 100, errors
        )
        width = self._parse_int(
            self.width_field, "Canvas width", MIN_FRAME_SIZE, MAX_FRAME_SIZE, errors
        )
        height = self._parse_int(
            self.height_field, "Canvas height", MIN_FRAME_SIZE, MAX_FRAME_SIZE, errors
        )
        scale_mode = ScaleMode(self.scale_dropdown.value or ScaleMode.FIT.value)

        pivot_mode = PivotMode(self.pivot_dropdown.value or PivotMode.BOTTOM_CENTER.value)
        pivot_x: float | None = None
        pivot_y: float | None = None
        if pivot_mode is PivotMode.CUSTOM:
            pivot_x = self._parse_float(
                self.pivot_x_field, "Pivot X", 0.0, 1.0, errors
            )
            pivot_y = self._parse_float(
                self.pivot_y_field, "Pivot Y", 0.0, 1.0, errors
            )
        else:
            self.pivot_x_field.error = None
            self.pivot_y_field.error = None

        offset_x = self._parse_int(
            self.offset_x_field, "Global offset X", -OFFSET_LIMIT, OFFSET_LIMIT, errors
        )
        offset_y = self._parse_int(
            self.offset_y_field, "Global offset Y", -OFFSET_LIMIT, OFFSET_LIMIT, errors
        )
        offsets_ok = self._sync_selected_offset()
        if not offsets_ok:
            errors.append("Selected frame offset must be a whole number within range.")

        if (
            errors
            or tolerance is None
            or width is None
            or height is None
            or offset_x is None
            or offset_y is None
            or (pivot_mode is PivotMode.CUSTOM and (pivot_x is None or pivot_y is None))
        ):
            self._set_error(" ".join(dict.fromkeys(errors)) or "Fix the highlighted fields.")
            return None

        try:
            config = ProcessingConfig(
                background=BackgroundRemovalConfig(
                    mode=bg_mode, color=color, tolerance=tolerance
                ),
                normalization=NormalizationConfig(
                    width=width,
                    height=height,
                    scale_mode=scale_mode,
                    allow_upscale=bool(self.upscale_checkbox.value),
                    top_margin=min(self._top_margin, max(0, height - 1)),
                ),
                alignment=AlignmentConfig(
                    pivot=PivotConfig(mode=pivot_mode, x=pivot_x, y=pivot_y),
                    foot_contact=bool(self.foot_contact_checkbox.value),
                    offset_x=offset_x,
                    offset_y=offset_y,
                    frame_offsets=dict(self._frame_offsets),
                ),
            )
        except (ValidationError, ValueError) as exc:
            message = (
                format_validation_error(exc) if isinstance(exc, ValidationError) else str(exc)
            )
            self._set_error(message)
            return None
        self._clear_error()
        return config

    # -------------------------------------------------------------- change hooks

    def _mark_stale(self) -> None:
        if self._preview is not None:
            self.preview_note.value = (
                "Settings changed. Click Update preview to see the new result."
            )
            self.preview_note.color = COLORS.warning
            self.preview_note.visible = True
        else:
            self.preview_status.value = "Settings changed. Click Update preview."

    def _on_field_changed(self, _event: object = None) -> None:
        self._mark_stale()
        self.app.page.update()

    def _on_field_dropdown_changed(self, _event: object = None) -> None:
        self._mark_stale()
        self.app.page.update()

    def _on_bg_mode_change(self, _event: object = None) -> None:
        if self.bg_mode_dropdown.value == BackgroundRemovalMode.SCREEN.value and (
            (self.bg_color_field.value or "").strip().upper() not in SCREEN_COLORS
        ):
            # A screen key needs a strong colour; start from green.
            self.bg_color_field.value = "#00FF00"
            self.bg_color_field.error = None
            self.color_swatch.bgcolor = "#00FF00"
        self._update_bg_visibility()
        self._mark_stale()
        self.app.page.update()

    def _on_pivot_mode_change(self, _event: object = None) -> None:
        if (
            self.pivot_dropdown.value == PivotMode.CUSTOM.value
            and not (self.pivot_x_field.value or "").strip()
        ):
            self.pivot_x_field.value = "0.5"
            self.pivot_y_field.value = "0.0"
        self._update_pivot_visibility()
        self._mark_stale()
        self.app.page.update()

    def _on_color_changed(self, _event: object = None) -> None:
        raw = (self.bg_color_field.value or "").strip()
        try:
            normalized = normalize_hex_color(raw)
            self.color_swatch.bgcolor = normalized
            self.bg_color_field.error = None
        except ValueError:
            self.color_swatch.bgcolor = COLORS.surface_alt
        self._on_field_changed()

    def _on_guides_toggled(self, _event: object = None) -> None:
        if self._preview is not None:
            self._render_preview()
        self.app.page.update()

    def _on_reset_frame_offset(self, _event: object = None) -> None:
        if not self._frame_ids or self._preview_busy or self._stage_busy:
            return
        frame_id = self._frame_ids[self._selected_index]
        self._frame_offsets.pop(frame_id, None)
        self.frame_offset_x_field.value = "0"
        self.frame_offset_y_field.value = "0"
        self.frame_offset_x_field.error = None
        self.frame_offset_y_field.error = None
        self._mark_stale()
        self.app.page.update()

    async def _on_sample_color(self, _event: object = None) -> None:
        if self._preview_busy or self._stage_busy:
            return
        project = self.app.current_project
        if project is None:
            return
        self._clear_error()
        try:
            bundle = await asyncio.to_thread(
                processing_service.load_source_bundle,
                project,
                self.character_id,
                self.animation_id,
            )
            frame = bundle.frames[min(self._selected_index, len(bundle.frames) - 1)]
            image = await asyncio.to_thread(load_rgba, frame.path)
            color = await asyncio.to_thread(sample_border_color, image)
        except (ProjectError, ProcessingError, ValueError) as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return
        self.bg_color_field.value = color
        self.bg_color_field.error = None
        self.color_swatch.bgcolor = color
        if self.bg_mode_dropdown.value == BackgroundRemovalMode.NONE.value:
            self.bg_mode_dropdown.value = BackgroundRemovalMode.COLOR.value
            self._update_bg_visibility()
        self._mark_stale()
        self.app.page.update()

    # --------------------------------------------------------------- previewing

    def _start_preview_refresh(self) -> None:
        if not self._dialog_open or self._stage_busy:
            return
        config = self._read_config()
        if config is None:
            self._preview = None
            self._clear_feedback()
            self.before_host.content = self._placeholder("Fix the settings\nabove")
            self.after_host.content = self._placeholder("No preview available")
            self.frame_meta_label.value = "No preview available."
            self.preview_summary.controls = []
            self.preview_note.visible = False
            self.preview_strip.controls = []
            self.preview_status.value = ""
            self._set_busy_state()
            self.app.page.update()
            return
        if self._preview_cancel is not None:
            self._preview_cancel.set()
        self._preview_token += 1
        token = self._preview_token
        cancel = threading.Event()
        self._preview_cancel = cancel
        self._preview_busy = True
        self.preview_status.value = "Updating preview…"
        self.preview_note.visible = False
        self._set_busy_state()
        self.app.page.update()
        self.app.page.run_task(self._preview_worker, config, token, cancel)

    async def _on_refresh_preview_clicked(self, _event: object = None) -> None:
        self._start_preview_refresh()

    async def _preview_worker(
        self, config: ProcessingConfig, token: int, cancel: threading.Event
    ) -> None:
        project = self.app.current_project
        preview: processing_service.ProcessingPreview | None = None
        error_message: str | None = None
        try:
            if project is None:
                raise ProjectError("The project was closed.")
            preview = await asyncio.to_thread(
                processing_service.preview_pipeline,
                project,
                self.character_id,
                self.animation_id,
                config=config,
                cancel_event=cancel,
            )
        except ProcessingCancelled:
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            error_message = str(exc)
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Processing preview failed")
            error_message = f"Unexpected preview error: {exc}"

        if not self._dialog_open or token != self._preview_token:
            return
        if error_message is not None:
            self._preview = None
            self._preview_busy = False
            self._clear_feedback()
            self._set_error(error_message)
            self.before_host.content = self._placeholder("Original unavailable")
            self.after_host.content = self._placeholder("Fix the error above\nto preview")
            self.frame_meta_label.value = "No preview available."
            self.preview_summary.controls = []
            self.preview_note.visible = False
            self.preview_strip.controls = []
            self.preview_status.value = ""
            self._set_busy_state()
            self.app.page.update()
            return

        assert preview is not None
        self._preview = preview
        self._preview_busy = False
        if self._selected_index >= len(preview.frames):
            self._selected_index = 0
            self._load_offset_fields_for_selected()
            self._selected_frame_label_update()
        self._render_preview()
        self._set_busy_state()
        self.app.page.update()

    def _render_preview(self) -> None:
        preview = self._preview
        if preview is None or not preview.frames:
            return
        index = max(0, min(self._selected_index, len(preview.frames) - 1))
        self._selected_index = index
        frame = preview.frames[index]
        guides = bool(self.guides_checkbox.value)
        spec = processing_service.alignment_spec(preview.config)
        pivot = target_point(spec)
        before_bytes = render_guided_preview(
            frame.original,
            size=PREVIEW_SIZE,
            show_guides=False,
        )
        after_bytes = render_guided_preview(
            frame.processed,
            size=PREVIEW_SIZE,
            show_guides=guides,
            pivot_pixel=pivot,
            bbox=frame.bbox,
            clipped=frame.clipped,
            empty=frame.empty,
        )
        self.before_host.content = ft.Image(
            src=before_bytes,
            width=PREVIEW_SIZE,
            height=PREVIEW_SIZE,
            fit=ft.BoxFit.CONTAIN,
            border_radius=8,
        )
        self.after_host.content = ft.Image(
            src=after_bytes,
            width=PREVIEW_SIZE,
            height=PREVIEW_SIZE,
            fit=ft.BoxFit.CONTAIN,
            border_radius=8,
        )

        flags: list[str] = []
        if frame.clipped:
            flags.append("clipped by canvas edge")
        if frame.empty:
            flags.append("empty after processing")
        flag_text = f". {', '.join(flags).capitalize()}" if flags else ""
        self.frame_meta_label.value = (
            f"Frame {index + 1} of {len(preview.frames)}, "
            f"canvas {preview.width}×{preview.height}, "
            f"shift ({frame.shift_x:+d}, {frame.shift_y:+d}){flag_text}"
        )

        summary: list[ft.Control] = [
            badge(
                f"{len(preview.frames)} frame{'s' if len(preview.frames) != 1 else ''}",
                color=COLORS.accent,
                bgcolor=COLORS.accent_soft,
            ),
            badge(
                f"Canvas {preview.width}×{preview.height}",
                color=COLORS.text_muted,
                bgcolor=COLORS.surface_alt,
            ),
            badge(
                f"Shared scale {preview.shared_scale:.3f}×",
                color=COLORS.info,
                bgcolor=COLORS.info_soft,
            ),
        ]
        if preview.clipped_count:
            summary.append(
                badge(
                    f"{preview.clipped_count} clipped",
                    color=COLORS.warning,
                    bgcolor=COLORS.warning_soft,
                )
            )
        if preview.empty_count:
            summary.append(
                badge(
                    f"{preview.empty_count} empty",
                    color=COLORS.error,
                    bgcolor=COLORS.error_soft,
                )
            )
        self.preview_summary.controls = summary

        note_parts: list[str] = []
        if preview.clipped_count:
            note_parts.append(
                f"{preview.clipped_count} frame{'s' if preview.clipped_count != 1 else ''} "
                "extend beyond the canvas after alignment."
            )
        if preview.empty_count:
            note_parts.append(
                f"{preview.empty_count} frame{'s' if preview.empty_count != 1 else ''} "
                "are empty after processing; they are kept, not discarded."
            )
        if note_parts:
            self.preview_note.value = " ".join(note_parts)
            self.preview_note.color = COLORS.warning
            self.preview_note.visible = True
        else:
            self.preview_note.value = ""
            self.preview_note.visible = False
        self.preview_status.value = ""

        tiles: list[ft.Control] = []
        for tile_index, tile_frame in enumerate(preview.frames):
            thumb = render_thumbnail(tile_frame.processed, size=STRIP_THUMB_SIZE)
            selected = tile_index == index
            flags_controls: list[ft.Control] = []
            if tile_frame.clipped:
                flags_controls.append(
                    ft.Text("clipped", size=9, color=COLORS.warning)
                )
            if tile_frame.empty:
                flags_controls.append(ft.Text("empty", size=9, color=COLORS.error))
            tiles.append(
                ft.Container(
                    width=88,
                    padding=4,
                    bgcolor=COLORS.surface_alt,
                    border=ft.Border.all(
                        1 if not selected else 2,
                        COLORS.accent if selected else COLORS.border,
                    ),
                    border_radius=8,
                    on_click=partial(self._on_select_frame, tile_index),
                    content=ft.Column(
                        controls=[
                            ft.Image(
                                src=thumb,
                                width=STRIP_THUMB_SIZE,
                                height=STRIP_THUMB_SIZE,
                                fit=ft.BoxFit.CONTAIN,
                                border_radius=4,
                            ),
                            ft.Row(
                                controls=[
                                    ft.Text(
                                        f"#{tile_index + 1}",
                                        size=10,
                                        weight=ft.FontWeight.W_600,
                                        color=COLORS.text,
                                    ),
                                    *flags_controls,
                                ],
                                spacing=4,
                                alignment=ft.MainAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=2,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        tight=True,
                    ),
                )
            )
        self.preview_strip.controls = tiles

    def _on_select_frame(self, index: int, _event: object = None) -> None:
        if self._preview is None or self._preview_busy or self._stage_busy:
            return
        if index == self._selected_index:
            return
        if not self._sync_selected_offset():
            self._set_error("Fix the selected frame offset before switching frames.")
            self.app.page.update()
            return
        self._selected_index = index
        self._load_offset_fields_for_selected()
        self._selected_frame_label_update()
        self._clear_error()
        self._render_preview()
        self.app.page.update()

    # -------------------------------------------------------------- stage runs

    def _refresh_stage_statuses(self) -> None:
        project = self.app.current_project
        if project is None:
            return
        try:
            statuses = processing_service.all_stage_statuses(
                project, self.character_id, self.animation_id
            )
        except ProjectError:
            return
        for status in statuses:
            stage_badge = self._stage_badges[status.stage]
            detail = self._stage_details[status.stage]
            if status.fresh:
                stage_badge.content.value = "Up to date"
                stage_badge.content.color = COLORS.success
                stage_badge.bgcolor = COLORS.success_soft
                stamp = (
                    status.updated_at[:19].replace("T", " ") + " UTC"
                    if status.updated_at
                    else ""
                )
                detail.value = (
                    f"{status.frame_count} frame{'s' if status.frame_count != 1 else ''}, "
                    f"{stamp}"
                )
                if status.warnings:
                    detail.value = f"{detail.value}. {status.warnings[0]}"
            else:
                stage_badge.content.value = "Needs run"
                stage_badge.content.color = COLORS.warning
                stage_badge.bgcolor = COLORS.warning_soft
                detail.value = (
                    "Output does not match the current frames/settings yet. "
                    "Click Run Stage."
                )

    async def _on_run_stage(self, stage: ProcessingStage, _event: object = None) -> None:
        await self._run_stages([stage], f"Run {stage.label.lower()}")

    async def _on_run_all(self, _event: object = None) -> None:
        await self._run_stages(list(processing_service.STAGES), "Run all processing stages")

    async def _run_stages(
        self, stages: list[ProcessingStage], job_label: str
    ) -> None:
        if self._preview_busy or self._stage_busy or not self._dialog_open:
            return
        project = self.app.current_project
        if project is None:
            self._set_error("Open or create a project first.")
            self.app.page.update()
            return
        config = self._read_config()
        if config is None:
            self.app.page.update()
            return

        try:
            character = character_service.get_character(project, self.character_id)
            animation = character_service.get_animation(character, self.animation_id)
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return
        old_config = animation.processing.model_copy(deep=True)
        job = ProcessingJob(
            label=f"{job_label} — {character.name} / {animation.name}"[:120],
            stage="full_pipeline" if len(stages) > 1 else stages[0].value,
            status=JobStatus.RUNNING,
            progress=0.0,
            character_id=self.character_id,
            animation_id=self.animation_id,
        )
        try:
            character_service.update_animation_processing(
                project,
                self.character_id,
                self.animation_id,
                background=config.background,
                normalization=config.normalization,
                alignment=config.alignment,
            )
            processing_service.register_job(project, job)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            try:
                character_service.update_animation_processing(
                    project,
                    self.character_id,
                    self.animation_id,
                    background=old_config.background,
                    normalization=old_config.normalization,
                    alignment=old_config.alignment,
                )
            except ProjectError:
                pass
            if job in project.processing_jobs:
                project.processing_jobs.remove(job)
            self._set_error(str(exc))
            self.app.page.update()
            return

        self._stage_busy = True
        self._stage_label = job_label
        self._stage_progress = 0.0
        self._stage_cancel = threading.Event()
        self.progress_row.visible = True
        self.progress_bar.value = 0
        self.progress_label.value = f"{job_label}: 0%"
        self._clear_error()
        self._clear_feedback()
        self._set_busy_state()
        self.app.page.update()

        status = JobStatus.FAILED
        error_message: str | None = None
        try:
            if len(stages) > 1:
                await asyncio.to_thread(
                    processing_service.run_all_stages,
                    project,
                    self.character_id,
                    self.animation_id,
                    progress=self._progress_from_thread,
                    cancel_event=self._stage_cancel,
                )
            else:
                await asyncio.to_thread(
                    processing_service.run_stage,
                    project,
                    self.character_id,
                    self.animation_id,
                    stages[0],
                    progress=self._progress_from_thread,
                    cancel_event=self._stage_cancel,
                )
        except ProcessingCancelled:
            status = JobStatus.CANCELLED
            error_message = "Cancelled"
        except (ProjectError, ProcessingError, ValueError) as exc:
            status = JobStatus.FAILED
            error_message = str(exc)
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Processing stage failed")
            status = JobStatus.FAILED
            error_message = f"Unexpected processing error: {exc}"
        else:
            status = JobStatus.COMPLETED

        job.status = status
        job.updated_at = utcnow()
        job.error = error_message if status is not JobStatus.COMPLETED else None
        if status is JobStatus.COMPLETED:
            job.progress = 1.0
            self._stage_progress = 1.0
        else:
            try:
                job.progress = max(0.0, min(1.0, self._stage_progress))
            except Exception:
                job.progress = 0.0
        try:
            processing_service.trim_processing_jobs(project)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            self._set_error(f"Stage finished, but could not save the project: {exc}")

        self._stage_busy = False
        self._stage_cancel = None
        self.progress_row.visible = False
        self._refresh_stage_statuses()
        self._set_busy_state()
        if status is JobStatus.COMPLETED:
            self._set_feedback(f"Finished {job_label.lower()} for '{animation.name}'.")
        elif status is JobStatus.CANCELLED:
            self._set_feedback(
                "Processing cancelled; source frames are untouched.", kind="info"
            )
        else:
            self._set_error(error_message or "Processing failed.")
            self._clear_feedback()
        self.app.page.update()
        if status is JobStatus.COMPLETED and self._dialog_open:
            self._start_preview_refresh()

    def _progress_from_thread(self, value: float) -> None:
        try:
            self.app.page.run_task(self._apply_progress, value)
        except Exception:
            logger.debug("Could not schedule progress update", exc_info=True)

    async def _apply_progress(self, value: float) -> None:
        if not self._stage_busy or not self._dialog_open:
            return
        clamped = max(0.0, min(1.0, value))
        self._stage_progress = clamped
        self.progress_bar.value = clamped
        self.progress_label.value = f"{self._stage_label}: {int(round(clamped * 100))}%"
        self.app.page.update()

    def _on_cancel_stage(self, _event: object = None) -> None:
        if self._stage_cancel is not None:
            self._stage_cancel.set()
            self.progress_label.value = f"{self._stage_label} — cancelling…"
            self.app.page.update()

    # --------------------------------------------------------------- reset/close

    def _on_reset_settings(self, _event: object = None) -> None:
        if self._preview_busy or self._stage_busy or not self._dialog_open:
            return
        project = self.app.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, self.character_id)
            animation = character_service.get_animation(character, self.animation_id)
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return
        old_config = animation.processing.model_copy(deep=True)
        defaults = character_service.default_processing_config(project, character)
        try:
            character_service.update_animation_processing(
                project,
                self.character_id,
                self.animation_id,
                background=defaults.background,
                normalization=defaults.normalization,
                alignment=defaults.alignment,
            )
            self.app.manager.save_project(project)
        except ProjectError as exc:
            try:
                character_service.update_animation_processing(
                    project,
                    self.character_id,
                    self.animation_id,
                    background=old_config.background,
                    normalization=old_config.normalization,
                    alignment=old_config.alignment,
                )
            except ProjectError:
                pass
            self._set_error(str(exc))
            self.app.page.update()
            return
        self._frame_offsets = {}
        self._load_form(defaults)
        self._refresh_stage_statuses()
        self._clear_error()
        self._set_feedback(
            "Processing settings reset to defaults; extracted frames were untouched."
        )
        self._start_preview_refresh()

    # ------------------------------------------------------------------- helpers

    def _set_busy_state(self) -> None:
        busy = self._preview_busy or self._stage_busy
        for control in self._input_controls:
            control.disabled = busy
        self.close_button.disabled = self._stage_busy
        self.cancel_stage_button.disabled = not self._stage_busy or (
            self._stage_cancel is not None and self._stage_cancel.is_set()
        )

    def _set_error(self, message: str | None) -> None:
        set_form_error(self.error_text, message)

    def _clear_error(self) -> None:
        set_form_error(self.error_text, None)

    def _set_feedback(self, message: str, *, kind: str = "success") -> None:
        color = {
            "success": COLORS.success,
            "info": COLORS.info,
            "warning": COLORS.warning,
        }.get(kind, COLORS.success)
        self.feedback_text.value = message
        self.feedback_text.color = color
        self.feedback_text.visible = bool(message)

    def _clear_feedback(self) -> None:
        self.feedback_text.value = ""
        self.feedback_text.visible = False


__all__ = ["ProcessingDialog"]
