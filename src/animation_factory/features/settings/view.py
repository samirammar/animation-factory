"""Settings view: application preferences persisted across sessions."""

from __future__ import annotations

import asyncio
import os
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
from pydantic import ValidationError

from ...core import generation_service, settings_db
from ...core.config import APP_NAME, APP_VERSION
from ...core.events import AppEvent
from ...core.models import GenerationRoute, GenerationSettings, ImageProvider, VideoSource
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
# Quick picks for fal.ai video models: (button, endpoint id). Any id works.
FAL_PICKS: tuple[tuple[str, str], ...] = (("Kling 4.5 Preview", generation_service.FAL_EXAMPLE_MODEL),)
VIDEO_MODEL_HELP = {
    VideoSource.VEO: ("For example, veo-3.1-fast-generate-preview", "Any Veo model on your Gemini key. Load models lists them."),
    VideoSource.FAL: (
        f"For example, {generation_service.FAL_EXAMPLE_MODEL}",
        "Any fal.ai image-to-video endpoint id, copied from the model's page on fal.ai.",
    ),
}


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
        self._build_key_controls()
        self._build_generation_controls(settings.generation)

    # -------------------------------------------------------------- API keys

    def _build_key_controls(self) -> None:
        self._saved_keys = self.app.settings_store.saved_keys()
        self.key_fields: dict[str, ft.TextField] = {}
        self.key_remove_buttons: dict[str, ft.Control] = {}
        self.keys_status = ft.Text(size=12, color=COLORS.text_muted, visible=False)
        for name in settings_db.SECRET_NAMES:
            field = styled_text_field(
                label=None,
                hint_text=self._key_hint(name),
                on_submit=partial(self._save_key, name),
                expand=True,
                dense=True,
            )
            field.password = True  # never shown; a saved key is never put back in the field
            field.can_reveal_password = True
            self.key_fields[name] = field
            remove = ghost_button("Remove", icon=ft.Icons.DELETE_OUTLINE, on_click=partial(self._remove_key, name))
            remove.visible = name in self._saved_keys
            self.key_remove_buttons[name] = remove

    def _key_source(self, names: tuple[str, ...] | list[str]) -> tuple[str, str] | None:
        """("env", name) when an environment variable has the key, ("saved", name) when Komaya has it."""
        for name in names:
            if os.environ.get(name, "").strip():
                return "env", name
        for name in names:
            if name in self._saved_keys:
                return "saved", name
        return None

    def _key_hint(self, name: str) -> str:
        if os.environ.get(name, "").strip():
            return f"Set by the environment variable {name}, which is used first"
        if name in self._saved_keys:
            return "Saved (encrypted). Paste a new key to replace it"
        return "Paste the key"

    def _keys_section(self) -> ft.Control:
        rows = []
        for name, label in settings_db.SECRET_NAMES.items():
            rows.append(
                ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(width=150, content=ft.Text(label, size=13, color=COLORS.text)),
                        self.key_fields[name],
                        secondary_button("Save", on_click=partial(self._save_key, name)),
                        self.key_remove_buttons[name],
                    ],
                )
            )
        return section(
            "API keys",
            ft.Text(
                "Keys are saved encrypted in Komaya's settings database. The key that unlocks them stays in this "
                "computer's keychain, never in the file. A key set as an environment variable is used first.",
                size=12,
                color=COLORS.text_muted,
            ),
            *rows,
            self.keys_status,
        )

    def _keys_changed(self, message: str, ok: bool = True) -> None:
        self._saved_keys = self.app.settings_store.saved_keys()
        for name, field in self.key_fields.items():
            field.value = ""
            field.hint_text = self._key_hint(name)
            self.key_remove_buttons[name].visible = name in self._saved_keys
        self.keys_status.value = message
        self.keys_status.color = COLORS.success if ok else COLORS.error
        self.keys_status.visible = True
        self._refresh_key_status()
        self._sync_video_groups()
        self.app.page.update()

    async def _save_key(self, name: str, _event: object = None) -> None:
        value = (self.key_fields[name].value or "").strip()
        label = settings_db.SECRET_NAMES[name]
        if not value:
            self._keys_changed(f"Paste the {label} key first.", ok=False)
            return
        try:
            await asyncio.to_thread(self.app.settings_store.save_key, name, value)
        except (settings_db.SecretsUnavailable, ValueError, OSError) as exc:
            self._keys_changed(str(exc), ok=False)
            return
        self._keys_changed(f"{label} key saved, encrypted.")

    async def _remove_key(self, name: str, _event: object = None) -> None:
        await asyncio.to_thread(self.app.settings_store.remove_key, name)
        self._keys_changed(f"{settings_db.SECRET_NAMES[name]} key removed.")

    def _key_line(self, names: tuple[str, ...], what: str, note: str = "") -> tuple[bool, str]:
        source = self._key_source(names)
        if source is None:
            return False, f"No {what} key. Paste it under API keys below, or set {' or '.join(names)}.{note}"
        kind, name = source
        where = f"the environment variable {name}" if kind == "env" else "Komaya (encrypted)"
        return True, f"{what} key found in {where}."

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
        self.base_url_field = styled_text_field(
            label="Service address",
            value=gen.api_base_url,
            hint_text="https://my-service.example/v1",
            helper="The web address of the OpenAI-style service. Its key goes in OPENAI_COMPATIBLE_API_KEY.",
            expand=True,
        )
        self.base_url_row = ft.Row(controls=[self.base_url_field], visible=gen.provider is ImageProvider.OTHER)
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
        self._build_video_controls(gen)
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
        self._sync_video_groups()

    # ----------------------------------------------------------------- video

    def _build_video_controls(self, gen: GenerationSettings) -> None:
        self._video_source = gen.video_source
        self._video_provider = gen.video_provider
        self.video_provider_control = segmented_control(
            options=[(provider.value, provider.label) for provider in ImageProvider],
            selected=gen.video_provider.value,
            on_change=self._on_video_provider_change,
        )
        self.video_provider_row = self._setting_row(
            "Service", "Which service makes the video, through the OpenAI package.", self.video_provider_control
        )
        self.video_base_url_field = styled_text_field(
            label="Video service address",
            value=gen.video_base_url,
            hint_text="https://my-service.example/v1",
            helper="The web address of the OpenAI-style service. Its key goes in OPENAI_COMPATIBLE_API_KEY.",
            expand=True,
        )
        self.video_base_url_row = ft.Row(controls=[self.video_base_url_field])
        self.video_source_control = segmented_control(
            options=[(source.value, source.label) for source in VideoSource],
            selected=gen.video_source.value,
            on_change=self._on_video_source_change,
            tooltip="Where clip videos come from",
        )
        self.video_note = ft.Text(size=12, color=COLORS.text_muted)
        self.video_model_field = styled_text_field(label="Video model", value=gen.video_model, expand=True)
        self.load_video_models_button = secondary_button(
            "Load models", icon=ft.Icons.REFRESH, on_click=self._load_video_models
        )
        self.video_model_picker = styled_dropdown(
            label="Available video models", options=[], on_select=self._on_video_model_pick, expand=True
        )
        self.video_model_picker_row = ft.Row(controls=[self.video_model_picker], visible=False)
        self.fal_picks = ft.Row(
            spacing=4,
            wrap=True,
            controls=[
                ft.Text("Quick pick", size=12, color=COLORS.text_muted),
                *[
                    ghost_button(label, color=COLORS.accent, on_click=lambda e, m=model: self._use_video_model(m))
                    for label, model in FAL_PICKS
                ],
            ],
        )
        self.mcp_server_field = styled_text_field(
            label="MCP server",
            value=gen.mcp_server,
            hint_text="npx -y some-video-mcp   or   https://example.hf.space/gradio_api/mcp/",
            helper="A command that starts the server on this computer, or the server's https address.",
            expand=True,
        )
        self.load_tools_button = secondary_button("Load tools", icon=ft.Icons.REFRESH, on_click=self._load_tools)
        self.mcp_tool_field = styled_text_field(
            label="Tool",
            value=gen.mcp_tool,
            hint_text="The tool that turns an image into a video",
            expand=True,
        )
        self.mcp_tool_picker = styled_dropdown(
            label="Tools on this server", options=[], on_select=self._on_tool_pick, expand=True
        )
        self.mcp_tool_picker_row = ft.Row(controls=[self.mcp_tool_picker], visible=False)
        self.video_options_field = styled_text_field(
            label="Video options (optional)",
            value=gen.video_options,
            hint_text='{"resolution": "480p"}',
            multiline=True,
            min_lines=2,
            max_lines=4,
            expand=True,
        )
        self.video_options_help = ft.Text(
            'Extra model inputs as JSON. To send a value under the model\'s own name, use "{image}", '
            '"{prompt}" or "{duration}", such as {"first_frame_url": "{image}"}.',
            size=12,
            color=COLORS.text_muted,
        )
        self.video_options_group = ft.Column(
            spacing=6, tight=True, controls=[ft.Row(controls=[self.video_options_field]), self.video_options_help]
        )
        self.video_status = ft.Text(size=12, color=COLORS.text_muted, visible=False)
        self.video_key_status = ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self.veo_row = ft.Row(
            controls=[self.video_model_field, self.load_video_models_button],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.mcp_group = ft.Column(
            spacing=12,
            tight=True,
            controls=[
                ft.Row(
                    controls=[self.mcp_server_field, self.load_tools_button],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                self.mcp_tool_picker_row,
                self.mcp_tool_field,
            ],
        )

    def _video_key_line(self) -> tuple[bool, str]:
        source = self._video_source
        if source is VideoSource.GEMINI_WEBSITE:
            return True, ""
        if source is VideoSource.OPENAI_STYLE:
            provider = self._video_provider
            return self._key_line(generation_service.API_KEY_ENV[provider], provider.label)
        if source is VideoSource.VEO:
            return self._key_line(generation_service.API_KEY_ENV[ImageProvider.GEMINI], "Gemini", " Veo needs billing on the key.")
        if source is VideoSource.FAL:
            return self._key_line(generation_service.FAL_KEY_ENV, "fal.ai", " fal.ai bills per second of video.")
        found = self._key_source(("KOMAYA_MCP_TOKEN",))
        return True, (
            "MCP token found; it is sent to https servers."
            if found
            else "Servers that need a token (such as Hugging Face) use the MCP server token under API keys."
        )

    def _sync_video_groups(self) -> None:
        source = self._video_source
        notes = {
            VideoSource.GEMINI_WEBSITE: "Uses the browser above. Making videos there needs a Google AI plan "
            "on the signed-in Google account.",
            VideoSource.OPENAI_STYLE: "Any OpenAI-style service and its video model, such as OpenAI's Sora. "
            "Komaya sends the first frame and the motion and takes the video back.",
            VideoSource.VEO: "Google's Veo models through the Gemini API.",
            VideoSource.FAL: "Any image-to-video model on fal.ai, such as Kling 4.5.",
            VideoSource.MCP: "A video tool on any MCP server. Komaya sends the start image and the prompt "
            "and takes the video back.",
        }
        self.video_note.value = notes[source]
        api_service = source is VideoSource.OPENAI_STYLE
        self.video_provider_row.visible = api_service
        self.video_base_url_row.visible = api_service and self._video_provider is ImageProvider.OTHER
        self.veo_row.visible = source in (VideoSource.VEO, VideoSource.FAL, VideoSource.OPENAI_STYLE)
        self.load_video_models_button.visible = source in (VideoSource.VEO, VideoSource.OPENAI_STYLE)
        if api_service:
            self.video_model_field.hint_text = f"For example, {generation_service.VIDEO_MODEL_EXAMPLES[self._video_provider]}"
            self.video_model_field.helper = "Any video model the service offers. Load models lists them."
        elif source in VIDEO_MODEL_HELP:
            hint, helper = VIDEO_MODEL_HELP[source]
            self.video_model_field.hint_text = hint
            self.video_model_field.helper = helper
        self.video_model_picker_row.visible = self.video_model_picker_row.visible and source in (
            VideoSource.VEO, VideoSource.OPENAI_STYLE
        )
        self.fal_picks.visible = source is VideoSource.FAL
        self.mcp_group.visible = source is VideoSource.MCP
        self.video_options_group.visible = source in (VideoSource.FAL, VideoSource.MCP, VideoSource.OPENAI_STYLE)
        ok, text = self._video_key_line()
        self.video_key_status.visible = bool(text)
        self.load_video_models_button.disabled = not ok
        self.video_key_status.controls = [
            ft.Icon(
                ft.Icons.CHECK_CIRCLE_OUTLINE if ok else ft.Icons.WARNING_AMBER,
                size=16,
                color=COLORS.success if ok else COLORS.warning,
            ),
            ft.Text(text, size=12, color=COLORS.text_muted, expand=True),
        ]

    def _on_video_source_change(self, event: ft.Event[ft.SegmentedButton]) -> None:
        value = self._choice(event)
        if value:
            self._video_source = VideoSource(value)
            self.video_status.visible = False
            self._sync_video_groups()
            self.app.page.update()

    def _on_video_provider_change(self, event: ft.Event[ft.SegmentedButton]) -> None:
        value = self._choice(event)
        if value:
            self._video_provider = ImageProvider(value)
            self.video_model_picker.options = []
            self.video_model_picker_row.visible = False
            self.video_status.visible = False
            self._sync_video_groups()
            self.app.page.update()

    def _use_video_model(self, model: str) -> None:
        self.video_model_field.value = model
        self.video_model_field.error = None
        self.app.page.update()

    def _on_tool_pick(self, event: ft.Event[ft.Dropdown]) -> None:
        if event.control.value:
            self.mcp_tool_field.value = event.control.value
            self.mcp_tool_field.error = None
            self.app.page.update()

    async def _load_tools(self) -> None:
        server = (self.mcp_server_field.value or "").strip()
        self.mcp_server_field.error = None
        if not server:
            self.mcp_server_field.error = "Enter a server command or address first."
            self.app.page.update()
            return
        self.load_tools_button.disabled = True
        self.video_status.value = "Connecting to the MCP server…"
        self.video_status.color = COLORS.text_muted
        self.video_status.visible = True
        self.app.page.update()
        try:
            tools = await asyncio.to_thread(generation_service.list_mcp_tools, server)
        except generation_service.GenerationError as exc:
            self.video_status.value = str(exc)
            self.video_status.color = COLORS.error
            self.mcp_tool_picker_row.visible = False
        else:
            self.mcp_tool_picker.options = [
                ft.DropdownOption(key=t.name, text=f"{t.name}: {t.description[:60]}" if t.description else t.name)
                for t in tools
            ]
            names = [t.name for t in tools]
            self.mcp_tool_picker.value = self.mcp_tool_field.value if self.mcp_tool_field.value in names else None
            self.mcp_tool_picker_row.visible = bool(tools)
            self.video_status.value = (
                f"{len(tools)} {'tool' if len(tools) == 1 else 'tools'} on this server. Pick the one that makes videos."
                if tools
                else "The server listed no tools."
            )
            self.video_status.color = COLORS.text_muted
        finally:
            self.load_tools_button.disabled = False
        self.app.page.update()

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
        found, text = self._key_line(generation_service.API_KEY_ENV[self._provider], self._provider.label)
        self.load_models_button.disabled = not found
        self.load_models_button.tooltip = None if found else "Add the API key first"
        icon, color = (ft.Icons.CHECK_CIRCLE_OUTLINE, COLORS.success) if found else (ft.Icons.WARNING_AMBER, COLORS.warning)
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
        self.base_url_row.visible = self._provider is ImageProvider.OTHER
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
        try:
            probe = GenerationSettings(
                route=GenerationRoute.API, provider=self._provider, api_base_url=(self.base_url_field.value or "").strip()
            )
        except ValidationError:
            self.base_url_field.error = "The address must start with https://"
            self.app.page.update()
            return
        self.base_url_field.error = None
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
        api_service = self._video_source is VideoSource.OPENAI_STYLE
        try:
            probe = GenerationSettings(
                route=GenerationRoute.API,
                provider=ImageProvider.GEMINI,
                video_source=self._video_source,
                video_provider=self._video_provider,
                video_base_url=(self.video_base_url_field.value or "").strip(),
            )
        except ValidationError:
            self.video_base_url_field.error = "The address must start with https://"
            self.app.page.update()
            return
        self.video_base_url_field.error = None
        asked = self._video_provider.label if api_service else "Gemini"
        self.load_video_models_button.disabled = True
        self.video_status.value = f"Asking {asked} for its video models…"
        self.video_status.color = COLORS.text_muted
        self.video_status.visible = True
        self.app.page.update()
        try:
            models = await asyncio.to_thread(generation_service.list_video_models, probe)
        except generation_service.GenerationError as exc:
            self.video_status.value = str(exc)
            self.video_status.color = COLORS.error
            self.video_model_picker_row.visible = False
        else:
            self.video_model_picker.options = [ft.DropdownOption(key=m, text=m) for m in models]
            self.video_model_picker.value = (
                self.video_model_field.value if self.video_model_field.value in models else None
            )
            self.video_model_picker_row.visible = bool(models)
            self.video_status.value = (
                f"{len(models)} video {'model' if len(models) == 1 else 'models'} available."
                if models
                else f"{asked} listed no video models for this key. You can still type a model name."
                if api_service
                else "Gemini listed no Veo models for this key. Veo needs billing on the key's project."
            )
            self.video_status.color = COLORS.text_muted
        finally:
            self._sync_video_groups()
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
            self._setting_row(
                "Service", "Which service draws, through the OpenAI package.", self.provider_control
            ),
            self.base_url_row,
            ft.Row(
                controls=[self.model_field, self.load_models_button],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            self.model_picker_row,
            self.models_status,
            self.key_status,
        ]
        return section(
            "Image and video generation",
            self._setting_row(
                "Draw characters and frames with",
                "Browser uses the Gemini website in Chrome and works on a free account. API calls "
                "the image model you choose and is billed by the provider.",
                self.route_control,
            ),
            self.browser_group,
            self.api_group,
            divider(),
            self._setting_row(
                "Make clip videos with",
                "Clips are cut from a video. Pick where it is made; the model is your choice.",
                self.video_source_control,
            ),
            self.video_note,
            self.video_provider_row,
            self.video_base_url_row,
            self.veo_row,
            self.video_model_picker_row,
            self.fal_picks,
            self.mcp_group,
            self.video_options_group,
            self.video_status,
            self.video_key_status,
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
                                        f"{load_error} The unreadable file was kept next to it, "
                                        "ending in .corrupt.",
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
            ("Settings database", str(self.app.settings_store.path)),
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
                    self._keys_section(),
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
        for field in (
            self.model_field,
            self.video_model_field,
            self.base_url_field,
            self.video_base_url_field,
            self.attempts_field,
            self.browser_url_field,
            self.video_options_field,
            self.mcp_server_field,
            self.mcp_tool_field,
        ):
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
        if self._video_source is VideoSource.FAL and not (self.video_model_field.value or "").strip():
            self.video_model_field.error = "Enter the fal.ai model id, or use a quick pick."
            problems.append("fal.ai needs a model")
            return None
        if self._route is GenerationRoute.API and self._provider is ImageProvider.OTHER and not (self.base_url_field.value or "").strip():
            self.base_url_field.error = "Enter the service's web address."
            problems.append("the Other service needs an address")
            return None
        if self._video_source is VideoSource.OPENAI_STYLE:
            if not (self.video_model_field.value or "").strip():
                self.video_model_field.error = "Type a video model or pick one from Load models."
                problems.append("the video service needs a model")
                return None
            if self._video_provider is ImageProvider.OTHER and not (self.video_base_url_field.value or "").strip():
                self.video_base_url_field.error = "Enter the video service's web address."
                problems.append("the Other video service needs an address")
                return None
        if self._video_source is VideoSource.MCP:
            for field, what in ((self.mcp_server_field, "a server"), (self.mcp_tool_field, "a tool")):
                if not (field.value or "").strip():
                    field.error = f"Enter {what}, or use Load tools."
                    problems.append(f"the MCP route needs {what}")
                    return None
        current = self.app.settings_store.settings.generation
        try:
            return GenerationSettings.model_validate(
                {
                    **current.model_dump(),
                    "route": self._route,
                    "provider": self._provider,
                    "model": model,
                    "api_base_url": (self.base_url_field.value or "").strip(),
                    "video_source": self._video_source,
                    "video_provider": self._video_provider,
                    "video_base_url": (self.video_base_url_field.value or "").strip(),
                    "video_model": (self.video_model_field.value or "").strip(),
                    "video_options": (self.video_options_field.value or "").strip(),
                    "mcp_server": (self.mcp_server_field.value or "").strip(),
                    "mcp_tool": (self.mcp_tool_field.value or "").strip(),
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
                self.video_base_url_field if "video_base_url" in text
                else self.base_url_field if "api_base_url" in text
                else self.browser_url_field if "browser_url" in text
                else self.video_options_field if "video_options" in text
                else self.video_model_field if "video_model" in text
                else self.model_field
            )
            target.error = message[:1].upper() + message[1:] + "."
            problems.append(message)
            return None


def build_settings_view(app: "FactoryApp") -> ft.Control:
    return SettingsView(app).build()
