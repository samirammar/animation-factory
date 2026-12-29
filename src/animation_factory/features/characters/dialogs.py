"""Dialogs for creating and editing characters and animations."""

from __future__ import annotations

from typing import TYPE_CHECKING

import flet as ft
from pydantic import ValidationError

from ...core import character_service
from ...core.constants import (
    DEFAULT_ANIMATION_PRESETS,
    MAX_FPS,
    MAX_FRAME_SIZE,
    MIN_FPS,
    MIN_FRAME_SIZE,
)
from ...core.models import Animation, Character, PivotConfig, PivotMode, PlaybackDirection
from ...core.project_manager import ProjectError, format_validation_error
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    form_error_text,
    ghost_button,
    primary_button,
    section,
    segmented_control,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp


_PIVOT_SHORT_LABELS: dict[PivotMode, str] = {PivotMode.CUSTOM: "Custom"}
_LOOP = "loop"
_ONCE = "once"


def _pivot_options() -> list[tuple[str, str]]:
    return [(mode.value, _PIVOT_SHORT_LABELS.get(mode, mode.label)) for mode in PivotMode]


def _direction_options() -> list[tuple[str, str]]:
    return [(direction.value, direction.label) for direction in PlaybackDirection]


def _selected(control: ft.SegmentedButton, default: str) -> str:
    """Current value of a single-choice segmented control."""
    selected = control.selected
    if isinstance(selected, (list, tuple, set)):
        return next(iter(selected), default) or default
    return default


class CharacterDialog:
    """Create or edit a character workspace."""

    def __init__(self, app: "FactoryApp", character: Character | None = None) -> None:
        self.app = app
        self.character = character
        project = app.current_project
        if project is None:
            raise ValueError("No project is open.")
        self.project = project
        editing = character is not None
        pivot = character.pivot if character is not None else PivotConfig()

        self.name_field = styled_text_field(
            label="Character name",
            value=character.name if character is not None else "",
            hint_text="For example, Desert Guardian",
            autofocus=True,
            on_submit=self._submit,
        )
        self.description_field = styled_text_field(
            label="Description (optional)",
            value=character.description if character is not None else "",
            hint_text="Role, personality, or production notes",
            multiline=True,
            min_lines=2,
            max_lines=3,
        )
        self.art_style_field = styled_text_field(
            label="Art style (optional)",
            value=character.art_style if character is not None else "",
            hint_text="For example, pixel art, hand-painted, or cel shaded",
        )
        self.frame_width_field = styled_text_field(
            label="Frame width (px)",
            value=(
                str(character.frame_width)
                if character is not None and character.frame_width is not None
                else ""
            ),
            hint_text=str(project.frame_width),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.frame_height_field = styled_text_field(
            label="Frame height (px)",
            value=(
                str(character.frame_height)
                if character is not None and character.frame_height is not None
                else ""
            ),
            hint_text=str(project.frame_height),
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.pivot_mode_control = segmented_control(
            options=_pivot_options(),
            selected=pivot.mode.value,
            on_change=self._on_pivot_select,
            tooltip="Where the character's anchor point sits in each frame",
            expand=True,
        )
        self.pivot_x_field = styled_text_field(
            label="Pivot x (0–1)",
            value="" if pivot.x is None else f"{pivot.x:g}",
            hint_text="0.5",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.pivot_y_field = styled_text_field(
            label="Pivot y (0–1)",
            value="" if pivot.y is None else f"{pivot.y:g}",
            hint_text="1.0",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        self.custom_pivot_section = ft.Column(
            controls=[
                ft.Row(controls=[self.pivot_x_field, self.pivot_y_field], spacing=10),
                ft.Text(
                    "Use values from 0 to 1. (0, 0) is the top-left corner of the frame "
                    "and (1, 1) the bottom-right corner.",
                    size=11,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=6,
            tight=True,
            visible=pivot.mode is PivotMode.CUSTOM,
        )
        self.error_text = form_error_text()

        self.dialog = dialog_shell(
            icon=ft.Icons.PERSON_OUTLINE,
            title="Edit character" if editing else "New character",
            subtitle="A character holds its reference art, frame size, pivot, and animations.",
            width=600,
            content=ft.Column(
                controls=[
                    self.name_field,
                    self.description_field,
                    self.art_style_field,
                    ft.Row(
                        controls=[self.frame_width_field, self.frame_height_field],
                        spacing=10,
                    ),
                    ft.Text(
                        f"Leave both blank to use the project default "
                        f"({project.frame_width}×{project.frame_height} px).",
                        size=11,
                        color=COLORS.text_dim,
                    ),
                    section("Pivot", ft.Row(controls=[self.pivot_mode_control])),
                    self.custom_pivot_section,
                    self.error_text,
                ],
                spacing=12,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ghost_button("Cancel", on_click=self._cancel),
                primary_button(
                    "Save changes" if editing else "Create character",
                    icon=ft.Icons.EDIT_OUTLINED if editing else ft.Icons.ADD,
                    on_click=self._submit,
                ),
            ],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _cancel(self) -> None:
        self.app.page.pop_dialog()

    def _on_pivot_select(self, _event: object = None) -> None:
        self.custom_pivot_section.visible = (
            _selected(self.pivot_mode_control, PivotMode.BOTTOM_CENTER.value)
            == PivotMode.CUSTOM.value
        )
        self.app.page.update()

    def _clear_errors(self) -> None:
        for field in (
            self.name_field,
            self.frame_width_field,
            self.frame_height_field,
            self.pivot_x_field,
            self.pivot_y_field,
        ):
            field.error = None
        set_form_error(self.error_text, None)

    @staticmethod
    def _parse_optional_int(field: ft.TextField, label: str) -> int | None:
        raw = (field.value or "").strip()
        if not raw:
            field.error = None
            return None
        try:
            value = int(raw)
        except ValueError:
            field.error = f"Enter a whole number between {MIN_FRAME_SIZE} and {MAX_FRAME_SIZE}."
            raise ValueError(f"{label} must be a whole number.") from None
        if not MIN_FRAME_SIZE <= value <= MAX_FRAME_SIZE:
            field.error = f"Enter a whole number between {MIN_FRAME_SIZE} and {MAX_FRAME_SIZE}."
            raise ValueError(
                f"{label} must be between {MIN_FRAME_SIZE} and {MAX_FRAME_SIZE}."
            )
        field.error = None
        return value

    @staticmethod
    def _parse_custom_coordinate(field: ft.TextField, label: str) -> float:
        raw = (field.value or "").strip()
        if not raw:
            field.error = "Enter a value between 0 and 1."
            raise ValueError(f"{label} is required for a custom pivot.")
        try:
            value = float(raw)
        except ValueError:
            field.error = "Enter a decimal number between 0 and 1."
            raise ValueError(f"{label} must be a number between 0 and 1.") from None
        if not 0.0 <= value <= 1.0:
            field.error = "Enter a decimal number between 0 and 1."
            raise ValueError(f"{label} must be between 0 and 1.")
        field.error = None
        return value

    def _submit(self) -> None:
        self._clear_errors()
        name = (self.name_field.value or "").strip()
        if not name:
            self.name_field.error = "Character name is required."

        width: int | None = None
        height: int | None = None
        try:
            width = self._parse_optional_int(self.frame_width_field, "Frame width")
            height = self._parse_optional_int(self.frame_height_field, "Frame height")
        except ValueError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        problem = False
        if not name:
            problem = True
        if (width is None) != (height is None):
            empty_field = self.frame_width_field if width is None else self.frame_height_field
            empty_field.error = "Set both width and height, or leave both blank."
            set_form_error(
                self.error_text, "Frame dimensions need both width and height."
            )
            problem = True
        if problem:
            self.app.page.update()
            return

        try:
            mode = PivotMode(
                _selected(self.pivot_mode_control, PivotMode.BOTTOM_CENTER.value)
            )
            if mode is PivotMode.CUSTOM:
                pivot_x: float | None = self._parse_custom_coordinate(
                    self.pivot_x_field, "Pivot x"
                )
                pivot_y: float | None = self._parse_custom_coordinate(
                    self.pivot_y_field, "Pivot y"
                )
            else:
                pivot_x = pivot_y = None
            pivot = PivotConfig(mode=mode, x=pivot_x, y=pivot_y)
        except ValueError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        except ValidationError as exc:
            set_form_error(self.error_text, format_validation_error(exc))
            self.app.page.update()
            return

        description = (self.description_field.value or "").strip()
        art_style = (self.art_style_field.value or "").strip()
        try:
            if self.character is None:
                character = character_service.add_character(
                    self.project,
                    name=name,
                    description=description,
                    art_style=art_style,
                    frame_width=width,
                    frame_height=height,
                    pivot=pivot,
                )
                message = f"Created character '{character.name}'"
            else:
                character = character_service.update_character(
                    self.project,
                    self.character.id,
                    name=name,
                    description=description,
                    art_style=art_style,
                    frame_width=width,
                    frame_height=height,
                    pivot=pivot,
                )
                message = f"Saved character '{character.name}'"
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        self.app.selected_character_id = character.id
        self.app.commit_project_change(message=message, close_dialog=True)


class AnimationDialog:
    """Create or edit an animation belonging to a character."""

    def __init__(
        self,
        app: "FactoryApp",
        character_id: str,
        animation: Animation | None = None,
    ) -> None:
        self.app = app
        project = app.current_project
        if project is None:
            raise ValueError("No project is open.")
        self.project = project
        self.character_id = character_id
        self.animation = animation
        self.character = character_service.get_character(project, character_id)
        editing = animation is not None

        self.preset_dropdown = styled_dropdown(
            label="Start from a preset",
            value="__custom__",
            options=[
                ft.DropdownOption(key="__custom__", text="Custom name"),
                *[
                    ft.DropdownOption(key=preset, text=preset)
                    for preset in DEFAULT_ANIMATION_PRESETS
                ],
            ],
            on_select=self._on_preset_select,
        )
        self.preset_dropdown.visible = not editing

        self.name_field = styled_text_field(
            label="Animation name",
            value=animation.name if animation is not None else "",
            hint_text="For example, Idle",
            autofocus=not editing,
            on_submit=self._submit,
        )
        default_fps = animation.fps if animation is not None else project.default_fps
        self.fps_field = styled_text_field(
            label="Frames per second",
            value=str(default_fps),
            keyboard_type=ft.KeyboardType.NUMBER,
            helper=f"From {MIN_FPS} to {MAX_FPS} fps.",
        )
        self.direction_control = segmented_control(
            options=_direction_options(),
            selected=(
                animation.playback_direction.value
                if animation is not None
                else PlaybackDirection.FORWARD.value
            ),
            tooltip="Order the frames play in",
            expand=True,
        )
        loops = animation.loop if animation is not None else True
        self.loop_control = segmented_control(
            options=[(_LOOP, "Loop"), (_ONCE, "Play once")],
            selected=_LOOP if loops else _ONCE,
            tooltip="Repeat continuously or stop on the last frame",
            expand=True,
        )
        self.error_text = form_error_text()

        self.dialog = dialog_shell(
            icon=ft.Icons.MOVIE_OUTLINED,
            title="Edit animation" if editing else "New animation",
            subtitle=f"For {self.character.name}.",
            content=ft.Column(
                controls=[
                    self.preset_dropdown,
                    self.name_field,
                    self.fps_field,
                    section("Direction", ft.Row(controls=[self.direction_control])),
                    section("Playback", ft.Row(controls=[self.loop_control])),
                    self.error_text,
                ],
                spacing=12,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ghost_button("Cancel", on_click=self._cancel),
                primary_button(
                    "Save changes" if editing else "Create animation",
                    icon=ft.Icons.EDIT_OUTLINED if editing else ft.Icons.ADD,
                    on_click=self._submit,
                ),
            ],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _cancel(self) -> None:
        self.app.page.pop_dialog()

    def _on_preset_select(self, event: ft.Event[ft.Dropdown]) -> None:
        selected = event.control.value
        if selected and selected != "__custom__":
            self.name_field.value = selected
            self.name_field.error = None
            self.app.page.update()

    def _clear_errors(self) -> None:
        self.name_field.error = None
        self.fps_field.error = None
        set_form_error(self.error_text, None)

    def _submit(self) -> None:
        self._clear_errors()
        name = (self.name_field.value or "").strip()
        if not name:
            self.name_field.error = "Animation name is required."

        raw_fps = (self.fps_field.value or "").strip()
        fps: int | None
        try:
            fps = int(raw_fps)
        except ValueError:
            fps = None
        if fps is None or not MIN_FPS <= fps <= MAX_FPS:
            self.fps_field.error = f"Enter a whole number between {MIN_FPS} and {MAX_FPS}."

        if not name or fps is None or not MIN_FPS <= fps <= MAX_FPS:
            set_form_error(self.error_text, "Fix the highlighted fields to continue.")
            self.app.page.update()
            return

        direction = PlaybackDirection(
            _selected(self.direction_control, PlaybackDirection.FORWARD.value)
        )
        loop = _selected(self.loop_control, _LOOP) == _LOOP
        try:
            if self.animation is None:
                animation = character_service.add_animation(
                    self.project,
                    self.character_id,
                    name=name,
                    fps=fps,
                    loop=loop,
                    playback_direction=direction,
                )
                message = f"Created animation '{animation.name}' for '{self.character.name}'"
            else:
                animation = character_service.update_animation(
                    self.project,
                    self.character_id,
                    self.animation.id,
                    name=name,
                    fps=fps,
                    loop=loop,
                    playback_direction=direction,
                )
                message = f"Saved animation '{animation.name}'"
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return

        self.app.commit_project_change(message=message, close_dialog=True)


__all__ = ["AnimationDialog", "CharacterDialog"]
