"""Godot Export: selection, QC gate, background export, validation summary."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import re
import threading
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core import godot_export_service, processing_service, quality_service
from ...core.godot_export_service import (
    ExportResult,
    ExportTarget,
    export_root_for,
    planned_export_paths,
)
from ...core.models import (
    Animation,
    Character,
    GodotExportMethod,
    JobStatus,
    ProcessingJob,
    Project,
    utcnow,
)
from ...core.project_manager import ProjectError
from ...core.quality_service import QualityState
from ...processing.errors import ExportError, ProcessingCancelled, ProcessingError
from ...ui.components.primitives import (
    badge,
    big_number,
    card,
    card_header,
    empty_state,
    form_error_text,
    ghost_button,
    icon_chip,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
    segmented_control,
    set_form_error,
    toggle_chip,
)
from ...ui.theme import COLORS
from ..projects.dialogs import ConfirmDialog

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

_QUALITY_STYLE: dict[QualityState, tuple[str, str]] = {
    QualityState.UNREVIEWED: (COLORS.text_muted, COLORS.surface_alt),
    QualityState.STALE: (COLORS.warning, COLORS.warning_soft),
    QualityState.ERRORS: (COLORS.error, COLORS.error_soft),
    QualityState.APPROVED: (COLORS.success, COLORS.success_soft),
    QualityState.WARNINGS: (COLORS.warning, COLORS.warning_soft),
    QualityState.CLEAN: (COLORS.info, COLORS.info_soft),
}


_METHOD_LABELS: dict[GodotExportMethod, str] = {
    GodotExportMethod.INDIVIDUAL_FRAMES: "Frames",
    GodotExportMethod.SPRITE_SHEETS: "Sheets",
    GodotExportMethod.BOTH: "Both",
}

_METHOD_NOTES: dict[GodotExportMethod, str] = {
    GodotExportMethod.INDIVIDUAL_FRAMES: (
        "One PNG per frame. Each character's SpriteFrames resource points at the frame files."
    ),
    GodotExportMethod.SPRITE_SHEETS: (
        "One sheet per animation. The SpriteFrames resource uses regions of each sheet."
    ),
    GodotExportMethod.BOTH: (
        "Writes frame PNGs and sheets. The SpriteFrames resource uses the sheets."
    ),
}

_FRAME_FILE = re.compile(r"^frame_\d+\.png$")
_TREE_ROW_LIMIT = 80


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _format_when(value: datetime) -> str:
    try:
        local = value.astimezone()
    except (ValueError, OSError):
        local = value
    return f"{local.day} {local.strftime('%b %Y, %H:%M')}"


def _tree_icon(name: str) -> ft.IconData:
    if name.endswith(".png"):
        return ft.Icons.IMAGE_OUTLINED
    if name.endswith(".gd"):
        return ft.Icons.CODE_ROUNDED
    return ft.Icons.DESCRIPTION_OUTLINED


def _build_tree(paths: tuple[str, ...] | list[str]) -> dict:
    """Nest relative paths into folders (dict) and files (None)."""
    root: dict = {}
    for path in paths:
        node = root
        parts = path.split("/")
        for part in parts[:-1]:
            child = node.setdefault(part + "/", {})
            node = child
        node.setdefault(parts[-1], None)
    return root


def _tree_rows(node: dict, depth: int = 0) -> list[tuple[int, str, str, bool]]:
    """Flatten a tree into (depth, label, detail, is_folder) rows.

    Folders come first; runs of frame_NNNN.png collapse into one row so a
    long animation does not bury the rest of the tree.
    """
    rows: list[tuple[int, str, str, bool]] = []
    folders = sorted(key for key, value in node.items() if isinstance(value, dict))
    files = sorted(key for key, value in node.items() if value is None)
    for folder in folders:
        rows.append((depth, folder, "", True))
        rows.extend(_tree_rows(node[folder], depth + 1))
    frames = [name for name in files if _FRAME_FILE.match(name)]
    others = [name for name in files if not _FRAME_FILE.match(name)]
    if len(frames) > 2:
        rows.append((depth, f"{frames[0]} … {frames[-1]}", _plural(len(frames), "frame"), False))
    else:
        others = sorted(others + frames)
    for name in others:
        rows.append((depth, name, "", False))
    return rows


def _find_animation(project: Project, character_id: str, animation_id: str) -> Animation | None:
    for character in project.characters:
        if character.id != character_id:
            continue
        for animation in character.animations:
            if animation.id == animation_id:
                return animation
    return None


def _clip(value: str, limit: int = 1200) -> str:
    text = value.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _open_in_file_manager(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    command = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
    subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class GodotExportView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self._disposed = False
        self._busy = False
        self._run_token = 0
        self._cancel_event: threading.Event | None = None
        self._progress_value = 0.0
        self._selected: set[tuple[str, str]] = set()
        self._quality_info: dict[tuple[str, str], tuple[QualityState, int, int]] = {}
        self._anim_checkboxes: dict[tuple[str, str], ft.Checkbox] = {}
        self._char_checkboxes: dict[str, ft.Checkbox] = {}
        self._godot_available = shutil.which("godot") is not None
        self._last_result: ExportResult | None = None

        self.export_button = primary_button(
            "Export to Godot", icon=ft.Icons.ROCKET_LAUNCH, on_click=self._on_export
        )
        self._progress_bar = ft.ProgressBar(
            value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt
        )
        self._progress_label = ft.Text("", size=12, color=COLORS.text_muted, expand=True)
        self._cancel_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self._progress_row = ft.Column(
            controls=[
                self._progress_bar,
                ft.Row(
                    controls=[self._progress_label, self._cancel_button],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=8,
            tight=True,
            visible=False,
        )
        self._error_text = form_error_text()
        self._feedback_text = ft.Text("", size=12, color=COLORS.info, visible=False)
        self._qc_host = ft.Container(visible=False)
        self._preview_host = ft.Container()
        self._result_host = ft.Container(visible=False)
        self._history_host = ft.Container(visible=False)
        self._method_note = ft.Text("", size=11, color=COLORS.text_dim)
        self._animations_readout = big_number("0", "animations", size=26)
        self._frames_readout = big_number("0", "frames", size=26)
        self._files_readout = big_number("0", "files", size=26)

    # ------------------------------------------------------------------ build

    def _eligible(self, character: Character) -> list[Animation]:
        return [animation for animation in character.animations if animation.frames]

    def _init_selection(self, project: Project) -> None:
        for character in project.characters:
            for animation in character.animations:
                key = (character.id, animation.id)
                try:
                    state = quality_service.animation_quality_state(
                        project, character.id, animation.id
                    )
                except ProjectError:
                    state = QualityState.UNREVIEWED
                report = animation.quality_report
                if state not in (QualityState.UNREVIEWED, QualityState.STALE) and report is not None:
                    info = (state, report.error_count, report.warning_count)
                else:
                    info = (state, 0, 0)
                self._quality_info[key] = info
                if animation.frames:
                    self._selected.add(key)

    def _method_value(self) -> str:
        control = getattr(self, "method_control", None)
        values = list(getattr(control, "selected", None) or [])
        if values:
            return str(values[0])
        if self.project is not None:
            return self.project.godot_export_method.value
        return GodotExportMethod.BOTH.value

    def _build_inspector(self, project: Project) -> ft.Control:
        self.method_control = segmented_control(
            options=[(method.value, _METHOD_LABELS[method]) for method in GodotExportMethod],
            selected=project.godot_export_method.value,
            on_change=self._on_method_change,
            tooltip="What the export writes for each animation",
            expand=True,
        )
        self.godot_chip = toggle_chip(
            "Check in Godot",
            selected=self._godot_available,
            icon=ft.Icons.VERIFIED_OUTLINED,
            tooltip=(
                "Open the export in Godot headless after writing it"
                if self._godot_available
                else "Godot was not found on PATH"
            ),
        )
        godot_note = (
            "Structural checks always run. Godot headless also loads the export."
            if self._godot_available
            else "Godot was not found on PATH, so only structural checks run."
        )
        return inspector(
            section(
                "Method",
                ft.Row(controls=[self.method_control]),
                self._method_note,
            ),
            section(
                "Checks",
                ft.Row(controls=[self.godot_chip]),
                note=godot_note,
            ),
            section(
                "This export",
                ft.Row(
                    controls=[self._animations_readout, self._frames_readout],
                    spacing=18,
                    wrap=True,
                    run_spacing=6,
                ),
                self._files_readout,
            ),
            self._qc_host,
            ft.Row(controls=[ft.Container(content=self.export_button, expand=True)]),
            self._progress_row,
            self._error_text,
            self._feedback_text,
            spacing=18,
        )

    def _build_output_card(self, project: Project) -> ft.Control:
        try:
            root_text = str(export_root_for(project))
        except ProjectError as exc:
            root_text = str(exc)
        return card(
            ft.Column(
                controls=[
                    card_header(
                        "Planned output",
                        "Files are written to a staging folder and only replace the "
                        "previous export after they pass validation.",
                    ),
                    ft.Text(
                        root_text,
                        size=11,
                        color=COLORS.text_dim,
                        selectable=True,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    self._preview_host,
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
        )

    def _quality_badge(self, key: tuple[str, str]) -> ft.Control:
        state, errors, warnings = self._quality_info.get(
            key, (QualityState.UNREVIEWED, 0, 0)
        )
        color, bgcolor = _QUALITY_STYLE[state]
        label = state.label
        counts = [
            text
            for count, text in (
                (errors, _plural(errors, "error")),
                (warnings, _plural(warnings, "warning")),
            )
            if count
        ]
        if counts:
            label += f", {' and '.join(counts)}"
        return badge(label, color=color, bgcolor=bgcolor)

    def _animation_row(self, character: Character, animation: Animation) -> ft.Control:
        key = (character.id, animation.id)
        has_frames = bool(animation.frames)
        checkbox = ft.Checkbox(
            value=key in self._selected,
            disabled=not has_frames,
            active_color=COLORS.accent,
            on_change=partial(self._on_anim_toggle, character.id, animation.id),
        )
        self._anim_checkboxes[key] = checkbox
        frame_count = len(animation.frames)
        if has_frames:
            detail = ft.Text(
                f"{_plural(frame_count, 'frame')}, {animation.fps} fps, "
                f"{'loops' if animation.loop else 'plays once'}, "
                f"{animation.playback_direction.label.lower()}",
                size=11,
                color=COLORS.text_dim,
            )
        else:
            detail = ft.Text(
                "No frames yet, so it can't be exported. Import frames first.",
                size=11,
                color=COLORS.warning,
            )
        return ft.Container(
            padding=ft.Padding.only(left=28, top=2, bottom=2),
            content=ft.Row(
                controls=[
                    checkbox,
                    ft.Column(
                        controls=[
                            ft.Text(
                                animation.name,
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text if has_frames else COLORS.text_dim,
                            ),
                            detail,
                        ],
                        spacing=1,
                        tight=True,
                        expand=True,
                    ),
                    self._quality_badge(key),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _build_selection_card(self, project: Project) -> ft.Control:
        self._select_all_button = ghost_button(
            "Select all", icon=ft.Icons.CHECKLIST, on_click=self._select_all, color=COLORS.accent
        )
        self._clear_button = ghost_button(
            "Clear", icon=ft.Icons.CLEAR_ALL, on_click=self._clear_selection
        )
        rows: list[ft.Control] = []
        for char_index, character in enumerate(project.characters):
            if char_index:
                rows.append(ft.Divider(height=1, thickness=1, color=COLORS.border))
            eligible = self._eligible(character)
            char_cb = ft.Checkbox(
                value=bool(eligible) and all(
                    (character.id, animation.id) in self._selected for animation in eligible
                ),
                disabled=not eligible,
                active_color=COLORS.accent,
                on_change=partial(self._on_char_toggle, character.id),
            )
            self._char_checkboxes[character.id] = char_cb
            trailing: ft.Control = ft.Text(
                _plural(len(character.animations), "animation"),
                size=12,
                color=COLORS.text_muted,
            )
            if not eligible:
                trailing = badge("No frames", color=COLORS.warning, bgcolor=COLORS.warning_soft)
            rows.append(
                ft.Row(
                    controls=[
                        char_cb,
                        ft.Text(
                            character.name,
                            size=14,
                            weight=ft.FontWeight.W_600,
                            color=COLORS.text,
                            expand=True,
                        ),
                        trailing,
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            if character.animations:
                for animation in character.animations:
                    rows.append(self._animation_row(character, animation))
            else:
                rows.append(
                    ft.Container(
                        padding=ft.Padding.only(left=28, top=2, bottom=2),
                        content=ft.Text(
                            "No animations yet.", size=12, color=COLORS.text_dim
                        ),
                    )
                )
        if not rows:
            body: ft.Control = ft.Text(
                "No animations yet. Add a character and an animation first.",
                size=12,
                color=COLORS.text_muted,
            )
        else:
            body = ft.Column(controls=rows, spacing=6, tight=True)
        return card(
            ft.Column(
                controls=[
                    card_header(
                        "Animations",
                        "Tick what goes into this export. Only animations with frames "
                        "can be exported.",
                        trailing=ft.Row(
                            controls=[self._select_all_button, self._clear_button],
                            spacing=2,
                            tight=True,
                        ),
                    ),
                    body,
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
        )

    def _update_history(self) -> None:
        project = self.project
        records = project.recent_exports(6) if project is not None else []
        if not records:
            self._history_host.visible = False
            self._history_host.content = None
            return
        rows: list[ft.Control] = []
        for record in records:
            names = ", ".join(record.character_names) or "No characters"
            rows.append(
                ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.HISTORY_ROUNDED, size=16, color=COLORS.text_dim),
                        ft.Column(
                            controls=[
                                ft.Text(
                                    f"{record.format.label}: "
                                    f"{_plural(record.animation_count, 'animation')}, "
                                    f"{_plural(record.frame_count, 'frame')}",
                                    size=12,
                                    color=COLORS.text,
                                ),
                                ft.Text(
                                    names,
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
                        ft.Text(
                            _format_when(record.created_at), size=11, color=COLORS.text_muted
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
        self._history_host.content = ft.Container(
            content=section("Recent exports", *rows),
            padding=ft.Padding.symmetric(horizontal=4, vertical=4),
        )
        self._history_host.visible = True

    def build(self) -> ft.Control:
        project = self.project
        subtitle = (
            "Turn approved animations into Godot 4 SpriteFrames, with a setup script "
            "and metadata."
        )
        if project is None:
            return ft.Column(
                controls=[
                    page_header("Godot Export", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.ROCKET_LAUNCH_OUTLINED,
                            title="No project open",
                            message="Create or open a project to export Godot assets.",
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
        if not project.characters:
            return ft.Column(
                controls=[
                    page_header("Godot Export", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.GROUPS_OUTLINED,
                            title="No characters yet",
                            message="Create a character with animations and frames before exporting.",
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
        self._init_selection(project)
        settings = self._build_inspector(project)
        selection_card = self._build_selection_card(project)
        output_card = self._build_output_card(project)
        self._update_history()
        self.export_button.disabled = not self._selected
        self._set_busy_controls()
        root = ft.Column(
            controls=[
                page_header(
                    "Godot Export",
                    subtitle,
                    actions=[
                        ghost_button(
                            "Open export folder",
                            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                            on_click=self._open_export_folder,
                        )
                    ],
                ),
                ft.Row(
                    controls=[
                        ft.Column(
                            controls=[
                                self._result_host,
                                selection_card,
                                output_card,
                                self._history_host,
                            ],
                            spacing=16,
                            tight=True,
                            expand=True,
                        ),
                        settings,
                    ],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=16,
            tight=True,
        )
        self._update_summary_ui(refresh_page=False)
        return root

    def _go_characters(self, _event: object = None) -> None:
        self.app.navigate("characters")

    # --------------------------------------------------------------- controls

    def _selected_targets(self) -> list[ExportTarget]:
        project = self.project
        if project is None:
            return []
        targets: list[ExportTarget] = []
        for character in project.characters:
            for animation in character.animations:
                if (character.id, animation.id) in self._selected and animation.frames:
                    targets.append(ExportTarget(character.id, animation.id))
        return targets

    def _on_method_change(self, _event: object = None) -> None:
        if self._busy or self._disposed:
            return
        self._set_error(None)
        self._update_summary_ui(refresh_page=True)

    def _on_anim_toggle(self, character_id: str, animation_id: str, event: object) -> None:
        if self._busy or self._disposed:
            return
        checkbox = self._anim_checkboxes.get((character_id, animation_id))
        if checkbox is None:
            return
        value = bool(getattr(event, "control", None).value) if getattr(event, "control", None) else bool(checkbox.value)
        key = (character_id, animation_id)
        if value:
            self._selected.add(key)
        else:
            self._selected.discard(key)
        self._set_error(None)
        self._update_summary_ui(refresh_page=True)

    def _on_char_toggle(self, character_id: str, event: object) -> None:
        if self._busy or self._disposed or self.project is None:
            return
        value = bool(getattr(event, "control", None).value) if getattr(event, "control", None) else False
        character = next(
            (item for item in self.project.characters if item.id == character_id), None
        )
        if character is None:
            return
        for animation in self._eligible(character):
            key = (character.id, animation.id)
            if value:
                self._selected.add(key)
            else:
                self._selected.discard(key)
            checkbox = self._anim_checkboxes.get(key)
            if checkbox is not None:
                checkbox.value = value
        self._set_error(None)
        self._update_summary_ui(refresh_page=True)

    def _select_all(self, _event: object = None) -> None:
        if self._busy or self._disposed or self.project is None:
            return
        for character in self.project.characters:
            for animation in self._eligible(character):
                self._selected.add((character.id, animation.id))
        self._set_error(None)
        self._update_summary_ui(refresh_page=True)

    def _clear_selection(self, _event: object = None) -> None:
        if self._busy or self._disposed:
            return
        self._selected.clear()
        self._set_error(None)
        self._update_summary_ui(refresh_page=True)

    def _update_selection_controls(self) -> None:
        project = self.project
        if project is None:
            return
        any_eligible = False
        for character in project.characters:
            eligible = self._eligible(character)
            any_eligible = any_eligible or bool(eligible)
            char_cb = self._char_checkboxes.get(character.id)
            if char_cb is not None:
                char_cb.value = bool(eligible) and all(
                    (character.id, animation.id) in self._selected for animation in eligible
                )
                char_cb.disabled = self._busy or not eligible
            for animation in character.animations:
                key = (character.id, animation.id)
                checkbox = self._anim_checkboxes.get(key)
                if checkbox is not None:
                    checkbox.value = key in self._selected and bool(animation.frames)
                    checkbox.disabled = self._busy or not animation.frames
        if hasattr(self, "_select_all_button"):
            self._select_all_button.disabled = self._busy or not any_eligible
        if hasattr(self, "_clear_button"):
            self._clear_button.disabled = self._busy or not self._selected
        self.export_button.disabled = self._busy or not self._selected

    def _update_qc_ui(self) -> None:
        project = self.project
        if project is None or not self._selected:
            self._qc_host.visible = False
            self._qc_host.content = None
            return
        selected = self._selected_targets()
        if not selected:
            self._qc_host.visible = False
            self._qc_host.content = None
            return
        unapproved: list[QualityState] = []
        errors = 0
        warnings = 0
        for target in selected:
            key = (target.character_id, target.animation_id)
            state, err_count, warn_count = self._quality_info.get(
                key, (QualityState.UNREVIEWED, 0, 0)
            )
            if state is not QualityState.APPROVED:
                unapproved.append(state)
            errors += err_count
            warnings += warn_count
        if not unapproved:
            self._qc_host.content = ft.Container(
                content=ft.Row(
                    controls=[
                        icon_chip(
                            ft.Icons.VERIFIED_OUTLINED,
                            color=COLORS.success,
                            bgcolor=COLORS.success_soft,
                            size=30,
                        ),
                        ft.Text(
                            "All selected animations are approved."
                            if len(selected) != 1
                            else "The selected animation is approved.",
                            size=12,
                            color=COLORS.text_muted,
                            expand=True,
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                bgcolor=COLORS.surface_alt,
                border_radius=10,
            )
            self._qc_host.visible = True
            return
        if len(unapproved) == len(selected):
            who = "None of the selected animations is" if len(selected) > 1 else "This animation isn't"
            message = f"{who} approved in Quality Control yet."
        else:
            message = (
                f"{len(unapproved)} of {len(selected)} selected animations "
                "aren't approved in Quality Control yet."
            )
        found = []
        if errors:
            found.append(f"{errors} error{'s' if errors != 1 else ''}")
        if warnings:
            found.append(f"{warnings} warning{'s' if warnings != 1 else ''}")
        if found:
            message += f" Their reports list {' and '.join(found)}."
        message += " You'll be asked to confirm before exporting."
        self._qc_host.content = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER, size=18, color=COLORS.warning),
                    ft.Column(
                        controls=[
                            ft.Text(
                                "Not approved yet",
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text,
                            ),
                            ft.Text(
                                message,
                                size=12,
                                color=COLORS.text_muted,
                                expand=True,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            bgcolor=COLORS.warning_soft,
            border_radius=10,
        )
        self._qc_host.visible = True

    def _set_readouts(self, animations: int, frames: int, files: int) -> None:
        for readout, count, word in (
            (self._animations_readout, animations, "animation"),
            (self._frames_readout, frames, "frame"),
            (self._files_readout, files, "file"),
        ):
            readout.controls[0].value = str(count)
            readout.controls[1].value = word if count == 1 else f"{word}s"

    def _update_output_preview(self) -> None:
        project = self.project
        try:
            self._method_note.value = _METHOD_NOTES[GodotExportMethod(self._method_value())]
        except ValueError:
            self._method_note.value = ""
        if project is None:
            self._preview_host.content = None
            return
        targets = self._selected_targets()
        if not targets:
            self._set_readouts(0, 0, 0)
            self._preview_host.content = ft.Text(
                "Select at least one animation to see the files it will create.",
                size=12,
                color=COLORS.text_dim,
            )
            return
        try:
            method = GodotExportMethod(self._method_value())
            paths = planned_export_paths(project, targets, method)
        except (ProjectError, ExportError, ValueError) as exc:
            self._set_readouts(len(targets), 0, 0)
            self._preview_host.content = ft.Text(
                f"Can't plan the output: {exc}", size=12, color=COLORS.warning
            )
            return
        frame_count = sum(
            len(animation.frames)
            for target in targets
            for animation in [
                _find_animation(project, target.character_id, target.animation_id)
            ]
            if animation is not None
        )
        self._set_readouts(len(targets), frame_count, len(paths))
        rows = _tree_rows(_build_tree(paths))
        hidden = max(0, len(rows) - _TREE_ROW_LIMIT)
        tree_controls: list[ft.Control] = []
        for depth, label, detail, is_folder in rows[:_TREE_ROW_LIMIT]:
            name = label.rstrip("/") if is_folder else label
            line: list[ft.Control] = [
                ft.Container(width=depth * 18),
                ft.Icon(
                    ft.Icons.FOLDER_OUTLINED if is_folder else _tree_icon(name),
                    size=15,
                    color=COLORS.text_muted if is_folder else COLORS.text_dim,
                ),
                ft.Text(
                    name,
                    size=12,
                    color=COLORS.text if is_folder else COLORS.text_muted,
                    font_family="monospace",
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ]
            if detail:
                line.append(ft.Text(detail, size=11, color=COLORS.text_dim))
            tree_controls.append(
                ft.Row(
                    controls=line,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
        if hidden:
            tree_controls.append(
                ft.Text(
                    f"and {_plural(hidden, 'more line')}",
                    size=11,
                    color=COLORS.text_dim,
                )
            )
        self._preview_host.content = ft.Container(
            content=ft.Column(controls=tree_controls, spacing=3, tight=True),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            bgcolor=COLORS.bg,
            border=ft.Border.all(1, COLORS.border),
            border_radius=10,
        )

    def _update_summary_ui(self, *, refresh_page: bool) -> None:
        if self._disposed:
            return
        self._update_selection_controls()
        self._update_qc_ui()
        self._update_output_preview()
        if refresh_page:
            self.app.page.update()

    # ------------------------------------------------------------- export flow

    def _on_export(self, _event: object = None) -> None:
        if self._busy or self._disposed or self.project is None:
            return
        targets = self._selected_targets()
        if not targets:
            self._set_error("Select at least one animation with frames to export.")
            self.app.page.update()
            return
        try:
            method = GodotExportMethod(self._method_value())
        except ValueError as exc:
            self._set_error(f"Unknown export method: {exc}")
            self.app.page.update()
            return
        validate_with_godot = bool(
            self._godot_available and self.godot_chip.selected
        )
        selected_unapproved: list[QualityState] = []
        errors = 0
        warnings = 0
        for target in targets:
            state, err_count, warn_count = self._quality_info.get(
                (target.character_id, target.animation_id),
                (QualityState.UNREVIEWED, 0, 0),
            )
            if state is not QualityState.APPROVED:
                selected_unapproved.append(state)
            errors += err_count
            warnings += warn_count
        if selected_unapproved:
            counts = Counter(selected_unapproved)
            state_text = ", ".join(
                f"{count} {state.label.lower()}" for state, count in counts.items()
            )
            message = (
                f"{len(selected_unapproved)} of {len(targets)} selected animation"
                f"{'s are' if len(selected_unapproved) != 1 else ' is'} not manually approved "
                f"({state_text}), and current quality reports contain {errors} error"
                f"{'s' if errors != 1 else ''} and {warnings} warning"
                f"{'s' if warnings != 1 else ''}.\n\n"
                f"Export method: {method.label}\n"
                "Export anyway? Existing export files will be replaced only after the new "
                "export is fully validated."
            )
            ConfirmDialog(
                self.app,
                title="Export without manual approval?",
                message=message,
                confirm_label="Export anyway",
                on_confirm=partial(
                    self._start_export, targets, method, validate_with_godot
                ),
                danger=False,
            ).open()
            return
        self._start_export(targets, method, validate_with_godot)

    def _start_export(
        self,
        targets: list[ExportTarget],
        method: GodotExportMethod,
        validate_with_godot: bool,
    ) -> None:
        project = self.project
        if self._busy or self._disposed or project is None:
            return
        if project.directory is None:
            self._set_error("The project is not bound to a folder.")
            self.app.page.update()
            return
        self._set_error(None)
        self._feedback_text.visible = False
        job = ProcessingJob(
            label=f"Godot export — {method.label}"[:120],
            stage=f"godot_export_{method.value}",
            status=JobStatus.RUNNING,
            progress=0.0,
        )
        try:
            processing_service.register_job(project, job)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            if job in project.processing_jobs:
                project.processing_jobs.remove(job)
            self._set_error(str(exc))
            self.app.page.update()
            return
        self._busy = True
        self._run_token += 1
        token = self._run_token
        self._progress_value = 0.0
        self._cancel_event = threading.Event()
        self._progress_bar.value = 0.0
        self._progress_label.value = "Exporting to Godot… 0%"
        self._progress_row.visible = True
        self._set_busy_controls()
        self.app.page.update()
        self.app.page.run_task(
            self._run_export_task,
            token,
            list(targets),
            method,
            validate_with_godot,
            job,
            self._cancel_event,
        )

    async def _run_export_task(
        self,
        token: int,
        targets: list[ExportTarget],
        method: GodotExportMethod,
        validate_with_godot: bool,
        job: ProcessingJob,
        cancel: threading.Event,
    ) -> None:
        project = self.project
        if project is None:
            return
        result: ExportResult | None = None
        status = JobStatus.FAILED
        error_message: str | None = None
        try:
            result = await asyncio.to_thread(
                godot_export_service.export_godot,
                project,
                targets,
                method,
                validate_with_godot=validate_with_godot,
                progress=self._progress_from_thread,
                cancel_event=cancel,
            )
        except ProcessingCancelled:
            status = JobStatus.CANCELLED
            error_message = "Cancelled"
        except (ProjectError, ProcessingError, ValueError) as exc:
            status = JobStatus.FAILED
            error_message = str(exc)
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Godot export failed unexpectedly")
            status = JobStatus.FAILED
            error_message = f"Unexpected export error: {exc}"
        else:
            status = JobStatus.COMPLETED

        job.status = status
        job.updated_at = utcnow()
        job.error = error_message if status is not JobStatus.COMPLETED else None
        if status is JobStatus.COMPLETED:
            job.progress = 1.0
        else:
            try:
                job.progress = max(0.0, min(1.0, float(self._progress_value)))
            except Exception:
                job.progress = 0.0
        save_error: str | None = None
        try:
            processing_service.trim_processing_jobs(project)
            self.app.manager.save_project(project)
        except ProjectError as exc:
            save_error = str(exc)
        if self._disposed or token != self._run_token:
            return
        self._busy = False
        self._cancel_event = None
        self._progress_row.visible = False
        self._set_busy_controls()
        if status is JobStatus.COMPLETED and result is not None:
            self._last_result = result
            self._render_result(result, save_error)
            self._update_history()
            self._set_error(None)
            self._feedback_text.visible = False
            self.app.page.update()
            short_error = (
                f" — export history was not saved: {save_error}" if save_error else ""
            )
            self.app.show_snack(
                f"Exported {result.animation_count} animation"
                f"{'s' if result.animation_count != 1 else ''} and {result.frame_count} frame"
                f"{'s' if result.frame_count != 1 else ''} to {result.target_dir}{short_error}",
                kind="warning" if save_error or not result.validation.ok else "success",
            )
            return
        if status is JobStatus.CANCELLED:
            self._set_error(None)
            self._feedback_text.value = (
                "Export cancelled. Temporary files were removed and any previous export "
                "was left unchanged."
            )
            self._feedback_text.visible = True
            self.app.page.update()
            self.app.show_snack("Godot export cancelled", kind="info")
            return
        message = error_message or "Godot export failed."
        self._set_error(_clip(message))
        self._feedback_text.visible = False
        self.app.page.update()
        self.app.show_snack(f"Godot export failed: {_clip(message, 240)}", kind="error")

    def _render_result(self, result: ExportResult, save_error: str | None) -> None:
        validation = result.validation
        structural_ok = validation.structural.ok
        godot_status = validation.godot.status
        structural_color = COLORS.success if structural_ok else COLORS.error
        structural_soft = COLORS.success_soft if structural_ok else COLORS.error_soft
        if godot_status == "passed":
            godot_color, godot_soft = COLORS.success, COLORS.success_soft
            godot_label = f"Godot check {godot_status}"
        elif godot_status == "skipped":
            godot_color, godot_soft = COLORS.info, COLORS.info_soft
            godot_label = "Godot check skipped"
        else:
            godot_color, godot_soft = COLORS.error, COLORS.error_soft
            godot_label = f"Godot check {godot_status}"

        issues = validation.structural.issues
        issue_controls: list[ft.Control] = []
        for issue in issues[:8]:
            issue_controls.append(
                ft.Text(
                    f"[{issue.severity}] {issue.path}: {issue.message}",
                    size=11,
                    color=COLORS.error if issue.severity == "error" else COLORS.warning,
                )
            )
        if len(issues) > 8:
            issue_controls.append(
                ft.Text(f"And {_plural(len(issues) - 8, 'more validation issue')}.", size=11, color=COLORS.text_muted)
            )
        godot_detail = validation.godot.message
        if godot_status == "skipped":
            godot_detail = (
                f"Not run: {validation.godot.message} "
                "Only structural validation was performed."
            )
        elif validation.godot.output:
            output_tail = validation.godot.output.strip().splitlines()[-4:]
            if output_tail:
                godot_detail += "\n" + "\n".join(output_tail)

        shown_files = result.files[:10]
        file_lines = "\n".join(f"  {path}" for path in shown_files)
        if len(result.files) > len(shown_files):
            file_lines += f"\n  and {len(result.files) - len(shown_files)} more files"
        resource_paths = "\n".join(
            f"  res://{character.sprite_frames}" for character in result.characters
        )

        mono = {"size": 11, "color": COLORS.text_muted, "font_family": "monospace", "selectable": True}
        content: list[ft.Control] = [
            card_header(
                "Export finished" if validation.ok else "Exported with problems",
                f"{_plural(result.animation_count, 'animation')}, "
                f"{_plural(result.frame_count, 'frame')}, {_plural(len(result.files), 'file')}",
                trailing=ft.Row(
                    controls=[
                        badge(
                            f"Structure {'passed' if structural_ok else 'failed'}",
                            color=structural_color,
                            bgcolor=structural_soft,
                        ),
                        badge(godot_label, color=godot_color, bgcolor=godot_soft),
                    ],
                    spacing=6,
                    tight=True,
                ),
            ),
            ft.Text(validation.summary, size=12, color=COLORS.text_muted),
            ft.Text(godot_detail, size=11, color=COLORS.text_muted, selectable=True),
        ]
        if issue_controls:
            content.append(
                ft.Column(controls=issue_controls, spacing=2, tight=True)
            )
        if save_error:
            content.append(
                ft.Text(
                    f"Export files were written, but the project history could not be saved: {save_error}",
                    size=12,
                    color=COLORS.warning,
                )
            )
        content.extend(
            [
                ft.Container(
                    content=ft.Column(
                        controls=[
                            section(
                                "Output folder",
                                ft.Text(
                                    str(result.target_dir),
                                    size=12,
                                    color=COLORS.text,
                                    selectable=True,
                                ),
                            ),
                            section("SpriteFrames resources", ft.Text(resource_paths, **mono)),
                            section("First files", ft.Text(file_lines, **mono)),
                        ],
                        spacing=12,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=12),
                    bgcolor=COLORS.bg,
                    border=ft.Border.all(1, COLORS.border),
                    border_radius=10,
                ),
                ft.Text(
                    "Copy the export into your Godot 4 project folder, open the project once "
                    "so it imports the PNGs, then run tools/setup_animations.gd from the "
                    "Script editor.",
                    size=11,
                    color=COLORS.text_dim,
                ),
                ft.Row(
                    controls=[
                        secondary_button(
                            "Open export folder",
                            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                            on_click=self._open_export_folder,
                        )
                    ],
                    alignment=ft.MainAxisAlignment.START,
                ),
            ]
        )
        self._result_host.content = card(
            ft.Column(controls=content, spacing=10, tight=True),
            padding=18,
        )
        self._result_host.visible = True

    def _open_export_folder(self, _event: object = None) -> None:
        project = self.project
        if project is None:
            return
        try:
            root = export_root_for(project)
            if not root.is_dir():
                self.app.show_snack("Export folder does not exist yet.", kind="warning")
                return
            _open_in_file_manager(root)
        except (ProjectError, OSError) as exc:
            self.app.show_snack(f"Could not open export folder: {exc}", kind="error")

    # --------------------------------------------------------------- progress

    def _progress_from_thread(self, value: float) -> None:
        try:
            self.app.page.run_task(self._apply_progress, value)
        except Exception:  # pragma: no cover - scheduling boundary
            pass

    async def _apply_progress(self, value: float) -> None:
        if not self._busy or self._disposed:
            return
        self._progress_value = max(0.0, min(1.0, value))
        self._progress_bar.value = self._progress_value
        self._progress_label.value = (
            f"Exporting to Godot… {int(round(self._progress_value * 100))}%"
        )
        self.app.page.update()

    def _on_cancel(self, _event: object = None) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._progress_label.value = "Cancelling…"
            self._cancel_button.disabled = True
            self.app.page.update()

    # ---------------------------------------------------------------- plumbing

    def _set_busy_controls(self) -> None:
        if hasattr(self, "method_control"):
            self.method_control.disabled = self._busy
        if hasattr(self, "godot_chip"):
            self.godot_chip.disabled = self._busy or not self._godot_available
        self._update_selection_controls()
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


__all__ = ["GodotExportView"]
