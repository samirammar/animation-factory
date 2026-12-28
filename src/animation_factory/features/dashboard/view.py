"""Dashboard view: project overview, stats, processing status, and recents."""

from __future__ import annotations

from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core import quality_service
from ...core.constants import PROJECT_FILE_NAME
from ...core.models import ExportRecord, JobStatus, ProcessingJob, Project, RecentProject
from ...ui.components.primitives import (
    badge,
    card,
    card_header,
    compact_text_button,
    divider,
    empty_state,
    ghost_button,
    icon_button,
    icon_chip,
    info_pair,
    page_header,
    primary_button,
    secondary_button,
    stat_card,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

RECENT_PROJECT_LIMIT = 6
RECENT_JOB_LIMIT = 5

_JOB_STYLES: dict[JobStatus, tuple[ft.IconData, str, str]] = {
    JobStatus.PENDING: (ft.Icons.SCHEDULE, COLORS.text_muted, COLORS.surface_alt),
    JobStatus.RUNNING: (ft.Icons.SCHEDULE, COLORS.info, COLORS.info_soft),
    JobStatus.COMPLETED: (ft.Icons.CHECK_CIRCLE_OUTLINE, COLORS.success, COLORS.success_soft),
    JobStatus.FAILED: (ft.Icons.ERROR_OUTLINE, COLORS.error, COLORS.error_soft),
    JobStatus.CANCELLED: (ft.Icons.CLOSE, COLORS.text_muted, COLORS.surface_alt),
    JobStatus.INTERRUPTED: (ft.Icons.WARNING_AMBER, COLORS.warning, COLORS.warning_soft),
}


def _format_timestamp(value: datetime) -> str:
    local = value.astimezone() if value.tzinfo is not None else value
    return local.strftime("%Y-%m-%d %H:%M")


def build_dashboard(app: "FactoryApp") -> ft.Control:
    project = app.current_project

    actions = (
        [
            primary_button("New Project", icon=ft.Icons.ADD, on_click=app.request_new_project),
            secondary_button(
                "Open Project",
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                on_click=app.request_open_project,
            ),
            ghost_button(
                "Import project.json",
                icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                on_click=app.request_import_project,
            ),
        ]
        if project is not None
        else []
    )

    controls: list[ft.Control] = [
        page_header(
            "Dashboard",
            "Production overview for your 2D animation projects.",
            actions=actions,
        )
    ]
    if project is None:
        controls.append(_onboarding_card(app))
    else:
        controls.append(_stats_row(project))
        controls.append(_project_summary_card(app, project))
        controls.append(_processing_card(project))
    controls.append(_recent_projects_and_exports(app, project))

    return ft.Column(controls=controls, spacing=18, tight=True)


def _onboarding_card(app: "FactoryApp") -> ft.Control:
    return card(
        ft.Row(
            controls=[
                icon_chip(
                    ft.Icons.ANIMATION_OUTLINED,
                    color=COLORS.accent,
                    bgcolor=COLORS.accent_soft,
                    size=56,
                    icon_size=28,
                ),
                ft.Column(
                    controls=[
                        ft.Text(
                            "Start a production workspace",
                            size=18,
                            weight=ft.FontWeight.W_600,
                            color=COLORS.text,
                        ),
                        ft.Text(
                            "No project is open. Create a project to configure target engine, "
                            "frame dimensions, default FPS, and export format, or open an existing "
                            "project from disk.",
                            size=13,
                            color=COLORS.text_muted,
                        ),
                        ft.Row(
                            controls=[
                                primary_button(
                                    "New Project",
                                    icon=ft.Icons.ADD,
                                    on_click=app.request_new_project,
                                ),
                                secondary_button(
                                    "Open Project",
                                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                    on_click=app.request_open_project,
                                ),
                                secondary_button(
                                    "Import project.json",
                                    icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                                    on_click=app.request_import_project,
                                ),
                            ],
                            spacing=8,
                            wrap=True,
                            run_spacing=8,
                        ),
                    ],
                    spacing=10,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=18,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=24,
    )


def _stats_row(project: Project) -> ft.Control:
    return ft.Row(
        controls=[
            stat_card(
                icon=ft.Icons.GROUPS_OUTLINED,
                label="Total characters",
                value=project.character_count,
                accent=COLORS.info,
                soft=COLORS.info_soft,
                hint="Character definitions",
            ),
            stat_card(
                icon=ft.Icons.ANIMATION_OUTLINED,
                label="Total animations",
                value=project.animation_count,
                accent=COLORS.purple,
                soft=COLORS.purple_soft,
                hint="Across all characters",
            ),
            stat_card(
                icon=ft.Icons.IMAGE_OUTLINED,
                label="Processed frames",
                value=project.processed_frame_count,
                accent=COLORS.success,
                soft=COLORS.success_soft,
                hint="Ready animation frames",
            ),
            stat_card(
                icon=ft.Icons.PENDING_ACTIONS_OUTLINED,
                label="Pending jobs",
                value=project.pending_job_count,
                accent=COLORS.warning,
                soft=COLORS.warning_soft,
                hint="Queued or running",
            ),
        ],
        spacing=14,
    )


def _project_summary_card(app: "FactoryApp", project: Project) -> ft.Control:
    header = ft.Row(
        controls=[
            icon_chip(
                ft.Icons.MOVIE_FILTER_OUTLINED,
                color=COLORS.accent,
                bgcolor=COLORS.accent_soft,
                size=42,
            ),
            ft.Column(
                controls=[
                    ft.Text(project.name, size=19, weight=ft.FontWeight.BOLD, color=COLORS.text),
                    ft.Text(
                        project.description or "No description provided.",
                        size=12,
                        color=COLORS.text_muted,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
            badge(project.target_engine.label, color=COLORS.info, bgcolor=COLORS.info_soft),
        ],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    path_row = ft.Row(
        controls=[
            ft.Icon(ft.Icons.FOLDER_OUTLINED, size=15, color=COLORS.text_dim),
            ft.Text(
                str(project.directory) if project.directory is not None else "Not saved",
                size=11,
                color=COLORS.text_dim,
                selectable=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            ),
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    quality_summary = quality_service.project_quality_summary(project)
    facts = ft.Row(
        controls=[
            info_pair("Frame size", f"{project.frame_width} × {project.frame_height} px"),
            info_pair("Default FPS", f"{project.default_fps} fps"),
            info_pair("Export format", project.default_export_format.label),
            info_pair("Engine", project.target_engine.label),
            info_pair(
                "Quality approved",
                f"{quality_summary.approved_animations} / {quality_summary.total_animations}",
            ),
            info_pair("Outdated reports", str(quality_summary.stale_reports)),
            info_pair("Created", _format_timestamp(project.created_at)),
            info_pair("Updated", _format_timestamp(project.updated_at)),
        ],
        spacing=16,
        run_spacing=14,
        wrap=True,
    )

    actions = ft.Row(
        controls=[
            secondary_button(
                "Save Project",
                icon=ft.Icons.SAVE_OUTLINED,
                on_click=app.request_save_project,
            ),
            secondary_button(
                "Duplicate Project",
                icon=ft.Icons.CONTENT_COPY_OUTLINED,
                on_click=app.request_duplicate_project,
            ),
            ghost_button(
                "Close Project",
                icon=ft.Icons.FOLDER_OUTLINED,
                on_click=app.request_close_project,
            ),
        ],
        spacing=8,
        wrap=True,
        run_spacing=8,
    )

    return card(
        ft.Column(
            controls=[header, path_row, divider(), facts, divider(), actions],
            spacing=14,
            tight=True,
        ),
        padding=20,
    )


def _job_row(job: ProcessingJob) -> ft.Control:
    icon, color, soft = _JOB_STYLES.get(job.status, _JOB_STYLES[JobStatus.PENDING])
    details = [f"{job.stage}", job.status.label]
    if job.progress > 0:
        details.append(f"{int(round(job.progress * 100))}%")
    subtitle = " · ".join(details)
    if job.error:
        subtitle += f" — {job.error}"
    return ft.Row(
        controls=[
            icon_chip(icon, color=color, bgcolor=soft, size=32),
            ft.Column(
                controls=[
                    ft.Text(job.label, size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                    ft.Text(
                        subtitle,
                        size=11,
                        color=COLORS.text_muted,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
            badge(job.status.label, color=color, bgcolor=soft),
        ],
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _processing_card(project: Project) -> ft.Control:
    header_badge = (
        badge(
            f"{project.pending_job_count} pending",
            color=COLORS.warning,
            bgcolor=COLORS.warning_soft,
        )
        if project.pending_job_count
        else None
    )

    if project.processing_jobs:
        jobs = sorted(project.processing_jobs, key=lambda job: job.created_at, reverse=True)
        rows: list[ft.Control] = []
        for index, job in enumerate(jobs[:RECENT_JOB_LIMIT]):
            if index:
                rows.append(divider())
            rows.append(_job_row(job))
        body: ft.Control = ft.Column(controls=rows, spacing=10, tight=True)
    else:
        body = ft.Row(
            controls=[
                icon_chip(
                    ft.Icons.CHECK_CIRCLE_OUTLINE,
                    color=COLORS.success,
                    bgcolor=COLORS.success_soft,
                    size=34,
                ),
                ft.Column(
                    controls=[
                        ft.Text("Queue is clear", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                        ft.Text(
                            "Long-running import, background removal, normalization, and export "
                            "jobs will report progress and recovery status here.",
                            size=12,
                            color=COLORS.text_muted,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    return card(
        ft.Column(
            controls=[
                card_header(
                    "Processing status",
                    "Background pipeline jobs and recovery state.",
                    trailing=header_badge,
                ),
                body,
            ],
            spacing=14,
            tight=True,
        ),
        padding=18,
    )


def _recent_project_row(app: "FactoryApp", entry: RecentProject) -> ft.Control:
    path = Path(entry.path).expanduser()
    exists = (path / PROJECT_FILE_NAME).is_file()
    title_controls: list[ft.Control] = [
        ft.Text(
            entry.name or path.name or "Untitled project",
            size=13,
            weight=ft.FontWeight.W_600,
            color=COLORS.text,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
    ]
    if not exists:
        title_controls.append(badge("Missing", color=COLORS.error, bgcolor=COLORS.error_soft))

    subtitle = f"{entry.path}  ·  {_format_timestamp(entry.last_opened)}"
    return ft.Row(
        controls=[
            icon_chip(
                ft.Icons.FOLDER_OUTLINED,
                color=COLORS.text_muted if not exists else COLORS.accent,
                bgcolor=COLORS.surface_alt if not exists else COLORS.accent_soft,
                size=34,
                icon_size=17,
            ),
            ft.Column(
                controls=[
                    ft.Row(controls=title_controls, spacing=6),
                    ft.Container(
                        tooltip=str(entry.path),
                        content=ft.Text(
                            subtitle,
                            size=11,
                            color=COLORS.text_dim,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
            compact_text_button(
                "Open",
                icon=ft.Icons.OPEN_IN_NEW,
                on_click=partial(app.request_open_recent, entry.path),
                disabled=not exists,
            ),
            icon_button(
                ft.Icons.DELETE_OUTLINE,
                tooltip="Remove from recent projects",
                on_click=partial(app.request_remove_recent, entry.path),
                color=COLORS.text_dim,
            ),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _recent_projects_card(app: "FactoryApp") -> ft.Control:
    entries = app.settings_store.settings.recent_projects

    if entries:
        rows: list[ft.Control] = []
        for index, entry in enumerate(entries[:RECENT_PROJECT_LIMIT]):
            if index:
                rows.append(divider())
            rows.append(_recent_project_row(app, entry))
        body: ft.Control = ft.Column(controls=rows, spacing=6, tight=True)
        if len(entries) > RECENT_PROJECT_LIMIT:
            body = ft.Column(
                controls=[
                    body,
                    ft.Text(
                        f"Showing {RECENT_PROJECT_LIMIT} of {len(entries)} recent projects.",
                        size=11,
                        color=COLORS.text_dim,
                    ),
                ],
                spacing=10,
                tight=True,
            )
    else:
        body = empty_state(
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            title="No recent projects",
            message="Projects you create, open, or import will be listed here.",
            compact=True,
        )

    return card(
        ft.Column(
            controls=[
                card_header(
                    "Recent projects",
                    "Open a project or remove it from the list (files are never deleted).",
                ),
                body,
            ],
            spacing=12,
            tight=True,
        ),
        padding=18,
        expand=True,
    )


def _export_title(record: ExportRecord) -> str:
    destination = record.destination.strip()
    if not destination:
        return "Export"
    name = Path(destination).name
    if name == "godot":
        return "Godot 4 export"
    return name or destination


def _recent_export_row(record: ExportRecord) -> ft.Control:
    subtitle = (
        f"{record.format.label} · {record.animation_count} animations · "
        f"{record.frame_count} frames · {_format_timestamp(record.created_at)}"
    )
    return ft.Row(
        controls=[
            icon_chip(
                ft.Icons.OUTPUT_OUTLINED,
                color=COLORS.purple,
                bgcolor=COLORS.purple_soft,
                size=34,
                icon_size=17,
            ),
            ft.Column(
                controls=[
                    ft.Text(
                        _export_title(record),
                        size=13,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(
                        subtitle,
                        size=11,
                        color=COLORS.text_dim,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _recent_exports_card(project: Project | None) -> ft.Control:
    exports = project.recent_exports(limit=5) if project is not None else []

    if project is None:
        body: ft.Control = empty_state(
            icon=ft.Icons.OUTPUT_OUTLINED,
            title="No project open",
            message="Open a project to see its latest exports.",
            compact=True,
        )
    elif not exports:
        body = empty_state(
            icon=ft.Icons.OUTPUT_OUTLINED,
            title="No exports yet",
            message="Generated sprite sheets and Godot exports will appear here.",
            compact=True,
        )
    else:
        rows: list[ft.Control] = []
        for index, record in enumerate(exports):
            if index:
                rows.append(divider())
            rows.append(_recent_export_row(record))
        body = ft.Column(controls=rows, spacing=8, tight=True)

    return card(
        ft.Column(
            controls=[
                card_header("Recent exports", "Latest generated sprite sheets and Godot exports."),
                body,
            ],
            spacing=12,
            tight=True,
        ),
        padding=18,
        expand=True,
    )


def _recent_projects_and_exports(app: "FactoryApp", project: Project | None) -> ft.Control:
    return ft.Row(
        controls=[
            _recent_projects_card(app),
            _recent_exports_card(project),
        ],
        spacing=16,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )
