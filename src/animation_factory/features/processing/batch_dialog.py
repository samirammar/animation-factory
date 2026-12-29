"""Batch processing dialog for running the pipeline across several animations."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any

import flet as ft

from ...core import character_service, processing_service
from ...core.models import (
    Animation,
    BackgroundRemovalMode,
    Character,
    JobStatus,
    ProcessingJob,
    Project,
    ScaleMode,
    utcnow,
)
from ...core.project_manager import ProjectError
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    badge,
    card_header,
    compact_text_button,
    form_error_text,
    primary_button,
    secondary_button,
    set_form_error,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)


class BatchProcessDialog:
    """Select animations, run all processing stages off-thread, and show a summary."""

    def __init__(self, app: "FactoryApp", character_id: str) -> None:
        self.app = app
        self.character_id = character_id
        project = self._require_project()
        character = character_service.get_character(project, character_id)
        self._character_name = character.name
        self._animations: list[Animation] = [
            animation for animation in character.animations if animation.frames
        ]
        if not self._animations:
            raise ProjectError(
                "No animations in this character have extracted frames to process."
            )
        self._checks: dict[str, ft.Checkbox] = {}
        self._busy = False
        self._dialog_open = True
        self._cancel_event: threading.Event | None = None
        self._run_total = 0
        self._input_controls: list[Any] = []
        self._build_controls(project, character)
        self.dialog = dialog_shell(
            icon=ft.Icons.TUNE,
            title="Batch process",
            subtitle=f"{character.name}, {len(self._animations)} animations with extracted frames",
            width=760,
            scrollable=False,
            content=self._build_content(),
            actions=[self.close_button, self.process_button],
        )
        self._update_process_button()

    def _require_project(self) -> Project:
        project = self.app.current_project
        if project is None:
            raise ProjectError("Open or create a project first.")
        return project

    # ---------------------------------------------------------------- UI build

    @staticmethod
    def _profile_summary(animation: Animation) -> str:
        background = animation.processing.background
        if background.mode is BackgroundRemovalMode.NONE:
            bg_text = "background kept"
        elif background.mode is BackgroundRemovalMode.COLOR:
            bg_text = f"color {background.color} (tol {background.tolerance})"
        elif background.mode is BackgroundRemovalMode.SCREEN:
            bg_text = f"screen {background.color}"
        else:
            bg_text = "AI rembg"
        normalization = animation.processing.normalization
        scale_text = {
            ScaleMode.FIT: "fit",
            ScaleMode.MATCH: "match size, fit",
            ScaleMode.NONE: "canvas only",
        }[normalization.scale_mode]
        if normalization.allow_upscale and normalization.scale_mode is not ScaleMode.NONE:
            scale_text += " + upscale"
        alignment = animation.processing.alignment
        pivot_text = alignment.pivot.mode.label.lower()
        if alignment.foot_contact:
            pivot_text += " + foot-contact"
        return (
            f"{len(animation.frames)} frame{'s' if len(animation.frames) != 1 else ''}, "
            f"{bg_text}, {normalization.width}×{normalization.height} {scale_text}, "
            f"pivot {pivot_text}"
        )

    def _build_controls(self, project: Project, character: Character) -> None:
        rows: list[ft.Control] = []
        for index, animation in enumerate(character.animations):
            if not animation.frames:
                continue
            checkbox = ft.Checkbox(
                value=True,
                active_color=COLORS.accent,
                on_change=self._on_selection_changed,
                width=28,
            )
            self._checks[animation.id] = checkbox
            self._input_controls.append(checkbox)
            rows.append(
                ft.Container(
                    padding=10,
                    bgcolor=COLORS.surface_alt,
                    border=ft.Border.all(1, COLORS.border),
                    border_radius=10,
                    content=ft.Row(
                        controls=[
                            checkbox,
                            ft.Column(
                                controls=[
                                    ft.Row(
                                        controls=[
                                            ft.Text(
                                                animation.name,
                                                size=13,
                                                weight=ft.FontWeight.W_600,
                                                color=COLORS.text,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            badge(
                                                f"{len(animation.frames)} frames",
                                                color=COLORS.success,
                                                bgcolor=COLORS.success_soft,
                                            ),
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(
                                        self._profile_summary(animation),
                                        size=11,
                                        color=COLORS.text_muted,
                                        max_lines=2,
                                    ),
                                ],
                                spacing=3,
                                tight=True,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                )
            )
        self._rows = rows

        self.select_all_button = compact_text_button(
            "Select all", on_click=self._on_select_all
        )
        self.clear_button = compact_text_button(
            "Clear", on_click=self._on_clear_selection, color=COLORS.text_muted
        )
        self.count_label = ft.Text("", size=12, color=COLORS.text_muted, expand=True)
        self._input_controls.extend([self.select_all_button, self.clear_button])

        self.progress_bar = ft.ProgressBar(
            value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt
        )
        self.progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self.cancel_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self.progress_row = ft.Row(
            controls=[
                ft.Container(content=self.progress_bar, expand=True),
                ft.Container(content=self.progress_label, width=230),
                self.cancel_button,
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False,
        )
        self.error_text = form_error_text()
        self.feedback_text = ft.Text("", size=12, color=COLORS.success, visible=False)
        self.results_text = ft.Text(
            "", size=11, color=COLORS.text_muted, visible=False, selectable=True
        )

        self.close_button = secondary_button(
            "Close", icon=ft.Icons.CLOSE, on_click=self._on_close_clicked
        )
        self.process_button = primary_button(
            "Process selected",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_process,
        )

    def _build_content(self) -> ft.Control:
        list_card = ft.Container(
            height=290,
            padding=ft.Padding.only(right=6),
            content=ft.Column(
                controls=self._rows,
                spacing=8,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
            ),
        )
        footer = ft.Column(
            controls=[
                self.progress_row,
                self.error_text,
                self.feedback_text,
                self.results_text,
            ],
            spacing=6,
            tight=True,
        )
        return ft.Container(
            height=500,
            padding=ft.Padding.only(top=2, right=6),
            content=ft.Column(
                controls=[
                    card_header(
                        "Animations",
                        "Each animation runs with its saved processing profile. "
                        "Extracted source frames are never modified.",
                    ),
                    ft.Row(
                        controls=[self.select_all_button, self.clear_button, self.count_label],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    list_card,
                    footer,
                ],
                spacing=10,
                tight=True,
                expand=True,
            ),
        )

    # ----------------------------------------------------------------- events

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)
        self.app.page.update()

    def close(self) -> None:
        if self._busy:
            return
        self._dialog_open = False
        self.app.page.pop_dialog()
        self.app.refresh()

    def _selected_ids(self) -> list[str]:
        return [
            animation.id
            for animation in self._animations
            if self._checks[animation.id].value
        ]

    def _update_process_button(self) -> None:
        selected = len(self._selected_ids())
        total = len(self._animations)
        self.count_label.value = f"{selected} of {total} selected"
        self.process_button.content = (
            f"Process {selected} Animation{'s' if selected != 1 else ''}"
        )
        self.process_button.disabled = self._busy or selected == 0

    def _on_selection_changed(self, _event: object = None) -> None:
        if self._busy:
            return
        self._clear_feedback()
        self._update_process_button()
        self.app.page.update()

    def _set_all(self, value: bool) -> None:
        if self._busy:
            return
        for checkbox in self._checks.values():
            checkbox.value = value
        self._on_selection_changed()

    def _on_select_all(self, _event: object = None) -> None:
        self._set_all(True)

    def _on_clear_selection(self, _event: object = None) -> None:
        self._set_all(False)

    def _on_close_clicked(self, _event: object = None) -> None:
        self.close()

    async def _on_process(self, _event: object = None) -> None:
        if self._busy:
            return
        selected_ids = self._selected_ids()
        if not selected_ids:
            self._set_error("Select at least one animation to process.")
            self.app.page.update()
            return
        project = self.app.current_project
        if project is None:
            self._set_error("The project was closed.")
            self.app.page.update()
            return
        try:
            character = character_service.get_character(project, self.character_id)
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return

        # Re-read profiles from the current project so the row summaries match.
        targets = [(self.character_id, animation_id) for animation_id in selected_ids]
        job = ProcessingJob(
            label=f"Batch process — {character.name}"[:120],
            stage="batch",
            status=JobStatus.RUNNING,
            progress=0.0,
            character_id=character.id,
        )
        processing_service.register_job(project, job)
        try:
            self.app.manager.save_project(project)
        except ProjectError as exc:
            if job in project.processing_jobs:
                project.processing_jobs.remove(job)
            self._set_error(str(exc))
            self.app.page.update()
            return

        self._busy = True
        self._run_total = len(targets)
        self._cancel_event = threading.Event()
        self.progress_row.visible = True
        self.progress_bar.value = 0
        self.progress_label.value = f"Processing 0/{self._run_total} animations"
        self._clear_error()
        self._clear_feedback()
        self.results_text.visible = False
        self._set_busy_state()
        self.app.page.update()

        status = JobStatus.FAILED
        error_message: str | None = None
        result: processing_service.BatchResult | None = None
        try:
            result = await asyncio.to_thread(
                processing_service.run_batch_stages,
                project,
                targets,
                progress=self._progress_from_thread,
                cancel_event=self._cancel_event,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Batch processing failed")
            error_message = f"Unexpected batch error: {exc}"
        else:
            if result.cancelled:
                status = JobStatus.CANCELLED
            elif result.failures:
                status = JobStatus.FAILED
                error_message = "; ".join(
                    f"{failure.animation_name}: {failure.error}"
                    for failure in result.failures
                )
            else:
                status = JobStatus.COMPLETED

        job.status = status
        job.updated_at = utcnow()
        job.error = error_message
        if status is JobStatus.COMPLETED:
            job.progress = 1.0
        elif result is not None and result.total:
            job.progress = min(1.0, (result.succeeded_count + result.failed_count) / result.total)
        try:
            processing_service.trim_processing_jobs(project)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            self._set_error(f"Batch finished, but could not save the project: {exc}")

        self._busy = False
        self._cancel_event = None
        self.progress_row.visible = False
        self._set_busy_state()
        self._show_result(result, status, error_message)
        self.app.page.update()

    def _show_result(
        self,
        result: processing_service.BatchResult | None,
        status: JobStatus,
        error_message: str | None,
    ) -> None:
        if result is None:
            self._set_error(error_message or "Batch processing failed.")
            self._clear_feedback()
            return
        lines: list[str] = []
        if result.succeeded_count:
            lines.append(
                f"Succeeded: {result.succeeded_count} of {result.total} animation"
                f"{'s' if result.total != 1 else ''}."
            )
        for failure in result.failures:
            lines.append(f"{failure.animation_name} failed: {failure.error}")
        if result.cancelled:
            processed = result.succeeded_count + result.failed_count
            lines.append(
                f"Cancelled after {processed} of {result.total} animation"
                f"{'s' if result.total != 1 else ''}; completed outputs were kept."
            )
        if lines:
            self.results_text.value = "\n".join(lines)
            self.results_text.color = COLORS.error if result.failures else COLORS.text_muted
            self.results_text.visible = True

        if status is JobStatus.COMPLETED:
            self._clear_error()
            self._set_feedback(
                f"Finished processing {result.succeeded_count} animation"
                f"{'s' if result.succeeded_count != 1 else ''}."
            )
        elif status is JobStatus.CANCELLED:
            self._clear_error()
            self._set_feedback("Batch processing cancelled.", kind="warning")
        else:
            self._clear_feedback()
            self._set_error(
                error_message or "Some animations could not be processed."
            )

    # ----------------------------------------------------------------- worker

    def _progress_from_thread(self, value: float) -> None:
        try:
            self.app.page.run_task(self._apply_progress, value)
        except Exception:
            logger.debug("Could not schedule batch progress update", exc_info=True)

    async def _apply_progress(self, value: float) -> None:
        if not self._busy or not self._dialog_open:
            return
        clamped = max(0.0, min(1.0, value))
        self.progress_bar.value = clamped
        completed = int(clamped * self._run_total)
        current = min(self._run_total, completed + (1 if clamped < 1.0 else 0))
        self.progress_label.value = (
            f"Processing {current}/{self._run_total} animations — "
            f"{int(round(clamped * 100))}%"
        )
        self.app.page.update()

    def _on_cancel(self, _event: object = None) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.progress_label.value = "Cancelling after the current frame…"
            self.cancel_button.disabled = True
            self.app.page.update()

    # ---------------------------------------------------------------- helpers

    def _set_busy_state(self) -> None:
        for control in self._input_controls:
            control.disabled = self._busy
        self.close_button.disabled = self._busy
        self.cancel_button.disabled = not self._busy or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )
        self._update_process_button()

    def _set_error(self, message: str | None) -> None:
        set_form_error(self.error_text, message)

    def _clear_error(self) -> None:
        set_form_error(self.error_text, None)

    def _set_feedback(self, message: str, *, kind: str = "success") -> None:
        self.feedback_text.value = message
        self.feedback_text.color = COLORS.warning if kind == "warning" else COLORS.success
        self.feedback_text.visible = bool(message)

    def _clear_feedback(self) -> None:
        self.feedback_text.value = ""
        self.feedback_text.visible = False


__all__ = ["BatchProcessDialog"]
