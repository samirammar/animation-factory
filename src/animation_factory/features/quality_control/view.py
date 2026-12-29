"""Quality Control section: run checks, review potential issues, approve manually.

Laid out as a review screen: a verdict readout for the selected animation,
then a calm list of potential issues grouped by severity, with the review
(approval) controls and thresholds in the inspector rail on the right.
"""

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
    QualityThresholds,
)
from ...core.project_manager import ProjectError
from ...core.quality_service import QualityState
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...processing.quality import check_explanation, check_label
from ...ui.components.primitives import (
    big_number,
    card,
    compact_text_button,
    divider,
    empty_state,
    form_error_text,
    icon_chip,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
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
# (singular, plural) group titles per severity.
_SEVERITY_NOUN: dict[QualitySeverity, tuple[str, str]] = {
    QualitySeverity.ERROR: ("error", "errors"),
    QualitySeverity.WARNING: ("warning", "warnings"),
    QualitySeverity.INFO: ("note", "notes"),
}
_SEVERITY_HINT: dict[QualitySeverity, str] = {
    QualitySeverity.ERROR: "Fix these before approving.",
    QualitySeverity.WARNING: "May be intentional; review each one in context.",
    QualitySeverity.INFO: "For your information only.",
}
def _tint(color: str, alpha: int) -> str:
    """Return a ``#AARRGGBB`` version of a ``#RRGGBB`` theme colour."""
    return f"#{alpha:02X}{color.lstrip('#')[-6:]}"


_STATE_STYLE: dict[QualityState, tuple[str, str]] = {
    QualityState.UNREVIEWED: (COLORS.text_muted, COLORS.surface_alt),
    QualityState.STALE: (COLORS.warning, COLORS.warning_soft),
    QualityState.ERRORS: (COLORS.error, COLORS.error_soft),
    QualityState.APPROVED: (COLORS.success, COLORS.success_soft),
    QualityState.WARNINGS: (COLORS.warning, COLORS.warning_soft),
    QualityState.CLEAN: (COLORS.success, COLORS.success_soft),
}
# Verdict readout: icon, headline, explanation.
_VERDICT: dict[QualityState, tuple[ft.IconData, str, str]] = {
    QualityState.UNREVIEWED: (
        ft.Icons.FACT_CHECK_OUTLINED,
        "Not reviewed yet",
        "Run checks to look over the final frames for potential issues.",
    ),
    QualityState.STALE: (
        ft.Icons.UPDATE,
        "Report out of date",
        "Frames, processing settings, or thresholds changed since these checks ran. "
        "Run checks again before approving.",
    ),
    QualityState.ERRORS: (
        ft.Icons.ERROR_OUTLINE,
        "Errors to fix",
        "Some frames may be missing, unreadable, or the wrong size. Approval stays "
        "locked until these are resolved.",
    ),
    QualityState.APPROVED: (
        ft.Icons.VERIFIED,
        "Approved",
        "You reviewed these frames and approved them.",
    ),
    QualityState.WARNINGS: (
        ft.Icons.WARNING_AMBER,
        "Warnings to review",
        "Look at each flagged frame. If it is fine, approve with a short note.",
    ),
    QualityState.CLEAN: (
        ft.Icons.CHECK_CIRCLE_OUTLINE,
        "No potential issues found",
        "Watch the animation once yourself, then approve it.",
    ),
}
_GUIDANCE = (
    "Checks point out possible problems for you to review. They cannot confirm "
    "that an animation is right or wrong."
)
_CHECKS_COVERED = (
    "Missing files, empty frames, duplicates, canvas size, edge and interior "
    "transparency, position drift, scale and bounding-box changes, and sudden "
    "jumps between frames."
)


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return ""
    local = value.astimezone() if value.tzinfo is not None else value
    return f"{local.day} {local:%b %Y}, {local:%H:%M}"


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


def _percent(value: float | int | str | None, digits: int = 1) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = f"{float(value) * 100:.{digits}f}".rstrip("0").rstrip(".")
        return f"{text}%"
    return _format_metric(value)


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def describe_measurement(issue: QualityIssue) -> str:
    """Measured value vs threshold in plain words ('' when not applicable)."""
    measured = issue.measured_value
    limit = issue.threshold
    if measured is None and limit is None:
        return ""
    check = issue.check
    if check in {"empty_frame", "near_empty_frame"}:
        return f"{_percent(measured, 2)} of pixels visible, expected at least {_percent(limit, 2)}"
    if check == "incorrect_dimensions":
        return f"Canvas is {measured} px, expected {limit} px"
    if check == "edge_touch":
        return f"Content is {_format_metric(measured)} px from the edge, margin is {_format_metric(limit)} px"
    if check == "interior_transparency":
        return f"{_percent(measured)} of the content box is transparent, limit is {_percent(limit)}"
    if check == "duplicate_frame":
        return "Pixel-identical to an earlier frame"
    if check == "near_duplicate_frame":
        return (
            f"Hash distance {_format_metric(measured)}, flagged at "
            f"{_format_metric(limit)} or less"
        )
    if check == "position_drift":
        return f"Drifts {_format_metric(measured)} px from the median, limit is {_format_metric(limit)} px"
    if check in {"scale_difference", "bbox_variation"}:
        return f"Differs {_percent(measured, 0)} from the median, allowed {limit}"
    if check == "animation_discontinuity":
        return (
            f"Change from the previous frame is {_format_metric(measured)}, "
            f"flagged above {_format_metric(limit)}"
        )
    return f"Measured {_format_metric(measured)}, threshold {_format_metric(limit)}"


def _threshold_rows(thresholds: QualityThresholds) -> list[tuple[str, str]]:
    return [
        ("Visible pixels", f"at least {_percent(thresholds.min_opaque_ratio)}"),
        ("Position drift", f"up to {thresholds.position_drift_px:g} px"),
        (
            "Scale change",
            f"height {_percent(thresholds.scale_height_tolerance, 0)}, "
            f"area {_percent(thresholds.scale_area_tolerance, 0)}",
        ),
        (
            "Bounding box",
            f"width {_percent(thresholds.bbox_variation_tolerance, 0)}, "
            f"aspect {_percent(thresholds.bbox_aspect_tolerance, 0)}",
        ),
        ("Near-duplicates", f"hash distance {thresholds.duplicate_max_hash_distance} or less"),
        ("Edge margin", f"{thresholds.edge_touch_margin_px} px"),
    ]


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

        self._content_host = ft.Container(expand=True)
        self._error_text = form_error_text()
        self._feedback_text = ft.Text("", size=12, color=COLORS.text_muted, visible=False)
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
                    text=f"{item.name} ({_plural(len(item.frames), 'frame')})",
                )
                for item in character.animations
            ],
            on_select=self._on_animation_select,
            expand=True,
            hint_text="No animations yet",
        )
        return ft.Row(
            controls=[
                ft.Container(content=self.char_dropdown, width=240),
                ft.Container(content=self.anim_dropdown, width=300),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    # ------------------------------------------------------------------- build

    def build(self) -> ft.Control:
        project = self.project
        subtitle = "Review each animation's final frames for potential issues, then approve it by hand."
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
                                    "New project",
                                    icon=ft.Icons.ADD,
                                    on_click=self.app.request_new_project,
                                ),
                                secondary_button(
                                    "Open project",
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
                                    "New character",
                                    icon=ft.Icons.ADD,
                                    on_click=self.app.request_new_character,
                                ),
                                secondary_button(
                                    "Go to characters",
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
                                    "New animation",
                                    icon=ft.Icons.ADD,
                                    on_click=partial(
                                        self.app.request_new_animation, character.id
                                    ),
                                ),
                                secondary_button(
                                    "Go to characters",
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
            "Run checks again" if report is not None else "Run checks",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_run_checks,
        )
        self.thresholds_button = secondary_button(
            "Edit thresholds",
            icon=ft.Icons.TUNE,
            on_click=self._on_edit_thresholds,
            tooltip="Change the project-wide limits the checks use",
        )
        header_actions: list[ft.Control] = []
        self.export_button: ft.Control | None = None
        if report is not None:
            self.export_button = secondary_button(
                "Export report",
                icon=ft.Icons.DOWNLOAD_OUTLINED,
                on_click=self._on_export_report,
                tooltip="Save this quality report as a Markdown file",
            )
            header_actions.append(self.export_button)
        # Before the first run the verdict panel carries the only Run button.
        if report is not None:
            header_actions.append(self.run_button)
        header = page_header("Quality Control", subtitle, actions=header_actions)
        self._base_controls = [
            self.char_dropdown,
            self.anim_dropdown,
            *([self.export_button] if self.export_button is not None else []),
            self.thresholds_button,
            *([self.run_button] if report is not None else []),
        ]

        if report is None:
            self._content_host.content = self._build_empty_report(character, animation)
        else:
            self._content_host.content = self._build_report_content(
                character, animation, report, current
            )
        rail = self._build_inspector(report, current)

        self._set_busy_controls()
        return ft.Column(
            controls=[
                header,
                selectors,
                self._progress_row,
                self._error_text,
                self._feedback_text,
                ft.Row(
                    controls=[self._content_host, rail],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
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

    def _build_verdict(
        self,
        state: QualityState,
        *,
        detail: str,
        readouts: list[ft.Control] | None = None,
        footer: list[ft.Control] | None = None,
    ) -> ft.Control:
        """Verdict readout: status icon + headline in the status colour."""
        color, soft = _STATE_STYLE[state]
        icon, headline, _explanation = _VERDICT[state]
        headline_row = ft.Row(
            controls=[
                icon_chip(icon, color=color, bgcolor=soft, size=52, icon_size=28),
                ft.Column(
                    controls=[
                        ft.Text(headline, size=24, weight=ft.FontWeight.W_600, color=color),
                        ft.Text(detail, size=13, color=COLORS.text_muted),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=16,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        controls: list[ft.Control] = [headline_row]
        if readouts:
            controls.append(
                ft.Container(
                    content=ft.Row(controls=readouts, spacing=40),
                    padding=ft.Padding.only(left=68, top=4),
                )
            )
        if footer:
            controls.extend(footer)
        return ft.Container(
            content=ft.Column(controls=controls, spacing=14, tight=True),
            bgcolor=COLORS.surface,
            # Flutter cannot round a border whose sides differ, so the status
            # shows as a uniform tinted edge instead of a thick left rule.
            border=ft.Border.all(1, _tint(color, 0x55)),
            border_radius=14,
            padding=ft.Padding.only(left=22, right=22, top=20, bottom=20),
        )

    @staticmethod
    def _readout(value: int, label: str, color: str) -> ft.Control:
        active = value > 0
        return ft.Column(
            controls=[
                big_number(value, size=34),
                ft.Row(
                    controls=[
                        ft.Container(
                            width=7,
                            height=7,
                            border_radius=99,
                            bgcolor=color if active else COLORS.border_strong,
                        ),
                        ft.Text(label, size=12, color=COLORS.text_muted),
                    ],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=0,
            tight=True,
        )

    def _build_empty_report(
        self, character: Character, animation: Animation
    ) -> ft.Control:
        self._empty_run_button = primary_button(
            "Run checks",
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
                        f"'{animation.name}' has no frames. Import frames first, or run "
                        "checks to record that frames are missing."
                    ),
                    actions=[
                        primary_button(
                            "Import frames",
                            icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                            on_click=partial(
                                self.app.request_import_frames,
                                character.id,
                                animation.id,
                            ),
                        ),
                        secondary_button(
                            "Go to characters",
                            icon=ft.Icons.GROUPS_OUTLINED,
                            on_click=self._go_characters,
                        ),
                        self._empty_run_button,
                    ],
                ),
                padding=24,
            )
        frames = _plural(len(animation.frames), "frame")
        return ft.Column(
            controls=[
                self._build_verdict(
                    QualityState.UNREVIEWED,
                    detail=f"{animation.name} has {frames} ready to check.",
                    footer=[
                        ft.Container(
                            content=ft.Row(controls=[self._empty_run_button]),
                            padding=ft.Padding.only(left=68),
                        )
                    ],
                ),
                card(
                    section("What gets checked", ft.Text(_CHECKS_COVERED, size=12, color=COLORS.text_muted)),
                    padding=18,
                ),
            ],
            spacing=14,
            tight=True,
        )

    def _build_report_content(
        self,
        character: Character,
        animation: Animation,
        report: QualityReport,
        current: bool,
    ) -> ft.Control:
        state, _color, _soft = self._state_style(
            self.project, character.id, animation.id
        )
        detail = _VERDICT[state][2]
        if state is QualityState.APPROVED:
            detail = f"You approved these frames on {_format_timestamp(report.approved_at)}."
        readouts = [
            self._readout(report.error_count, "errors" if report.error_count != 1 else "error", COLORS.error),
            self._readout(
                report.warning_count,
                "warnings" if report.warning_count != 1 else "warning",
                COLORS.warning,
            ),
            self._readout(report.info_count, "notes" if report.info_count != 1 else "note", COLORS.info),
            self._readout(report.frame_count, "frames checked" if report.frame_count != 1 else "frame checked", COLORS.text_muted),
        ]
        footer: list[ft.Control] = []
        footer_lines: list[ft.Control] = [
            ft.Text(
                f"Checked {_format_timestamp(report.generated_at)}"
                + ("" if current else ". Showing the previous results."),
                size=12,
                color=COLORS.text_dim,
            )
        ]
        if report.approved and current and report.approval_note:
            footer_lines.insert(
                0,
                ft.Text(
                    f"Your note: {report.approval_note}",
                    size=12,
                    color=COLORS.text,
                    italic=True,
                ),
            )
        elif report.approved and not current:
            footer_lines.insert(
                0,
                ft.Text(
                    "The earlier approval no longer applies because the animation changed.",
                    size=12,
                    color=COLORS.warning,
                ),
            )
        footer.append(
            ft.Container(
                content=ft.Column(controls=footer_lines, spacing=4, tight=True),
                padding=ft.Padding.only(left=68),
            )
        )
        controls: list[ft.Control] = [
            self._build_verdict(state, detail=detail, readouts=readouts, footer=footer)
        ]
        controls.append(self._build_issue_list(report))
        return ft.Column(controls=controls, spacing=14, tight=True)

    def _build_issue_list(self, report: QualityReport) -> ft.Control:
        if not report.issues:
            return card(
                ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=20, color=COLORS.success),
                        ft.Column(
                            controls=[
                                ft.Text(
                                    "Nothing flagged",
                                    size=14,
                                    weight=ft.FontWeight.W_600,
                                    color=COLORS.text,
                                ),
                                ft.Text(
                                    "The checks did not flag missing, empty, duplicate, misaligned, "
                                    "scaled, or jumpy frames. Watch the animation yourself before "
                                    "approving.",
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
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                padding=18,
            )
        issues = sorted(
            report.issues,
            key=lambda issue: (
                _SEVERITY_ORDER[issue.severity],
                issue.check,
                issue.frame_index if issue.frame_index is not None else -1,
            ),
        )
        groups: list[ft.Control] = []
        for severity in (QualitySeverity.ERROR, QualitySeverity.WARNING, QualitySeverity.INFO):
            in_severity = [issue for issue in issues if issue.severity is severity]
            if not in_severity:
                continue
            if groups:
                groups.append(ft.Container(height=6))
            groups.append(self._build_severity_group(severity, in_severity))
        return ft.Container(
            content=ft.Column(controls=groups, spacing=8, tight=True),
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=ft.Padding.only(left=20, right=14, top=18, bottom=14),
        )

    def _build_severity_group(
        self, severity: QualitySeverity, issues: list[QualityIssue]
    ) -> ft.Control:
        icon, color, _soft = _SEVERITY_STYLE[severity]
        singular, plural = _SEVERITY_NOUN[severity]
        header = ft.Row(
            controls=[
                ft.Icon(icon, size=18, color=color),
                ft.Text(
                    _plural(len(issues), singular, plural).capitalize(),
                    size=15,
                    weight=ft.FontWeight.W_600,
                    color=COLORS.text,
                ),
                ft.Text(_SEVERITY_HINT[severity], size=12, color=COLORS.text_dim, expand=True),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        controls: list[ft.Control] = [header]
        # Group by check so repeated findings read as one item with frames.
        by_check: dict[str, list[QualityIssue]] = {}
        for issue in issues:
            by_check.setdefault(issue.check, []).append(issue)
        for check, items in by_check.items():
            controls.append(self._build_check_block(check, items, color))
        return ft.Column(controls=controls, spacing=6, tight=True)

    def _build_check_block(
        self, check: str, issues: list[QualityIssue], color: str
    ) -> ft.Control:
        frames = sorted(
            {issue.frame_index + 1 for issue in issues if issue.frame_index is not None}
        )
        if not frames:
            where = ""
        elif len(frames) == 1:
            where = f"Frame {frames[0]}"
        else:
            shown = ", ".join(str(number) for number in frames[:12])
            more = f" and {len(frames) - 12} more" if len(frames) > 12 else ""
            where = f"Frames {shown}{more}"
        title_controls: list[ft.Control] = [
            ft.Text(check_label(check), size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
        ]
        if where:
            title_controls.append(ft.Text(where, size=12, color=COLORS.text_muted))
        rows: list[ft.Control] = [
            ft.Row(
                controls=title_controls,
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        explanation = check_explanation(check)
        if explanation:
            rows.append(ft.Text(explanation, size=11, color=COLORS.text_dim))
        for issue in issues:
            rows.append(self._build_issue_row(issue))
        return ft.Container(
            content=ft.Column(controls=rows, spacing=4, tight=True),
            padding=ft.Padding.only(left=14, top=8, bottom=8),
            margin=ft.Margin.only(left=8),
            border=ft.Border.only(left=ft.BorderSide(2, color)),
        )

    def _build_issue_row(self, issue: QualityIssue) -> ft.Control:
        measurement = describe_measurement(issue)
        text_controls: list[ft.Control] = [
            ft.Text(issue.message, size=12, color=COLORS.text_muted),
        ]
        if measurement:
            text_controls.append(ft.Text(measurement, size=11, color=COLORS.text_dim))
        row_controls: list[ft.Control] = [
            ft.Container(
                content=ft.Text(
                    f"{issue.frame_index + 1}" if issue.frame_index is not None else "—",
                    size=13,
                    weight=ft.FontWeight.W_300,
                    color=COLORS.text,
                    text_align=ft.TextAlign.RIGHT,
                ),
                width=28,
                tooltip=(
                    f"Frame {issue.frame_index + 1}" if issue.frame_index is not None else None
                ),
            ),
            ft.Column(controls=text_controls, spacing=1, tight=True, expand=True),
        ]
        if issue.frame_index is not None:
            row_controls.append(
                compact_text_button(
                    "Inspect frame",
                    icon=ft.Icons.OPEN_IN_NEW,
                    on_click=partial(self._on_jump_to_frame, issue.frame_index),
                    tooltip=f"Open Animation Studio at frame {issue.frame_index + 1}",
                )
            )
        return ft.Container(
            content=ft.Row(
                controls=row_controls,
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.only(top=4, bottom=4),
        )

    # -------------------------------------------------------------- inspector

    def _build_inspector(self, report: QualityReport | None, current: bool) -> ft.Control:
        project = self.project
        thresholds = project.quality_thresholds if project is not None else QualityThresholds()
        sections: list[ft.Control] = []
        if report is not None:
            sections.append(self._build_approval_section(report, current))
            sections.append(divider())
        sections.append(
            section(
                "Thresholds",
                *[
                    ft.Row(
                        controls=[
                            ft.Text(label, size=12, color=COLORS.text_muted, width=110),
                            ft.Text(value, size=12, color=COLORS.text, expand=True),
                        ],
                        spacing=8,
                    )
                    for label, value in _threshold_rows(thresholds)
                ],
                ft.Container(height=2),
                ft.Row(controls=[self.thresholds_button]),
                note="Shared by every animation in this project. Changing them marks reports out of date.",
            )
        )
        sections.append(divider())
        sections.append(
            section(
                "About these checks",
                ft.Text(_GUIDANCE, size=12, color=COLORS.text_muted),
            )
        )
        return inspector(*sections, spacing=18)

    def _build_approval_section(
        self, report: QualityReport, current: bool
    ) -> ft.Control:
        disabled_by_state = (not current) or report.has_errors
        self._approval_base_disabled = disabled_by_state
        self._approval_checkbox = ft.Checkbox(
            label="I reviewed and approve these frames",
            value=bool(report.approved) and current,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=13, color=COLORS.text),
            disabled=disabled_by_state,
        )
        self._approval_note = styled_text_field(
            label="Note (optional)",
            hint_text="For example, why a warning is intended",
            value=report.approval_note if current else "",
            multiline=True,
            min_lines=2,
            max_lines=4,
            read_only=disabled_by_state,
        )
        self._approval_button = primary_button(
            "Save review",
            icon=ft.Icons.CHECK,
            on_click=self._on_save_approval,
            disabled=disabled_by_state,
        )
        self._approval_controls = [
            self._approval_checkbox,
            self._approval_note,
            self._approval_button,
        ]
        if not current:
            status = ft.Text(
                "Run checks again before changing the review for the current frames.",
                size=12,
                color=COLORS.warning,
            )
        elif report.has_errors:
            status = ft.Text(
                "Fix the errors first. Warnings can be approved with a note after you "
                "review them.",
                size=12,
                color=COLORS.error,
            )
        else:
            status = ft.Text(
                "Warnings are possible issues, not proof of a defect. Approving records "
                "that you looked at them.",
                size=12,
                color=COLORS.text_muted,
            )
        return section(
            "Your review",
            status,
            self._approval_checkbox,
            self._approval_note,
            ft.Row(controls=[self._approval_button]),
            note="Approval covers these exact frames and settings. Any change makes it out of date.",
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
                f"Checks found {_plural(report.error_count, 'error')} and "
                f"{_plural(report.warning_count, 'warning')}. Fix the errors before approving."
            )
            kind = "warning"
        elif report.warning_count or report.info_count:
            message = (
                f"Checks found {_plural(report.warning_count, 'warning')} and "
                f"{_plural(report.info_count, 'note')}. Review them before approving."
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
