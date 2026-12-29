"""Dialog for exporting an animation as a review video (MP4 or GIF)."""

from __future__ import annotations

import asyncio
import logging
import threading
from functools import partial
from typing import TYPE_CHECKING

import flet as ft

from ...core import character_service, video_export_service
from ...core.constants import MAX_FPS, MIN_FPS
from ...core.models import normalize_hex_color
from ...core.project_manager import ProjectError
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    form_error_text,
    primary_button,
    secondary_button,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)


class VideoExportDialog:
    """Modal options dialog that encodes and saves one animation video."""

    def __init__(
        self,
        app: "FactoryApp",
        character_id: str,
        animation_id: str,
        *,
        default_fps: int | None = None,
        background: str = "checker",
        background_color: str = "#1B2430",
        frame_size: tuple[int, int] | None = None,
    ) -> None:
        self.app = app
        self.project = app.current_project
        if self.project is None:
            raise ProjectError("Open or create a project first.")
        self.character = character_service.get_character(self.project, character_id)
        self.animation = character_service.get_animation(
            self.character, animation_id
        )
        self.character_id = self.character.id
        self.animation_id = self.animation.id
        self._busy = False
        self._closed = False
        self._cancel_event: threading.Event | None = None
        self._progress_token = 0
        self._default_fps = default_fps or self.animation.fps
        self._frame_size = frame_size
        self._default_scale = (
            video_export_service.suggest_video_scale(*frame_size)
            if frame_size is not None
            else 1
        )
        self._background = background if background in ("checker", "color") else "checker"
        try:
            self._background_color = normalize_hex_color(background_color)
        except ValueError:
            self._background_color = "#1B2430"
        self._build()

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        self.format_dropdown = styled_dropdown(
            label="Format",
            value="mp4",
            options=[
                ft.DropdownOption(key="mp4", text="MP4 video (.mp4)"),
                ft.DropdownOption(key="gif", text="Animated GIF (.gif)"),
            ],
            on_select=self._on_format_changed,
            expand=True,
        )
        self.fps_field = styled_text_field(
            label="FPS",
            value=str(self._default_fps),
            helper=f"{MIN_FPS}–{MAX_FPS}",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.repeats_field = styled_text_field(
            label="Repeat cycles",
            value=str(video_export_service.DEFAULT_REPEATS),
            helper=(
                f"{video_export_service.MIN_REPEATS}–{video_export_service.MAX_REPEATS}"
                " cycles in the file"
            ),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.scale_dropdown = styled_dropdown(
            label="Scale",
            value=str(self._default_scale),
            options=[
                ft.DropdownOption(key=str(scale), text=self._scale_label(scale))
                for scale in video_export_service.SCALE_OPTIONS
            ],
            on_select=self._on_scale_changed,
            expand=True,
        )
        self.background_dropdown = styled_dropdown(
            label="Background",
            value=self._background,
            options=[
                ft.DropdownOption(key="checker", text="Transparent checkerboard"),
                ft.DropdownOption(key="color", text="Solid colour"),
            ],
            on_select=self._on_background_changed,
            expand=True,
        )
        self.bg_color_field = styled_text_field(
            label="Background color",
            value=self._background_color,
            on_change=self._on_bg_color_changed,
            expand=True,
        )
        self.bg_swatch = ft.Container(
            width=32,
            height=44,
            bgcolor=self._background_color,
            border=ft.Border.all(1, COLORS.border_strong),
            border_radius=8,
        )
        self.bg_color_row = ft.Row(
            controls=[self.bg_color_field, self.bg_swatch],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=self._background == "color",
        )
        self._input_controls: list[ft.Control] = [
            self.format_dropdown,
            self.fps_field,
            self.background_dropdown,
            self.repeats_field,
            self.scale_dropdown,
            self.bg_color_field,
        ]
        self.error_text = form_error_text()
        self.feedback_text = ft.Text("", size=12, color=COLORS.info, visible=False)
        self.progress_bar = ft.ProgressBar(
            value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt
        )
        self.progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self.cancel_export_button = secondary_button(
            "Cancel export", icon=ft.Icons.CLOSE, on_click=self._on_cancel_export
        )
        self.progress_row = ft.Row(
            controls=[
                ft.Container(content=self.progress_bar, expand=True),
                ft.Container(content=self.progress_label, width=190),
                self.cancel_export_button,
            ],
            spacing=10,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.close_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self.export_button = primary_button(
            "Export video",
            icon=ft.Icons.MOVIE_OUTLINED,
            on_click=self._on_export,
        )
        direction = self.animation.playback_direction.label
        content = ft.Column(
            controls=[
                ft.Row(
                    controls=[self.format_dropdown, self.fps_field], spacing=10
                ),
                ft.Row(
                    controls=[self.background_dropdown, self.repeats_field],
                    spacing=10,
                ),
                ft.Row(controls=[self.scale_dropdown], spacing=10),
                self.bg_color_row,
                ft.Text(
                    f"Exports the final processed frames in the animation's saved "
                    f"direction ({direction}) and loop setting. Scaling uses whole "
                    "pixels so sprites stay sharp. Preview zoom and grid are not "
                    "included. GIF files loop forever in viewers.",
                    size=11,
                    color=COLORS.text_dim,
                ),
                self.progress_row,
                self.feedback_text,
                self.error_text,
            ],
            spacing=10,
            tight=True,
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.MOVIE_OUTLINED,
            title="Export video",
            subtitle="Save a review video of this animation's final frames.",
            width=560,
            scrollable=False,
            content=content,
            actions=[self.close_button, self.export_button],
        )

    def open(self) -> None:
        if self._closed:
            return
        self.app.page.show_dialog(self.dialog)
        self.app.page.update()

    def _scale_label(self, scale: int) -> str:
        if self._frame_size is None:
            return f"{scale}×"
        width, height = self._frame_size
        return f"{scale}×  ({width * scale}×{height * scale} px)"

    # ----------------------------------------------------------------- actions

    def _on_scale_changed(self, _event: object = None) -> None:
        self.app.page.update()

    def _on_format_changed(self, _event: object = None) -> None:
        self.app.page.update()

    def _on_background_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if self._busy or self._closed:
            return
        value = event.control.value or "checker"
        self.bg_color_row.visible = value == "color"
        self.app.page.update()

    def _on_bg_color_changed(self, _event: object = None) -> None:
        if self._busy or self._closed:
            return
        try:
            normalized = normalize_hex_color(self.bg_color_field.value or "")
        except ValueError:
            return
        self.bg_color_field.error = None
        self.bg_swatch.bgcolor = normalized
        self.app.page.update()

    def _on_cancel(self, _event: object = None) -> None:
        if self._busy or self._closed:
            return
        self._close()

    def _on_cancel_export(self, _event: object = None) -> None:
        if self._cancel_event is not None and not self._cancel_event.is_set():
            self._cancel_event.set()
            self.progress_label.value = "Cancelling…"
            self.cancel_export_button.disabled = True
            self.app.page.update()

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._busy = False
        self._progress_token += 1
        self._cancel_event = None
        self.app.page.pop_dialog()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in self._input_controls:
            control.disabled = busy
        self.close_button.disabled = busy
        self.export_button.disabled = busy
        self.progress_row.visible = busy
        self.cancel_export_button.disabled = False

    def _finish(self, *, error: str | None, feedback: str = "") -> None:
        if self._closed:
            return
        self._cancel_event = None
        self._progress_token += 1
        self._set_busy(False)
        set_form_error(self.error_text, error)
        self.feedback_text.value = feedback
        self.feedback_text.visible = bool(feedback)
        self.app.page.update()

    async def _on_export(self, _event: object = None) -> None:
        if self._busy or self._closed:
            return
        set_form_error(self.error_text, None)
        self.feedback_text.visible = False
        self.fps_field.error = None
        self.repeats_field.error = None
        self.bg_color_field.error = None

        errors: list[str] = []
        fps = 0
        raw_fps = (self.fps_field.value or "").strip()
        try:
            fps = int(raw_fps)
        except ValueError:
            self.fps_field.error = "Whole number required."
            errors.append("FPS: enter a whole number.")
        else:
            if not (MIN_FPS <= fps <= MAX_FPS):
                self.fps_field.error = f"{MIN_FPS}–{MAX_FPS}"
                errors.append(f"FPS: enter {MIN_FPS}–{MAX_FPS}.")

        repeats = 0
        raw_repeats = (self.repeats_field.value or "").strip()
        try:
            repeats = int(raw_repeats)
        except ValueError:
            self.repeats_field.error = "Whole number required."
            errors.append("Repeat cycles: enter a whole number.")
        else:
            if not (
                video_export_service.MIN_REPEATS
                <= repeats
                <= video_export_service.MAX_REPEATS
            ):
                self.repeats_field.error = (
                    f"{video_export_service.MIN_REPEATS}–"
                    f"{video_export_service.MAX_REPEATS}"
                )
                errors.append(
                    f"Repeat cycles: enter {video_export_service.MIN_REPEATS}–"
                    f"{video_export_service.MAX_REPEATS}."
                )

        background = self.background_dropdown.value or "checker"
        raw_color = (self.bg_color_field.value or "").strip()
        color = self._background_color
        if background == "color":
            try:
                color = normalize_hex_color(raw_color)
            except ValueError:
                self.bg_color_field.error = "Use #RRGGBB."
                errors.append("Background color: use a hex value such as #1B2430.")
        if errors:
            set_form_error(self.error_text, " ".join(errors))
            self.app.page.update()
            return

        fmt = self.format_dropdown.value or "mp4"
        try:
            scale = int(self.scale_dropdown.value or self._default_scale)
        except ValueError:
            scale = self._default_scale
        try:
            options = video_export_service.validate_options(
                video_export_service.VideoExportOptions(
                    format=fmt,
                    fps=fps,
                    background=background,
                    background_color=color,
                    repeats=repeats,
                    scale=scale,
                )
            )
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        default_name = video_export_service.suggest_video_filename(
            self.character.name, self.animation.name, options.format
        )
        if self.app.saves_need_bytes:
            await self._export_as_download(options, default_name)
            return
        path = await self.app.pick_save_file(
            dialog_title="Export animation video",
            file_name=default_name,
            allowed_extensions=[options.format],
            initial=(
                str(self.project.directory)
                if self.project.directory is not None
                else None
            ),
            on_error=self._show_picker_error,
        )
        if self._closed or not path:
            return

        self._progress_token += 1
        token = self._progress_token
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self.progress_bar.value = 0
        self.progress_label.value = "Preparing final frames… 0%"
        self._set_busy(True)
        self.app.page.update()
        try:
            saved = await asyncio.to_thread(
                video_export_service.export_video,
                self.project,
                self.character_id,
                self.animation_id,
                path,
                options=options,
                progress=partial(self._progress_from_thread, token),
                cancel_event=cancel_event,
            )
        except ProcessingCancelled:
            self._finish(error=None, feedback="Video export cancelled; no file was written.")
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            self._finish(error=str(exc))
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Video export failed unexpectedly")
            self._finish(error=f"Unexpected video export error: {exc}")
            return
        if self._closed:
            return
        self._close()
        self.app.show_snack(f"Animation video exported to {saved}", kind="success")

    def _show_picker_error(self, message: str) -> None:
        if self._closed:
            return
        set_form_error(self.error_text, message)
        self.app.page.update()

    async def _export_as_download(
        self, options: video_export_service.VideoExportOptions, file_name: str
    ) -> None:
        """Web/mobile path: encode first, then hand the bytes to the picker.

        These clients cannot write to a local path, so the video is built in
        memory and the browser saves it as a download.
        """
        self._progress_token += 1
        token = self._progress_token
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self.progress_bar.value = 0
        self.progress_label.value = "Preparing final frames… 0%"
        self._set_busy(True)
        self.app.page.update()
        try:
            result = await asyncio.to_thread(
                video_export_service.build_video,
                self.project,
                self.character_id,
                self.animation_id,
                options=options,
                progress=partial(self._progress_from_thread, token),
                cancel_event=cancel_event,
            )
        except ProcessingCancelled:
            self._finish(error=None, feedback="Video export cancelled; no file was written.")
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            self._finish(error=str(exc))
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Video export failed unexpectedly")
            self._finish(error=f"Unexpected video export error: {exc}")
            return
        if self._closed:
            return
        failed: list[str] = []
        await self.app.pick_save_file(
            dialog_title="Export animation video",
            file_name=file_name,
            allowed_extensions=[options.format],
            src_bytes=result.data,
            on_error=failed.append,
        )
        if self._closed:
            return
        if failed:
            self._finish(error=failed[0])
            return
        self._close()
        self.app.show_snack(
            f"Animation video ready: {file_name} "
            f"({result.width * result.scale}×{result.height * result.scale}, "
            f"{result.frame_count} frames)",
            kind="success",
        )

    # --------------------------------------------------------------- progress

    def _progress_from_thread(self, token: int, value: float) -> None:
        if self._closed or token != self._progress_token:
            return
        try:
            self.app.page.run_task(self._apply_progress, token, value)
        except Exception:  # pragma: no cover - scheduling boundary
            pass

    async def _apply_progress(self, token: int, value: float) -> None:
        if self._closed or not self._busy or token != self._progress_token:
            return
        if self._cancel_event is not None and self._cancel_event.is_set():
            # Keep "Cancelling…" visible; late progress must not overwrite it.
            return
        clamped = max(0.0, min(1.0, value))
        self.progress_bar.value = clamped
        self.progress_label.value = f"Exporting video… {int(round(clamped * 100))}%"
        self.app.page.update()


__all__ = ["VideoExportDialog"]
