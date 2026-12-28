"""Quality Control section: run checks, review potential issues, approve manually."""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

import flet as ft

from ...core import quality_service
from ...core.models import (
    Animation,
    Character,
    QualityIssue,
    QualityReport,
    QualitySeverity,
)
from ...core.project_manager import ProjectError
from ...core.quality_service import QualityState
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...processing.quality import check_explanation, check_label
from ...ui.components.primitives import (
    badge,
    card,
    card_header,
    compact_text_button,
    empty_state,
    form_error_text,
    icon_chip,
    page_header,
    primary_button,
    secondary_button,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.theme import COLORS
from ...utils.files import slugify
from .dialog import QualityThresholdsDialog

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

_SEVERITY_ORDER = {
    QualitySeverity.ERROR: 0,
    QualitySeverity.WARNING: 1,
    QualitySeverity.INFO: 2,
}
_SEVERITY_STYLE: dict[QualitySeverity, tuple[ft.IconData, str, str]] = {
    QualitySeverity.ERROR: (ft.Icons.ERROR_OUTLINE, COLORS.error, COLORS.error_soft),
    QualitySeverity.WARNING: (ft.Icons.WARNING_AMBER, COLORS.warning, COLORS.warning_soft),
    QualitySeverity.INFO: (ft.Icons.INFO_OUTLINE, COLORS.info, COLORS.info_soft),
}
_STATE_STYLE: dict[QualityState, tuple[str, str]] = {
    QualityState.UNREVIEWED: (COLORS.text_muted, COLORS.surface_alt),
    QualityState.STALE: (COLORS.warning, COLORS.warning_soft),
    QualityState.ERRORS: (COLORS.error, COLORS.error_soft),
    QualityState.APPROVED: (COLORS.success, COLORS.success_soft),
    QualityState.WARNINGS: (COLORS.warning, COLORS.warning_soft),
    QualityState.CLEAN: (COLORS.info, COLORS.info_soft),
}


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return ""
    local = value.astimezone() if value.tzinfo is not None else value
    return local.strftime("%Y-%m-%d %H:%M")


def _format_metric(value: float | int | str | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if abs(value) >= 100:
            return f"{value:.1f}"
        if abs(value) >= 1:
            return f"{value:.2f}".rstrip("0").rstrip(".")
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


class QualityControlView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.character: Character | None = None
        self.animation: Animation | None = None
        self._disposed = False
        self._busy = False
        self._run_token = 0
        self._cancel_event: threading.Event | None = None
        self._base_controls: list[Any] = []
        self._approval_controls: list[Any] = []
        self._approval_base_disabled = False
        self._approval_checkbox: ft.Checkbox | None = None
        self._approval_note: ft.TextField | None = None
        self._approval_button: ft.Control | None = None

        self._banner_host = ft.Container(visible=False)
        self._content_host = ft.Container()
        self._error_text = form_error_text()
        self._feedback_text = ft.Text("", size=12, color=COLORS.info, visible=False)
        self._progress_bar = ft.ProgressBar(
            value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt
        )
        self._progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self._cancel_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self._progress_row = ft.Row(
            controls=[
                ft.Container(content=self._progress_bar, expand=True),
                ft.Container(content=self._progress_label, width=230),
                self._cancel_button,
            ],
            spacing=10,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    # ------------------------------------------------------------------ helpers

    def _state_style(
        self, project: Any, character_id: str, animation_id: str
    ) -> tuple[QualityState, str, str]:
        state = quality_service.animation_quality_state(
            project, character_id, animation_id
        )
        color, bgcolor = _STATE_STYLE[state]
        return state, color, bgcolor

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
        project = self.project
        characters = project.characters if project is not None else []
        self.char_dropdown = styled_dropdown(
            label="Character",
            value=character.id,
            options=[
                ft.DropdownOption(key=item.id, text=item.name) for item in characters
            ],
            on_select=self._on_character_select,
            expand=True,
        )
        self.anim_dropdown = styled_dropdown(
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
        meta: list[ft.Control] = []
        if animation is not None and project is not None:
            state, color, bgcolor = self._state_style(
                project, character.id, animation.id
            )
            thresholds = project.quality_thresholds
            meta = [
                badge(state.label, color=color, bgcolor=bgcolor),
                badge(
                    f"Opaque ≥ {thresholds.min_opaque_ratio:.1%} · drift ≤ {thresholds.position_drift_px:g}px",
                    color=COLORS.text_muted,
                    bgcolor=COLORS.surface_alt,
                ),
            ]
            if animation.quality_report is not None:
                report = animation.quality_report
                meta.append(
                    badge(
                        f"Report: {report.error_count}E / {report.warning_count}W",
                        color=COLORS.text_muted,
                        bgcolor=COLORS.surface_alt,
                    )
                )
        return card(
            ft.Column(
                controls=[
                    ft.Row(controls=[self.char_dropdown, self.anim_dropdown], spacing=10),
                    ft.Row(controls=meta, spacing=6) if meta else ft.Container(height=0),
                ],
                spacing=10,
                tight=True,
            ),
            padding=14,
        )

    # ------------------------------------------------------------------- build

    def build(self) -> ft.Control:
        project = self.project
        subtitle = (
            "Automated checks flag potential issues for manual review. They identify "
            "possible problems only and do not guarantee animation quality."
        )
        if project is None:
            return ft.Column(
                controls=[
                    page_header("Quality Control", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.FACT_CHECK_OUTLINED,
                            title="No project open",
                            message="Create or open a project to run quality checks.",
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
                    page_header("Quality Control", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.GROUPS_OUTLINED,
                            title="No characters yet",
                            message="Create a character and import frames before running quality checks.",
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
        self._base_controls = []
        self._approval_controls = []
        selectors = self._build_selectors(character, animation)
        if animation is None:
            return ft.Column(
                controls=[
                    page_header("Quality Control", subtitle),
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.ANIMATION_OUTLINED,
                            title="No animations yet",
                            message="Create an animation and import frames to run quality checks.",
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

        report = animation.quality_report
        current = (
            quality_service.report_is_current(project, character.id, animation.id)
            if report is not None
            else False
        )
        self.run_button = primary_button(
            "Re-run Checks" if report is not None else "Run Checks",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_run_checks,
        )
        self.thresholds_button = secondary_button(
            "Thresholds",
            icon=ft.Icons.TUNE,
            on_click=self._on_edit_thresholds,
            tooltip="Edit project-level quality check thresholds",
        )
        header_actions: list[ft.Control] = []
        self.export_button: ft.Control | None = None
        if report is not None:
            self.export_button = secondary_button(
                "Export Report",
                icon=ft.Icons.DOWNLOAD_OUTLINED,
                on_click=self._on_export_report,
                tooltip="Save this quality report as a Markdown file",
            )
            header_actions.append(self.export_button)
        header_actions.extend([self.thresholds_button, self.run_button])
        header = page_header(
            "Quality Control",
            subtitle,
            actions=header_actions,
        )
        self._base_controls = [
            self.char_dropdown,
            self.anim_dropdown,
            *([self.export_button] if self.export_button is not None else []),
            self.thresholds_button,
            self.run_button,
        ]

        if report is not None and not current:
            self._banner_host.content = card(
                ft.Row(
                    controls=[
                        icon_chip(
                            ft.Icons.WARNING_AMBER,
                            color=COLORS.warning,
                            bgcolor=COLORS.warning_soft,
                            size=36,
                        ),
                        ft.Column(
                            controls=[
                                ft.Text(
                                    "Quality report is out of date",
                                    size=13,
                                    weight=ft.FontWeight.W_600,
                                    color=COLORS.text,
                                ),
                                ft.Text(
                                    "Frames, processing settings, or quality thresholds changed "
                                    "since this report was generated. Re-run checks to refresh it "
                                    "before approving.",
                                    size=12,
                                    color=COLORS.text_muted,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                            expand=True,
                        ),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=14,
                bgcolor=COLORS.warning_soft,
            )
            self._banner_host.visible = True
        else:
            self._banner_host.visible = False
            self._banner_host.content = None

        if report is None:
            self._content_host.content = self._build_empty_report(character, animation)
        else:
            self._content_host.content = self._build_report_content(
                character, animation, report, current
            )

        self._set_busy_controls()
        return ft.Column(
            controls=[
                header,
                selectors,
                self._banner_host,
                self._progress_row,
                self._error_text,
                self._feedback_text,
                self._content_host,
            ],
            spacing=14,
            tight=True,
        )

    def _go_characters(self, _event: object = None) -> None:
        self.app.navigate("characters")

    def _on_character_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_character_id:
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

    # -------------------------------------------------------------- report UI

    def _build_empty_report(
        self, character: Character, animation: Animation
    ) -> ft.Control:
        self._empty_run_button = primary_button(
            "Run Quality Checks",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_run_checks,
        )
        self._base_controls.append(self._empty_run_button)
        if not animation.frames:
            return card(
                empty_state(
                    icon=ft.Icons.VIEW_MODULE_OUTLINED,
                    title="No frames in this animation",
                    message=(
                        f"'{animation.name}' has no frames. Run checks to report missing "
                        "frames, or import frames first."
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
                        self._empty_run_button,
                    ],
                ),
                padding=24,
            )
        return card(
            ft.Column(
                controls=[
                    empty_state(
                        icon=ft.Icons.FACT_CHECK_OUTLINED,
                        title="No quality report yet",
                        message=(
                            "Run quality checks to scan the final processed frames for "
                            "potential problems. Results are guidance for manual review, "
                            "not a guarantee."
                        ),
                        actions=[self._empty_run_button],
                        compact=True,
                    ),
                    ft.Row(
                        controls=[
                            ft.Text(
                                "Checks include: missing files, empty frames, duplicates, "
                                "dimensions, edge/interior transparency, position drift, "
                                "scale and bounding-box changes, and animation discontinuities.",
                                size=11,
                                color=COLORS.text_dim,
                            )
                        ],
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                spacing=2,
                tight=True,
            ),
            padding=20,
        )

    def _build_report_content(
        self,
        character: Character,
        animation: Animation,
        report: QualityReport,
        current: bool,
    ) -> ft.Control:
        state, state_color, state_bg = self._state_style(
            self.project, character.id, animation.id
        )
        counts = [
            badge(
                f"{report.error_count} error{'s' if report.error_count != 1 else ''}",
                color=COLORS.error if report.error_count else COLORS.text_muted,
                bgcolor=COLORS.error_soft if report.error_count else COLORS.surface_alt,
            ),
            badge(
                f"{report.warning_count} warning{'s' if report.warning_count != 1 else ''}",
                color=COLORS.warning if report.warning_count else COLORS.text_muted,
                bgcolor=COLORS.warning_soft if report.warning_count else COLORS.surface_alt,
            ),
            badge(
                f"{report.info_count} info",
                color=COLORS.info if report.info_count else COLORS.text_muted,
                bgcolor=COLORS.info_soft if report.info_count else COLORS.surface_alt,
            ),
            badge(
                f"{report.frame_count} frame{'s' if report.frame_count != 1 else ''}",
                color=COLORS.text_muted,
                bgcolor=COLORS.surface_alt,
            ),
        ]
        summary_lines: list[ft.Control] = [
            ft.Row(
                controls=[
                    badge(state.label, color=state_color, bgcolor=state_bg),
                    *counts,
                ],
                spacing=6,
            ),
            ft.Text(
                f"Generated {_format_timestamp(report.generated_at)}"
                + (" · showing previous results (outdated)" if not current else ""),
                size=11,
                color=COLORS.text_muted,
            ),
        ]
        if report.approved and current:
            approval_text = (
                f"Manually approved {_format_timestamp(report.approved_at)}"
            )
            if report.approval_note:
                approval_text += f" · Note: {report.approval_note}"
            summary_lines.append(
                ft.Text(approval_text, size=12, color=COLORS.success)
            )
        elif report.approved and not current:
            summary_lines.append(
                ft.Text(
                    "Approval is out of date because the animation changed; re-run checks and review again.",
                    size=12,
                    color=COLORS.warning,
                )
            )
        if report.has_errors:
            summary_lines.append(
                ft.Text(
                    "Error-level issues are present and must be resolved before manual approval.",
                    size=12,
                    color=COLORS.error,
                )
            )
        summary_lines.append(
            ft.Text(
                "Results identify potential issues for manual review only — they are not a "
                "guarantee that the animation is correct or incorrect.",
                size=11,
                color=COLORS.text_dim,
            )
        )

        controls: list[ft.Control] = [
            card(
                ft.Column(controls=summary_lines, spacing=8, tight=True),
                padding=16,
            )
        ]

        issues = sorted(
            report.issues,
            key=lambda issue: (
                _SEVERITY_ORDER[issue.severity],
                issue.frame_index if issue.frame_index is not None else -1,
                issue.check,
            ),
        )
        if issues:
            controls.append(
                card_header(
                    f"Potential Issues ({len(issues)})",
                    "Review each item in context; warnings may be intentional animation choices.",
                )
            )
            for issue in issues:
                controls.append(self._build_issue_card(issue))
        else:
            controls.append(
                card(
                    ft.Row(
                        controls=[
                            icon_chip(
                                ft.Icons.CHECK_CIRCLE_OUTLINE,
                                color=COLORS.success,
                                bgcolor=COLORS.success_soft,
                                size=38,
                            ),
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        "No potential issues detected",
                                        size=14,
                                        weight=ft.FontWeight.W_600,
                                        color=COLORS.text,
                                    ),
                                    ft.Text(
                                        "The current automated checks did not flag missing, empty, "
                                        "duplicate, misaligned, scaled, or discontinuous frames. "
                                        "This is guidance, not a guarantee — review the animation "
                                        "manually before approval.",
                                        size=12,
                                        color=COLORS.text_muted,
                                    ),
                                ],
                                spacing=3,
                                tight=True,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=16,
                )
            )

        controls.append(self._build_approval_card(report, current))
        return ft.Column(controls=controls, spacing=12, tight=True)

    def _build_issue_card(self, issue: QualityIssue) -> ft.Control:
        icon, color, soft = _SEVERITY_STYLE[issue.severity]
        header_controls: list[ft.Control] = [
            badge(issue.severity.label, color=color, bgcolor=soft),
            badge(
                check_label(issue.check),
                color=COLORS.text,
                bgcolor=COLORS.surface,
            ),
        ]
        if issue.frame_index is not None:
            header_controls.append(
                badge(
                    f"Frame #{issue.frame_index + 1}",
                    color=COLORS.accent,
                    bgcolor=COLORS.accent_soft,
                )
            )
        details: list[ft.Control] = [
            ft.Row(controls=header_controls, spacing=6),
            ft.Text(issue.message, size=13, color=COLORS.text),
        ]
        if issue.measured_value is not None or issue.threshold is not None:
            details.append(
                ft.Text(
                    f"Measured: {_format_metric(issue.measured_value)} · "
                    f"Threshold: {_format_metric(issue.threshold)}",
                    size=11,
                    color=COLORS.text_muted,
                )
            )
        explanation = check_explanation(issue.check)
        if explanation:
            details.append(
                ft.Text(explanation, size=11, color=COLORS.text_dim)
            )
        trailing: ft.Control
        if issue.frame_index is not None:
            trailing = compact_text_button(
                "Inspect frame",
                icon=ft.Icons.OPEN_IN_NEW,
                on_click=partial(self._on_jump_to_frame, issue.frame_index),
                tooltip=f"Open Animation Studio at frame #{issue.frame_index + 1}",
            )
        else:
            trailing = ft.Container(width=0)
        return card(
            ft.Row(
                controls=[
                    icon_chip(icon, color=color, bgcolor=soft, size=34),
                    ft.Column(controls=details, spacing=4, tight=True, expand=True),
                    trailing,
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            padding=12,
        )

    def _build_approval_card(
        self, report: QualityReport, current: bool
    ) -> ft.Control:
        disabled_by_state = (not current) or report.has_errors
        self._approval_base_disabled = disabled_by_state
        self._approval_checkbox = ft.Checkbox(
            label="Approve these frames manually",
            value=bool(report.approved) and current,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=13, color=COLORS.text),
            disabled=disabled_by_state,
        )
        self._approval_note = styled_text_field(
            label="Approval note (optional)",
            value=report.approval_note if current else "",
            multiline=True,
            min_lines=2,
            max_lines=3,
            read_only=disabled_by_state,
        )
        self._approval_button = secondary_button(
            "Save Approval Decision",
            icon=ft.Icons.SAVE_OUTLINED,
            on_click=self._on_save_approval,
            disabled=disabled_by_state,
        )
        self._approval_controls = [
            self._approval_checkbox,
            self._approval_note,
            self._approval_button,
        ]
        note_bits: list[ft.Control] = [
            card_header(
                "Manual Approval",
                "Approval is recorded for this exact frame state and becomes outdated when "
                "frames, processing settings, or thresholds change.",
            )
        ]
        if not current:
            note_bits.append(
                ft.Text(
                    "Re-run checks before changing approval for the current frames.",
                    size=12,
                    color=COLORS.warning,
                )
            )
        elif report.has_errors:
            note_bits.append(
                ft.Text(
                    "Resolve error-level issues before approving. Warning-level issues may be "
                    "accepted with an explanatory note after manual review.",
                    size=12,
                    color=COLORS.error,
                )
            )
        else:
            note_bits.append(
                ft.Text(
                    "Warnings are potential issues, not proof of defects. Approving confirms a "
                    "human reviewed them.",
                    size=11,
                    color=COLORS.text_dim,
                )
            )
        note_bits.extend(
            [
                self._approval_checkbox,
                self._approval_note,
                ft.Row(
                    controls=[self._approval_button],
                    alignment=ft.MainAxisAlignment.END,
                ),
            ]
        )
        return card(
            ft.Column(controls=note_bits, spacing=8, tight=True),
            padding=16,
        )

    # ----------------------------------------------------------------- actions

    def _on_edit_thresholds(self, _event: object = None) -> None:
        if self._busy or self._disposed:
            return
        try:
            QualityThresholdsDialog(self.app).open()
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.page.update()

    def _on_jump_to_frame(self, frame_index: int, _event: object = None) -> None:
        if self.character is None or self.animation is None or self._disposed:
            return
        try:
            preferences = self.app.get_preview_preferences(
                self.character.id, self.animation.id
            )
        except ProjectError:
            return
        preferences.frame_index = max(0, frame_index)
        self.app.selected_character_id = self.character.id
        self.app.selected_animation_id = self.animation.id
        self.app.navigate("animation_studio")

    def _on_save_approval(self, _event: object = None) -> None:
        if (
            self._busy
            or self._disposed
            or self.project is None
            or self.character is None
            or self.animation is None
            or self._approval_checkbox is None
            or self._approval_note is None
        ):
            return
        approved = bool(self._approval_checkbox.value)
        note = self._approval_note.value or ""
        try:
            quality_service.set_approval(
                self.project,
                self.character.id,
                self.animation.id,
                approved=approved,
                note=note,
            )
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.show_snack(str(exc), kind="error")
            return
        self.app.refresh()
        self.app.show_snack(
            "Manual approval saved." if approved else "Manual approval revoked.",
            kind="success",
        )

    async def _on_export_report(self, _event: object = None) -> None:
        if (
            self._busy
            or self._disposed
            or self.project is None
            or self.character is None
            or self.animation is None
            or self.animation.quality_report is None
        ):
            return
        project = self.project
        character = self.character
        animation = self.animation
        file_name = (
            f"quality-report-{slugify(character.name, fallback='character')}"
            f"-{slugify(animation.name, fallback='animation')}.md"
        )
        path = await self.app.pick_save_file(
            dialog_title="Export quality report",
            file_name=file_name,
            allowed_extensions=["md"],
            initial=str(project.directory) if project.directory is not None else None,
        )
        if not path or self._disposed:
            return
        try:
            saved = await asyncio.to_thread(
                quality_service.export_report,
                project,
                character.id,
                animation.id,
                path,
            )
        except (ProjectError, OSError) as exc:
            self._set_error(str(exc))
            self.app.page.update()
            self.app.show_snack(str(exc), kind="error")
            return
        set_form_error(self._error_text, None)
        self.app.show_snack(f"Quality report exported to {saved}", kind="success")

    def _on_run_checks(self, _event: object = None) -> None:
        if (
            self._busy
            or self._disposed
            or self.project is None
            or self.character is None
            or self.animation is None
        ):
            return
        self._busy = True
        self._run_token += 1
        token = self._run_token
        cancel = threading.Event()
        self._cancel_event = cancel
        self._progress_row.visible = True
        self._progress_bar.value = 0
        self._progress_label.value = "Running quality checks… 0%"
        set_form_error(self._error_text, None)
        self._feedback_text.visible = False
        self._set_busy_controls()
        self.app.page.update()
        self.app.page.run_task(self._run_task, token, cancel)

    async def _run_task(self, token: int, cancel: threading.Event) -> None:
        project = self.project
        character = self.character
        animation = self.animation
        if project is None or character is None or animation is None:
            return
        report: QualityReport | None = None
        try:
            report = await asyncio.to_thread(
                quality_service.analyze_animation,
                project,
                character.id,
                animation.id,
                thresholds=project.quality_thresholds,
                progress=self._progress_from_thread,
                cancel_event=cancel,
            )
        except ProcessingCancelled:
            if self._disposed or token != self._run_token:
                return
            self._finish_busy(error=None, feedback="Quality checks cancelled; report unchanged.")
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            if self._disposed or token != self._run_token:
                return
            self._finish_busy(error=str(exc))
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Quality checks failed unexpectedly")
            if self._disposed or token != self._run_token:
                return
            self._finish_busy(error=f"Unexpected quality check error: {exc}")
            return
        if self._disposed or token != self._run_token or report is None:
            return

        try:
            quality_service.save_report(project, character.id, animation.id, report)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            self._finish_busy(
                error=f"Quality checks finished but could not be saved: {exc}"
            )
            return

        self._busy = False
        self._cancel_event = None
        self._progress_row.visible = False
        self._set_busy_controls()
        self.app.refresh()
        if report.error_count:
            message = (
                f"Quality checks found {report.error_count} error(s) and "
                f"{report.warning_count} warning(s); review manually before approval."
            )
            kind = "warning"
        elif report.warning_count or report.info_count:
            message = (
                f"Quality checks found {report.warning_count} warning(s) and "
                f"{report.info_count} info item(s); review manually before approval."
            )
            kind = "warning"
        else:
            message = "Quality checks finished with no potential issues detected."
            kind = "success"
        self.app.show_snack(message, kind=kind)

    def _finish_busy(
        self, *, error: str | None, feedback: str | None = None
    ) -> None:
        self._busy = False
        self._cancel_event = None
        self._progress_row.visible = False
        set_form_error(self._error_text, error)
        self._feedback_text.value = feedback or ""
        self._feedback_text.visible = bool(feedback)
        self._set_busy_controls()
        self.app.page.update()

    def _progress_from_thread(self, value: float) -> None:
        try:
            self.app.page.run_task(self._apply_progress, value)
        except Exception:  # pragma: no cover - scheduling boundary
            pass

    async def _apply_progress(self, value: float) -> None:
        if not self._busy or self._disposed:
            return
        clamped = max(0.0, min(1.0, value))
        self._progress_bar.value = clamped
        self._progress_label.value = f"Running quality checks… {int(round(clamped * 100))}%"
        self.app.page.update()

    def _on_cancel(self, _event: object = None) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._progress_label.value = "Cancelling…"
            self._cancel_button.disabled = True
            self.app.page.update()

    # ---------------------------------------------------------------- plumbing

    def _set_busy_controls(self) -> None:
        for control in self._base_controls:
            control.disabled = self._busy
        for control in self._approval_controls:
            control.disabled = self._busy or self._approval_base_disabled
        self._cancel_button.disabled = not self._busy or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )

    def _set_error(self, message: str | None) -> None:
        set_form_error(self._error_text, message)

    def dispose(self) -> None:
        self._disposed = True
        self._run_token += 1
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None


__all__ = ["QualityControlView"]
