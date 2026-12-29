"""Settings view: application preferences persisted across sessions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core.config import APP_NAME, APP_VERSION
from ...core.events import AppEvent
from ...ui.components.primitives import (
    card,
    divider,
    form_error_text,
    ghost_button,
    page_header,
    primary_button,
    secondary_button,
    section,
    set_form_error,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

SETTINGS_WIDTH = 720


class SettingsView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        settings = app.settings_store.settings

        self.root_field = styled_text_field(
            label="Default projects folder",
            value=str(settings.default_projects_root),
            hint_text="~/AnimationFactoryProjects",
            helper="New projects go here unless you pick another folder when you create one.",
            expand=True,
        )
        self.restore_switch = ft.Switch(
            value=settings.restore_last_project,
            active_color=COLORS.accent,
        )
        self.max_recent_field = styled_text_field(
            label=None,
            value=str(settings.max_recent_projects),
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        self.form_error = form_error_text()

    def build(self) -> ft.Control:
        controls: list[ft.Control] = [
            page_header(
                "Settings",
                "How the app behaves on this computer. Each project keeps its own options "
                "in its project.json.",
            )
        ]

        load_error = self.app.settings_store.load_error
        if load_error:
            controls.append(
                ft.Container(
                    width=SETTINGS_WIDTH,
                    padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                    bgcolor=COLORS.warning_soft,
                    border_radius=14,
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.WARNING_AMBER, size=18, color=COLORS.warning),
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        "Settings were reset to defaults",
                                        size=13,
                                        weight=ft.FontWeight.W_600,
                                        color=COLORS.text,
                                    ),
                                    ft.Text(
                                        f"{load_error} The unreadable file was kept as "
                                        "settings.json.corrupt in the data folder.",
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
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                )
            )

        locations = section(
            "New projects",
            ft.Row(
                controls=[
                    self.root_field,
                    secondary_button(
                        "Browse",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=self._browse,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        )

        startup = section(
            "Startup",
            self._setting_row(
                "Reopen the last project",
                "Opens the project you used last when the app starts.",
                self.restore_switch,
            ),
        )

        history = section(
            "Recent projects",
            self._setting_row(
                "How many to keep",
                "Between 1 and 50. Older entries drop off the dashboard list; "
                "project folders on disk are never deleted.",
                ft.Container(width=120, content=self.max_recent_field),
            ),
            ft.Row(
                controls=[
                    ghost_button(
                        "Clear recent projects",
                        icon=ft.Icons.DELETE_OUTLINE,
                        on_click=self.app.request_clear_recents,
                    ),
                ],
            ),
        )

        footer = ft.Row(
            controls=[
                ft.Container(content=self.form_error, expand=True),
                primary_button(
                    "Save settings",
                    icon=ft.Icons.SAVE_OUTLINED,
                    on_click=self._save,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        info_rows = [
            ("Version", f"{APP_NAME} {APP_VERSION}"),
            ("Settings file", str(self.app.settings_store.path)),
            ("Data folder", str(self.app.settings_store.data_dir)),
            ("Theme", "Dark"),
        ]
        about = section(
            "About",
            ft.Text(
                "Local desktop tools for turning drawn animation into Godot 4 assets.",
                size=12,
                color=COLORS.text_muted,
            ),
            ft.Column(
                controls=[self._info_row(label, value) for label, value in info_rows],
                spacing=6,
                tight=True,
            ),
        )

        surface = card(
            ft.Column(
                controls=[
                    locations,
                    divider(),
                    startup,
                    divider(),
                    history,
                    divider(),
                    footer,
                ],
                spacing=20,
                tight=True,
            ),
            padding=24,
            width=SETTINGS_WIDTH,
        )
        about_surface = ft.Container(
            width=SETTINGS_WIDTH,
            padding=ft.Padding.symmetric(horizontal=24, vertical=4),
            content=about,
        )

        controls.extend([surface, about_surface])
        return ft.Column(controls=controls, spacing=18, tight=True)

    @staticmethod
    def _setting_row(title: str, description: str, control: ft.Control) -> ft.Row:
        return ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text(title, size=13, color=COLORS.text),
                        ft.Text(description, size=12, color=COLORS.text_muted),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                control,
            ],
            spacing=16,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    @staticmethod
    def _info_row(label: str, value: str) -> ft.Row:
        return ft.Row(
            controls=[
                ft.Text(label, size=12, color=COLORS.text_dim, width=110),
                ft.Text(value, size=12, color=COLORS.text, selectable=True, expand=True),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

    async def _browse(self) -> None:
        current = (self.root_field.value or "").strip()
        initial = current if current and Path(current).expanduser().is_dir() else None
        path = await self.app.pick_directory(
            dialog_title="Choose default projects folder",
            initial=initial,
        )
        if path:
            self.root_field.value = path
            self.root_field.error = None
            self.app.page.update()

    def _save(self) -> None:
        self.root_field.error = None
        self.max_recent_field.error = None
        set_form_error(self.form_error, None)

        raw_root = (self.root_field.value or "").strip()
        root_path = Path(raw_root).expanduser() if raw_root else None
        max_raw = (self.max_recent_field.value or "").strip()
        max_recent: int | None
        try:
            max_recent = int(max_raw)
        except ValueError:
            max_recent = None

        problems: list[str] = []
        if root_path is None:
            self.root_field.error = "Enter a folder path."
            problems.append("default projects folder is required")
        elif root_path.exists() and not root_path.is_dir():
            self.root_field.error = "This path points to a file; choose a folder."
            problems.append("default projects folder must be a directory")
        if max_recent is None or not 1 <= max_recent <= 50:
            self.max_recent_field.error = "Enter a whole number between 1 and 50."
            problems.append("maximum recent projects must be between 1 and 50")

        if problems:
            set_form_error(self.form_error, "Fix the highlighted fields before saving.")
            self.app.page.update()
            return

        assert root_path is not None and max_recent is not None
        settings = self.app.settings_store.settings
        settings.default_projects_root = root_path.resolve()
        settings.restore_last_project = bool(self.restore_switch.value)
        settings.max_recent_projects = max_recent
        if len(settings.recent_projects) > max_recent:
            settings.recent_projects = settings.recent_projects[:max_recent]
        self.app.settings_store.save()
        self.app.event_bus.emit(AppEvent.SETTINGS_CHANGED, settings)
        self.app.refresh()
        self.app.show_snack("Settings saved", kind="success")


def build_settings_view(app: "FactoryApp") -> ft.Control:
    return SettingsView(app).build()
