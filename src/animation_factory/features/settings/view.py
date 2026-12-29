"""Settings view: application preferences persisted across sessions."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
from pydantic import ValidationError

from ...core import generation_service
from ...core.config import APP_NAME, APP_VERSION
from ...core.events import AppEvent
from ...core.models import GenerationRoute, GenerationSettings, ImageProvider
from ...ui.components.primitives import (
    card,
    divider,
    form_error_text,
    ghost_button,
    page_header,
    primary_button,
    secondary_button,
    section,
    segmented_control,
    segmented_value,
    set_form_error,
    styled_dropdown,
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
        self._build_generation_controls(settings.generation)

    # ------------------------------------------------------ image generation

    def _build_generation_controls(self, gen: GenerationSettings) -> None:
        self._route = gen.route
        self._provider = gen.provider
        self.route_control = segmented_control(
            options=[(route.value, route.label) for route in GenerationRoute],
            selected=gen.route.value,
            on_change=self._on_route_change,
            tooltip="Where key poses are generated",
        )
        # Browser route
        self.browser_url_field = styled_text_field(
            label="Gemini address",
            value=gen.browser_url,
            helper="The page Komaya opens in Chrome. Leave it unless Google moves Gemini.",
            expand=True,
        )
        self.browser_status = ft.Text(size=12, color=COLORS.text_muted)
        self.browser_visible_switch = ft.Switch(
            value=gen.browser_visible,
            active_color=COLORS.accent,
        )
        self.sign_in_button = secondary_button(
            "Open browser to sign in",
            icon=ft.Icons.LOGIN,
            on_click=self._sign_in,
        )
        # API route
        self.provider_control = segmented_control(
            options=[(provider.value, provider.label) for provider in ImageProvider],
            selected=gen.provider.value,
            on_change=self._on_provider_change,
        )
        self.model_field = styled_text_field(
            label="Image model",
            value=gen.model,
            hint_text=self._model_hint(gen.provider),
            helper="Any model name the provider accepts. Load models lists the current ones.",
            expand=True,
        )
        self.load_models_button = secondary_button(
            "Load models",
            icon=ft.Icons.REFRESH,
            on_click=self._load_models,
        )
        self.model_picker = styled_dropdown(
            label="Available image models",
            options=[],
            on_select=self._on_model_pick,
            expand=True,
        )
        self.model_picker_row = ft.Row(controls=[self.model_picker], visible=False)
        self.video_model_field = styled_text_field(
            label="Video model",
            value=gen.video_model,
            hint_text="For example, veo-3.1-fast-generate-preview",
            helper="Clips are cut from a video made by this Veo model. Gemini provider only.",
            expand=True,
        )
        self.load_video_models_button = secondary_button(
            "Load video models",
            icon=ft.Icons.REFRESH,
            on_click=self._load_video_models,
        )
        self.video_model_picker = styled_dropdown(
            label="Available video models",
            options=[],
            on_select=self._on_video_model_pick,
            expand=True,
        )
        self.video_model_picker_row = ft.Row(controls=[self.video_model_picker], visible=False)
        self.models_status = ft.Text(size=12, color=COLORS.text_muted, visible=False)
        self.key_status = ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self.attempts_field = styled_text_field(
            label=None,
            value=str(gen.max_attempts),
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        self.browser_group = ft.Column(spacing=12, tight=True)
        self.api_group = ft.Column(spacing=12, tight=True)
        self._refresh_browser_status()
        self._refresh_key_status()
        self._sync_route_groups()

    @staticmethod
    def _model_hint(provider: ImageProvider) -> str:
        return f"For example, {generation_service.MODEL_EXAMPLES[provider]}"

    def _profile_dir(self) -> Path:
        return generation_service.browser_profile_dir(
            self.app.settings_store.settings.generation, self.app.settings_store.data_dir
        )

    def _refresh_browser_status(self) -> None:
        if generation_service.playwright_available():
            self.browser_status.value = (
                f"Uses Gemini in Google Chrome with its own profile at {self._profile_dir()}. "
                "Sign in once; your usual Chrome profile is not touched."
            )
            self.browser_status.color = COLORS.text_muted
            self.sign_in_button.disabled = False
        else:
            self.browser_status.value = generation_service.BROWSER_NEEDS_PLAYWRIGHT
            self.browser_status.color = COLORS.warning
            self.sign_in_button.disabled = True

    def _refresh_key_status(self) -> None:
        names, found = generation_service.api_key_env(self._provider)
        self.load_models_button.disabled = found is None
        self.load_models_button.tooltip = None if found else "Set the API key first"
        video_ok = found is not None and self._provider is ImageProvider.GEMINI
        self.load_video_models_button.disabled = not video_ok
        self.load_video_models_button.tooltip = (
            None if video_ok else "Set the Gemini API key first" if self._provider is ImageProvider.GEMINI
            else "Video models need the Gemini provider"
        )
        if found:
            icon, color = ft.Icons.CHECK_CIRCLE_OUTLINE, COLORS.success
            text = f"API key found in {found}."
        else:
            icon, color = ft.Icons.WARNING_AMBER, COLORS.warning
            text = (
                f"No API key. Set {' or '.join(names)} in your environment and restart "
                "the app. Keys are never saved in settings."
            )
        self.key_status.controls = [
            ft.Icon(icon, size=16, color=color),
            ft.Text(text, size=12, color=COLORS.text_muted, expand=True),
        ]

    def _sync_route_groups(self) -> None:
        self.browser_group.visible = self._route is GenerationRoute.BROWSER
        self.api_group.visible = self._route is GenerationRoute.API

    @staticmethod
    def _choice(event: ft.Event) -> str | None:
        return segmented_value(event.control)

    def _on_route_change(self, event: ft.Event[ft.SegmentedButton]) -> None:
        value = self._choice(event)
        if value:
            self._route = GenerationRoute(value)
            self._sync_route_groups()
            self.app.page.update()

    def _on_provider_change(self, event: ft.Event[ft.SegmentedButton]) -> None:
        value = self._choice(event)
        if not value:
            return
        self._provider = ImageProvider(value)
        self.model_field.hint_text = self._model_hint(self._provider)
        self.model_picker.options = []
        self.model_picker_row.visible = False
        self.models_status.visible = False
        self._refresh_key_status()
        self.app.page.update()

    def _on_model_pick(self, event: ft.Event[ft.Dropdown]) -> None:
        if event.control.value:
            self.model_field.value = event.control.value
            self.model_field.error = None
            self.app.page.update()

    async def _load_models(self) -> None:
        probe = GenerationSettings(route=GenerationRoute.API, provider=self._provider)
        self.load_models_button.disabled = True
        self.models_status.value = f"Asking {self._provider.label} for its image models…"
        self.models_status.color = COLORS.text_muted
        self.models_status.visible = True
        self.app.page.update()
        try:
            models = await asyncio.to_thread(generation_service.list_models, probe)
        except generation_service.GenerationError as exc:
            self.models_status.value = str(exc)
            self.models_status.color = COLORS.error
            self.model_picker_row.visible = False
        else:
            if models:
                self.model_picker.options = [ft.DropdownOption(key=m, text=m) for m in models]
                self.model_picker.value = (
                    self.model_field.value if self.model_field.value in models else None
                )
                self.model_picker_row.visible = True
                self.models_status.value = (
                    f"{len(models)} image {'model' if len(models) == 1 else 'models'} available. "
                    "Pick one or keep typing your own."
                )
            else:
                self.model_picker_row.visible = False
                self.models_status.value = (
                    f"{self._provider.label} listed no image models for this key. "
                    "You can still type a model name."
                )
            self.models_status.color = COLORS.text_muted
        finally:
            self._refresh_key_status()
        self.app.page.update()

    def _on_video_model_pick(self, event: ft.Event[ft.Dropdown]) -> None:
        if event.control.value:
            self.video_model_field.value = event.control.value
            self.video_model_field.error = None
            self.app.page.update()

    async def _load_video_models(self) -> None:
        probe = GenerationSettings(route=GenerationRoute.API, provider=self._provider)
        self.load_video_models_button.disabled = True
        self.models_status.value = "Asking Gemini for its video models…"
        self.models_status.color = COLORS.text_muted
        self.models_status.visible = True
        self.app.page.update()
        try:
            models = await asyncio.to_thread(generation_service.list_video_models, probe)
        except generation_service.GenerationError as exc:
            self.models_status.value = str(exc)
            self.models_status.color = COLORS.error
            self.video_model_picker_row.visible = False
        else:
            self.video_model_picker.options = [ft.DropdownOption(key=m, text=m) for m in models]
            self.video_model_picker.value = (
                self.video_model_field.value if self.video_model_field.value in models else None
            )
            self.video_model_picker_row.visible = bool(models)
            self.models_status.value = (
                f"{len(models)} video {'model' if len(models) == 1 else 'models'} available."
                if models
                else "Gemini listed no Veo models for this key. Veo needs billing on the key's project."
            )
            self.models_status.color = COLORS.text_muted
        finally:
            self._refresh_key_status()
        self.app.page.update()

    async def _sign_in(self) -> None:
        settings = self.app.settings_store.settings.generation
        url = (self.browser_url_field.value or "").strip() or settings.browser_url
        browser = generation_service.BrowserGenerator(url, self._profile_dir())
        self.sign_in_button.disabled = True
        self.browser_status.value = "Chrome is open. Sign in to Gemini there, then close the window."
        self.browser_status.color = COLORS.text_muted
        self.app.page.update()
        try:
            await asyncio.to_thread(browser.sign_in)
        except generation_service.GenerationError as exc:
            self.browser_status.value = str(exc)
            self.browser_status.color = COLORS.error
        else:
            self.browser_status.value = (
                "Browser closed. The sign-in is kept in Komaya's Chrome profile."
            )
            self.browser_status.color = COLORS.success
        finally:
            self.sign_in_button.disabled = False
        self.app.page.update()

    def _generation_section(self) -> ft.Control:
        self.browser_group.controls = [
            self.browser_status,
            ft.Row(
                controls=[self.browser_url_field],
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            self._setting_row(
                "Show the browser window",
                "Watch Chrome while it generates. Turn off to run it in the background.",
                self.browser_visible_switch,
            ),
            ft.Row(controls=[self.sign_in_button]),
        ]
        self.api_group.controls = [
            self._setting_row("Provider", "Which image API to call.", self.provider_control),
            ft.Row(
                controls=[self.model_field, self.load_models_button],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            self.model_picker_row,
            ft.Row(
                controls=[self.video_model_field, self.load_video_models_button],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            self.video_model_picker_row,
            self.models_status,
            self.key_status,
        ]
        return section(
            "Image and video generation",
            self._setting_row(
                "Make characters and clips with",
                "Browser uses the Gemini website in Chrome; its videos need a Google AI plan on "
                "the signed-in account. API calls the models you choose and is billed by the provider.",
                self.route_control,
            ),
            self.browser_group,
            self.api_group,
            self._setting_row(
                "Attempts per frame",
                "How many times a failed or rejected frame is generated again, from 1 to 10.",
                ft.Container(width=120, content=self.attempts_field),
            ),
        )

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
                    self._generation_section(),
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

        generation = self._validated_generation(problems)

        if problems:
            set_form_error(self.form_error, "Fix the highlighted fields before saving.")
            self.app.page.update()
            return

        assert root_path is not None and max_recent is not None and generation is not None
        settings = self.app.settings_store.settings
        settings.generation = generation
        settings.default_projects_root = root_path.resolve()
        settings.restore_last_project = bool(self.restore_switch.value)
        settings.max_recent_projects = max_recent
        if len(settings.recent_projects) > max_recent:
            settings.recent_projects = settings.recent_projects[:max_recent]
        self.app.settings_store.save()
        self.app.event_bus.emit(AppEvent.SETTINGS_CHANGED, settings)
        self.app.refresh()
        self.app.show_snack("Settings saved", kind="success")


    def _validated_generation(self, problems: list[str]) -> GenerationSettings | None:
        for field in (self.model_field, self.video_model_field, self.attempts_field, self.browser_url_field):
            field.error = None
        try:
            attempts = int((self.attempts_field.value or "").strip())
        except ValueError:
            attempts = 0
        if not 1 <= attempts <= 10:
            self.attempts_field.error = "Enter a whole number between 1 and 10."
            problems.append("attempts per frame must be between 1 and 10")
            return None
        model = (self.model_field.value or "").strip()
        if self._route is GenerationRoute.API and not model:
            self.model_field.error = "Type a model name or pick one from Load models."
            problems.append("the API route needs a model")
            return None
        current = self.app.settings_store.settings.generation
        try:
            return GenerationSettings.model_validate(
                {
                    **current.model_dump(),
                    "route": self._route,
                    "provider": self._provider,
                    "model": model,
                    "video_model": (self.video_model_field.value or "").strip(),
                    "browser_url": (self.browser_url_field.value or "").strip()
                    or current.browser_url,
                    "browser_visible": bool(self.browser_visible_switch.value),
                    "max_attempts": attempts,
                }
            )
        except ValidationError as exc:
            message = exc.errors()[0].get("msg", "Invalid value").removeprefix("Value error, ")
            text = str(exc)
            target = (
                self.browser_url_field if "browser_url" in text
                else self.video_model_field if "video_model" in text
                else self.model_field
            )
            target.error = message[:1].upper() + message[1:] + "."
            problems.append(message)
            return None


def build_settings_view(app: "FactoryApp") -> ft.Control:
    return SettingsView(app).build()
