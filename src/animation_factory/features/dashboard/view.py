"""Dashboard: the open project as a production pipeline, plus recents.

With a project open, the screen answers "how far along is every
animation?": a pipeline readout (frames imported, processed, quality
approved, sheet built, in the Godot export), a production board with one
quiet row per animation, and an inspector rail with the next step,
background jobs, and project facts. With no project open it explains the
flow and lists recent projects.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core import godot_export_service, processing_service, quality_service, sprite_service
from ...core.constants import PROJECT_FILE_NAME
from ...core.models import (
    Animation,
    Character,
    ExportRecord,
    JobStatus,
    ProcessingJob,
    Project,
    RecentProject,
)
from ...core.quality_service import QualityState
from ...ui.components.primitives import (
    badge,
    big_number,
    card,
    compact_text_button,
    divider,
    empty_state,
    ghost_button,
    icon_button,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
)
from ...ui.navigation import get_section
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

RECENT_PROJECT_LIMIT = 6
RECENT_JOB_LIMIT = 5
RECENT_EXPORT_LIMIT = 5
INSPECTOR_WIDTH = 318
DOT_SIZE = 9

_JOB_STYLES: dict[JobStatus, tuple[ft.IconData, str]] = {
    JobStatus.PENDING: (ft.Icons.SCHEDULE, COLORS.text_muted),
    JobStatus.RUNNING: (ft.Icons.AUTORENEW, COLORS.info),
    JobStatus.COMPLETED: (ft.Icons.CHECK_CIRCLE_OUTLINE, COLORS.success),
    JobStatus.FAILED: (ft.Icons.ERROR_OUTLINE, COLORS.error),
    JobStatus.CANCELLED: (ft.Icons.CLOSE, COLORS.text_muted),
    JobStatus.INTERRUPTED: (ft.Icons.WARNING_AMBER, COLORS.warning),
}


# ------------------------------------------------------------------ pipeline


@dataclass(frozen=True)
class PipelineStep:
    key: str
    label: str
    action: str
    section_id: str
    icon: ft.IconData
    caption: str
    todo: tuple[str, str]  # (one animation, several animations)


PIPELINE_STEPS: tuple[PipelineStep, ...] = (
    PipelineStep(
        "imported",
        "Frames imported",
        "Import frames",
        "characters",
        ft.Icons.UPLOAD_FILE_OUTLINED,
        "Bring in a sheet, a video or loose frames per animation.",
        ("needs frames", "need frames"),
    ),
    PipelineStep(
        "processed",
        "Processed",
        "Process frames",
        "characters",
        ft.Icons.AUTO_FIX_HIGH_OUTLINED,
        "Remove the background, fit the canvas and line up the pivot.",
        ("needs processing", "need processing"),
    ),
    PipelineStep(
        "approved",
        "Quality approved",
        "Review quality",
        "quality_control",
        ft.Icons.FACT_CHECK_OUTLINED,
        "Run checks, look at what they flag, then approve.",
        ("needs a quality review", "need a quality review"),
    ),
    PipelineStep(
        "sheet",
        "Sheet built",
        "Build sprite sheet",
        "spritesheets",
        ft.Icons.GRID_ON_OUTLINED,
        "Pack the final frames into one sheet per animation.",
        ("needs a sprite sheet", "need a sprite sheet"),
    ),
    PipelineStep(
        "exported",
        "In Godot export",
        "Export to Godot",
        "godot_export",
        ft.Icons.ROCKET_LAUNCH_OUTLINED,
        "Write SpriteFrames resources ready to drop into Godot 4.",
        ("is not in the Godot export yet", "are not in the Godot export yet"),
    ),
)


@dataclass(frozen=True)
class AnimationProgress:
    character: Character
    animation: Animation
    imported: bool
    processed: bool
    quality: QualityState
    sheet: bool
    exported: bool

    @property
    def approved(self) -> bool:
        return self.quality is QualityState.APPROVED

    def done(self, key: str) -> bool:
        return bool(getattr(self, key))

    @property
    def next_step(self) -> PipelineStep | None:
        for step in PIPELINE_STEPS:
            if not self.done(step.key):
                return step
        return None


def _exported_ids(project: Project) -> set[tuple[str, str]]:
    """(character_id, animation_id) pairs in the current Godot export, read-only."""
    if project.directory is None:
        return set()
    try:
        path = godot_export_service.export_root_for(project) / "metadata.json"
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # missing or unreadable export counts as not exported
        return set()
    if not isinstance(data, dict):
        return set()
    owner = data.get("project")
    if isinstance(owner, dict) and owner.get("id") not in (None, project.id):
        return set()
    pairs: set[tuple[str, str]] = set()
    characters = data.get("characters")
    for character in characters if isinstance(characters, list) else []:
        if not isinstance(character, dict):
            continue
        animations = character.get("animations")
        for animation in animations if isinstance(animations, list) else []:
            if isinstance(animation, dict):
                pairs.add((str(character.get("character_id")), str(animation.get("animation_id"))))
    return pairs


def _is_processed(project: Project, character: Character, animation: Animation) -> bool:
    if project.directory is None or not animation.frames:
        return False
    try:
        statuses = processing_service.all_stage_statuses(project, character.id, animation.id)
    except Exception:  # status is informational; never break the dashboard
        logger.debug("Stage status failed for %s", animation.id, exc_info=True)
        return False
    return bool(statuses) and all(status.fresh for status in statuses)


def _has_sheet(project: Project, character: Character, animation: Animation) -> bool:
    if project.directory is None:
        return False
    try:
        rel_png, rel_json = sprite_service.sheet_relative_paths(project, character.id, animation.id)
    except Exception:
        return False
    return (project.directory / rel_png).is_file() and (project.directory / rel_json).is_file()


def _quality_state(project: Project, character: Character, animation: Animation) -> QualityState:
    try:
        return quality_service.animation_quality_state(project, character.id, animation.id)
    except Exception:
        logger.debug("Quality state failed for %s", animation.id, exc_info=True)
        return QualityState.UNREVIEWED


def collect_progress(project: Project) -> list[AnimationProgress]:
    exported = _exported_ids(project)
    rows: list[AnimationProgress] = []
    for character in project.characters:
        for animation in character.animations:
            rows.append(
                AnimationProgress(
                    character=character,
                    animation=animation,
                    imported=bool(animation.frames),
                    processed=_is_processed(project, character, animation),
                    quality=_quality_state(project, character, animation),
                    sheet=_has_sheet(project, character, animation),
                    exported=(character.id, animation.id) in exported,
                )
            )
    return rows


# ------------------------------------------------------------------ helpers


def _format_timestamp(value: datetime) -> str:
    local = value.astimezone() if value.tzinfo is not None else value
    return f"{local.day} {local.strftime('%b %Y, %H:%M')}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _go(app: "FactoryApp", section_id: str) -> None:
    app.navigate(section_id)


def _open_animation(app: "FactoryApp", character_id: str, animation_id: str) -> None:
    app.selected_character_id = character_id
    app.selected_animation_id = animation_id
    if app.selected_section_id == "animation_studio":
        app.refresh()
    else:
        app.navigate("animation_studio")


def _open_character(app: "FactoryApp", character_id: str) -> None:
    if app.selected_character_id != character_id:
        app.selected_character_id = character_id
        app.selected_animation_id = None
    app.navigate("characters")


def _fact(label: str, value: str) -> ft.Row:
    return ft.Row(
        controls=[
            ft.Text(label, size=12, color=COLORS.text_muted, width=112),
            ft.Text(
                value,
                size=12,
                color=COLORS.text,
                expand=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
        ],
        spacing=8,
    )


def _dot(color: str, *, filled: bool, tooltip: str) -> ft.Container:
    return ft.Container(
        width=DOT_SIZE,
        height=DOT_SIZE,
        border_radius=99,
        bgcolor=color if filled else None,
        border=None if filled else ft.Border.all(1.5, COLORS.border_strong),
        tooltip=tooltip,
    )


def _quality_colour(state: QualityState) -> str:
    return {
        QualityState.APPROVED: COLORS.success,
        QualityState.ERRORS: COLORS.error,
        QualityState.STALE: COLORS.warning,
        QualityState.WARNINGS: COLORS.warning,
        QualityState.CLEAN: COLORS.text_muted,
    }.get(state, COLORS.border_strong)


def _step_dots(progress: AnimationProgress) -> ft.Row:
    dots: list[ft.Control] = []
    for step in PIPELINE_STEPS:
        if step.key == "approved":
            state = progress.quality
            filled = state is not QualityState.UNREVIEWED
            dots.append(_dot(_quality_colour(state), filled=filled, tooltip=state.label))
            continue
        done = progress.done(step.key)
        tip = step.label if done else f"{step.label}: not yet"
        dots.append(_dot(COLORS.success, filled=done, tooltip=tip))
    return ft.Row(controls=dots, spacing=6, tight=True)


# ------------------------------------------------------------------ entry


def build_dashboard(app: "FactoryApp") -> ft.Control:
    project = app.current_project
    if project is None:
        return _build_welcome(app)
    return _build_project(app, project)


# ------------------------------------------------------------------ no project


def _build_welcome(app: "FactoryApp") -> ft.Control:
    header = page_header(
        "Dashboard",
        "Open a project to see how far each animation has come.",
    )

    flow: list[ft.Control] = []
    for index, step in enumerate(PIPELINE_STEPS):
        flow.append(
            ft.Row(
                controls=[
                    ft.Container(
                        width=30,
                        height=30,
                        border_radius=99,
                        border=ft.Border.all(1, COLORS.border_strong),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(step.icon, size=15, color=COLORS.text_muted),
                    ),
                    ft.Column(
                        controls=[
                            ft.Text(
                                step.label, size=13, weight=ft.FontWeight.W_600, color=COLORS.text
                            ),
                            ft.Text(step.caption, size=12, color=COLORS.text_muted),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
        )
        if index < len(PIPELINE_STEPS) - 1:
            flow.append(
                ft.Container(
                    width=1,
                    height=14,
                    bgcolor=COLORS.border_strong,
                    margin=ft.Margin.only(left=15),
                )
            )

    welcome = card(
        ft.Column(
            controls=[
                ft.Text(
                    "Start a project", size=22, weight=ft.FontWeight.W_600, color=COLORS.text
                ),
                ft.Text(
                    "A project holds your characters, their animations and every file made "
                    "from them. Set the frame size, frame rate and export format when you "
                    "create it, or open one you already have.",
                    size=13,
                    color=COLORS.text_muted,
                ),
                ft.Row(
                    controls=[
                        primary_button(
                            "New project", icon=ft.Icons.ADD, on_click=app.request_new_project
                        ),
                        secondary_button(
                            "Open project",
                            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                            on_click=app.request_open_project,
                        ),
                        ghost_button(
                            "Import project.json",
                            icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                            on_click=app.request_import_project,
                        ),
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=8,
                ),
                ft.Container(height=10),
                ft.Text("How work flows", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Column(controls=flow, spacing=4, tight=True),
            ],
            spacing=12,
            tight=True,
        ),
        padding=28,
        expand=True,
    )

    rail = inspector(_recent_projects_section(app), width=INSPECTOR_WIDTH + 40)

    return ft.Column(
        controls=[
            header,
            ft.Row(
                controls=[welcome, rail],
                spacing=16,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        ],
        spacing=18,
        tight=True,
    )


# ------------------------------------------------------------------ project open


def _build_project(app: "FactoryApp", project: Project) -> ft.Control:
    progress = collect_progress(project)

    subtitle_parts = [
        _plural(project.character_count, "character"),
        _plural(project.animation_count, "animation"),
        _plural(project.processed_frame_count, "frame"),
    ]
    subtitle = ", ".join(subtitle_parts) + "."

    header = page_header(
        project.name,
        subtitle,
        actions=[
            ghost_button(
                "New project", icon=ft.Icons.ADD, on_click=app.request_new_project
            ),
            ghost_button(
                "Open project",
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                on_click=app.request_open_project,
            ),
            ghost_button(
                "Import project.json",
                icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                on_click=app.request_import_project,
            ),
        ],
    )

    main = ft.Column(
        controls=[
            _pipeline_card(app, progress),
            _board_card(app, project, progress),
            _recents_card(app, project),
        ],
        spacing=16,
        tight=True,
        expand=True,
    )
    rail = inspector(
        _next_step_section(app, project, progress),
        divider(),
        _jobs_section(project),
        divider(),
        _project_section(app, project, progress),
        width=INSPECTOR_WIDTH,
        spacing=18,
    )
    return ft.Column(
        controls=[
            header,
            ft.Row(
                controls=[main, rail],
                spacing=16,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        ],
        spacing=18,
        tight=True,
    )


def _pipeline_card(app: "FactoryApp", progress: list[AnimationProgress]) -> ft.Control:
    total = len(progress)
    steps: list[ft.Control] = []
    for index, step in enumerate(PIPELINE_STEPS):
        count = sum(1 for item in progress if item.done(step.key))
        complete = total > 0 and count == total
        value = (count / total) if total else 0.0
        steps.append(
            ft.Container(
                expand=True,
                padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                border_radius=10,
                ink=True,
                on_click=partial(_go, app, step.section_id),
                tooltip=f"Go to {get_section(step.section_id).label}",
                content=ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                ft.Icon(
                                    ft.Icons.CHECK_CIRCLE if complete else step.icon,
                                    size=15,
                                    color=COLORS.success if complete else COLORS.text_muted,
                                ),
                                ft.Text(
                                    step.label,
                                    size=12,
                                    color=COLORS.text_muted,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True,
                                ),
                            ],
                            spacing=6,
                        ),
                        big_number(count, f"of {total}", size=30),
                        ft.ProgressBar(
                            value=value,
                            bar_height=3,
                            color=COLORS.success,
                            bgcolor=COLORS.border,
                            border_radius=99,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
            )
        )
        if index < len(PIPELINE_STEPS) - 1:
            steps.append(ft.Icon(ft.Icons.CHEVRON_RIGHT, size=16, color=COLORS.text_dim))

    return card(
        ft.Column(
            controls=[
                ft.Text("Pipeline", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Row(
                    controls=steps,
                    spacing=2,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=8,
            tight=True,
        ),
        padding=ft.Padding.only(left=18, right=18, top=16, bottom=12),
    )


def _animation_row(app: "FactoryApp", item: AnimationProgress) -> ft.Control:
    animation = item.animation
    next_step = item.next_step
    if item.quality is QualityState.ERRORS:
        next_text, next_colour = "Fix quality errors", COLORS.error
    elif next_step is None:
        next_text, next_colour = "Ready in Godot", COLORS.success
    else:
        next_text, next_colour = next_step.action, COLORS.text_muted

    frames = len(animation.frames)
    meta = f"{_plural(frames, 'frame')}, {animation.fps} fps" if frames else "No frames yet"
    return ft.Container(
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        border_radius=8,
        ink=True,
        on_click=partial(_open_animation, app, item.character.id, animation.id),
        tooltip="Open in Animation Studio",
        content=ft.Row(
            controls=[
                ft.Text(
                    animation.name,
                    size=13,
                    color=COLORS.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                ft.Text(meta, size=12, color=COLORS.text_dim, width=130),
                _step_dots(item),
                ft.Text(
                    next_text,
                    size=12,
                    color=next_colour,
                    width=140,
                    text_align=ft.TextAlign.RIGHT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


def _board_card(
    app: "FactoryApp", project: Project, progress: list[AnimationProgress]
) -> ft.Control:
    title = ft.Row(
        controls=[
            ft.Text("Animations", size=13, weight=ft.FontWeight.W_600, color=COLORS.text, expand=True),
            ghost_button(
                "New character",
                icon=ft.Icons.PERSON_ADD_ALT_OUTLINED,
                on_click=app.request_new_character,
                height=32,
            ),
        ],
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    if not project.characters:
        body: ft.Control = empty_state(
            icon=ft.Icons.GROUPS_OUTLINED,
            title="No characters yet",
            message="Add a character, then import frames for its first animation.",
            actions=[
                primary_button(
                    "New character", icon=ft.Icons.ADD, on_click=app.request_new_character
                ),
                secondary_button(
                    "Go to Characters",
                    icon=ft.Icons.GROUPS_OUTLINED,
                    on_click=partial(_go, app, "characters"),
                ),
            ],
            compact=True,
        )
        return card(ft.Column(controls=[title, body], spacing=8, tight=True), padding=18)

    by_character: dict[str, list[AnimationProgress]] = {}
    for item in progress:
        by_character.setdefault(item.character.id, []).append(item)

    groups: list[ft.Control] = []
    for character in project.characters:
        items = by_character.get(character.id, [])
        ready = sum(1 for item in items if item.next_step is None)
        summary = (
            f"{ready} of {len(items)} ready" if items else "No animations yet"
        )
        group: list[ft.Control] = [
            ft.Row(
                controls=[
                    ft.Text(
                        character.name,
                        size=14,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(summary, size=12, color=COLORS.text_dim, expand=True),
                    compact_text_button(
                        "Add animation",
                        icon=ft.Icons.ADD,
                        on_click=partial(app.request_new_animation, character.id),
                    ),
                    compact_text_button(
                        "Open character",
                        on_click=partial(_open_character, app, character.id),
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        group.extend(_animation_row(app, item) for item in items)
        groups.append(
            ft.Container(
                content=ft.Column(controls=group, spacing=2, tight=True),
                padding=ft.Padding.only(left=10, top=4, bottom=4),
            )
        )

    legend = ft.Text(
        "Dots follow the pipeline: frames, processed, quality, sheet, export. "
        "Click a row to open it in the Animation Studio.",
        size=11,
        color=COLORS.text_dim,
    )
    return card(
        ft.Column(controls=[title, *groups, legend], spacing=10, tight=True),
        padding=18,
    )


def _next_step_section(
    app: "FactoryApp", project: Project, progress: list[AnimationProgress]
) -> ft.Control:
    if not project.characters:
        return section(
            "Up next",
            ft.Text("Create a character to start.", size=13, color=COLORS.text_muted),
            primary_button("New character", icon=ft.Icons.ADD, on_click=app.request_new_character),
        )
    if not progress:
        return section(
            "Up next",
            ft.Text("Add an animation to a character.", size=13, color=COLORS.text_muted),
            primary_button(
                "Go to Characters",
                icon=ft.Icons.GROUPS_OUTLINED,
                on_click=partial(_go, app, "characters"),
            ),
        )

    controls: list[ft.Control] = []
    errors = sum(1 for item in progress if item.quality is QualityState.ERRORS)
    stale = sum(1 for item in progress if item.quality is QualityState.STALE)

    first: PipelineStep | None = None
    waiting = 0
    for step in PIPELINE_STEPS:
        waiting = sum(1 for item in progress if not item.done(step.key))
        if waiting:
            first = step
            break

    if first is None:
        controls.append(
            ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CHECK_CIRCLE, size=16, color=COLORS.success),
                    ft.Text(
                        "Every animation is in the Godot export.",
                        size=13,
                        color=COLORS.text,
                        expand=True,
                    ),
                ],
                spacing=8,
            )
        )
    else:
        controls.append(
            ft.Text(
                (
                    f"1 animation {first.todo[0]}."
                    if waiting == 1
                    else f"{waiting} of {len(progress)} animations {first.todo[1]}."
                ),
                size=13,
                color=COLORS.text_muted,
            )
        )
        controls.append(
            primary_button(
                first.action,
                icon=first.icon,
                on_click=partial(_go, app, first.section_id),
            )
        )
    if errors:
        controls.append(
            ft.Text(
                f"{_plural(errors, 'animation')} {'has' if errors == 1 else 'have'} "
                "quality errors to look at.",
                size=12,
                color=COLORS.error,
            )
        )
    if stale:
        controls.append(
            ft.Text(
                f"{_plural(stale, 'quality report')} {'is' if stale == 1 else 'are'} out of date. "
                "Run the checks again.",
                size=12,
                color=COLORS.warning,
            )
        )
    return section("Up next", *controls)


def _job_row(job: ProcessingJob) -> ft.Control:
    icon, colour = _JOB_STYLES.get(job.status, _JOB_STYLES[JobStatus.PENDING])
    stage = job.stage.replace("_", " ").strip().capitalize() or "Job"
    details = f"{stage}, {job.status.label.lower()}"
    if job.progress > 0 and job.status in (JobStatus.RUNNING, JobStatus.PENDING):
        details += f", {int(round(job.progress * 100))}%"
    if job.error:
        details += f". {job.error}"
    return ft.Row(
        controls=[
            ft.Icon(icon, size=16, color=colour),
            ft.Column(
                controls=[
                    ft.Text(
                        job.label,
                        size=12,
                        color=COLORS.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(
                        details,
                        size=11,
                        color=COLORS.text_dim,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=1,
                tight=True,
                expand=True,
            ),
        ],
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


def _jobs_section(project: Project) -> ft.Control:
    pending = project.pending_job_count
    title = ft.Row(
        controls=[
            ft.Text("Background jobs", size=13, weight=ft.FontWeight.W_600, color=COLORS.text, expand=True),
            *(
                [badge(f"{pending} running", color=COLORS.info, bgcolor=COLORS.info_soft)]
                if pending
                else []
            ),
        ],
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    if not project.processing_jobs:
        return ft.Column(
            controls=[
                title,
                ft.Text(
                    "Nothing running. Processing, sheet and export jobs show up here.",
                    size=12,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=8,
            tight=True,
        )
    jobs = sorted(project.processing_jobs, key=lambda job: job.created_at, reverse=True)
    return ft.Column(
        controls=[title, *(_job_row(job) for job in jobs[:RECENT_JOB_LIMIT])],
        spacing=10,
        tight=True,
    )


def _project_section(
    app: "FactoryApp", project: Project, progress: list[AnimationProgress]
) -> ft.Control:
    approved = sum(1 for item in progress if item.approved)
    folder = str(project.directory) if project.directory is not None else "Not saved yet"
    facts = ft.Column(
        controls=[
            _fact("Frame size", f"{project.frame_width}×{project.frame_height} px"),
            _fact("Frame rate", f"{project.default_fps} fps"),
            _fact("Export format", project.default_export_format.label),
            _fact("Engine", project.target_engine.label),
            _fact("Quality approved", f"{approved} of {len(progress)}"),
            _fact("Created", _format_timestamp(project.created_at)),
            _fact("Updated", _format_timestamp(project.updated_at)),
        ],
        spacing=6,
        tight=True,
    )
    path = ft.Container(
        tooltip=folder,
        content=ft.Text(
            folder,
            size=11,
            color=COLORS.text_dim,
            selectable=True,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        ),
    )
    actions = ft.Row(
        controls=[
            secondary_button(
                "Save project", icon=ft.Icons.SAVE_OUTLINED, on_click=app.request_save_project
            ),
            ghost_button(
                "Duplicate",
                icon=ft.Icons.CONTENT_COPY_OUTLINED,
                on_click=app.request_duplicate_project,
                tooltip="Duplicate project",
            ),
            ghost_button(
                "Close",
                icon=ft.Icons.CLOSE,
                on_click=app.request_close_project,
                tooltip="Close project",
            ),
        ],
        spacing=4,
        wrap=True,
        run_spacing=6,
    )
    controls: list[ft.Control] = []
    if project.description.strip():
        controls.append(
            ft.Text(project.description.strip(), size=12, color=COLORS.text_muted, max_lines=4)
        )
    controls.extend([facts, path, actions])
    return section("Project", *controls)


# ------------------------------------------------------------------ recents


def _recent_project_row(app: "FactoryApp", entry: RecentProject) -> ft.Control:
    path = Path(entry.path).expanduser()
    exists = (path / PROJECT_FILE_NAME).is_file()
    name_row: list[ft.Control] = [
        ft.Text(
            entry.name or path.name or "Untitled project",
            size=13,
            color=COLORS.text if exists else COLORS.text_muted,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
    ]
    if not exists:
        name_row.append(badge("Missing", color=COLORS.error, bgcolor=COLORS.error_soft))
    return ft.Row(
        controls=[
            ft.Container(
                expand=True,
                tooltip=str(entry.path),
                content=ft.Column(
                    controls=[
                        ft.Row(controls=name_row, spacing=6),
                        ft.Text(
                            f"Opened {_format_timestamp(entry.last_opened)}",
                            size=11,
                            color=COLORS.text_dim,
                            max_lines=1,
                        ),
                    ],
                    spacing=1,
                    tight=True,
                ),
            ),
            compact_text_button(
                "Open",
                on_click=partial(app.request_open_recent, entry.path),
                disabled=not exists,
            ),
            icon_button(
                ft.Icons.CLOSE,
                tooltip="Remove from recent projects (files stay on disk)",
                on_click=partial(app.request_remove_recent, entry.path),
                color=COLORS.text_dim,
            ),
        ],
        spacing=4,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _recent_projects_section(app: "FactoryApp") -> ft.Control:
    entries = app.settings_store.settings.recent_projects
    if not entries:
        return section(
            "Recent projects",
            ft.Text(
                "Projects you create, open or import show up here.",
                size=12,
                color=COLORS.text_dim,
            ),
        )
    rows = [_recent_project_row(app, entry) for entry in entries[:RECENT_PROJECT_LIMIT]]
    note = (
        f"Showing {RECENT_PROJECT_LIMIT} of {len(entries)}."
        if len(entries) > RECENT_PROJECT_LIMIT
        else "Removing one only takes it off this list."
    )
    return section(
        "Recent projects",
        ft.Column(controls=rows, spacing=6, tight=True),
        note=note,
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
    detail = (
        f"{_plural(record.animation_count, 'animation')}, "
        f"{_plural(record.frame_count, 'frame')}, {record.format.label.lower()}"
    )
    return ft.Row(
        controls=[
            ft.Column(
                controls=[
                    ft.Text(
                        _export_title(record),
                        size=13,
                        color=COLORS.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(
                        detail,
                        size=11,
                        color=COLORS.text_dim,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=1,
                tight=True,
                expand=True,
            ),
            ft.Text(_format_timestamp(record.created_at), size=11, color=COLORS.text_dim),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _recent_exports_section(project: Project) -> ft.Control:
    exports = project.recent_exports(limit=RECENT_EXPORT_LIMIT)
    if not exports:
        return section(
            "Recent exports",
            ft.Text(
                "Nothing exported yet. Godot exports show up here.",
                size=12,
                color=COLORS.text_dim,
            ),
        )
    return section(
        "Recent exports",
        ft.Column(controls=[_recent_export_row(record) for record in exports], spacing=8, tight=True),
    )


def _recents_card(app: "FactoryApp", project: Project) -> ft.Control:
    return card(
        ft.Row(
            controls=[
                ft.Container(content=_recent_exports_section(project), expand=True),
                ft.Container(content=_recent_projects_section(app), expand=True),
            ],
            spacing=36,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=18,
    )
