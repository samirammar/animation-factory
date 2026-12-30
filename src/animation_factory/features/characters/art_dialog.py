"""Design a character with AI: describe it, see the drawing, keep it or try again."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import flet as ft
from PIL import Image

from ...core import character_art_service, character_service
from ...core.character_art_service import CharacterArt
from ...core.generation_service import GenerationError, make_generator
from ...core.models import Character, GenerationRoute
from ...core.project_manager import ProjectError
from ...processing.background import SCREEN_COLORS
from ...processing.errors import ProcessingError
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    form_error_text,
    ghost_button,
    primary_button,
    secondary_button,
    section,
    segmented_control,
    segmented_value,
    set_form_error,
    stage,
    styled_text_field,
)
from ...ui.components.thumbnails import render_thumbnail
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

PREVIEW = 300
SCREEN_CHOICES = (("auto", "Auto"), ("#00FF00", "Green"), ("#FF00FF", "Magenta"), ("#0000FF", "Blue"))


class CharacterArtDialog:
    """One character, one drawing at a time. Nothing changes until "Use this drawing"."""

    def __init__(self, app: "FactoryApp", character: Character) -> None:
        self.app = app
        project = app.current_project
        if project is None:
            raise ValueError("No project is open.")
        self.project = project
        self.character_id = character.id
        self.art: CharacterArt | None = None
        self.busy = False
        settings = app.settings_store.settings.generation
        route = (
            "the Gemini website" if settings.route is GenerationRoute.BROWSER
            else f"the {settings.provider.label} API ({settings.model or 'no model chosen'})"
        )
        self.description_field = styled_text_field(
            label="Who is the character?",
            value=character.description,
            hint_text="A young desert ranger in a sand-colored hooded cloak, leather boots, "
            "a short curved bow on the back",
            multiline=True,
            min_lines=3,
            max_lines=3,
            autofocus=True,
        )
        self.style_field = styled_text_field(
            label="Art style (optional)",
            value=character.art_style,
            hint_text="Hand-painted 2D game art, bold clean outlines, soft cel shading",
        )
        self.screen_control = segmented_control(options=SCREEN_CHOICES, selected="auto")
        self.replace_switch = ft.Switch(
            label="Replace the current reference images",
            value=bool(character.reference_images),
            visible=bool(character.reference_images),
        )
        self.preview = stage(self._placeholder(), width=PREVIEW, height=PREVIEW, radius=12)
        self.status = ft.Text("", size=12, color=COLORS.text_muted)
        self.ring = ft.ProgressRing(width=16, height=16, stroke_width=2, visible=False, color=COLORS.accent)
        self.error_text = form_error_text()
        self.draw_button = primary_button("Draw it", icon=ft.Icons.AUTO_AWESOME, on_click=self._on_draw)
        self.again_button = secondary_button("Try again", icon=ft.Icons.REFRESH, on_click=self._on_draw)
        self.use_button = primary_button("Use this drawing", icon=ft.Icons.CHECK, on_click=self._on_use)
        self.again_button.visible = False
        self.use_button.visible = False
        self.cancel_button = ghost_button("Cancel", on_click=self._close)
        form = ft.Column(
            expand=True,
            spacing=12,
            tight=True,
            controls=[
                self.description_field,
                self.style_field,
                section(
                    "Background",
                    self.screen_control,
                    note="Drawn on this flat color, then removed. Auto avoids colors the description names.",
                ),
                self.replace_switch,
                ft.Text(
                    f"Drawn by {route}: full body, side view facing right, standing. That pose is "
                    "where every clip's video starts.",
                    size=11,
                    color=COLORS.text_dim,
                ),
                self.error_text,
            ],
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.AUTO_AWESOME,
            title=f"Design {character.name} with AI",
            subtitle="Describe the character. Komaya has it drawn, removes the background and shows you the result.",
            width=860,
            content=ft.Row(
                controls=[
                    form,
                    ft.Column(
                        tight=True,
                        spacing=8,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[self.preview, ft.Row(controls=[self.ring, self.status], spacing=8, tight=True)],
                    ),
                ],
                spacing=20,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            actions=[self.cancel_button, self.again_button, self.draw_button, self.use_button],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _close(self, _event: object = None) -> None:
        if not self.busy:
            self.app.page.pop_dialog()

    @staticmethod
    def _placeholder() -> ft.Control:
        return ft.Column(
            tight=True,
            spacing=6,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Icon(ft.Icons.PERSON_OUTLINE, size=40, color=COLORS.text_dim),
                ft.Text("The drawing shows up here", size=12, color=COLORS.text_dim),
            ],
        )

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.busy = busy
        self.ring.visible = busy
        self.status.value = message
        for control in (self.draw_button, self.again_button, self.use_button, self.cancel_button):
            control.disabled = busy
        self.description_field.disabled = busy
        self.style_field.disabled = busy

    def _on_draw(self, _event: object = None) -> None:
        if self.busy:
            return
        description = (self.description_field.value or "").strip()
        if not description:
            set_form_error(self.error_text, "Describe the character first: what they look like, wear and carry.")
            self.app.page.update()
            return
        set_form_error(self.error_text, None)
        screen = segmented_value(self.screen_control, "auto") or "auto"
        color = character_art_service.pick_screen_color(description, self.style_field.value or "") if screen == "auto" else screen
        self._set_busy(True, f"Drawing on {SCREEN_COLORS.get(color, 'a screen color')}. This can take a few minutes…")
        self.app.page.update()
        self.app.page.run_task(self._draw, description, (self.style_field.value or "").strip(), screen)

    async def _draw(self, description: str, style: str, screen: str) -> None:
        settings = self.app.settings_store.settings.generation
        try:
            generator = make_generator(settings, self.app.settings_store.data_dir)
            art = await asyncio.to_thread(
                character_art_service.generate_character_art,
                self.project,
                self.character_id,
                description,
                generator,
                style=style,
                screen_color=screen,
                attempts=settings.max_attempts,
            )
        except (GenerationError, ProjectError, ProcessingError) as exc:
            self._set_busy(False)
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        except Exception as exc:  # unexpected boundary; keep the dialog usable
            logger.exception("Character design failed")
            self._set_busy(False)
            set_form_error(self.error_text, f"Unexpected error: {exc}")
            self.app.page.update()
            return
        self.art = art
        with Image.open(art.transparent) as image:
            data = render_thumbnail(image.convert("RGBA"), size=PREVIEW - 12, checkerboard=True)
        self.preview.content = ft.Image(src=data, width=PREVIEW - 12, height=PREVIEW - 12, fit=ft.BoxFit.CONTAIN)
        self._set_busy(False, "Keep it, or change the words and try again.")
        self.draw_button.visible = False
        self.again_button.visible = True
        self.use_button.visible = True
        self.app.page.update()

    def _on_use(self, _event: object = None) -> None:
        if self.busy or self.art is None:
            return
        try:
            character_service.update_character(
                self.project,
                self.character_id,
                description=(self.description_field.value or "").strip(),
                art_style=(self.style_field.value or "").strip(),
            )
            character_art_service.use_character_art(
                self.project, self.character_id, self.art, replace=bool(self.replace_switch.value)
            )
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        self.app.page.pop_dialog()
        self.app.show_snack("New reference image added. Clips start from it.", kind="success")
        self.app.refresh()


def open_character_art_dialog(app: "FactoryApp", character_id: str, _event: object = None) -> None:
    project = app.current_project
    if project is None:
        return
    try:
        character = character_service.get_character(project, character_id)
    except ProjectError as exc:
        app.show_snack(str(exc), kind="error")
        return
    CharacterArtDialog(app, character).open()
