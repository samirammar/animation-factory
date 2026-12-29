"""Frame Editor workspace: thumbnails, batch edits, reorder, undo/redo."""

from __future__ import annotations

import asyncio
import logging
import threading
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import flet as ft

from ...core import character_service, processing_service
from ...core.frame_editor_service import FrameEditorSession
from ...core.models import Animation, Character, PivotConfig, PivotMode
from ...core.project_manager import ProjectError
from ...processing.errors import ProcessingCancelled, ProcessingError
from ...processing.image_loader import FILE_PICKER_IMAGE_EXTENSIONS, load_rgba
from ...ui.components.primitives import (
    big_number,
    card,
    compact_text_button,
    empty_state,
    ghost_button,
    icon_button,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
    styled_dropdown,
    styled_text_field,
)
from ...ui.components.thumbnails import render_studio_frame, render_thumbnail
from ...ui.theme import COLORS
from ..preview.state import default_pixel_perfect

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

TILE_THUMB_SIZE = 124
GRID_HOST_HEIGHT = 340
INSPECTOR_WIDTH = 340
STAGE_HEIGHT = 500
PREVIEW_WIDTH = 760
PREVIEW_HEIGHT = 420


def _plural(count: int, word: str = "frame") -> str:
    return f"{count} {word}{'s' if count != 1 else ''}"


class FrameEditorView:
    """Stateful controller for the Frame Editor section."""

    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.character: Character | None = None
        self.animation: Animation | None = None
        self.session: FrameEditorSession | None = None
        self._disposed = False
        self._load_token = 0
        self._load_cancel: threading.Event | None = None
        self._loading = False
        self._thumbs: dict[str, bytes] = {}
        self._dims: dict[str, tuple[int, int]] = {}
        self._tile_cards: dict[str, ft.Container] = {}
        self._tile_checks: dict[str, ft.Checkbox] = {}
        self._paths: dict[str, Path] = {}
        self._frame_order: list[str] = []
        self._preview_token = 0
        # Large preview of the first selected frame, drawn on the stage.
        self._preview_host = ft.Container(
            alignment=ft.Alignment.CENTER,
            content=self._placeholder("Loading frames…"),
        )
        self._stage_title = ft.Text("", size=13, weight=ft.FontWeight.W_600, color=COLORS.text)
        self._stage_detail = ft.Text("", size=12, color=COLORS.text_muted)
        self._prev_button = ft.IconButton(
            icon=ft.Icons.CHEVRON_LEFT_ROUNDED,
            tooltip="Select the previous frame",
            icon_size=22,
            icon_color=COLORS.text,
            disabled_color=COLORS.text_dim,
            on_click=partial(self._on_step_selection, -1),
            disabled=True,
        )
        self._next_button = ft.IconButton(
            icon=ft.Icons.CHEVRON_RIGHT_ROUNDED,
            tooltip="Select the next frame",
            icon_size=22,
            icon_color=COLORS.text,
            disabled_color=COLORS.text_dim,
            on_click=partial(self._on_step_selection, 1),
            disabled=True,
        )
        self._hud_position = ft.Text("", size=13, weight=ft.FontWeight.W_600, color=COLORS.text)
        self._grid_host = ft.Container(
            height=GRID_HOST_HEIGHT,
            alignment=ft.Alignment.CENTER,
            content=self._placeholder("Loading thumbnails…"),
        )
        self._inspector_host = ft.Container(
            content=self._placeholder("Select a frame to edit it.")
        )
        # Field references are assigned when the inspector is rebuilt.
        self.angle_field: ft.TextField | None = None
        self.crop_left_field: ft.TextField | None = None
        self.crop_top_field: ft.TextField | None = None
        self.crop_right_field: ft.TextField | None = None
        self.crop_bottom_field: ft.TextField | None = None
        self.offset_x_field: ft.TextField | None = None
        self.offset_y_field: ft.TextField | None = None
        self.pivot_checkbox: ft.Checkbox | None = None
        self.pivot_mode_dropdown: ft.Dropdown | None = None
        self.pivot_x_field: ft.TextField | None = None
        self.pivot_y_field: ft.TextField | None = None
        self.pivot_custom_row: ft.Row | None = None
        self.pivot_controls_body: ft.Column | None = None

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _placeholder(message: str) -> ft.Control:
        return ft.Container(
            padding=20,
            alignment=ft.Alignment.CENTER,
            content=ft.Text(
                message,
                size=12,
                color=COLORS.text_muted,
                text_align=ft.TextAlign.CENTER,
            ),
        )

    def _resolve_selection(self) -> tuple[Character | None, Animation | None]:
        project = self.project
        if project is None or not project.characters:
            return None, None
        character = next(
            (
                item
                for item in project.characters
                if item.id == self.app.selected_character_id
            ),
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
        char_dropdown = styled_dropdown(
            label="Character",
            value=character.id,
            options=[
                ft.DropdownOption(key=item.id, text=item.name) for item in characters
            ],
            on_select=self._on_character_select,
            expand=True,
        )
        anim_dropdown = styled_dropdown(
            label="Animation",
            value=animation.id if animation is not None else None,
            options=[
                ft.DropdownOption(
                    key=item.id,
                    text=f"{item.name} ({_plural(len(item.frames))})",
                )
                for item in character.animations
            ],
            on_select=self._on_animation_select,
            expand=True,
            hint_text="No animations yet",
        )
        return card(
            ft.Row(controls=[char_dropdown, anim_dropdown], spacing=10),
            padding=14,
        )

    # ------------------------------------------------------------------- build

    def build(self) -> ft.Control:
        project = self.project
        if project is None:
            return ft.Column(
                controls=[
                    page_header(
                        "Frame Editor",
                        "Non-destructive frame editing with undo/redo and batch operations.",
                    ),
                    card(
                        empty_state(
                            icon=ft.Icons.VIEW_MODULE_OUTLINED,
                            title="No project open",
                            message="Create or open a project to edit animation frames.",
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
                    page_header(
                        "Frame Editor",
                        "Non-destructive frame editing with undo/redo and batch operations.",
                    ),
                    card(
                        empty_state(
                            icon=ft.Icons.GROUPS_OUTLINED,
                            title="No characters yet",
                            message="Create a character and import frames before editing.",
                            actions=[
                                primary_button(
                                    "New character",
                                    icon=ft.Icons.ADD,
                                    on_click=self.app.request_new_character,
                                ),
                                secondary_button(
                                    "Go to Characters",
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
        self.animation = animation
        selectors = self._build_selectors(character, animation)
        if animation is None:
            return ft.Column(
                controls=[
                    page_header(
                        "Frame Editor",
                        "Non-destructive frame editing with undo/redo and batch operations.",
                    ),
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.ANIMATION_OUTLINED,
                            title="No animations yet",
                            message="Create an animation and import frames to start editing.",
                            actions=[
                                primary_button(
                                    "New animation",
                                    icon=ft.Icons.ADD,
                                    on_click=partial(
                                        self.app.request_new_animation, character.id
                                    ),
                                ),
                                secondary_button(
                                    "Go to Characters",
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
        if not animation.frames:
            try:
                self.session = self.app.get_frame_editor_session(
                    character.id, animation.id
                )
            except ProjectError:
                self.session = None
            empty_actions: list[ft.Control] = []
            header_actions: list[ft.Control] = []
            if self.session is not None and self.session.can_undo:
                undo_label = f"Undo: {self.session.undo_label}" if self.session.undo_label else "Undo"
                undo_button = secondary_button(
                    undo_label,
                    icon=ft.Icons.UNDO,
                    on_click=self._on_undo,
                    tooltip="Undo last frame edit",
                )
                header_actions.append(undo_button)
                empty_actions.append(
                    secondary_button(
                        "Undo last edit",
                        icon=ft.Icons.UNDO,
                        on_click=self._on_undo,
                    )
                )
            empty_actions.extend(
                [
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
                        "Go to Characters",
                        icon=ft.Icons.GROUPS_OUTLINED,
                        on_click=self._go_characters,
                    ),
                ]
            )
            return ft.Column(
                controls=[
                    page_header(
                        "Frame Editor",
                        "Non-destructive frame editing with undo/redo and batch operations.",
                        actions=header_actions or None,
                    ),
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.VIEW_MODULE_OUTLINED,
                            title="No frames to edit",
                            message=(
                                f"'{animation.name}' has no extracted frames. Import frames "
                                "first; the editor never touches source artwork."
                            ),
                            actions=empty_actions,
                        ),
                        padding=24,
                    ),
                ],
                spacing=16,
                tight=True,
            )

        try:
            self.session = self.app.get_frame_editor_session(
                character.id, animation.id
            )
        except ProjectError as exc:
            return ft.Column(
                controls=[
                    page_header("Frame Editor", "Non-destructive frame editing."),
                    selectors,
                    card(
                        empty_state(
                            icon=ft.Icons.ERROR_OUTLINE,
                            title="Could not open the editor",
                            message=str(exc),
                        ),
                        padding=24,
                    ),
                ],
                spacing=16,
                tight=True,
            )
        known = set(animation.frames)
        self.session.selected_ids = [
            frame_id
            for frame_id in self.session.selected_ids
            if frame_id in known
        ]
        if not self.session.selected_ids:
            self.session.selected_ids = [animation.frames[0]]
        self._frame_order = list(animation.frames)

        undo_label = (
            f"Undo: {self.session.undo_label}"
            if self.session.undo_label
            else "Undo"
        )
        redo_label = (
            f"Redo: {self.session.redo_label}"
            if self.session.redo_label
            else "Redo"
        )
        undo_button = secondary_button(
            undo_label,
            icon=ft.Icons.UNDO,
            on_click=self._on_undo,
            disabled=not self.session.can_undo,
            tooltip="Undo last frame edit",
        )
        redo_button = secondary_button(
            redo_label,
            icon=ft.Icons.REDO,
            on_click=self._on_redo,
            disabled=not self.session.can_redo,
            tooltip="Redo last undone edit",
        )
        header = page_header(
            "Frame Editor",
            "Edits are saved as new versions. Extracted source frames are never changed.",
            actions=[undo_button, redo_button],
        )
        workspace = ft.Row(
            controls=[self._build_work_area(), self._inspector_rail()],
            spacing=16,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        root = ft.Column(
            controls=[header, selectors, workspace],
            spacing=16,
            tight=True,
        )
        self._schedule_load()
        return root

    def _build_hud(self) -> ft.Control:
        return ft.Container(
            content=ft.Row(
                controls=[
                    self._prev_button,
                    ft.Container(
                        content=self._hud_position,
                        width=64,
                        alignment=ft.Alignment.CENTER,
                    ),
                    self._next_button,
                ],
                spacing=2,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=COLORS.hud,
            blur=ft.Blur(14, 14),
            border=ft.Border.all(1, COLORS.border),
            border_radius=40,
            padding=ft.Padding.only(left=8, right=8, top=4, bottom=4),
            shadow=ft.BoxShadow(blur_radius=24, color=COLORS.shadow, offset=ft.Offset(0, 8)),
        )

    def _build_work_area(self) -> ft.Control:
        """Stage (large preview of the selection) joined to the frame grid."""
        stage_area = ft.Container(
            height=STAGE_HEIGHT,
            gradient=ft.RadialGradient(
                center=ft.Alignment(0, 0.55),
                radius=0.95,
                colors=[COLORS.stage_glow, COLORS.stage],
            ),
            border_radius=ft.BorderRadius.only(top_left=14, top_right=14),
            content=ft.Stack(
                controls=[
                    ft.Container(
                        content=self._preview_host,
                        left=0,
                        right=0,
                        top=44,
                        bottom=60,
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Container(
                        content=ft.Column(
                            controls=[self._stage_title, self._stage_detail],
                            spacing=2,
                            tight=True,
                        ),
                        left=18,
                        top=14,
                        right=18,
                    ),
                    ft.Container(
                        content=ft.Row(
                            controls=[self._build_hud()],
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                        left=0,
                        right=0,
                        bottom=12,
                    ),
                ],
                expand=True,
            ),
        )
        grid_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text(
                                "Frames",
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text,
                            ),
                            ft.Text(
                                "Drag to reorder. Tick several to edit them together.",
                                size=12,
                                color=COLORS.text_dim,
                                expand=True,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            compact_text_button("Select all", on_click=self._on_select_all),
                            compact_text_button(
                                "Clear",
                                on_click=self._on_clear_selection,
                                color=COLORS.text_muted,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._grid_host,
                ],
                spacing=8,
                tight=True,
            ),
            bgcolor=COLORS.surface,
            padding=ft.Padding.only(left=16, right=16, top=12, bottom=14),
            border_radius=ft.BorderRadius.only(bottom_left=14, bottom_right=14),
            border=ft.Border.only(top=ft.BorderSide(1, COLORS.border)),
        )
        return ft.Container(
            content=ft.Column(controls=[stage_area, grid_area], spacing=0, tight=True),
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            expand=True,
        )

    def _inspector_rail(self) -> ft.Control:
        return inspector(self._inspector_host, width=INSPECTOR_WIDTH)

    def _go_characters(self, _event: object = None) -> None:
        self.app.navigate("characters")

    def _on_character_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_character_id:
            return
        self.app.selected_character_id = value
        self.app.selected_animation_id = None
        self.app.refresh()

    def _on_animation_select(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if not value or value == self.app.selected_animation_id:
            return
        self.app.selected_animation_id = value
        self.app.refresh()

    # ---------------------------------------------------------------- loading

    def _schedule_load(self) -> None:
        if self._disposed or self.project is None or self.character is None or self.animation is None:
            return
        if self._load_cancel is not None:
            self._load_cancel.set()
        self._load_token += 1
        token = self._load_token
        cancel = threading.Event()
        self._load_cancel = cancel
        self._loading = True
        self.app.page.run_task(self._load_task, token, cancel)

    def _load_thumbs(
        self, cancel: threading.Event
    ) -> tuple[dict[str, bytes], dict[str, tuple[int, int]], list[str], dict[str, Path]]:
        bundle = processing_service.load_source_bundle(
            self.project, self.character.id, self.animation.id
        )
        thumbs: dict[str, bytes] = {}
        dims: dict[str, tuple[int, int]] = {}
        order: list[str] = []
        paths: dict[str, Path] = {}
        for frame in bundle.frames:
            if cancel.is_set():
                raise ProcessingCancelled("Cancelled")
            image = load_rgba(frame.path)
            thumbs[frame.id] = render_thumbnail(
                image, size=TILE_THUMB_SIZE, checkerboard=True
            )
            dims[frame.id] = (image.width, image.height)
            order.append(frame.id)
            paths[frame.id] = frame.path
        return thumbs, dims, order, paths

    async def _load_task(self, token: int, cancel: threading.Event) -> None:
        try:
            thumbs, dims, order, paths = await asyncio.to_thread(self._load_thumbs, cancel)
        except ProcessingCancelled:
            return
        except (ProjectError, ProcessingError, ValueError) as exc:
            if self._disposed or token != self._load_token:
                return
            self._handle_load_error(str(exc))
            return
        except Exception as exc:  # unexpected boundary; keep UI alive
            logger.exception("Frame Editor thumbnail load failed")
            if self._disposed or token != self._load_token:
                return
            self._handle_load_error(f"Unexpected preview error: {exc}")
            return
        if self._disposed or token != self._load_token:
            return
        self._loading = False
        self._thumbs = thumbs
        self._dims = dims
        self._frame_order = order
        self._paths = paths
        self._build_grid()
        self._inspector_host.content = self._build_inspector()
        self._sync_stage()
        self.app.page.update()
        self._schedule_preview()

    def _handle_load_error(self, message: str) -> None:
        self._loading = False
        self._grid_host.content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.ERROR_OUTLINE, color=COLORS.error, size=30),
                ft.Text(
                    message,
                    size=12,
                    color=COLORS.text_muted,
                    text_align=ft.TextAlign.CENTER,
                ),
                secondary_button(
                    "Retry", icon=ft.Icons.REFRESH, on_click=self._on_retry
                ),
            ],
            spacing=10,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._inspector_host.content = self._placeholder(
            "Editing is unavailable until the frames load."
        )
        self._preview_host.content = self._placeholder("The frames could not be loaded.")
        self._stage_title.value = ""
        self._stage_detail.value = ""
        self.app.page.update()

    def _on_retry(self, _event: object = None) -> None:
        self.app.refresh()

    # ---------------------------------------------------------------- preview

    def _frame_flags(self, animation: Animation, frame_id: str) -> list[str]:
        meta = animation.frame_meta.get(frame_id)
        flags: list[str] = []
        if meta is not None and meta.edited_path:
            flags.append("edited")
        offset = animation.processing.alignment.frame_offsets.get(frame_id)
        if offset is not None:
            flags.append(f"offset {offset.x}, {offset.y} px")
        if meta is not None and meta.pivot_override is not None:
            flags.append(f"pivot {meta.pivot_override.mode.label.lower()}")
        return flags

    def _sync_stage(self) -> None:
        """Update the stage caption and the previous/next buttons."""
        selected = self._selected_ids()
        total = len(self._frame_order)
        if not selected or self.animation is None:
            self._stage_title.value = "No frame selected"
            self._stage_detail.value = "Click a frame below to see it here."
            self._hud_position.value = f"– / {total}"
            self._prev_button.disabled = total == 0
            self._next_button.disabled = total == 0
            return
        primary = selected[0]
        index = self._frame_order.index(primary)
        dims = self._dims.get(primary)
        title = f"Frame {index + 1}"
        if len(selected) > 1:
            title += f" and {_plural(len(selected) - 1, 'other')}"
        parts: list[str] = []
        if dims:
            parts.append(f"{dims[0]}×{dims[1]} px")
        parts.extend(self._frame_flags(self.animation, primary))
        self._stage_title.value = title
        self._stage_detail.value = ", ".join(parts)
        self._hud_position.value = f"{index + 1} / {total}"
        self._prev_button.disabled = index <= 0
        self._next_button.disabled = index >= total - 1

    def _on_step_selection(self, delta: int, _event: object = None) -> None:
        if self.session is None or not self._frame_order:
            return
        selected = self._selected_ids()
        if selected:
            index = self._frame_order.index(selected[0]) + delta
        else:
            index = 0 if delta > 0 else len(self._frame_order) - 1
        if not 0 <= index < len(self._frame_order):
            return
        self.session.selected_ids = [self._frame_order[index]]
        self._refresh_selection_ui()

    def _schedule_preview(self) -> None:
        if self._disposed:
            return
        self._preview_token += 1
        token = self._preview_token
        selected = self._selected_ids()
        path = self._paths.get(selected[0]) if selected else None
        if path is None:
            self._preview_host.content = self._placeholder("Select a frame to preview it.")
            self.app.page.update()
            return
        self.app.page.run_task(self._preview_task, token, path)

    @staticmethod
    def _render_preview(path: Path) -> bytes:
        image = load_rgba(path)
        return render_studio_frame(
            image,
            width=PREVIEW_WIDTH,
            height=PREVIEW_HEIGHT,
            pixel_perfect=default_pixel_perfect(image.width, image.height),
            stage=True,
        )

    async def _preview_task(self, token: int, path: Path) -> None:
        try:
            data = await asyncio.to_thread(self._render_preview, path)
        except Exception as exc:  # display boundary; keep the editor usable
            logger.warning("Frame Editor preview failed for %s: %s", path, exc)
            if self._disposed or token != self._preview_token:
                return
            self._preview_host.content = self._placeholder(
                f"This frame could not be drawn: {exc}"
            )
            self.app.page.update()
            return
        if self._disposed or token != self._preview_token:
            return
        self._preview_host.content = ft.Image(
            src=data,
            width=PREVIEW_WIDTH,
            height=PREVIEW_HEIGHT,
            fit=ft.BoxFit.CONTAIN,
            gapless_playback=True,
        )
        self.app.page.update()

    # ------------------------------------------------------------------ grid

    def _is_selected(self, frame_id: str) -> bool:
        return bool(self.session and frame_id in self.session.selected_ids)

    def _build_grid(self) -> None:
        if self.session is None or self.animation is None:
            return
        animation = character_service.get_animation(
            character_service.get_character(self.project, self.character.id),
            self.animation.id,
        )
        self.animation = animation
        self._tile_cards = {}
        self._tile_checks = {}
        if not animation.frames:
            self._grid_host.content = self._placeholder("No frames in this animation.")
            return
        tiles: list[ft.Control] = []
        for index, frame_id in enumerate(animation.frames):
            tiles.append(self._build_tile(animation, frame_id, index))
        self._grid_host.content = ft.GridView(
            expand=True,
            max_extent=154,
            child_aspect_ratio=0.9,
            spacing=10,
            run_spacing=10,
            controls=tiles,
        )

    def _build_tile(
        self, animation: Animation, frame_id: str, index: int
    ) -> ft.Control:
        meta = animation.frame_meta.get(frame_id)
        dims = self._dims.get(frame_id)
        if dims is None and meta is not None and meta.width and meta.height:
            dims = (meta.width, meta.height)
        dims_text = f"{dims[0]}×{dims[1]}" if dims else "—"
        thumb = self._thumbs.get(frame_id)
        selected = self._is_selected(frame_id)
        checkbox = ft.Checkbox(
            value=selected,
            width=24,
            height=26,
            active_color=COLORS.accent,
            on_change=partial(self._on_tile_check, frame_id),
            tooltip="Add to selection",
        )
        flags: list[ft.Control] = []
        if meta is not None and meta.edited_path:
            flags.append(ft.Icon(ft.Icons.EDIT_OUTLINED, size=13, color=COLORS.text_muted, tooltip="Edited image"))
        if frame_id in animation.processing.alignment.frame_offsets:
            flags.append(ft.Icon(ft.Icons.OPEN_WITH, size=13, color=COLORS.text_muted, tooltip="Has its own offset"))
        if meta is not None and meta.pivot_override is not None:
            flags.append(ft.Icon(ft.Icons.CENTER_FOCUS_WEAK, size=13, color=COLORS.text_muted, tooltip="Has its own pivot"))
        tile = ft.Container(
            width=140,
            padding=8,
            border_radius=10,
            on_click=partial(self._on_tile_click, frame_id),
            content=ft.Column(
                controls=[
                    ft.Image(
                        src=thumb or b"",
                        width=TILE_THUMB_SIZE,
                        height=TILE_THUMB_SIZE,
                        fit=ft.BoxFit.CONTAIN,
                        border_radius=6,
                    ),
                    ft.Row(
                        controls=[
                            checkbox,
                            ft.Text(
                                f"{index + 1}",
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text,
                                tooltip=f"Frame {index + 1}, {dims_text} px",
                            ),
                            ft.Container(expand=True),
                            *flags,
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=4,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self._style_tile(tile, selected)
        self._tile_cards[frame_id] = tile
        self._tile_checks[frame_id] = checkbox
        draggable = ft.Draggable(
            group="frame_editor",
            data=frame_id,
            content=tile,
            content_feedback=ft.Container(
                width=84,
                height=84,
                bgcolor=COLORS.surface,
                border=ft.Border.all(1, COLORS.accent),
                border_radius=8,
                alignment=ft.Alignment.CENTER,
                content=ft.Image(
                    src=thumb or b"",
                    width=74,
                    height=74,
                    fit=ft.BoxFit.CONTAIN,
                ),
            ),
        )
        return ft.DragTarget(
            group="frame_editor",
            on_will_accept=self._on_will_accept,
            on_accept=partial(self._on_drop_on, index),
            content=draggable,
        )

    def _on_will_accept(self, event: Any) -> None:
        if getattr(event, "src", None) is not None:
            event.accept = True

    def _on_drop_on(self, target_index: int, event: Any) -> None:
        source = getattr(event, "src", None)
        frame_id = getattr(source, "data", None)
        if not isinstance(frame_id, str) or self.session is None:
            return
        if frame_id not in self._frame_order:
            return
        current_index = self._frame_order.index(frame_id)
        if current_index == target_index:
            return
        self._run_op(
            lambda session: session.reorder_frame(frame_id, target_index),
            f"Moved frame to position #{target_index + 1}",
        )

    def _on_tile_click(self, frame_id: str, _event: object = None) -> None:
        if self.session is None or frame_id not in self._tile_cards:
            return
        self.session.selected_ids = [frame_id]
        self._refresh_selection_ui()

    def _on_tile_check(self, frame_id: str, _event: object = None) -> None:
        if self.session is None or frame_id not in self._tile_checks:
            return
        selected = bool(self._tile_checks[frame_id].value)
        current = set(self.session.selected_ids)
        if selected:
            current.add(frame_id)
        else:
            current.discard(frame_id)
        self.session.selected_ids = [
            fid for fid in self._frame_order if fid in current
        ]
        self._refresh_selection_ui()

    def _on_select_all(self, _event: object = None) -> None:
        if self.session is None:
            return
        self.session.selected_ids = list(self._frame_order)
        self._refresh_selection_ui()

    def _on_clear_selection(self, _event: object = None) -> None:
        if self.session is None:
            return
        self.session.selected_ids = []
        self._refresh_selection_ui()

    def _refresh_selection_ui(self) -> None:
        if self.session is None:
            return
        selected = set(self.session.selected_ids)
        for frame_id, tile in self._tile_cards.items():
            is_selected = frame_id in selected
            self._style_tile(tile, is_selected)
            checkbox = self._tile_checks.get(frame_id)
            if checkbox is not None:
                checkbox.value = is_selected
        self._inspector_host.content = self._build_inspector()
        self._sync_stage()
        self.app.page.update()
        self._schedule_preview()

    @staticmethod
    def _style_tile(tile: ft.Container, selected: bool) -> None:
        tile.border = ft.Border.all(
            2 if selected else 1,
            COLORS.accent if selected else COLORS.border,
        )
        tile.bgcolor = COLORS.accent_soft if selected else COLORS.surface_alt

    # ---------------------------------------------------------------- operations

    def _run_op(self, operation: Any, message: str) -> bool:
        if self.session is None or self.project is None:
            return False
        try:
            operation(self.session)
        except ProjectError as exc:
            self.app.show_snack(str(exc), kind="error")
            return False
        try:
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            try:
                self.session.undo()
                self.app.manager.save_project(self.project)
            except ProjectError as rollback_exc:
                logger.warning("Could not roll back frame edit after save failure: %s", rollback_exc)
            self.app.refresh()
            self.app.show_snack(f"Could not save frame edit: {exc}", kind="error")
            return False
        self.app.refresh()
        self.app.show_snack(message, kind="success")
        return True

    def _on_undo(self, _event: object = None) -> None:
        if self.session is None or self.project is None:
            return
        try:
            label = self.session.undo()
        except ProjectError as exc:
            self.app.show_snack(str(exc), kind="error")
            return
        try:
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            self.app.show_snack(f"Could not save undo: {exc}", kind="error")
            return
        self.app.refresh()
        self.app.show_snack(f"Undid: {label}", kind="success")

    def _on_redo(self, _event: object = None) -> None:
        if self.session is None or self.project is None:
            return
        try:
            label = self.session.redo()
        except ProjectError as exc:
            self.app.show_snack(str(exc), kind="error")
            return
        try:
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            self.app.show_snack(f"Could not save redo: {exc}", kind="error")
            return
        self.app.refresh()
        self.app.show_snack(f"Redid: {label}", kind="success")

    def _selected_ids(self) -> list[str]:
        if self.session is None:
            return []
        return [fid for fid in self._frame_order if fid in set(self.session.selected_ids)]

    def _on_move_selected(self, delta: int, _event: object = None) -> None:
        selected = self._selected_ids()
        if len(selected) != 1:
            self.app.show_snack("Select exactly one frame to move it.", kind="warning")
            return
        frame_id = selected[0]
        if self.session is None:
            return
        current_index = self._frame_order.index(frame_id)
        target = current_index + delta
        if target < 0 or target >= len(self._frame_order):
            return
        self._run_op(
            lambda session: session.move_frame(frame_id, delta),
            f"Moved frame to position #{target + 1}",
        )

    def _on_duplicate(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        count = len(selected)
        self._run_op(
            lambda session: session.duplicate_frames(selected),
            f"Duplicated {count} frame{'s' if count != 1 else ''}",
        )

    def _on_delete(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        count = len(selected)
        self._run_op(
            lambda session: session.delete_frames(selected),
            f"Deleted {count} frame{'s' if count != 1 else ''} (files kept; undo available)",
        )

    def _on_restore_original(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        count = len(selected)
        self._run_op(
            lambda session: session.restore_original_frames(selected),
            f"Restored original image for {count} frame{'s' if count != 1 else ''}",
        )

    async def _on_replace(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        files = await self.app.pick_files(
            dialog_title="Replace selected frame image",
            allowed_extensions=list(FILE_PICKER_IMAGE_EXTENSIONS),
            allow_multiple=False,
        )
        if self._disposed or not files:
            return
        path = files[0].path
        if not path:
            self.app.show_snack("The selected file has no accessible path.", kind="error")
            return
        count = len(selected)
        self._run_op(
            lambda session: session.replace_frames(selected, path),
            f"Replaced {count} frame{'s' if count != 1 else ''} with {Path(path).name}",
        )

    def _on_rotate_left(self, _event: object = None) -> None:
        self._rotate(90.0)

    def _on_rotate_right(self, _event: object = None) -> None:
        self._rotate(-90.0)

    def _rotate(self, angle: float) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        count = len(selected)
        direction = "counter-clockwise" if angle > 0 else "clockwise"
        self._run_op(
            lambda session: session.rotate_frames(selected, angle),
            f"Rotated {count} frame{'s' if count != 1 else ''} {abs(angle):g}° {direction}",
        )

    def _on_rotate_custom(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected or self.angle_field is None:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        raw = (self.angle_field.value or "").strip()
        try:
            angle = float(raw)
        except ValueError:
            self.angle_field.error = "Number required."
            self.app.page.update()
            return
        self.angle_field.error = None
        count = len(selected)
        self._run_op(
            lambda session: session.rotate_frames(selected, angle),
            f"Rotated {count} frame{'s' if count != 1 else ''} by {angle:g}°",
        )

    def _on_flip_horizontal(self, _event: object = None) -> None:
        self._flip(True)

    def _on_flip_vertical(self, _event: object = None) -> None:
        self._flip(False)

    def _flip(self, horizontal: bool) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        count = len(selected)
        axis = "horizontally" if horizontal else "vertically"
        self._run_op(
            lambda session: session.flip_frames(selected, horizontal=horizontal),
            f"Flipped {count} frame{'s' if count != 1 else ''} {axis}",
        )

    def _parse_int_field(
        self, field: ft.TextField | None, label: str, minimum: int, maximum: int
    ) -> int | None:
        if field is None:
            return None
        raw = (field.value or "").strip()
        try:
            value = int(raw)
        except ValueError:
            field.error = "Whole number required."
            self.app.show_snack(f"{label}: enter a whole number.", kind="warning")
            self.app.page.update()
            return None
        if value < minimum or value > maximum:
            field.error = f"{minimum} to {maximum}"
            self.app.show_snack(
                f"{label}: enter a number between {minimum} and {maximum}.",
                kind="warning",
            )
            self.app.page.update()
            return None
        field.error = None
        return value

    def _on_apply_crop(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        left = self._parse_int_field(self.crop_left_field, "Crop left", 0, 32768)
        top = self._parse_int_field(self.crop_top_field, "Crop top", 0, 32768)
        right = self._parse_int_field(self.crop_right_field, "Crop right", 0, 32768)
        bottom = self._parse_int_field(self.crop_bottom_field, "Crop bottom", 0, 32768)
        if None in (left, top, right, bottom):
            return
        assert left is not None and top is not None and right is not None and bottom is not None
        count = len(selected)
        self._run_op(
            lambda session: session.crop_frames(selected, left, top, right, bottom),
            f"Cropped {count} frame{'s' if count != 1 else ''}",
        )

    def _on_apply_offsets(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        x = self._parse_int_field(self.offset_x_field, "Offset X", -8192, 8192)
        y = self._parse_int_field(self.offset_y_field, "Offset Y", -8192, 8192)
        if x is None or y is None:
            return
        count = len(selected)
        self._run_op(
            lambda session: session.set_frame_offsets(selected, x, y),
            f"Set offset ({x}, {y}) for {count} frame{'s' if count != 1 else ''}",
        )

    def _on_pivot_toggle(self, _event: object = None) -> None:
        if self.pivot_checkbox is None or self.pivot_controls_body is None:
            return
        self.pivot_controls_body.visible = bool(self.pivot_checkbox.value)
        self.app.page.update()

    def _on_pivot_mode_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if self.pivot_custom_row is not None:
            self.pivot_custom_row.visible = (
                event.control.value == PivotMode.CUSTOM.value
            )
        self.app.page.update()

    def _on_apply_pivot(self, _event: object = None) -> None:
        selected = self._selected_ids()
        if not selected:
            self.app.show_snack("Select at least one frame.", kind="warning")
            return
        assert self.pivot_checkbox is not None and self.pivot_mode_dropdown is not None
        if not self.pivot_checkbox.value:
            count = len(selected)
            self._run_op(
                lambda session: session.set_pivot_override(selected, None),
                f"Cleared pivot override for {count} frame{'s' if count != 1 else ''}",
            )
            return
        mode = PivotMode(
            self.pivot_mode_dropdown.value or PivotMode.BOTTOM_CENTER.value
        )
        x: float | None = None
        y: float | None = None
        if mode is PivotMode.CUSTOM:
            assert self.pivot_x_field is not None and self.pivot_y_field is not None
            try:
                x = float((self.pivot_x_field.value or "").strip())
                y = float((self.pivot_y_field.value or "").strip())
            except ValueError:
                self.pivot_x_field.error = "Number 0–1 required."
                self.app.show_snack(
                    "Custom pivot X and Y must be numbers between 0 and 1.",
                    kind="warning",
                )
                self.app.page.update()
                return
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                self.pivot_x_field.error = "0 to 1"
                self.app.show_snack(
                    "Custom pivot X and Y must be between 0 and 1.",
                    kind="warning",
                )
                self.app.page.update()
                return
            self.pivot_x_field.error = None
            self.pivot_y_field.error = None
        try:
            pivot = PivotConfig(mode=mode, x=x, y=y)
        except ValueError as exc:
            self.app.show_snack(str(exc), kind="error")
            return
        count = len(selected)
        self._run_op(
            lambda session: session.set_pivot_override(selected, pivot),
            f"Set per-frame pivot ({pivot.mode.label}) for {count} frame{'s' if count != 1 else ''}",
        )

    # ---------------------------------------------------------------- inspector

    def _build_inspector(self) -> ft.Control:
        if self.session is None or self.project is None or self.animation is None:
            return self._placeholder("Select a frame to edit it.")
        animation = character_service.get_animation(
            character_service.get_character(self.project, self.character.id),
            self.animation.id,
        )
        self.animation = animation
        selected = self._selected_ids()
        if not selected:
            return empty_state(
                icon=ft.Icons.VIEW_MODULE_OUTLINED,
                title="No frames selected",
                message="Click a thumbnail to select one frame, or tick checkboxes to select several for batch operations.",
                compact=True,
            )
        count = len(selected)
        primary_id = selected[0]
        primary_index = animation.frames.index(primary_id)
        primary_dims = self._dims.get(primary_id)
        meta = animation.frame_meta.get(primary_id)
        offset = animation.processing.alignment.frame_offsets.get(primary_id)
        if primary_dims is None and meta is not None and meta.width and meta.height:
            primary_dims = (meta.width, meta.height)

        detail = f"Frame {primary_index + 1}"
        if count > 1:
            detail = f"Frames {', '.join(str(self._frame_order.index(fid) + 1) for fid in selected[:6])}"
            if count > 6:
                detail += f" and {count - 6} more"
        elif primary_dims:
            detail += f", {primary_dims[0]}×{primary_dims[1]} px"

        def wide(button: ft.Control) -> ft.Control:
            button.expand = True
            return button

        # Order fallback (keyboard-accessible alternative to drag-and-drop).
        can_move = count == 1
        move_up = icon_button(
            ft.Icons.ARROW_BACK,
            tooltip="Move frame earlier",
            on_click=partial(self._on_move_selected, -1),
            disabled=not can_move or primary_index <= 0,
        )
        move_down = icon_button(
            ft.Icons.ARROW_FORWARD,
            tooltip="Move frame later",
            on_click=partial(self._on_move_selected, 1),
            disabled=not can_move or primary_index >= len(animation.frames) - 1,
        )
        selection_section = section(
            "Selection",
            ft.Row(
                controls=[
                    big_number(count, "frame selected" if count == 1 else "frames selected"),
                    ft.Container(expand=True),
                    move_up,
                    move_down,
                ],
                spacing=2,
                vertical_alignment=ft.CrossAxisAlignment.END,
            ),
            ft.Text(detail, size=12, color=COLORS.text_muted),
            note=None if can_move else "Select one frame to move it with the arrows.",
        )

        frame_section = section(
            "Frame",
            ft.Row(
                controls=[
                    wide(
                        secondary_button(
                            "Duplicate",
                            icon=ft.Icons.CONTENT_COPY_OUTLINED,
                            on_click=self._on_duplicate,
                            tooltip="Insert a copy after each selected frame",
                        )
                    ),
                    wide(
                        secondary_button(
                            "Replace",
                            icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                            on_click=self._on_replace,
                            tooltip="Replace selected frame image files",
                        )
                    ),
                ],
                spacing=6,
            ),
            ft.Row(
                controls=[
                    wide(
                        secondary_button(
                            "Restore",
                            icon=ft.Icons.RESTORE,
                            on_click=self._on_restore_original,
                            tooltip="Discard image edits for selected frames (extracted source is untouched)",
                        )
                    ),
                    wide(
                        ghost_button(
                            "Delete",
                            icon=ft.Icons.DELETE_OUTLINE,
                            on_click=self._on_delete,
                            tooltip="Remove selected frames from the animation (undoable; files kept)",
                            color=COLORS.error,
                        )
                    ),
                ],
                spacing=6,
            ),
        )

        # Transforms.
        def tool(icon: ft.IconData, tooltip: str, handler: object) -> ft.Control:
            return ft.Container(
                content=icon_button(icon, tooltip=tooltip, on_click=handler, color=COLORS.text),
                expand=True,
                alignment=ft.Alignment.CENTER,
            )

        tool_divider = ft.Container(width=1, height=20, bgcolor=COLORS.border_strong)
        toolbar = ft.Container(
            content=ft.Row(
                controls=[
                    tool(ft.Icons.ROTATE_LEFT, "Rotate 90° left", self._on_rotate_left),
                    tool(ft.Icons.ROTATE_RIGHT, "Rotate 90° right", self._on_rotate_right),
                    tool_divider,
                    tool(ft.Icons.SWAP_HORIZ, "Flip horizontally", self._on_flip_horizontal),
                    tool(ft.Icons.SWAP_VERT, "Flip vertically", self._on_flip_vertical),
                ],
                spacing=0,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border_strong),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=4, vertical=2),
        )
        self.angle_field = styled_text_field(
            label="Angle, counter-clockwise (°)",
            value="45",
            keyboard_type=ft.KeyboardType.NUMBER,
            on_submit=self._on_rotate_custom,
            expand=True,
            dense=True,
        )
        transform_section = section(
            "Rotate and flip",
            toolbar,
            ft.Row(
                controls=[
                    self.angle_field,
                    secondary_button(
                        "Rotate",
                        icon=ft.Icons.ROTATE_LEFT,
                        on_click=self._on_rotate_custom,
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        # Crop.
        crop_prefill = (
            ("0", "0", str(primary_dims[0]), str(primary_dims[1]))
            if count == 1 and primary_dims
            else ("0", "0", "", "")
        )

        def number_field(label: str, value: str) -> ft.TextField:
            return styled_text_field(
                label=label,
                value=value,
                keyboard_type=ft.KeyboardType.NUMBER,
                on_change=self._on_field_changed,
                expand=True,
                dense=True,
            )

        self.crop_left_field = number_field("Left (px)", crop_prefill[0])
        self.crop_top_field = number_field("Top (px)", crop_prefill[1])
        self.crop_right_field = number_field("Right (px)", crop_prefill[2])
        self.crop_bottom_field = number_field("Bottom (px)", crop_prefill[3])
        crop_section = section(
            "Crop",
            ft.Row(controls=[self.crop_left_field, self.crop_top_field], spacing=6),
            ft.Row(controls=[self.crop_right_field, self.crop_bottom_field], spacing=6),
            ft.Row(
                controls=[
                    ft.Text(
                        "Right and bottom edges are not included.",
                        size=11,
                        color=COLORS.text_dim,
                        expand=True,
                    ),
                    secondary_button(
                        "Apply crop", icon=ft.Icons.CROP, on_click=self._on_apply_crop
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        # Offsets.
        self.offset_x_field = number_field("X (px)", str(offset.x if offset else 0))
        self.offset_y_field = number_field("Y (px)", str(offset.y if offset else 0))
        offset_section = section(
            "Offset",
            ft.Row(controls=[self.offset_x_field, self.offset_y_field], spacing=6),
            ft.Row(
                controls=[
                    secondary_button(
                        "Apply offset",
                        icon=ft.Icons.OPEN_WITH,
                        on_click=self._on_apply_offsets,
                    )
                ],
                alignment=ft.MainAxisAlignment.END,
            ),
        )

        # Pivot override.
        override = meta.pivot_override if meta is not None else None
        has_override = override is not None or any(
            (animation.frame_meta.get(fid).pivot_override is not None)
            for fid in selected
            if animation.frame_meta.get(fid) is not None
        )
        self.pivot_checkbox = ft.Checkbox(
            label="Use its own pivot",
            value=has_override,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=12, color=COLORS.text),
            on_change=self._on_pivot_toggle,
        )
        pivot_value = override or animation.processing.alignment.pivot
        self.pivot_mode_dropdown = styled_dropdown(
            label="Pivot",
            value=pivot_value.mode.value,
            options=[
                ft.DropdownOption(key=mode.value, text=mode.label)
                for mode in PivotMode
            ],
            on_select=self._on_pivot_mode_changed,
            expand=True,
        )
        self.pivot_x_field = number_field(
            "X (0–1)", f"{pivot_value.x:.3f}" if pivot_value.x is not None else "0.5"
        )
        self.pivot_y_field = number_field(
            "Y (0–1)", f"{pivot_value.y:.3f}" if pivot_value.y is not None else "0.0"
        )
        self.pivot_custom_row = ft.Row(
            controls=[self.pivot_x_field, self.pivot_y_field],
            spacing=6,
            visible=pivot_value.mode is PivotMode.CUSTOM,
        )
        self.pivot_controls_body = ft.Column(
            controls=[ft.Row(controls=[self.pivot_mode_dropdown]), self.pivot_custom_row],
            spacing=6,
            tight=True,
            visible=has_override,
        )
        pivot_section = section(
            "Pivot",
            self.pivot_checkbox,
            self.pivot_controls_body,
            ft.Row(
                controls=[
                    secondary_button(
                        "Apply pivot",
                        icon=ft.Icons.CENTER_FOCUS_STRONG,
                        on_click=self._on_apply_pivot,
                    )
                ],
                alignment=ft.MainAxisAlignment.END,
            ),
            note="Without its own pivot a frame uses the animation's pivot.",
        )

        spacer = ft.Container(height=4)
        return ft.Column(
            controls=[
                selection_section,
                spacer,
                frame_section,
                spacer,
                transform_section,
                spacer,
                crop_section,
                spacer,
                offset_section,
                spacer,
                pivot_section,
            ],
            spacing=14,
            tight=True,
        )

    def _on_field_changed(self, _event: object = None) -> None:
        # Field edits only mark their own error present; validation happens on apply.
        self.app.page.update()

    # --------------------------------------------------------------- lifecycle

    def dispose(self) -> None:
        self._disposed = True
        self._load_token += 1
        self._preview_token += 1
        if self._load_cancel is not None:
            self._load_cancel.set()
            self._load_cancel = None


__all__ = ["FrameEditorView"]
