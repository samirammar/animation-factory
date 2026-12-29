"""Import dialog: analyse sprite sheets or individual images, preview, then extract."""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core import character_service, import_service
from ...core.import_service import StagedImport
from ...core.models import Character
from ...core.project_manager import ProjectError
from ...processing.errors import (
    FrameDetectionError,
    ImageLoadError,
    ProcessingCancelled,
    ProcessingError,
)
from ...processing.frame_detector import (
    FrameRegion,
    GridSpec,
    detect_components,
    detect_grid,
    parse_manual_regions,
)
from ...processing.frame_extractor import (
    ExtractionPlan,
    PlannedFrame,
    plan_frames_from_sheet,
)
from ...processing.image_loader import (
    FILE_PICKER_IMAGE_EXTENSIONS,
    ImageInfo,
    inspect_image,
    list_images_in_folder,
    load_rgba,
    natural_sort_key,
)
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    badge,
    form_error_text,
    ghost_button,
    icon_button,
    primary_button,
    secondary_button,
    set_form_error,
    styled_dropdown,
    styled_text_field,
)
from ...ui.components.thumbnails import render_thumbnail
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

NEW_ANIMATION_KEY = "__new_animation__"
MODE_SPRITE_SHEET = "sprite_sheet"
MODE_INDIVIDUAL = "individual"
STRATEGY_GRID = "grid"
STRATEGY_COMPONENTS = "components"
STRATEGY_MANUAL = "manual"

PREVIEW_TILE_LIMIT = 48
PREVIEW_THUMB_SIZE = 84
INDIVIDUAL_LIST_HEIGHT = 156
PREVIEW_HEIGHT = 250


@dataclass(frozen=True)
class IndividualEntry:
    path: Path
    info: ImageInfo


class FrameImportDialog:
    """Modal workflow for importing frames into a character animation."""

    def __init__(
        self,
        app: "FactoryApp",
        character_id: str | None = None,
        animation_id: str | None = None,
    ) -> None:
        project = app.current_project
        if project is None:
            raise ValueError("No project is open.")
        if not project.characters:
            raise ValueError("Create a character before importing frames.")
        self.app = app
        self.project = project

        self._mode = MODE_SPRITE_SHEET
        self._strategy = STRATEGY_GRID
        self._sheet_path: Path | None = None
        self._entries: list[IndividualEntry] = []
        self._staged: StagedImport | None = None
        self._staged_key: tuple[object, ...] | None = None
        self._plan: ExtractionPlan | None = None
        self._busy = False
        self._accepted = False
        self._cancel_event: threading.Event | None = None

        valid_character_ids = {character.id for character in project.characters}
        self._character_id = (
            character_id if character_id in valid_character_ids else project.characters[0].id
        )

        # ------------------------------------------------------- target section
        self.character_dropdown = styled_dropdown(
            label="Character",
            value=self._character_id,
            options=[
                ft.DropdownOption(key=character.id, text=character.name)
                for character in project.characters
            ],
            on_select=self._on_character_select,
            expand=True,
        )
        self.animation_dropdown = styled_dropdown(
            label="Animation",
            value=None,
            options=[],
            on_select=self._on_animation_select,
            expand=True,
        )
        self.new_animation_field = styled_text_field(
            label="New animation name",
            hint_text="e.g. Walk",
            helper="New animations use the project default FPS; edit them later in Characters.",
        )
        self.existing_frames_note = ft.Text("", size=11, color=COLORS.text_dim)

        # --------------------------------------------------------- import mode
        self.mode_control = ft.SegmentedButton(
            segments=[
                ft.Segment(
                    value=MODE_SPRITE_SHEET,
                    label="Sprite sheet",
                    icon=ft.Icons.IMAGE_OUTLINED,
                ),
                ft.Segment(
                    value=MODE_INDIVIDUAL,
                    label="Individual images",
                    icon=ft.Icons.PHOTO_LIBRARY_OUTLINED,
                ),
            ],
            selected={MODE_SPRITE_SHEET},
            on_change=self._on_mode_change,
            show_selected_icon=False,
            style=ft.ButtonStyle(
                color=COLORS.text_muted,
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_500),
            ),
        )
        self.trim_checkbox = ft.Checkbox(
            label="Trim transparent margins from each frame",
            value=True,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=13, color=COLORS.text),
        )

        # ------------------------------------------------------- sheet controls
        self.sheet_info = ft.Text(
            "No sprite sheet selected.",
            size=12,
            color=COLORS.text_muted,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
        self.choose_sheet_button = secondary_button(
            "Choose image…",
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            on_click=self._choose_sheet,
        )
        self.strategy_dropdown = styled_dropdown(
            label="Detection method",
            value=STRATEGY_GRID,
            options=[
                ft.DropdownOption(key=STRATEGY_GRID, text="Grid (detected, adjustable)"),
                ft.DropdownOption(key=STRATEGY_COMPONENTS, text="Connected components"),
                ft.DropdownOption(key=STRATEGY_MANUAL, text="Manual regions"),
            ],
            on_select=self._on_strategy_select,
        )
        self.auto_detect_button = secondary_button(
            "Auto-detect grid",
            icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
            on_click=self._on_auto_detect_clicked,
        )
        self.update_preview_button = secondary_button(
            "Update preview",
            icon=ft.Icons.REFRESH,
            on_click=self._on_update_preview_clicked,
        )

        self.grid_fields: dict[str, ft.TextField] = {}
        for key, label in (
            ("columns", "Columns"),
            ("rows", "Rows"),
            ("cell_width", "Cell width"),
            ("cell_height", "Cell height"),
            ("spacing_x", "Spacing X"),
            ("spacing_y", "Spacing Y"),
            ("margin_left", "Margin left"),
            ("margin_top", "Margin top"),
            ("margin_right", "Margin right"),
            ("margin_bottom", "Margin bottom"),
        ):
            self.grid_fields[key] = styled_text_field(
                label=label,
                keyboard_type=ft.KeyboardType.NUMBER,
                expand=True,
                dense=True,
            )
        self.grid_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.grid_fields["columns"],
                        self.grid_fields["rows"],
                        self.grid_fields["cell_width"],
                        self.grid_fields["cell_height"],
                    ],
                    spacing=8,
                ),
                ft.Row(
                    controls=[
                        self.grid_fields["spacing_x"],
                        self.grid_fields["spacing_y"],
                        self.grid_fields["margin_left"],
                        self.grid_fields["margin_top"],
                    ],
                    spacing=8,
                ),
                ft.Row(
                    controls=[
                        self.grid_fields["margin_right"],
                        self.grid_fields["margin_bottom"],
                    ],
                    spacing=8,
                ),
                ft.Text(
                    "Auto-detection fills these values from the visible content. Edit them "
                    "for uniform sheets that automatic detection cannot infer, then update the "
                    "preview.",
                    size=11,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=8,
            tight=True,
        )

        self.merge_gap_field = styled_text_field(
            label="Merge gap (px)",
            value="2",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            dense=True,
        )
        self.min_area_field = styled_text_field(
            label="Minimum part area (px)",
            value="4",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            dense=True,
        )
        self.components_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[self.merge_gap_field, self.min_area_field],
                    spacing=8,
                ),
                ft.Text(
                    "Detects each visible component as a frame region. Nearby parts within the "
                    "merge gap are joined into one frame; tiny specks below the minimum area "
                    "are ignored.",
                    size=11,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=8,
            tight=True,
        )

        self.manual_regions_field = styled_text_field(
            label="Manual regions — x, y, width, height (one per line)",
            hint_text="0, 0, 64, 64",
            multiline=True,
            min_lines=3,
            max_lines=5,
        )
        self.manual_section = ft.Column(
            controls=[
                self.manual_regions_field,
                ft.Text(
                    "Type regions in pixel coordinates. Use this for irregular sheets that do "
                    "not follow a uniform grid.",
                    size=11,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=8,
            tight=True,
        )

        self.sheet_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.choose_sheet_button,
                        ft.Container(content=self.sheet_info, expand=True),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[
                        ft.Container(width=270, content=self.strategy_dropdown),
                        self.auto_detect_button,
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.grid_section,
                self.components_section,
                self.manual_section,
            ],
            spacing=10,
            tight=True,
        )

        # -------------------------------------------------- individual controls
        self.add_images_button = secondary_button(
            "Add images…",
            icon=ft.Icons.ADD,
            on_click=self._add_images_picker,
        )
        self.add_folder_button = secondary_button(
            "Add folder…",
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            on_click=self._add_folder_picker,
        )
        self.clear_images_button = ghost_button(
            "Clear list",
            on_click=self._clear_individual,
        )
        self.individual_list_host = ft.Container(
            height=INDIVIDUAL_LIST_HEIGHT,
            padding=8,
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border),
            border_radius=8,
        )
        self.individual_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.add_images_button,
                        self.add_folder_button,
                        self.clear_images_button,
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=8,
                ),
                self.individual_list_host,
                ft.Text(
                    "New files are added in natural filename order (frame_2 before frame_10). "
                    "Use the arrows to reorder before extracting.",
                    size=11,
                    color=COLORS.text_dim,
                ),
            ],
            spacing=10,
            tight=True,
        )

        # --------------------------------------------------------- preview area
        self.preview_summary = ft.Row(controls=[], spacing=6, wrap=True, run_spacing=6)
        self.preview_note = ft.Text("", size=11, color=COLORS.text_dim, visible=False)
        self.preview_host = ft.Container(
            height=PREVIEW_HEIGHT,
            bgcolor=COLORS.surface_alt,
            border=ft.Border.all(1, COLORS.border),
            border_radius=10,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
            content=self._placeholder("Choose a sprite sheet to detect frames."),
        )
        preview_header = ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text(
                            "Frame preview",
                            size=14,
                            weight=ft.FontWeight.W_600,
                            color=COLORS.text,
                        ),
                        self.preview_summary,
                    ],
                    spacing=6,
                    tight=True,
                    expand=True,
                ),
                self.update_preview_button,
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

        # ------------------------------------------------------- progress/errors
        self.progress_bar = ft.ProgressBar(
            value=0,
            color=COLORS.accent,
            bgcolor=COLORS.border,
            bar_height=6,
        )
        self.progress_label = ft.Text("", size=12, color=COLORS.text_muted)
        self.cancel_op_button = secondary_button(
            "Stop",
            icon=ft.Icons.CLOSE,
            on_click=self._cancel_operation,
        )
        self.progress_row = ft.Row(
            controls=[
                ft.Container(
                    expand=True,
                    content=ft.Column(
                        controls=[self.progress_bar, self.progress_label],
                        spacing=4,
                        tight=True,
                    ),
                ),
                self.cancel_op_button,
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False,
        )
        self.error_text = form_error_text()

        self.close_button = ghost_button("Cancel", on_click=self._close)
        self.accept_button = primary_button(
            "Accept frames",
            icon=ft.Icons.CHECK,
            on_click=self._accept,
            disabled=True,
        )

        self._refresh_animation_options(preferred_id=animation_id)
        self._apply_strategy_visibility(STRATEGY_GRID)
        self._refresh_individual_list()

        # Keep the dialog body in a bounded, independently scrolling column. Very tall
        # AlertDialog content with `scrollable=True` renders nothing in Flet 1.2, and
        # pinning the actions keeps Accept/Cancel visible while the form scrolls.
        self.scroll_body = ft.Column(
            controls=[
                # Spacer keeps floating field labels clear of the scroll viewport's
                # top clipping edge.
                ft.Container(height=8),
                ft.Row(
                    controls=[self.character_dropdown, self.animation_dropdown],
                    spacing=10,
                ),
                self.new_animation_field,
                self.existing_frames_note,
                ft.Row(
                    controls=[self.mode_control, self.trim_checkbox],
                    spacing=16,
                    wrap=True,
                    run_spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.sheet_section,
                self.individual_section,
                preview_header,
                self.preview_host,
                self.preview_note,
                self.progress_row,
                self.error_text,
            ],
            spacing=12,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.FILE_UPLOAD_OUTLINED,
            title="Import frames",
            subtitle="Extract frames from a sprite sheet or individual images.",
            width=900,
            scrollable=False,
            content=ft.Container(
                height=600,
                padding=ft.Padding.only(top=2, right=8),
                content=self.scroll_body,
            ),
            actions=[self.close_button, self.accept_button],
        )

        # Initial visibility for mode-specific sections.
        self.individual_section.visible = False

    # ------------------------------------------------------------- open/close

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)

    def _close(self) -> None:
        if self._busy:
            return
        self.app.page.pop_dialog()
        self._cleanup_unaccepted_staging()

    def _cleanup_unaccepted_staging(self) -> None:
        if self._accepted or self._staged is None:
            return
        try:
            import_service.discard_staged_import(self.project, self._staged)
        except ProjectError as exc:
            logger.warning("Could not clean up staged import files: %s", exc)
        self._staged = None
        self._staged_key = None

    # ------------------------------------------------------- target controls

    def _selected_character(self) -> Character:
        selected_id = self.character_dropdown.value or self._character_id
        for character in self.project.characters:
            if character.id == selected_id:
                return character
        return self.project.characters[0]

    def _refresh_animation_options(self, preferred_id: str | None = None) -> None:
        character = self._selected_character()
        options = [
            ft.DropdownOption(
                key=animation.id,
                text=f"{animation.name} ({len(animation.frames)} frame"
                f"{'s' if len(animation.frames) != 1 else ''})",
            )
            for animation in character.animations
        ]
        options.append(ft.DropdownOption(key=NEW_ANIMATION_KEY, text="+ New animation…"))
        self.animation_dropdown.options = options
        valid_keys = {option.key for option in options}
        if preferred_id is not None and preferred_id in valid_keys:
            self.animation_dropdown.value = preferred_id
        elif character.animations:
            self.animation_dropdown.value = character.animations[0].id
        else:
            self.animation_dropdown.value = NEW_ANIMATION_KEY
        self._update_new_animation_visibility()

    def _update_new_animation_visibility(self) -> None:
        is_new = self.animation_dropdown.value == NEW_ANIMATION_KEY
        self.new_animation_field.visible = is_new
        if is_new:
            self.existing_frames_note.value = (
                f"A new animation will be created with the project default FPS "
                f"({self.project.default_fps})."
            )
            return
        character = self._selected_character()
        animation = next(
            (
                item
                for item in character.animations
                if item.id == self.animation_dropdown.value
            ),
            None,
        )
        if animation is None:
            self.existing_frames_note.value = ""
        elif animation.frames:
            self.existing_frames_note.value = (
                f"The existing {len(animation.frames)} "
                f"{'frame stays' if len(animation.frames) == 1 else 'frames stay'}; "
                "imported frames are added after them."
            )
        else:
            self.existing_frames_note.value = (
                "This animation has no frames yet; imported frames become its first frames."
            )

    def _on_character_select(self, event: ft.Event[ft.Dropdown]) -> None:
        if self._busy:
            return
        self._character_id = event.control.value or self._character_id
        self._refresh_animation_options()
        self.app.page.update()

    def _on_animation_select(self, event: ft.Event[ft.Dropdown]) -> None:
        if self._busy:
            return
        self._update_new_animation_visibility()
        self.app.page.update()

    # ------------------------------------------------------------ mode/strategy

    def _on_mode_change(self, event: ft.Event[ft.SegmentedButton]) -> None:
        if self._busy:
            return
        selected = next(iter(event.control.selected), MODE_SPRITE_SHEET)
        self._set_mode(selected)

    def _set_mode(self, mode: str) -> None:
        if mode not in (MODE_SPRITE_SHEET, MODE_INDIVIDUAL):
            mode = MODE_SPRITE_SHEET
        self._mode = mode
        self.mode_control.selected = {mode}
        self.sheet_section.visible = mode == MODE_SPRITE_SHEET
        self.individual_section.visible = mode == MODE_INDIVIDUAL
        placeholder = (
            "Choose a sprite sheet to detect frames."
            if mode == MODE_SPRITE_SHEET
            else "Add individual images, then click Update Preview."
        )
        self._reset_preview(placeholder)
        self._clear_error()
        if self.app.page:
            self.app.page.update()

    def _on_strategy_select(self, event: ft.Event[ft.Dropdown]) -> None:
        if self._busy:
            return
        strategy = event.control.value or STRATEGY_GRID
        self._strategy = strategy
        self._apply_strategy_visibility(strategy)
        self._reset_preview("Adjust the detection settings, then click Update Preview.")
        self._clear_error()
        self.app.page.update()

    def _apply_strategy_visibility(self, strategy: str) -> None:
        self._strategy = strategy
        self.grid_section.visible = strategy == STRATEGY_GRID
        self.components_section.visible = strategy == STRATEGY_COMPONENTS
        self.manual_section.visible = strategy == STRATEGY_MANUAL
        self.auto_detect_button.visible = strategy == STRATEGY_GRID

    # ------------------------------------------------------------ sheet source

    async def _choose_sheet(self) -> None:
        if self._busy:
            return
        files = await self.app.pick_files(
            dialog_title="Choose a sprite sheet",
            allowed_extensions=list(FILE_PICKER_IMAGE_EXTENSIONS),
            allow_multiple=False,
        )
        if not files:
            return
        raw_path = files[0].path
        if not raw_path:
            self._set_error("The selected file has no accessible path.")
            self.app.page.update()
            return
        self._sheet_path = Path(raw_path)
        self.sheet_info.value = f"Selected: {self._sheet_path.name}"
        self.strategy_dropdown.value = STRATEGY_GRID
        self._apply_strategy_visibility(STRATEGY_GRID)
        self._clear_error()
        self._reset_preview("Detecting grid…")
        self.app.page.update()
        await self._auto_detect_and_preview()

    async def _on_auto_detect_clicked(self) -> None:
        await self._auto_detect_and_preview()

    async def _auto_detect_and_preview(self) -> None:
        if self._busy:
            return
        if self._sheet_path is None:
            self._set_error("Choose a sprite sheet image first.")
            self.app.page.update()
            return
        self._clear_error()
        self.strategy_dropdown.value = STRATEGY_GRID
        self._apply_strategy_visibility(STRATEGY_GRID)
        self._set_busy(True, "Detecting grid…")
        self.app.page.update()
        try:
            key, paths = self._source_spec()
            staged = await self._ensure_staged(key, paths)
            source = staged.sources[0]
            self.sheet_info.value = (
                f"{source.original_path.name}, {source.info.width}×{source.info.height} px"
            )
            self._cancel_event = threading.Event()
            cancel_event = self._cancel_event
            trim = bool(self.trim_checkbox.value)

            def worker() -> tuple[GridSpec, ExtractionPlan]:
                image = load_rgba(source.staged_path)
                spec = detect_grid(image)
                regions = spec.regions(image.width, image.height)
                plan = plan_frames_from_sheet(
                    image,
                    regions,
                    source_file=source.relative_path,
                    trim_transparent=trim,
                    progress=self._progress_from_thread,
                    cancel_event=cancel_event,
                )
                return spec, plan

            spec, plan = await asyncio.to_thread(worker)
        except ProcessingCancelled:
            self._set_error("Auto-detection cancelled.")
            self._reset_preview("Auto-detection cancelled.")
        except FrameDetectionError as exc:
            self._set_error(
                f"Auto grid detection did not find a uniform grid: {exc} "
                "Use Connected components, Manual regions, or enter grid values and click "
                "Update Preview."
            )
            self._reset_preview("No uniform grid was detected.")
            self._apply_strategy_visibility(STRATEGY_GRID)
        except (ProjectError, ProcessingError, ValueError) as exc:
            self._set_error(str(exc))
            self._reset_preview("No preview available.")
        else:
            self._fill_grid_fields(spec)
            self._set_plan(plan)
        finally:
            self._set_busy(False)
            self.app.page.update()

    def _fill_grid_fields(self, spec: GridSpec) -> None:
        values = {
            "columns": spec.columns,
            "rows": spec.rows,
            "cell_width": spec.cell_width,
            "cell_height": spec.cell_height,
            "spacing_x": spec.spacing_x,
            "spacing_y": spec.spacing_y,
            "margin_left": spec.margin_left,
            "margin_top": spec.margin_top,
            "margin_right": spec.margin_right,
            "margin_bottom": spec.margin_bottom,
        }
        for key, value in values.items():
            field = self.grid_fields[key]
            field.value = str(value)
            field.error = None
        self.strategy_dropdown.value = STRATEGY_GRID
        self._apply_strategy_visibility(STRATEGY_GRID)

    # ------------------------------------------------------ individual source

    async def _add_images_picker(self) -> None:
        if self._busy:
            return
        files = await self.app.pick_files(
            dialog_title="Add individual frame images",
            allowed_extensions=list(FILE_PICKER_IMAGE_EXTENSIONS),
            allow_multiple=True,
        )
        if not files:
            return
        paths = [Path(item.path) for item in files if item.path]
        if len(paths) != len(files):
            self.app.show_snack(
                "Some selected files had no accessible path and were skipped.",
                kind="warning",
            )
        self._add_individual_paths(paths)

    async def _add_folder_picker(self) -> None:
        if self._busy:
            return
        folder = await self.app.pick_directory(dialog_title="Add image folder")
        if not folder:
            return
        try:
            paths = list_images_in_folder(folder)
        except ImageLoadError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return
        if not paths:
            self._set_error("No supported images were found in that folder.")
            self.app.page.update()
            return
        self._add_individual_paths(paths)

    def _add_individual_paths(self, paths: list[Path]) -> None:
        if not paths:
            return
        existing = {entry.path.resolve() for entry in self._entries}
        valid: list[tuple[Path, ImageInfo]] = []
        rejected: list[str] = []
        batch_seen: set[Path] = set()
        for path in paths:
            try:
                resolved = path.expanduser().resolve()
            except OSError:
                resolved = path
            if resolved in existing or resolved in batch_seen:
                continue
            try:
                info = inspect_image(path)
            except ImageLoadError as exc:
                rejected.append(str(exc))
                continue
            batch_seen.add(resolved)
            valid.append((resolved, info))

        valid.sort(key=lambda item: natural_sort_key(item[0]))
        for path, info in valid:
            self._entries.append(IndividualEntry(path=path, info=info))

        if rejected:
            self.app.show_snack(
                f"Skipped {len(rejected)} {'file' if len(rejected) == 1 else 'files'}: {rejected[0]}",
                kind="warning",
            )
        if valid:
            self._clear_error()
            self._refresh_individual_list()
            self._reset_preview("Click Update Preview to analyse the selected images.")
            self.app.page.update()
        elif rejected:
            self._set_error(rejected[0])
            self.app.page.update()

    def _move_entry(self, index: int, delta: int) -> None:
        if self._busy:
            return
        target = index + delta
        if not (0 <= index < len(self._entries) and 0 <= target < len(self._entries)):
            return
        self._entries[index], self._entries[target] = (
            self._entries[target],
            self._entries[index],
        )
        self._refresh_individual_list()
        self._reset_preview("Order changed — click Update Preview to refresh the preview.")
        self.app.page.update()

    def _remove_entry(self, index: int) -> None:
        if self._busy or not (0 <= index < len(self._entries)):
            return
        self._entries.pop(index)
        self._refresh_individual_list()
        self._reset_preview(
            "Add individual images, then click Update Preview."
            if not self._entries
            else "Click Update Preview to analyse the selected images."
        )
        self.app.page.update()

    def _clear_individual(self) -> None:
        if self._busy:
            return
        self._entries.clear()
        self._refresh_individual_list()
        self._reset_preview("Add individual images, then click Update Preview.")
        self._clear_error()
        self.app.page.update()

    def _refresh_individual_list(self) -> None:
        if not self._entries:
            self.individual_list_host.content = ft.Container(
                alignment=ft.Alignment.CENTER,
                content=ft.Text(
                    "No images added yet. Use Add Images… or Add Folder….",
                    size=12,
                    color=COLORS.text_muted,
                    text_align=ft.TextAlign.CENTER,
                ),
            )
            return

        total = len(self._entries)
        rows: list[ft.Control] = []
        for index, entry in enumerate(self._entries):
            rows.append(
                ft.Row(
                    controls=[
                        ft.Text(
                            f"#{index + 1}",
                            size=11,
                            weight=ft.FontWeight.W_600,
                            color=COLORS.text_dim,
                            width=30,
                        ),
                        ft.Column(
                            controls=[
                                ft.Text(
                                    entry.path.name,
                                    size=12,
                                    color=COLORS.text,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"{entry.info.width}×{entry.info.height} {entry.info.format}",
                                    size=10,
                                    color=COLORS.text_dim,
                                ),
                            ],
                            spacing=0,
                            tight=True,
                            expand=True,
                        ),
                        icon_button(
                            ft.Icons.ARROW_UPWARD,
                            tooltip="Move up",
                            disabled=index == 0,
                            on_click=partial(self._move_entry, index, -1),
                        ),
                        icon_button(
                            ft.Icons.ARROW_DOWNWARD,
                            tooltip="Move down",
                            disabled=index == total - 1,
                            on_click=partial(self._move_entry, index, 1),
                        ),
                        icon_button(
                            ft.Icons.CLOSE,
                            tooltip="Remove from import list",
                            color=COLORS.error,
                            on_click=partial(self._remove_entry, index),
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
        self.individual_list_host.content = ft.Column(
            controls=rows,
            spacing=4,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

    # ------------------------------------------------------------ analysis flow

    def _source_spec(self) -> tuple[tuple[object, ...], list[Path]]:
        if self._mode == MODE_SPRITE_SHEET:
            if self._sheet_path is None:
                raise ValueError("Choose a sprite sheet image first.")
            path = self._sheet_path.expanduser().resolve()
            return (MODE_SPRITE_SHEET, str(path)), [path]
        if not self._entries:
            raise ValueError("Add at least one individual image first.")
        paths = [entry.path.expanduser().resolve() for entry in self._entries]
        return (MODE_INDIVIDUAL, tuple(str(path) for path in paths)), paths

    async def _ensure_staged(
        self, key: tuple[object, ...], paths: list[Path]
    ) -> StagedImport:
        if self._staged is not None and self._staged_key == key:
            return self._staged
        old = self._staged
        self._staged = None
        self._staged_key = None
        if old is not None:
            try:
                await asyncio.to_thread(
                    import_service.discard_staged_import, self.project, old
                )
            except ProjectError as exc:
                logger.warning("Could not discard previous staged import: %s", exc)
        staged = await asyncio.to_thread(
            import_service.stage_import_files, self.project, paths
        )
        self._staged = staged
        self._staged_key = key
        return staged

    async def _on_update_preview_clicked(self) -> None:
        await self._update_preview()

    async def _update_preview(self) -> None:
        if self._busy:
            return
        self._clear_error()
        try:
            key, paths = self._source_spec()
        except ValueError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return

        self._set_busy(True, "Preparing images…")
        self.app.page.update()
        try:
            staged = await self._ensure_staged(key, paths)
            strategy = self.strategy_dropdown.value or STRATEGY_GRID
            regions: list[FrameRegion] | None = None
            component_params: tuple[int, int] | None = None

            if self._mode == MODE_SPRITE_SHEET:
                source = staged.sources[0]
                info = source.info
                self.sheet_info.value = (
                    f"{source.original_path.name}, {info.width}×{info.height} px"
                )
                if strategy == STRATEGY_GRID:
                    _spec, regions = self._read_grid_spec(info.width, info.height)
                elif strategy == STRATEGY_COMPONENTS:
                    component_params = self._read_component_params()
                else:
                    self.manual_regions_field.error = None
                    try:
                        regions = parse_manual_regions(
                            self.manual_regions_field.value or "",
                            info.width,
                            info.height,
                        )
                    except FrameDetectionError as exc:
                        self.manual_regions_field.error = str(exc)
                        raise

            self._cancel_event = threading.Event()
            cancel_event = self._cancel_event
            trim = bool(self.trim_checkbox.value)
            mode = self._mode
            plan = await asyncio.to_thread(
                self._analyze_worker,
                staged,
                mode,
                strategy,
                regions,
                component_params,
                trim,
                cancel_event,
            )
        except ProcessingCancelled:
            self._set_error("Analysis cancelled.")
            self._reset_preview("Analysis cancelled.")
        except FrameDetectionError as exc:
            self._set_error(str(exc))
            self._reset_preview("No preview available — fix the detection settings and try again.")
        except (ProjectError, ProcessingError, ValueError) as exc:
            self._set_error(str(exc))
            self._reset_preview("No preview available — fix the issue above and try again.")
        else:
            self._set_plan(plan)
        finally:
            self._set_busy(False)
            self.app.page.update()

    def _analyze_worker(
        self,
        staged: StagedImport,
        mode: str,
        strategy: str,
        regions: list[FrameRegion] | None,
        component_params: tuple[int, int] | None,
        trim: bool,
        cancel_event: threading.Event,
    ) -> ExtractionPlan:
        progress = self._progress_from_thread
        if mode == MODE_SPRITE_SHEET:
            source = staged.sources[0]
            if strategy == STRATEGY_COMPONENTS:
                if component_params is None:
                    raise FrameDetectionError("Component settings are missing.")
                image = load_rgba(source.staged_path)
                regions = detect_components(
                    image,
                    merge_gap=component_params[0],
                    min_area=component_params[1],
                )
                return plan_frames_from_sheet(
                    image,
                    regions,
                    source_file=source.relative_path,
                    trim_transparent=trim,
                    progress=progress,
                    cancel_event=cancel_event,
                )
            if regions is None:
                raise FrameDetectionError("No frame regions were provided.")
            return import_service.build_sheet_plan(
                staged,
                regions,
                trim_transparent=trim,
                progress=progress,
                cancel_event=cancel_event,
            )
        return import_service.build_individual_plan(
            staged,
            trim_transparent=trim,
            progress=progress,
            cancel_event=cancel_event,
        )

    def _require_int(
        self,
        field: ft.TextField,
        label: str,
        *,
        minimum: int = 0,
        maximum: int | None = None,
    ) -> int:
        raw = (field.value or "").strip()
        if not raw:
            field.error = "Required"
            raise ValueError(f"{label} is required.")
        try:
            value = int(raw)
        except ValueError:
            field.error = "Enter a whole number."
            raise ValueError(f"{label} must be a whole number.") from None
        if value < minimum or (maximum is not None and value > maximum):
            if maximum is not None:
                field.error = f"Enter a number between {minimum} and {maximum}."
                raise ValueError(f"{label} must be between {minimum} and {maximum}.")
            field.error = f"Enter a number of at least {minimum}."
            raise ValueError(f"{label} must be at least {minimum}.")
        field.error = None
        return value

    @staticmethod
    def _clear_field_errors(fields: list[ft.TextField]) -> None:
        for field in fields:
            field.error = None

    def _read_grid_spec(self, width: int, height: int) -> tuple[GridSpec, list[FrameRegion]]:
        fields = list(self.grid_fields.values())
        self._clear_field_errors(fields)
        spec = GridSpec(
            columns=self._require_int(self.grid_fields["columns"], "Columns", minimum=1),
            rows=self._require_int(self.grid_fields["rows"], "Rows", minimum=1),
            cell_width=self._require_int(self.grid_fields["cell_width"], "Cell width", minimum=1),
            cell_height=self._require_int(
                self.grid_fields["cell_height"], "Cell height", minimum=1
            ),
            spacing_x=self._require_int(self.grid_fields["spacing_x"], "Spacing X", minimum=0),
            spacing_y=self._require_int(self.grid_fields["spacing_y"], "Spacing Y", minimum=0),
            margin_left=self._require_int(self.grid_fields["margin_left"], "Margin left", minimum=0),
            margin_top=self._require_int(self.grid_fields["margin_top"], "Margin top", minimum=0),
            margin_right=self._require_int(
                self.grid_fields["margin_right"], "Margin right", minimum=0
            ),
            margin_bottom=self._require_int(
                self.grid_fields["margin_bottom"], "Margin bottom", minimum=0
            ),
        )
        return spec, spec.regions(width, height)

    def _read_component_params(self) -> tuple[int, int]:
        self._clear_field_errors([self.merge_gap_field, self.min_area_field])
        merge_gap = self._require_int(self.merge_gap_field, "Merge gap", minimum=0)
        min_area = self._require_int(self.min_area_field, "Minimum part area", minimum=1)
        return merge_gap, min_area

    # ------------------------------------------------------------- preview UI

    @staticmethod
    def _placeholder(message: str) -> ft.Control:
        return ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            padding=20,
            content=ft.Text(
                message,
                size=12,
                color=COLORS.text_muted,
                text_align=ft.TextAlign.CENTER,
            ),
        )

    def _reset_preview(self, placeholder: str) -> None:
        self._plan = None
        self.accept_button.disabled = True
        self.accept_button.content = "Accept frames"
        self.preview_summary.controls = []
        self.preview_note.visible = False
        self.preview_host.content = self._placeholder(placeholder)

    def _set_plan(self, plan: ExtractionPlan | None) -> None:
        if plan is None:
            self._reset_preview("No preview available.")
            return
        self._plan = plan
        preview_frames = plan.frames[:PREVIEW_TILE_LIMIT]
        tiles = [
            self._preview_tile(frame, display_number=index + 1)
            for index, frame in enumerate(preview_frames)
        ]
        self.preview_host.content = ft.ListView(
            controls=[
                ft.Row(
                    controls=tiles,
                    wrap=True,
                    spacing=8,
                    run_spacing=8,
                    run_alignment=ft.MainAxisAlignment.START,
                )
            ],
            expand=True,
            padding=10,
            spacing=0,
        )

        summary: list[ft.Control] = [
            badge(
                f"{plan.frame_count} frame{'s' if plan.frame_count != 1 else ''}",
                color=COLORS.accent,
                bgcolor=COLORS.accent_soft,
            )
        ]
        if plan.empty_count:
            summary.append(
                badge(
                    f"{plan.empty_count} empty",
                    color=COLORS.warning,
                    bgcolor=COLORS.warning_soft,
                )
            )
        if plan.duplicate_count:
            summary.append(
                badge(
                    f"{plan.duplicate_count} duplicate",
                    color=COLORS.warning,
                    bgcolor=COLORS.warning_soft,
                )
            )
        if not plan.empty_count and not plan.duplicate_count:
            summary.append(
                badge(
                    "No empty or duplicate frames",
                    color=COLORS.success,
                    bgcolor=COLORS.success_soft,
                )
            )
        self.preview_summary.controls = summary

        if plan.frame_count > PREVIEW_TILE_LIMIT:
            self.preview_note.value = (
                f"Previewing the first {PREVIEW_TILE_LIMIT} of {plan.frame_count} frames — "
                f"all {plan.frame_count} frames will be extracted and saved."
            )
            self.preview_note.visible = True
        else:
            self.preview_note.visible = False
            self.preview_note.value = ""

        self.accept_button.content = (
            f"Accept {plan.frame_count} Frame{'s' if plan.frame_count != 1 else ''}"
        )
        self.accept_button.disabled = False

    @staticmethod
    def _preview_tile(frame: PlannedFrame, *, display_number: int) -> ft.Control:
        thumbnail = render_thumbnail(
            frame.image, size=PREVIEW_THUMB_SIZE, checkerboard=True
        )
        flag_controls: list[ft.Control] = []
        if frame.is_empty:
            flag_controls.append(
                badge("Empty", color=COLORS.error, bgcolor=COLORS.error_soft)
            )
        if frame.duplicate_of is not None:
            flag_controls.append(
                badge(
                    f"Duplicate of #{frame.duplicate_of + 1}",
                    color=COLORS.warning,
                    bgcolor=COLORS.warning_soft,
                )
            )

        controls: list[ft.Control] = [
            ft.Image(
                src=thumbnail,
                width=PREVIEW_THUMB_SIZE,
                height=PREVIEW_THUMB_SIZE,
                fit=ft.BoxFit.CONTAIN,
                border_radius=4,
            ),
            ft.Row(
                controls=[
                    ft.Text(
                        f"#{display_number}",
                        size=11,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                    ),
                    ft.Container(expand=True),
                    ft.Text(
                        f"{frame.width}×{frame.height}",
                        size=10,
                        color=COLORS.text_dim,
                    ),
                ],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]
        if flag_controls:
            controls.append(
                ft.Row(controls=flag_controls, spacing=4, wrap=True, run_spacing=2)
            )
        return ft.Container(
            width=106,
            padding=6,
            bgcolor=COLORS.surface,
            border=ft.Border.all(
                1, COLORS.error if frame.is_empty else COLORS.border
            ),
            border_radius=8,
            content=ft.Column(controls=controls, spacing=3, tight=True),
        )

    # ----------------------------------------------------------- busy/feedback

    def _set_busy(self, busy: bool, label: str = "") -> None:
        self._busy = busy
        self.progress_row.visible = busy
        if busy:
            self.progress_bar.value = 0
            self.progress_label.value = label
        else:
            self.progress_label.value = ""
        self.accept_button.disabled = busy or self._plan is None
        self.update_preview_button.disabled = busy
        self.auto_detect_button.disabled = busy
        self.choose_sheet_button.disabled = busy
        self.add_images_button.disabled = busy
        self.add_folder_button.disabled = busy
        self.clear_images_button.disabled = busy
        self.close_button.disabled = busy
        self.cancel_op_button.disabled = not busy
        self.mode_control.disabled = busy
        self.strategy_dropdown.disabled = busy
        self.character_dropdown.disabled = busy
        self.animation_dropdown.disabled = busy
        self.new_animation_field.disabled = busy
        self.trim_checkbox.disabled = busy

    def _set_error(self, message: str | None) -> None:
        set_form_error(self.error_text, message)

    def _clear_error(self) -> None:
        set_form_error(self.error_text, None)

    def _progress_from_thread(self, value: float) -> None:
        try:
            self.app.page.run_task(self._apply_progress, value)
        except Exception:
            logger.debug("Could not schedule progress update", exc_info=True)

    async def _apply_progress(self, value: float) -> None:
        if not self._busy:
            return
        clamped = max(0.0, min(1.0, value))
        self.progress_bar.value = clamped
        self.progress_label.value = f"{int(round(clamped * 100))}%"
        self.app.page.update()

    def _cancel_operation(self) -> None:
        if self._busy and self._cancel_event is not None:
            self._cancel_event.set()
            self.progress_label.value = "Cancelling…"
            self.app.page.update()

    # ------------------------------------------------------------------ accept

    async def _accept(self) -> None:
        if self._busy or self._plan is None or self._staged is None:
            return
        self._clear_error()

        char_id = self.character_dropdown.value or ""
        try:
            character = character_service.get_character(self.project, char_id)
        except ProjectError as exc:
            self._set_error(str(exc))
            self.app.page.update()
            return

        anim_value = self.animation_dropdown.value
        new_animation_id: str | None = None
        if not anim_value or anim_value == NEW_ANIMATION_KEY:
            self.new_animation_field.error = None
            raw_name = (self.new_animation_field.value or "").strip()
            if not raw_name:
                self.new_animation_field.error = "Animation name is required."
                self._set_error(
                    "Enter a name for the new animation or choose an existing animation."
                )
                self.app.page.update()
                return
            try:
                animation = character_service.add_animation(
                    self.project,
                    char_id,
                    name=raw_name,
                    fps=self.project.default_fps,
                )
            except ProjectError as exc:
                self.new_animation_field.error = str(exc)
                self._set_error(str(exc))
                self.app.page.update()
                return
            new_animation_id = animation.id
            animation_id = animation.id
            animation_name = animation.name
        else:
            animation_id = anim_value
            try:
                animation = character_service.get_animation(character, animation_id)
            except ProjectError as exc:
                self._set_error(str(exc))
                self.app.page.update()
                return
            animation_name = animation.name

        plan = self._plan
        self._set_busy(True, "Saving frames…")
        self._cancel_event = threading.Event()
        self.app.page.update()
        succeeded = False
        try:
            frame_ids = await asyncio.to_thread(
                import_service.accept_extraction,
                self.app.manager,
                self.project,
                char_id,
                animation_id,
                plan,
                progress=self._progress_from_thread,
                cancel_event=self._cancel_event,
            )
        except ProcessingCancelled:
            self._rollback_new_target(char_id, new_animation_id)
            self._set_error("Import cancelled; no frames were saved.")
        except (ProjectError, ProcessingError) as exc:
            self._rollback_new_target(char_id, new_animation_id)
            self._set_error(str(exc))
        except Exception as exc:  # defensive boundary for worker failures
            logger.exception("Unexpected frame import failure")
            self._rollback_new_target(char_id, new_animation_id)
            self._set_error(f"Unexpected error while saving frames: {exc}")
        else:
            succeeded = True
            self._accepted = True
            self._staged = None
            self._staged_key = None
            self.app.page.pop_dialog()
            self.app.selected_character_id = char_id
            self.app.refresh()
            self.app.show_snack(
                f"Imported {len(frame_ids)} frame{'s' if len(frame_ids) != 1 else ''} "
                f"into '{character.name} / {animation_name}'.",
                kind="success",
            )
        finally:
            self._set_busy(False)
        if not succeeded:
            self.app.page.update()

    def _rollback_new_target(self, char_id: str, animation_id: str | None) -> None:
        if animation_id is None:
            return
        try:
            character_service.remove_animation(self.project, char_id, animation_id)
        except ProjectError as exc:
            logger.warning("Could not roll back new animation: %s", exc)
        import_service.discard_animation_workspace(self.project, char_id, animation_id)
        # Keep the user's intent to create a new animation selected for a retry.
        self._refresh_animation_options(preferred_id=NEW_ANIMATION_KEY)


__all__ = ["FrameImportDialog", "IndividualEntry", "NEW_ANIMATION_KEY"]
