"""Settings view: application preferences persisted across sessions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core.config import APP_NAME, APP_VERSION
from ...core.events import AppEvent
from ...ui.components.primitives import (
    card,
    card_header,
    form_error_text,
    icon_chip,
    page_header,
    primary_button,
    secondary_button,
    set_form_error,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp


class SettingsView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        settings = app.settings_store.settings

        self.root_field = styled_text_field(
            label="Default projects folder",
            value=str(settings.default_projects_root),
            hint_text="~/AnimationFactoryProjects",
            helper="New projects are created here unless another location is chosen in the dialog.",
            expand=True,
        )
        self.restore_switch = ft.Switch(
            value=settings.restore_last_project,
            active_color=COLORS.accent,
        )
        self.max_recent_field = styled_text_field(
            label="Limit",
            value=str(settings.max_recent_projects),
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        self.form_error = form_error_text()

    def build(self) -> ft.Control:
        controls: list[ft.Control] = [
            page_header(
                "Settings",
                "Application preferences. Project-specific options live in each project's project.json.",
            )
        ]

        load_error = self.app.settings_store.load_error
        if load_error:
            controls.append(
                card(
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
                                        "Settings were restored to defaults",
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
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=16,
                    bgcolor=COLORS.warning_soft,
                )
            )

        locations = card(
            ft.Column(
                controls=[
                    card_header(
                        "Project locations",
                        "Where new project folders are created by default.",
                    ),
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
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=14,
                tight=True,
            ),
            padding=20,
        )

        restore_row = ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text(
                            "Reopen the last project on startup",
                            size=13,
                            color=COLORS.text,
                        ),
                        ft.Text(
                            "Restores the most recently opened project automatically when the "
                            "application starts.",
                            size=12,
                            color=COLORS.text_muted,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                self.restore_switch,
            ],
            spacing=16,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        history_row = ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text("Maximum recent projects", size=13, color=COLORS.text),
                        ft.Text(
                            "Older entries drop off the dashboard list. Project folders on disk "
                            "are never deleted.",
                            size=12,
                            color=COLORS.text_muted,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                ft.Container(width=120, content=self.max_recent_field),
            ],
            spacing=16,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        startup_card = card(
            ft.Column(
                controls=[
                    card_header("Startup & history", "Session behavior and recent-project list."),
                    restore_row,
                    ft.Divider(height=1, thickness=1, color=COLORS.border),
                    history_row,
                ],
                spacing=14,
                tight=True,
            ),
            padding=20,
        )

        info_rows = [
            ("Application", APP_NAME),
            ("Version", APP_VERSION),
            ("Settings file", str(self.app.settings_store.path)),
            ("Data folder", str(self.app.settings_store.data_dir)),
            ("Theme", "Dark"),
        ]
        about_card = card(
            ft.Column(
                controls=[
                    card_header("About", "Local desktop tooling for the Godot 4 animation pipeline."),
                    ft.Column(
                        controls=[self._info_row(label, value) for label, value in info_rows],
                        spacing=8,
                        tight=True,
                    ),
                ],
                spacing=14,
                tight=True,
            ),
            padding=20,
        )

        actions = card(
            ft.Column(
                controls=[
                    self.form_error,
                    ft.Row(
                        controls=[
                            primary_button(
                                "Save Settings",
                                icon=ft.Icons.SAVE_OUTLINED,
                                on_click=self._save,
                            ),
                            secondary_button(
                                "Clear Recent Projects",
                                icon=ft.Icons.DELETE_OUTLINE,
                                on_click=self.app.request_clear_recents,
                            ),
                        ],
                        spacing=8,
                        wrap=True,
                        run_spacing=8,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
            padding=16,
            bgcolor=COLORS.surface,
        )

        controls.extend([locations, startup_card, about_card, actions])
        return ft.Column(controls=controls, spacing=18, tight=True)

    @staticmethod
    def _info_row(label: str, value: str) -> ft.Row:
        return ft.Row(
            controls=[
                ft.Text(label, size=12, color=COLORS.text_muted, width=130),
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
