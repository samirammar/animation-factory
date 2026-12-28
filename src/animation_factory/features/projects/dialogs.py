"""Modal dialogs for creating, duplicating, and confirming project actions."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core.constants import (
    DEFAULT_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    MAX_FPS,
    MAX_FRAME_SIZE,
    MIN_FPS,
    MIN_FRAME_SIZE,
)
from ...core.models import ExportFormat, TargetEngine
from ...core.project_manager import ProjectError
from ...ui.components.primitives import (
    danger_button,
    form_error_text,
    ghost_button,
    icon_chip,
    primary_button,
    secondary_button,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

DIALOG_WIDTH = 600


def _dialog_shell(
    *,
    icon: ft.IconData,
    title: str,
    subtitle: str,
    content: ft.Control,
    actions: list[ft.Control],
) -> ft.AlertDialog:
    return ft.AlertDialog(
        modal=True,
        scrollable=True,
        bgcolor=COLORS.surface,
        shape=ft.RoundedRectangleBorder(radius=14),
        title_padding=ft.Padding.only(left=24, right=24, top=22, bottom=6),
        content_padding=ft.Padding.only(left=24, right=24, top=8, bottom=8),
        actions_padding=ft.Padding.only(left=24, right=24, top=8, bottom=20),
        title=ft.Row(
            controls=[
                icon_chip(icon, size=36),
                ft.Column(
                    controls=[
                        ft.Text(title, size=17, weight=ft.FontWeight.W_600, color=COLORS.text),
                        ft.Text(subtitle, size=12, color=COLORS.text_muted),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        content=ft.Container(width=DIALOG_WIDTH, content=content),
        actions=actions,
        actions_alignment=ft.MainAxisAlignment.END,
    )


def _engine_options() -> list[ft.DropdownOption]:
    return [ft.DropdownOption(key=engine.value, text=engine.label) for engine in TargetEngine]


def _export_options() -> list[ft.DropdownOption]:
    return [ft.DropdownOption(key=fmt.value, text=fmt.label) for fmt in ExportFormat]


class NewProjectDialog:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        settings = app.settings_store.settings

        self.name_field = styled_text_field(
            label="Project name",
            hint_text="e.g. Desert Guardian",
            autofocus=True,
            on_submit=self._create,
        )
        self.description_field = styled_text_field(
            label="Description (optional)",
            hint_text="Short production notes for this project",
            multiline=True,
            min_lines=2,
            max_lines=3,
        )
        self.location_field = styled_text_field(
            label="Projects folder",
            value=str(settings.default_projects_root),
            hint_text="~/AnimationFactoryProjects",
            helper="A new folder named after the project is created inside this location.",
            expand=True,
        )
        self.frame_width_field = styled_text_field(
            label="Frame width (px)",
            value=str(DEFAULT_FRAME_WIDTH),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.frame_height_field = styled_text_field(
            label="Frame height (px)",
            value=str(DEFAULT_FRAME_HEIGHT),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.fps_field = styled_text_field(
            label="Default FPS",
            value=str(DEFAULT_FPS),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.engine_dropdown = styled_dropdown(
            label="Target engine",
            value=TargetEngine.GODOT_4.value,
            options=_engine_options(),
            expand=True,
        )
        self.export_dropdown = styled_dropdown(
            label="Default export format",
            value=ExportFormat.SPRITE_SHEETS.value,
            options=_export_options(),
            expand=True,
        )
        self.error_text = form_error_text()

        self.dialog = _dialog_shell(
            icon=ft.Icons.ADD,
            title="New Project",
            subtitle="Set up a production workspace for a character pipeline.",
            content=ft.Column(
                controls=[
                    self.name_field,
                    self.description_field,
                    ft.Row(
                        controls=[
                            self.location_field,
                            secondary_button(
                                "Browse",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                on_click=self._browse,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[self.frame_width_field, self.frame_height_field, self.fps_field],
                        spacing=10,
                    ),
                    ft.Row(controls=[self.engine_dropdown, self.export_dropdown], spacing=10),
                    self.error_text,
                ],
                spacing=12,
                tight=True,
            ),
            actions=[
                ghost_button("Cancel", on_click=self._cancel),
                primary_button("Create Project", icon=ft.Icons.ADD, on_click=self._create),
            ],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _cancel(self) -> None:
        self.app.page.pop_dialog()

    async def _browse(self) -> None:
        current = (self.location_field.value or "").strip()
        initial = current if current and Path(current).expanduser().is_dir() else None
        path = await self.app.pick_directory(
            dialog_title="Choose projects folder",
            initial=initial,
        )
        if path:
            self.location_field.value = path
            self.location_field.error = None
            self.app.page.update()

    def _clear_errors(self) -> None:
        for field in (
            self.name_field,
            self.location_field,
            self.frame_width_field,
            self.frame_height_field,
            self.fps_field,
        ):
            field.error = None
        set_form_error(self.error_text, None)

    @staticmethod
    def _parse_int(
        field: ft.TextField, label: str, minimum: int, maximum: int
    ) -> int:
        raw = (field.value or "").strip()
        try:
            value = int(raw)
        except ValueError:
            field.error = f"Enter a whole number between {minimum} and {maximum}."
            raise ValueError(f"{label} must be a whole number.") from None
        if not minimum <= value <= maximum:
            field.error = f"Enter a whole number between {minimum} and {maximum}."
            raise ValueError(f"{label} must be between {minimum} and {maximum}.")
        return value

    def _create(self) -> None:
        self._clear_errors()
        name = (self.name_field.value or "").strip()
        if not name:
            self.name_field.error = "Project name is required."
        location_raw = (self.location_field.value or "").strip()
        if not location_raw:
            self.location_field.error = "Choose a folder for the project."
        if not name or not location_raw:
            set_form_error(self.error_text, "Fix the highlighted fields to continue.")
            self.app.page.update()
            return

        try:
            frame_width = self._parse_int(
                self.frame_width_field, "Frame width", MIN_FRAME_SIZE, MAX_FRAME_SIZE
            )
            frame_height = self._parse_int(
                self.frame_height_field, "Frame height", MIN_FRAME_SIZE, MAX_FRAME_SIZE
            )
            default_fps = self._parse_int(self.fps_field, "Default FPS", MIN_FPS, MAX_FPS)
        except ValueError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        try:
            project = self.app.manager.create_project(
                name,
                parent_dir=Path(location_raw).expanduser(),
                description=(self.description_field.value or "").strip(),
                target_engine=TargetEngine(self.engine_dropdown.value or TargetEngine.GODOT_4.value),
                frame_width=frame_width,
                frame_height=frame_height,
                default_fps=default_fps,
                default_export_format=ExportFormat(
                    self.export_dropdown.value or ExportFormat.SPRITE_SHEETS.value
                ),
            )
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        self.app.page.pop_dialog()
        self.app.activate_project(project, message=f"Created project '{project.name}'")


class DuplicateProjectDialog:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        project = app.current_project
        if project is None:
            raise ValueError("No project is open to duplicate.")
        self.project = project

        default_parent = (
            project.directory.parent
            if project.directory is not None
            else app.settings_store.settings.default_projects_root
        )
        self.name_field = styled_text_field(
            label="New project name",
            value=f"{project.name} Copy",
            autofocus=True,
            on_submit=self._duplicate,
        )
        self.location_field = styled_text_field(
            label="Destination folder",
            value=str(default_parent),
            expand=True,
        )
        self.error_text = form_error_text()

        self.dialog = _dialog_shell(
            icon=ft.Icons.CONTENT_COPY_OUTLINED,
            title="Duplicate Project",
            subtitle=f"Create an independent copy of '{project.name}'.",
            content=ft.Column(
                controls=[
                    ft.Text(
                        "Copies the project folder, characters, and animations under a new "
                        "project ID. Export history and processing jobs are reset; the "
                        "original project is never modified.",
                        size=12,
                        color=COLORS.text_muted,
                    ),
                    self.name_field,
                    ft.Row(
                        controls=[
                            self.location_field,
                            secondary_button(
                                "Browse",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                on_click=self._browse,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.error_text,
                ],
                spacing=12,
                tight=True,
            ),
            actions=[
                ghost_button("Cancel", on_click=self._cancel),
                primary_button(
                    "Duplicate Project",
                    icon=ft.Icons.CONTENT_COPY_OUTLINED,
                    on_click=self._duplicate,
                ),
            ],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _cancel(self) -> None:
        self.app.page.pop_dialog()

    async def _browse(self) -> None:
        current = (self.location_field.value or "").strip()
        initial = current if current and Path(current).expanduser().is_dir() else None
        path = await self.app.pick_directory(
            dialog_title="Choose destination folder",
            initial=initial,
        )
        if path:
            self.location_field.value = path
            self.location_field.error = None
            self.app.page.update()

    def _duplicate(self) -> None:
        self.name_field.error = None
        self.location_field.error = None
        set_form_error(self.error_text, None)

        new_name = (self.name_field.value or "").strip()
        location_raw = (self.location_field.value or "").strip()
        if not new_name:
            self.name_field.error = "Project name is required."
        if not location_raw:
            self.location_field.error = "Choose a destination folder."
        if not new_name or not location_raw:
            set_form_error(self.error_text, "Fix the highlighted fields to continue.")
            self.app.page.update()
            return

        try:
            duplicate = self.app.manager.duplicate_project(
                self.project,
                new_name=new_name,
                parent_dir=Path(location_raw).expanduser(),
            )
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        self.app.page.pop_dialog()
        self.app.activate_project(duplicate, message=f"Duplicated as '{duplicate.name}'")


class ConfirmDialog:
    def __init__(
        self,
        app: "FactoryApp",
        *,
        title: str,
        message: str,
        confirm_label: str,
        on_confirm: Callable[[], None],
        danger: bool = True,
    ) -> None:
        self.app = app
        self._on_confirm = on_confirm

        confirm_control: ft.Control
        if danger:
            confirm_control = danger_button(confirm_label, on_click=self._confirm)
        else:
            confirm_control = primary_button(confirm_label, on_click=self._confirm)

        self.dialog = _dialog_shell(
            icon=ft.Icons.WARNING_AMBER if danger else ft.Icons.INFO_OUTLINED,
            title=title,
            subtitle="This action needs your confirmation.",
            content=ft.Text(message, size=13, color=COLORS.text_muted),
            actions=[
                ghost_button("Cancel", on_click=self._cancel),
                confirm_control,
            ],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _cancel(self) -> None:
        self.app.page.pop_dialog()

    def _confirm(self) -> None:
        self.app.page.pop_dialog()
        self._on_confirm()


__all__ = [
    "ConfirmDialog",
    "DuplicateProjectDialog",
    "NewProjectDialog",
]
