"""Sprite Sheet Generator: per-animation sheet settings, live preview, and saving."""

from __future__ import annotations

import asyncio
import io
import logging
import threading
from functools import partial
from typing import TYPE_CHECKING, Any

import flet as ft
from PIL import Image, ImageDraw
from pydantic import ValidationError

from ...core import processing_service, sprite_service
from ...core.models import (
    Animation,
    Character,
    JobStatus,
    ProcessingJob,
    SpriteSheetConfig,
    SpriteSheetLayout,
    utcnow,
)
from ...core.project_manager import ProjectError
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...processing.sprite_builder import WARN_SHEET_DIMENSION, SheetLayoutInfo
from ...ui.components.primitives import (
    badge,
    big_number,
    card,
    empty_state,
    form_error_text,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
    segmented_control,
    set_form_error,
    stage,
    styled_dropdown,
    styled_text_field,
    toggle_chip,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

_PREVIEW_WIDTH = 880
_PREVIEW_HEIGHT = 420
_STAGE_HEIGHT = 460

# Short labels for the layout segmented control (values are SpriteSheetLayout).
_LAYOUT_LABELS: dict[SpriteSheetLayout, str] = {
    SpriteSheetLayout.HORIZONTAL: "Row",
    SpriteSheetLayout.VERTICAL: "Column",
    SpriteSheetLayout.GRID: "Grid",
}


def _rgba(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    cleaned = value.lstrip("#")[-6:]
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16), alpha)


def _render_sheet_preview(
    image: Image.Image, layout: SheetLayoutInfo, *, width: int = _PREVIEW_WIDTH, height: int = _PREVIEW_HEIGHT
) -> bytes:
    """Scale a generated sheet for display on the stage; never saves it.

    The checkerboard is drawn only inside the sheet's real bounds and the rest
    stays transparent, so the sheet reads as a lit card on the stage and its
    exact edges (including power-of-two padding) are visible.
    """
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    margin = 18
    box_w = max(1, width - margin * 2)
    box_h = max(1, height - margin * 2)
    scale = min(box_w / max(1, image.width), box_h / max(1, image.height))
    scaled_w = max(1, round(image.width * scale))
    scaled_h = max(1, round(image.height * scale))
    left = (width - scaled_w) // 2
    top = (height - scaled_h) // 2

    backdrop = Image.new("RGBA", (scaled_w, scaled_h), _rgba(COLORS.surface))
    draw = ImageDraw.Draw(backdrop)
    cell = 12
    light = _rgba(COLORS.surface_alt)
    for y in range(0, scaled_h, cell):
        for x in range(0, scaled_w, cell):
            if ((x // cell) + (y // cell)) % 2 == 0:
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=light)
    canvas.alpha_composite(backdrop, dest=(left, top))

    resized = image.convert("RGBA").resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    canvas.alpha_composite(resized, dest=(left, top))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    frame_outline = _rgba(COLORS.accent, 150)
    for rect in layout.rects:
        x0 = left + round(rect.x * scale)
        y0 = top + round(rect.y * scale)
        x1 = left + round((rect.x + rect.w) * scale)
        y1 = top + round((rect.y + rect.h) * scale)
        overlay_draw.rectangle(
            [x0, y0, max(x0, x1 - 1), max(y0, y1 - 1)],
            outline=frame_outline,
            width=1,
        )
    overlay_draw.rectangle(
        [left - 1, top - 1, left + scaled_w, top + scaled_h],
        outline=_rgba(COLORS.border_strong),
        width=1,
    )
    canvas.alpha_composite(overlay)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def _choice(event: object) -> str | None:
    """Selected value of a segmented control."""
    control = getattr(event, "control", None)
    selected = getattr(control, "selected", None)
    if isinstance(selected, (list, tuple, set)):
        return next(iter(selected), None)
    return None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _readout(value: ft.Row, caption: str) -> ft.Column:
    return ft.Column(
        controls=[value, ft.Text(caption, size=11, color=COLORS.text_dim)],
        spacing=0,
        tight=True,
    )


class SpriteSheetView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.character: Character | None = None
        self.animation: Animation | None = None
        self._disposed = False
        self._busy = False
        self._run_token = 0
        self._preview_token = 0
        self._cancel_event: threading.Event | None = None
        self._preview_cancel: threading.Event | None = None
        self._progress_value = 0.0
        self._form_controls: list[Any] = []
        self._selector_controls: list[Any] = []

        self._preview_host = ft.Container(alignment=ft.Alignment.CENTER, expand=True)
        self._size_readout = big_number("—", "px")
        self._frames_readout = big_number("—", "frames")
        self._grid_readout = big_number("—", "")
        self._fps_readout = big_number("—", "fps")
        self._meta_text = ft.Text("", size=12, color=COLORS.text_muted)
        self._status_host = ft.Container()
        self._padding_badge = badge(
            "Padded to power of two", color=COLORS.text_muted, bgcolor=COLORS.surface_alt
        )
        self._padding_badge.visible = False
        self._oversized_banner = ft.Container(
            visible=False,
            bgcolor=COLORS.warning_soft,
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
        )
        self._output_paths_text = ft.Text("", size=11, color=COLORS.text_dim, selectable=True)
        self._error_text = form_error_text()
        self._feedback_text = ft.Text("", size=12, color=COLORS.info, visible=False)
        self._progress_bar = ft.ProgressBar(
            value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt
        )
        self._progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self._cancel_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self._progress_row = ft.Row(
            controls=[
                ft.Container(content=self._progress_bar, expand=True),
                ft.Container(content=self._progress_label, width=210),
                self._cancel_button,
            ],
            spacing=10,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.generate_button = primary_button(
            "Save sheet",
            icon=ft.Icons.SAVE_OUTLINED,
            on_click=self._on_generate,
            tooltip="Write the sheet PNG and its JSON metadata into spritesheets/",
        )

    # --------------------------------------------------------------- selection

    def _resolve_selection(self) -> tuple[Character | None, Animation | None]:
        project = self.project
        if project is None or not project.characters:
            return None, None
        character = next(
            (item for item in project.characters if item.id == self.app.selected_character_id),
            project.characters[0],
        )
        if self.app.selected_character_id != character.id:
            self.app.selected_character_id = character.id
            self.app.selected_animation_id = None
        if not character.animations:
            return character, None
        animation = next(
            (
                item
                for item in character.animations
                if item.id == self.app.selected_animation_id
            ),
            character.animations[0],
        )
        if self.app.selected_animation_id != animation.id:
            self.app.selected_animation_id = animation.id
        return character, animation

    def _build_selectors(
        self, character: Character, animation: Animation | None
    ) -> ft.Control:
        project = self.project
        characters = project.characters if project is not None else []
        self.char_dropdown = styled_dropdown(
            label="Character",
            value=character.id,
            options=[ft.DropdownOption(key=item.id, text=item.name) for item in characters],
            on_select=self._on_character_select,
            expand=True,
        )
        self.anim_dropdown = styled_dropdown(
            label="Animation",
            value=animation.id if animation is not None else None,
            options=[
                ft.DropdownOption(
                    key=item.id,
                    text=f"{item.name} ({_plural(len(item.frames), 'frame')})",
                )
                for item in character.animations
            ],
            on_select=self._on_animation_select,
            expand=True,
            hint_text="No animations yet",
        )
        self._selector_controls = [self.char_dropdown, self.anim_dropdown]
        return ft.Row(
            controls=[
                ft.Container(content=self.char_dropdown, width=240),
                ft.Container(content=self.anim_dropdown, width=300),
                self._status_host,
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _on_character_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_character_id or self._busy:
            return
        self.app.selected_character_id = value
        self.app.selected_animation_id = None
        self.app.refresh()

    def _on_animation_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_animation_id or self._busy:
            return
        self.app.selected_animation_id = value
        self.app.refresh()

    # ------------------------------------------------------------------- build

    def build(self) -> ft.Control:
        project = self.project
        subtitle = (
            "Pack an animation's final frames into one sheet. Your source art and "
            "processed frames are never changed."
        )
        if project is None:
            return ft.Column(
                controls=[
                    page_header("Sprite Sheets", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.GRID_ON_OUTLINED,
                            title="No project open",
                            message="Create or open a project to build sprite sheets.",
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
        character, animation = self._resolve_selection()
        if character is None:
            return ft.Column(
                controls=[
                    page_header("Sprite Sheets", subtitle),
                    card(
                        empty_state(
                            icon=ft.Icons.GROUPS_OUTLINED,
                            title="No characters yet",
                            message="Create a character and add animations with frames first.",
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
        self.character = character
        if animation is None:
            return ft.Column(
                controls=[
                    page_header("Sprite Sheets", subtitle),
                    self._build_selectors(character, None),
                    card(
                        empty_state(
                            icon=ft.Icons.ANIMATION_OUTLINED,
                            title="No animations yet",
                            message="Create an animation and import frames to build a sprite sheet.",
                            actions=[
                                primary_button(
                                    "New animation",
                                    icon=ft.Icons.ADD,
                                    on_click=partial(self.app.request_new_animation, character.id),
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
                spacing=16,
                tight=True,
            )
        self.animation = animation
        selectors = self._build_selectors(character, animation)
        if not animation.frames:
            return ft.Column(
                controls=[
                    page_header("Sprite Sheets", subtitle),
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.VIEW_MODULE_OUTLINED,
                            title="No frames in this animation",
                            message=(
                                f"'{animation.name}' has no frames yet. Import frames and run "
                                "processing before generating a sprite sheet."
                            ),
                            actions=[
                                primary_button(
                                    "Import frames",
                                    icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                                    on_click=partial(
                                        self.app.request_import_frames,
                                        character.id,
                                        animation.id,
                                    ),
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
                spacing=16,
                tight=True,
            )

        config = animation.sheet_config
        self.layout_control = segmented_control(
            options=[(layout.value, _LAYOUT_LABELS[layout]) for layout in SpriteSheetLayout],
            selected=config.layout.value,
            on_change=self._on_control_change,
            tooltip="How frames are arranged on the sheet",
            expand=True,
        )

        def number_field(label: str, value: int) -> ft.TextField:
            return styled_text_field(
                label=label,
                value=str(value),
                keyboard_type=ft.KeyboardType.NUMBER,
                on_change=self._on_control_change,
                expand=True,
                dense=True,
            )

        self.max_columns_field = number_field("Max columns", config.max_columns)
        self.spacing_x_field = number_field("Horizontal (px)", config.spacing_x)
        self.spacing_y_field = number_field("Vertical (px)", config.spacing_y)
        self.margin_left_field = number_field("Left (px)", config.margin_left)
        self.margin_top_field = number_field("Top (px)", config.margin_top)
        self.margin_right_field = number_field("Right (px)", config.margin_right)
        self.margin_bottom_field = number_field("Bottom (px)", config.margin_bottom)
        self.power_two_chip = toggle_chip(
            "Power of two",
            selected=config.power_of_two,
            icon=ft.Icons.CROP_SQUARE_ROUNDED,
            on_select=self._on_control_change,
            tooltip="Round the sheet up to the next power of two; frames stay anchored top-left",
        )
        self._columns_row = ft.Row(
            controls=[self.max_columns_field],
            visible=config.layout is SpriteSheetLayout.GRID,
        )
        self._form_controls = [
            self.layout_control,
            self.max_columns_field,
            self.spacing_x_field,
            self.spacing_y_field,
            self.margin_left_field,
            self.margin_top_field,
            self.margin_right_field,
            self.margin_bottom_field,
            self.power_two_chip,
        ]

        rel_png, rel_json = sprite_service.sheet_relative_paths(
            project, character.id, animation.id
        )
        output_dir = project.directory if project.directory is not None else None
        png_abs = str(output_dir / rel_png) if output_dir is not None else rel_png
        json_abs = str(output_dir / rel_json) if output_dir is not None else rel_json
        self._output_paths_text.value = f"{png_abs}\n{json_abs}"
        generated = bool(
            output_dir is not None
            and (output_dir / rel_png).is_file()
            and (output_dir / rel_json).is_file()
        )
        self._status_host.content = badge(
            "Sheet saved" if generated else "Not saved yet",
            color=COLORS.success if generated else COLORS.text_muted,
            bgcolor=COLORS.success_soft if generated else COLORS.surface_alt,
        )
        self._set_preview_placeholder(
            "Rendering preview…",
            icon=ft.Icons.HOURGLASS_EMPTY,
        )

        settings = inspector(
            section(
                "Layout",
                ft.Row(controls=[self.layout_control]),
                self._columns_row,
            ),
            section(
                "Spacing between frames",
                ft.Row(controls=[self.spacing_x_field, self.spacing_y_field], spacing=8),
            ),
            section(
                "Margins",
                ft.Row(controls=[self.margin_left_field, self.margin_right_field], spacing=8),
                ft.Row(controls=[self.margin_top_field, self.margin_bottom_field], spacing=8),
            ),
            section(
                "Texture size",
                ft.Row(controls=[self.power_two_chip]),
                note="Some older GPUs and engines want power-of-two textures.",
            ),
            section(
                "Saved to",
                self._output_paths_text,
                note="Saving replaces the PNG and JSON together, never one without the other.",
            ),
            spacing=18,
        )
        sheet_stage = stage(
            ft.Stack(
                controls=[
                    ft.Container(
                        content=self._preview_host,
                        left=0,
                        right=0,
                        top=0,
                        bottom=0,
                        padding=ft.Padding.only(left=12, right=12, top=36, bottom=12),
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Container(content=self._padding_badge, left=16, top=14),
                ],
                expand=True,
            ),
            height=_STAGE_HEIGHT,
        )
        readouts = ft.Row(
            controls=[
                _readout(self._size_readout, "Sheet size"),
                _readout(self._frames_readout, "On the sheet"),
                _readout(self._grid_readout, "Columns × rows"),
                _readout(self._fps_readout, "Saved frame rate"),
                ft.Container(expand=True),
            ],
            spacing=36,
            vertical_alignment=ft.CrossAxisAlignment.END,
        )
        work_area = ft.Column(
            controls=[
                sheet_stage,
                ft.Container(
                    content=ft.Column(
                        controls=[readouts, self._meta_text],
                        spacing=6,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=4),
                ),
                self._oversized_banner,
                self._progress_row,
                self._error_text,
                self._feedback_text,
            ],
            spacing=14,
            tight=True,
            expand=True,
        )
        self._set_busy_controls()
        root = ft.Column(
            controls=[
                page_header(
                    "Sprite Sheets",
                    subtitle,
                    actions=[self.generate_button],
                ),
                selectors,
                ft.Row(
                    controls=[work_area, settings],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=16,
            tight=True,
        )
        self._request_preview()
        return root

    def _go_characters(self, _event: object = None) -> None:
        self.app.navigate("characters")

    # ------------------------------------------------------------ settings read

    def _clear_field_errors(self) -> None:
        for field in (
            self.max_columns_field,
            self.spacing_x_field,
            self.spacing_y_field,
            self.margin_left_field,
            self.margin_top_field,
            self.margin_right_field,
            self.margin_bottom_field,
        ):
            field.error = None

    @staticmethod
    def _read_int(field: ft.TextField, label: str) -> int:
        raw = (field.value or "").strip()
        try:
            return int(raw)
        except ValueError:
            field.error = "Enter a whole number."
            raise ValueError(f"{label} must be a whole number.") from None

    def _layout_value(self) -> str:
        selected = getattr(self, "layout_control", None)
        values = list(getattr(selected, "selected", None) or [])
        return str(values[0]) if values else SpriteSheetLayout.HORIZONTAL.value

    def _read_config(self) -> SpriteSheetConfig | None:
        if self.animation is None:
            return None
        self._clear_field_errors()
        try:
            layout = SpriteSheetLayout(self._layout_value())
            config = SpriteSheetConfig(
                layout=layout,
                max_columns=self._read_int(self.max_columns_field, "Max columns"),
                spacing_x=self._read_int(self.spacing_x_field, "Horizontal spacing"),
                spacing_y=self._read_int(self.spacing_y_field, "Vertical spacing"),
                margin_left=self._read_int(self.margin_left_field, "Margin left"),
                margin_top=self._read_int(self.margin_top_field, "Margin top"),
                margin_right=self._read_int(self.margin_right_field, "Margin right"),
                margin_bottom=self._read_int(self.margin_bottom_field, "Margin bottom"),
                power_of_two=bool(self.power_two_chip.selected),
            )
        except ValidationError as exc:
            parts = []
            for error in exc.errors():
                location = " / ".join(str(part) for part in error["loc"])
                message = str(error["msg"]).replace("Value error, ", "")
                parts.append(f"{location}: {message}" if location else message)
            self._set_error("; ".join(parts) or "Invalid sprite sheet settings.")
            return None
        except ValueError as exc:
            self._set_error(str(exc))
            return None
        return config

    # ---------------------------------------------------------------- preview

    def _set_preview_placeholder(self, message: str, *, icon: ft.IconData = ft.Icons.IMAGE_OUTLINED) -> None:
        self._preview_host.content = ft.Container(
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                controls=[
                    ft.Icon(icon, size=32, color=COLORS.text_dim),
                    ft.Text(message, size=12, color=COLORS.text_muted),
                ],
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        for readout in (
            self._size_readout,
            self._frames_readout,
            self._grid_readout,
            self._fps_readout,
        ):
            readout.controls[0].value = "—"
        self._meta_text.value = ""
        self._padding_badge.visible = False

    def _set_error(self, message: str | None) -> None:
        set_form_error(self._error_text, message)

    def _on_control_change(self, _event: object = None) -> None:
        if self._disposed or self._busy:
            return
        self._sync_columns_field()
        self._set_error(None)
        self._request_preview()
        self.app.page.update()

    def _request_preview(self) -> None:
        if (
            self._disposed
            or self.project is None
            or self.character is None
            or self.animation is None
            or not self.animation.frames
        ):
            return
        config = self._read_config()
        if config is None:
            self._set_preview_placeholder(
                "Fix the highlighted settings to preview the sheet.",
                icon=ft.Icons.WARNING_AMBER,
            )
            self.app.page.update()
            return
        if self._preview_cancel is not None:
            self._preview_cancel.set()
        self._preview_token += 1
        token = self._preview_token
        cancel = threading.Event()
        self._preview_cancel = cancel
        self.app.page.run_task(self._preview_task, token, config, cancel)

    async def _preview_task(
        self, token: int, config: SpriteSheetConfig, cancel: threading.Event
    ) -> None:
        project, character, animation = self.project, self.character, self.animation
        if project is None or character is None or animation is None:
            return
        try:
            build = await asyncio.to_thread(
                sprite_service.build_animation_sheet,
                project,
                character.id,
                animation.id,
                config=config,
                cancel_event=cancel,
            )
        except ProcessingCancelled:
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            if self._disposed or token != self._preview_token:
                return
            self._set_preview_placeholder(
                f"Preview unavailable: {exc}", icon=ft.Icons.ERROR_OUTLINE
            )
            self._oversized_banner.visible = False
            self.app.page.update()
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Sprite sheet preview failed unexpectedly")
            if self._disposed or token != self._preview_token:
                return
            self._set_preview_placeholder(
                f"Preview failed: {exc}", icon=ft.Icons.ERROR_OUTLINE
            )
            self._oversized_banner.visible = False
            self.app.page.update()
            return
        if self._disposed or token != self._preview_token:
            return
        preview_bytes = _render_sheet_preview(build.image, build.layout)
        self._preview_host.content = ft.Container(
            alignment=ft.Alignment.CENTER,
            content=ft.Image(
                src=preview_bytes,
                fit=ft.BoxFit.CONTAIN,
                gapless_playback=True,
            ),
        )
        layout = build.layout
        frame_count = len(build.metadata["frames"])
        self._size_readout.controls[0].value = f"{layout.width}×{layout.height}"
        self._frames_readout.controls[0].value = str(frame_count)
        self._frames_readout.controls[1].value = "frame" if frame_count == 1 else "frames"
        self._grid_readout.controls[0].value = f"{layout.columns}×{layout.rows}"
        self._fps_readout.controls[0].value = str(build.metadata["fps"])
        try:
            layout_label = SpriteSheetLayout(layout.layout).label
        except ValueError:
            layout_label = str(layout.layout)
        self._meta_text.value = (
            f"{layout_label} layout. Blue outlines show each frame's exact rectangle; "
            "the preview is scaled to fit and is not saved."
        )
        self._padding_badge.visible = bool(layout.power_of_two_applied)
        if layout.oversized:
            self._oversized_banner.content = ft.Row(
                controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER, size=18, color=COLORS.warning),
                    ft.Text(
                        f"This sheet is {layout.width}×{layout.height} px, larger than "
                        f"{WARN_SHEET_DIMENSION} px on at least one side. Some GPUs and "
                        "engines reject textures this big; try the grid layout.",
                        size=12,
                        color=COLORS.warning,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            self._oversized_banner.visible = True
        else:
            self._oversized_banner.visible = False
        self.app.page.update()

    # --------------------------------------------------------------- generate

    def _on_generate(self, _event: object = None) -> None:
        if (
            self._busy
            or self._disposed
            or self.project is None
            or self.character is None
            or self.animation is None
        ):
            return
        if not self.animation.frames:
            self._set_error("This animation has no frames to build a sprite sheet.")
            self.app.page.update()
            return
        if self.project.directory is None:
            self._set_error("The project is not bound to a folder.")
            self.app.page.update()
            return
        config = self._read_config()
        if config is None:
            self.app.page.update()
            return
        self._set_error(None)
        self._feedback_text.visible = False
        job = ProcessingJob(
            label=f"Sprite sheet — {self.character.name} / {self.animation.name}"[:120],
            stage="sprite_sheet",
            status=JobStatus.RUNNING,
            progress=0.0,
            character_id=self.character.id,
            animation_id=self.animation.id,
        )
        try:
            processing_service.register_job(self.project, job)
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            if job in self.project.processing_jobs:
                self.project.processing_jobs.remove(job)
            self._set_error(str(exc))
            self.app.page.update()
            return
        self._busy = True
        self._run_token += 1
        token = self._run_token
        self._progress_value = 0.0
        self._cancel_event = threading.Event()
        self._progress_bar.value = 0.0
        self._progress_label.value = "Generating sprite sheet… 0%"
        self._progress_row.visible = True
        self._set_busy_controls()
        self.app.page.update()
        self.app.page.run_task(
            self._run_generate_task, token, config, job, self._cancel_event
        )

    async def _run_generate_task(
        self,
        token: int,
        config: SpriteSheetConfig,
        job: ProcessingJob,
        cancel: threading.Event,
    ) -> None:
        project, character, animation = self.project, self.character, self.animation
        if project is None or character is None or animation is None:
            return
        saved = None
        status = JobStatus.FAILED
        error_message: str | None = None
        try:
            saved = await asyncio.to_thread(
                sprite_service.generate_sprite_sheet,
                project,
                character.id,
                animation.id,
                config=config,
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
            logger.exception("Sprite sheet generation failed unexpectedly")
            status = JobStatus.FAILED
            error_message = f"Unexpected sprite sheet error: {exc}"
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
        if status is JobStatus.COMPLETED and save_error is None and saved is not None:
            self.app.refresh()
            self.app.show_snack(
                f"Saved sprite sheet '{saved.build.png_relative}' "
                f"({saved.build.layout.width}×{saved.build.layout.height}px).",
                kind="success",
            )
            return
        if status is JobStatus.COMPLETED and save_error is not None:
            set_form_error(
                self._error_text,
                f"Sprite sheet was generated but the project could not be saved: {save_error}",
            )
        elif status is JobStatus.CANCELLED:
            self._feedback_text.value = "Sprite sheet generation cancelled; existing sheet left unchanged."
            self._feedback_text.visible = True
            self._set_error(None)
        else:
            self._set_error(error_message or "Sprite sheet generation failed.")
            self._feedback_text.visible = False
        self.app.page.update()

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
            f"Generating sprite sheet… {int(round(self._progress_value * 100))}%"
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
        for control in [*self._selector_controls, *self._form_controls]:
            control.disabled = self._busy
        self._sync_columns_field()
        self.generate_button.disabled = self._busy
        self._cancel_button.disabled = not self._busy or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )

    def _sync_columns_field(self) -> None:
        """Max columns only applies to the grid layout, so only show it there."""
        if not hasattr(self, "max_columns_field"):
            return
        is_grid = self._layout_value() == SpriteSheetLayout.GRID.value
        self.max_columns_field.disabled = self._busy or not is_grid
        self._columns_row.visible = is_grid

    def dispose(self) -> None:
        self._disposed = True
        self._run_token += 1
        self._preview_token += 1
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None
        if self._preview_cancel is not None:
            self._preview_cancel.set()
            self._preview_cancel = None


__all__ = ["SpriteSheetView"]
