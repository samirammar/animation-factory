"""New map: describe a place; Komaya draws its building blocks and makes a Godot TileSet.

Laid out like New clip: a description card with quick starts, a source
switch, a progress card with steps, a result card, and an inspector on the
right. The drawing comes from the image route chosen in Settings (the one
that designs characters), or the user brings their own. A run belongs to the
app, not the screen: switching screens keeps it going, and only Stop ends it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
from PIL import Image
from pydantic import ValidationError

from ...core import map_service
from ...core.game_plan import PLACES, Place
from ...core.generation_service import GenerationError, make_generator
from ...core.map_service import MapCancelled, MapRecipe, MapResult
from ...core.models import Project
from ...core.project_manager import ProjectError
from ...processing.errors import ProcessingError
from ...processing.tile_maker import TILE_IMAGE_TYPES
from ...ui.components.primitives import (
    compact_text_button,
    empty_state,
    form_error_text,
    ghost_button,
    inspector,
    page_header,
    primary_button,
    secondary_button,
    section,
    segmented_control,
    segmented_value,
    set_form_error,
    stage,
    styled_dropdown,
    styled_text_field,
)
from ...ui.components.thumbnails import render_thumbnail
from ...ui.theme import COLORS
from ...utils.system import open_path
from ..new_clip.view import REEL_WIDTH, SCREEN_CHOICES, START_THUMB, display_thumbnail, image_route_description, marked_preview

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

TILE_THUMB = 56
REF_THUMB = 64
NO_CHARACTER = "none"
SOURCE_CHOICES = (("generate", "Draw blocks"), ("file", "My drawing"))
SIZE_CHOICES = (("16", "16"), ("32", "32"), ("48", "48"), ("64", "64"))

# Quick starts: the ready places Make a game uses too.
Preset = Place
PRESETS: tuple[Place, ...] = PLACES
PROP_HEIGHTS = (("2", "2"), ("3", "3"), ("4", "4"), ("5", "5"))
PHASES = (
    ("draw", "Drawing"),
    ("cut", "Cut"),
    ("tiles", "Blocks"),
    ("scenery", "Background"),
    ("props", "Props"),
    ("godot", "Godot"),
)
WAITING_PHASES = ("draw", "cut", "scenery", "props")


# ------------------------------------------------------------------ draft


@dataclass
class MapDraft:
    name: str = ""
    place: str = ""
    style: str = ""
    tile_size: int = map_service.DEFAULT_TILE
    screen: str = "auto"
    style_character: str = NO_CHARACTER  # character id whose look the blocks match
    source: str = "generate"  # or "file"
    file: str | None = None  # project-relative
    make_background: bool = True
    far: str = ""
    middle: str = ""
    make_props: bool = True
    props: str = ""
    prop_height: int = 3  # the tallest prop, in blocks


_DRAFTS: dict[str, MapDraft] = {}


def _project_key(project: Project) -> str:
    return str(project.directory)


def suggested_tile_size(project: Project) -> int:
    """About a quarter of the character's height, from the sizes on offer."""
    target = max(16, project.frame_height // 4)
    return min((int(value) for value, _ in SIZE_CHOICES), key=lambda size: abs(size - target))


def draft_for(project: Project) -> MapDraft:
    key = _project_key(project)
    if key not in _DRAFTS:
        draft = MapDraft(tile_size=suggested_tile_size(project))
        if project.characters:
            first = project.characters[0]
            draft.style_character = first.id
            draft.style = first.art_style
        _DRAFTS[key] = draft
    draft = _DRAFTS[key]
    if draft.style_character != NO_CHARACTER and not any(c.id == draft.style_character for c in project.characters):
        draft.style_character = NO_CHARACTER
    return draft


def draft_to_recipe(project: Project, draft: MapDraft) -> MapRecipe:
    """Build a recipe (paths relative to the project) or raise ``ValueError``."""
    if not draft.name.strip():
        raise ValueError("Give the map a name, such as Temple.")
    if draft.source == "file":
        if not draft.file:
            raise ValueError("Choose your drawing of the ground block and platform.")
    elif not draft.place.strip():
        raise ValueError("Describe the place, such as an ancient temple of sandstone blocks.")
    character = next((c for c in project.characters if c.id == draft.style_character), None)
    try:
        return MapRecipe(
            name=draft.name.strip(),
            place=draft.place.strip(),
            style_prompt=draft.style.strip(),
            tile_size=draft.tile_size,
            screen_color=draft.screen,
            style_references=list(character.reference_images[:1]) if character else [],
            file=draft.file if draft.source == "file" else None,
            make_background=draft.make_background,
            far_scenery=draft.far.strip(),
            middle_scenery=draft.middle.strip(),
            make_props=draft.make_props,
            props=draft.props.strip(),
            prop_height=draft.prop_height,
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        raise ValueError(first["msg"].removeprefix("Value error, ")) from exc


def recipe_to_draft(project: Project, recipe: MapRecipe) -> MapDraft:
    character = next(
        (c for c in project.characters if recipe.style_references and recipe.style_references[0] in c.reference_images),
        None,
    )
    return MapDraft(
        name=recipe.name,
        place=recipe.place,
        style=recipe.style_prompt,
        tile_size=recipe.tile_size,
        screen=recipe.screen_color,
        style_character=character.id if character else NO_CHARACTER,
        source="file" if recipe.file else "generate",
        file=recipe.file,
        make_background=recipe.make_background,
        far=recipe.far_scenery,
        middle=recipe.middle_scenery,
        make_props=recipe.make_props,
        props=recipe.props,
        prop_height=recipe.prop_height,
    )


def size_note(project: Project, tile_size: int) -> str:
    blocks = round(project.frame_height / tile_size, 1)
    return (
        f"Blocks are {tile_size} px square. Your characters are {project.frame_height} px tall, "
        f"about {blocks:g} block{'s' if blocks != 1 else ''}."
    )


def phase_for(message: str) -> str | None:
    """Which step a map log line belongs to."""
    if message.startswith(("Background", "The background layers", "Far layer", "Middle layer")):
        return "scenery"
    if message.startswith(("Props", "The props", "Asked for", "Kept the")):
        return "props"
    if message.startswith("Saved everything"):
        return "godot"
    if message.startswith(("Asking for", "Reusing the drawing", "Using the drawing", "That drawing could not")):
        return "draw"
    if message.startswith("Cutting the drawing"):
        return "cut"
    if message.startswith(("Writing the blocks", "Saved the Godot")) or (
        message.startswith("Cut ") and "building blocks" in message
    ):
        return "tiles"
    return None


# -------------------------------------------------------------------- run


class MapJob:
    """One running map. Lives at module level so it survives screen changes."""

    def __init__(self, project: Project, recipe: MapRecipe) -> None:
        self.project_key = _project_key(project)
        self.recipe = recipe
        self.status = "Starting…"
        self.phase = PHASES[0][0]
        self.running = True
        self.result: MapResult | None = None
        self.error: str | None = None
        self.cancelled = False
        self.cancel_event = threading.Event()
        self._listeners: list[Callable[[], None]] = []

    def listen(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    def unlisten(self, callback: Callable[[], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # a closed view must not stop the run
                logger.exception("New map listener failed")


_JOB: MapJob | None = None


def tile_thumbnail(path: Path, size: int) -> bytes | None:
    """A picture shown whole (no crop). See-through blocks sit on a checkerboard,
    so the empty sky above a top block stays visible; solid pictures do not."""
    try:
        with Image.open(path) as source:
            see_through = "A" in source.getbands()
            image = source.convert("RGBA")
    except Exception:  # display boundary
        return None
    return render_thumbnail(image, size=size, checkerboard=see_through, transparent=not see_through)


# ------------------------------------------------------------------- view


class NewMapView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.draft = draft_for(self.project) if self.project is not None else None
        self._disposed = False
        self._thumbs: dict[str, bytes | None] = {}
        self.error_text = form_error_text()
        self.status_text = ft.Text("", size=13, color=COLORS.text_muted)
        self.progress = ft.ProgressBar(value=None, color=COLORS.accent, bgcolor=COLORS.surface_alt, height=4)
        self.phase_row = ft.Row(spacing=8)
        self.progress_card = ft.Container(
            visible=False,
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=16,
            content=ft.Column(controls=[self.phase_row, self.status_text, self.progress], spacing=10, tight=True),
        )
        self.result_card = ft.Container(visible=False)
        self.generate_button = primary_button("Make map", icon=ft.Icons.GRID_VIEW_OUTLINED, on_click=self._on_generate)
        self.stop_button = secondary_button(
            "Stop", icon=ft.Icons.STOP_CIRCLE_OUTLINED, on_click=self._on_stop, disabled=True
        )
        self.save_button = ghost_button("Save draft", icon=ft.Icons.SAVE_OUTLINED, on_click=self._on_save)
        self._job_listener = self._schedule_sync
        if _JOB is not None:
            _JOB.listen(self._job_listener)

    # ------------------------------------------------------------ building

    def build(self) -> ft.Control:
        project, draft = self.project, self.draft
        if project is None or draft is None:
            return empty_state(
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                title="Open a project first",
                message="Maps are made inside a project, next to its characters.",
                actions=[primary_button("Go to the dashboard", on_click=partial(self.app.navigate, "dashboard"))],
            )
        header = page_header(
            "New map",
            "Describe the place. Komaya draws its building blocks, a background and props, ready for Godot.",
            actions=[self.save_button, self.stop_button, self.generate_button],
        )
        main = ft.Column(
            expand=True,
            spacing=14,
            controls=[
                self.error_text,
                self._build_place_card(draft),
                self._build_extras_card(draft),
                self.progress_card,
                self.result_card,
            ],
        )
        body = ft.Row(
            controls=[main, self._build_inspector(project, draft)],
            spacing=20,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self._sync_from_job()
        return ft.Column(controls=[header, body], spacing=22)

    def _card(self, *controls: ft.Control, spacing: int = 14) -> ft.Container:
        return ft.Container(
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=18,
            content=ft.Column(controls=list(controls), spacing=spacing, tight=True),
        )

    def _build_place_card(self, draft: MapDraft) -> ft.Control:
        self.preview_tile = ft.Container()
        self.preview_label = ft.Text("", size=11, color=COLORS.text_dim)
        self._fill_preview_tile()
        self.place_field = styled_text_field(
            label="What is the place like?",
            value=draft.place,
            hint_text="An ancient temple of big sandstone blocks with a gold trim on top",
            multiline=True,
            min_lines=3,
            max_lines=6,
            on_change=self._on_place,
            expand=True,
        )
        presets = ft.Row(
            spacing=6,
            wrap=True,
            controls=[
                ft.Text("Quick start", size=12, color=COLORS.text_dim),
                *[compact_text_button(preset.label, on_click=partial(self._on_preset, preset)) for preset in PRESETS],
            ],
        )
        self.source_control = segmented_control(options=SOURCE_CHOICES, selected=draft.source, on_change=self._on_source)
        self.size_control = segmented_control(options=SIZE_CHOICES, selected=str(draft.tile_size), on_change=self._on_size)
        self.file_row = ft.Row(spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self._fill_file_row()
        return self._card(
            ft.Row(
                controls=[
                    ft.Column(
                        spacing=6,
                        tight=True,
                        controls=[self.preview_tile, self.preview_label],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Column(controls=[self.place_field, presets], spacing=10, expand=True),
                ],
                spacing=16,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            ft.Divider(height=1, color=COLORS.border),
            ft.Row(
                controls=[
                    ft.Column(
                        spacing=6,
                        tight=True,
                        controls=[ft.Text("Where the blocks come from", size=12, color=COLORS.text_muted), self.source_control],
                    ),
                    ft.Column(
                        spacing=6,
                        tight=True,
                        controls=[ft.Text("Block size (px)", size=12, color=COLORS.text_muted), self.size_control],
                    ),
                ],
                spacing=24,
                vertical_alignment=ft.CrossAxisAlignment.END,
            ),
            self.file_row,
        )

    def _build_extras_card(self, draft: MapDraft) -> ft.Control:
        self.background_check = ft.Checkbox(
            label="Background layers",
            value=draft.make_background,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=13, color=COLORS.text),
            on_change=self._on_make_background,
        )
        self.far_field = styled_text_field(
            label="Far away",
            value=draft.far,
            hint_text="Sand dunes and distant pyramids under an evening sky",
            on_change=partial(self._on_text, "far"),
            expand=True,
        )
        self.middle_field = styled_text_field(
            label="In the middle",
            value=draft.middle,
            hint_text="Broken temple columns and palm trees",
            on_change=partial(self._on_text, "middle"),
            expand=True,
        )
        self.props_check = ft.Checkbox(
            label="Props",
            value=draft.make_props,
            active_color=COLORS.accent,
            label_style=ft.TextStyle(size=13, color=COLORS.text),
            on_change=self._on_make_props,
        )
        self.props_field = styled_text_field(
            label="Which props (separate them with commas)",
            value=draft.props,
            hint_text="wall torch, statue, clay vase, potted palm",
            on_change=partial(self._on_text, "props"),
            expand=True,
        )
        self.prop_height_control = segmented_control(
            options=PROP_HEIGHTS, selected=str(draft.prop_height), on_change=self._on_prop_height
        )
        self.background_fields = ft.Column(
            spacing=8, tight=True, visible=draft.make_background, controls=[self.far_field, self.middle_field]
        )
        self.props_fields = ft.Row(
            spacing=16,
            visible=draft.make_props,
            vertical_alignment=ft.CrossAxisAlignment.END,
            controls=[
                self.props_field,
                ft.Column(
                    spacing=6,
                    tight=True,
                    controls=[ft.Text("Tallest prop (blocks)", size=12, color=COLORS.text_muted), self.prop_height_control],
                ),
            ],
        )
        return self._card(
            ft.Text("Background and props", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
            ft.Text(
                "Each is one more drawing. The background has two layers that scroll at different speeds "
                "behind the level; props are separate things to place, like torches and statues.",
                size=12,
                color=COLORS.text_dim,
            ),
            self.background_check,
            self.background_fields,
            self.props_check,
            self.props_fields,
            spacing=10,
        )

    def _saved_sample(self) -> Path | None:
        if self.project is None or self.draft is None or not self.draft.name.strip():
            return None
        try:
            recipe = MapRecipe(name=self.draft.name.strip(), place="-")
            sample = map_service.work_folder(self.project, recipe) / map_service.SAMPLE_NAME
        except (ValueError, ProjectError):
            return None
        return sample if sample.is_file() else None

    def _fill_preview_tile(self) -> None:
        sample = self._saved_sample()
        if sample is not None:
            self.preview_tile.content = self._picture_tile(sample, START_THUMB)
            self.preview_label.value = "Made before"
            return
        self.preview_tile.content = stage(
            ft.Column(
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.LANDSCAPE_OUTLINED, size=30, color=COLORS.text_dim),
                    ft.Text("Not made yet", size=11, color=COLORS.text_dim),
                ],
            ),
            width=START_THUMB,
            height=START_THUMB,
            radius=10,
        )
        self.preview_label.value = "Sample level"

    def _fill_file_row(self) -> None:
        assert self.draft is not None
        if self.draft.source != "file":
            self.file_row.visible = False
            return
        self.file_row.visible = True
        name = Path(self.draft.file).name if self.draft.file else "No drawing chosen yet"
        self.file_row.controls = [
            ft.Icon(ft.Icons.IMAGE_OUTLINED, size=16, color=COLORS.text_muted),
            ft.Text(name, size=13, color=COLORS.text if self.draft.file else COLORS.text_dim),
            secondary_button("Choose drawing", icon=ft.Icons.FOLDER_OPEN_OUTLINED, on_click=self._on_choose_file),
            ft.Text(
                "One square ground block and one floating platform, apart, on a plain or transparent background.",
                size=11,
                color=COLORS.text_dim,
                expand=True,
            ),
        ]

    def _build_inspector(self, project: Project, draft: MapDraft) -> ft.Control:
        self.name_field = styled_text_field(label="Map name", value=draft.name, hint_text="Temple", on_change=self._on_name)
        self.character_dropdown = styled_dropdown(
            label="Match the look of",
            value=draft.style_character,
            options=[ft.DropdownOption(key=NO_CHARACTER, text="No character")]
            + [ft.DropdownOption(key=c.id, text=c.name) for c in project.characters],
            on_select=self._on_character,
            expand=True,
        )
        self.references_row = ft.Row(spacing=6)
        self._fill_references()
        self.style_field = styled_text_field(
            label="Style",
            value=draft.style,
            hint_text="Hand-drawn 2D game art, crisp outlines.",
            multiline=True,
            min_lines=2,
            max_lines=5,
            on_change=self._on_style,
        )
        self.screen_control = segmented_control(options=SCREEN_CHOICES, selected=draft.screen, on_change=self._on_screen)
        self.size_note = ft.Text(size_note(project, draft.tile_size), size=11, color=COLORS.text_dim)
        settings = self.app.settings_store.settings.generation
        self.saved_column = ft.Column(spacing=4, tight=True)
        self._fill_saved()
        return inspector(
            section("Map", self.name_field, self.size_note),
            section(
                "Look",
                self.character_dropdown,
                self.references_row,
                note="The blocks are drawn in this character's style, so the level and the hero match.",
            ),
            section("Style", self.style_field),
            section(
                "Screen color",
                self.screen_control,
                note="The flat color the blocks and props are drawn on, then removed. Auto picks one the place's colors don't use.",
            ),
            section(
                "Made with",
                ft.Text(f"Drawings: {image_route_description(settings)}", size=12, color=COLORS.text_muted),
                ft.Row(controls=[compact_text_button("Change in Settings", on_click=partial(self.app.navigate, "settings"))]),
            ),
            section("Saved maps", self.saved_column),
        )

    def _fill_saved(self) -> None:
        assert self.project is not None
        saved = map_service.list_maps(self.project)
        self.saved_column.controls = [
            compact_text_button(item.recipe.name, on_click=partial(self._on_load, item.path)) for item in saved[:8]
        ] or [ft.Text("None yet. Making blocks saves the map here.", size=12, color=COLORS.text_dim)]

    def _fill_references(self) -> None:
        assert self.project is not None and self.draft is not None
        character = next((c for c in self.project.characters if c.id == self.draft.style_character), None)
        if character is None:
            self.references_row.controls = [ft.Text("Only the style text guides the look.", size=12, color=COLORS.text_dim)]
            return
        if not character.reference_images:
            self.references_row.controls = [
                ft.Text(f"{character.name} has no reference image yet.", size=12, color=COLORS.warning)
            ]
            return
        self.references_row.controls = [self._picture_tile(character.reference_images[0], REF_THUMB, crop=True)]

    def _picture_tile(self, relative: str | Path, size: int, *, crop: bool = False) -> ft.Control:
        data = self._thumb(relative, size, crop)
        content: ft.Control = (
            ft.Image(src=data, width=size - 6, height=size - 6, fit=ft.BoxFit.CONTAIN)
            if data
            else ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, color=COLORS.text_dim)
        )
        return stage(content, width=size, height=size, radius=8, padding=3)

    def _thumb(self, relative: str | Path, size: int, crop: bool) -> bytes | None:
        assert self.project is not None
        path = Path(relative)
        if not path.is_absolute():
            path = Path(self.project.directory) / path
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        key = f"{path}@{size}@{stamp}@{crop}"
        if key not in self._thumbs:
            self._thumbs[key] = display_thumbnail(path, size) if crop else tile_thumbnail(path, size)
        return self._thumbs[key]

    def _key(self) -> str:
        return _project_key(self.project) if self.project is not None else ""

    # ------------------------------------------------------------- editing

    def _busy(self) -> bool:
        return _JOB is not None and _JOB.running

    def _on_name(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.name = event.control.value or ""

    def _on_place(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.place = event.control.value or ""

    def _on_style(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.style = event.control.value or ""

    def _on_preset(self, preset: Preset, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.place = preset.place
        self.place_field.value = preset.place
        self.draft.far, self.draft.middle, self.draft.props = preset.far, preset.middle, preset.props
        self.far_field.value, self.middle_field.value, self.props_field.value = preset.far, preset.middle, preset.props
        if not self.draft.name.strip():
            self.draft.name = preset.label
            self.name_field.value = preset.label
        self._fill_preview_tile()
        self.app.page.update()

    def _on_text(self, attribute: str, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        setattr(self.draft, attribute, event.control.value or "")

    def _on_make_background(self, event: ft.Event[ft.Checkbox]) -> None:
        assert self.draft is not None
        self.draft.make_background = bool(event.control.value)
        self.background_fields.visible = self.draft.make_background
        self.app.page.update()

    def _on_make_props(self, event: ft.Event[ft.Checkbox]) -> None:
        assert self.draft is not None
        self.draft.make_props = bool(event.control.value)
        self.props_fields.visible = self.draft.make_props
        self.app.page.update()

    def _on_prop_height(self, _event: object = None) -> None:
        assert self.draft is not None
        value = segmented_value(self.prop_height_control, str(self.draft.prop_height))
        self.draft.prop_height = int(value or self.draft.prop_height)

    def _on_character(self, event: ft.Event[ft.Dropdown]) -> None:
        assert self.draft is not None and self.project is not None
        self.draft.style_character = event.control.value or NO_CHARACTER
        character = next((c for c in self.project.characters if c.id == self.draft.style_character), None)
        if character is not None and character.art_style and not self.draft.style.strip():
            self.draft.style = character.art_style
            self.style_field.value = character.art_style
        self._fill_references()
        self.app.page.update()

    def _on_size(self, _event: object = None) -> None:
        assert self.draft is not None and self.project is not None
        self.draft.tile_size = int(segmented_value(self.size_control, str(self.draft.tile_size)) or self.draft.tile_size)
        self.size_note.value = size_note(self.project, self.draft.tile_size)
        self.app.page.update()

    def _on_screen(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.screen = segmented_value(self.screen_control, "auto") or "auto"

    def _on_source(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.source = segmented_value(self.source_control, "generate") or "generate"
        self._fill_file_row()
        self.app.page.update()

    async def _on_choose_file(self, _event: object = None) -> None:
        if self.project is None or self.draft is None:
            return
        files = await self.app.pick_files(
            dialog_title="Choose a drawing of a ground block and a platform",
            allowed_extensions=[ext.lstrip(".") for ext in TILE_IMAGE_TYPES],
        )
        if not files:
            return
        paths = [Path(f.path) for f in files if f.path]
        if not paths:
            set_form_error(self.error_text, "That drawing has no file path. Choose it in the desktop app.")
            self.app.page.update()
            return
        try:
            relative = await asyncio.to_thread(map_service.import_drawing, self.project, paths[0])
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        if self._disposed:
            return
        self.draft.file = relative
        set_form_error(self.error_text, None)
        self._fill_file_row()
        self.app.page.update()

    def _on_load(self, path: Path, _event: object = None) -> None:
        if self.project is None or self._busy():
            return
        match = next((m for m in map_service.list_maps(self.project) if m.path == path), None)
        if match is None:
            set_form_error(self.error_text, "That saved map could not be read.")
            self.app.page.update()
            return
        _DRAFTS[self._key()] = recipe_to_draft(self.project, match.recipe)
        self.app.refresh()

    def _recipe_or_error(self) -> MapRecipe | None:
        assert self.project is not None and self.draft is not None
        try:
            recipe = draft_to_recipe(self.project, self.draft)
        except ValueError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return None
        set_form_error(self.error_text, None)
        return recipe

    def _on_save(self, _event: object = None) -> None:
        recipe = self._recipe_or_error()
        if recipe is None or self.project is None:
            return
        try:
            map_service.save_recipe(self.project, recipe)
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        self._fill_saved()
        self.app.show_snack(f"Saved {recipe.name}", kind="success")

    # ----------------------------------------------------------------- run

    def _on_generate(self, _event: object = None) -> None:
        global _JOB
        if self._busy() or self.project is None:
            return
        recipe = self._recipe_or_error()
        if recipe is None:
            return
        settings = self.app.settings_store.settings.generation
        generator = None
        try:
            map_service.save_recipe(self.project, recipe)
            if not recipe.file or recipe.make_background or recipe.make_props:
                generator = make_generator(settings, self.app.settings_store.data_dir)
        except (ProjectError, GenerationError) as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        job = MapJob(self.project, recipe)
        _JOB = job
        job.listen(self._job_listener)
        self._sync_from_job()
        self.app.page.update()
        self.app.page.run_task(_run_job, self.app, self.project, job, generator, settings.max_attempts)

    def _on_stop(self, _event: object = None) -> None:
        if _JOB is not None and _JOB.running:
            _JOB.cancel_event.set()
            _JOB.status = "Stopping after the current step…"
            self._sync_from_job()
            self.app.page.update()

    def _schedule_sync(self) -> None:
        """Called from the worker thread: hop onto the UI loop."""
        if self._disposed:
            return
        try:
            self.app.page.run_task(self._apply_job)
        except Exception:  # scheduling boundary
            pass

    async def _apply_job(self) -> None:
        if self._disposed:
            return
        self._sync_from_job()
        self.app.page.update()

    def _phase_pills(self, job: MapJob) -> list[ft.Control]:
        order = [key for key, _ in PHASES]
        current = order.index(job.phase) if job.phase in order else 0
        pills: list[ft.Control] = []
        for position, (_key, label) in enumerate(PHASES):
            done = position < current or (not job.running and job.error is None and job.result is not None)
            active = position == current and job.running
            color = COLORS.success if done else COLORS.accent if active else COLORS.text_dim
            icon = ft.Icons.CHECK_CIRCLE if done else ft.Icons.RADIO_BUTTON_CHECKED if active else ft.Icons.RADIO_BUTTON_UNCHECKED
            pills.append(
                ft.Row(spacing=4, tight=True, controls=[ft.Icon(icon, size=14, color=color), ft.Text(label, size=12, color=color)])
            )
            if position < len(PHASES) - 1:
                pills.append(ft.Container(width=18, height=1, bgcolor=COLORS.border))
        return pills

    def _sync_from_job(self) -> None:
        job = _JOB if _JOB is not None and _JOB.project_key == self._key() else None
        busy = job is not None and job.running
        self.generate_button.disabled = busy
        self.save_button.disabled = busy
        self.stop_button.disabled = not busy or (job is not None and job.cancel_event.is_set())
        self.progress_card.visible = busy
        if job is not None and busy:
            self.phase_row.controls = self._phase_pills(job)
            self.status_text.value = job.status
            order = [key for key, _ in PHASES]
            self.progress.value = None if job.phase in WAITING_PHASES else (order.index(job.phase) + 1) / len(order)
        self.result_card.visible = False
        if job is not None and not job.running:
            self.result_card.content = self._result_card(job)
            self.result_card.visible = True
            if job.result is not None and hasattr(self, "preview_tile"):
                self._fill_preview_tile()
            if hasattr(self, "saved_column"):
                self._fill_saved()

    def _result_card(self, job: MapJob) -> ft.Control:
        if job.cancelled:
            return self._card(ft.Text(job.error or "Stopped.", size=13, color=COLORS.text_muted))
        if job.error:
            return self._card(
                ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    controls=[
                        ft.Icon(ft.Icons.ERROR_OUTLINE, color=COLORS.error, size=18),
                        ft.Text(job.error, size=13, color=COLORS.error, expand=True, selectable=True),
                    ],
                )
            )
        result = job.result
        if result is None:
            return ft.Container()
        slug = result.recipe.slug
        controls: list[ft.Control] = [
            ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, color=COLORS.success, size=18),
                    ft.Text(result.headline(), size=13, color=COLORS.text, expand=True),
                    primary_button(
                        "Open the Godot files", icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=partial(self._open_file, result.export_folder),
                    ),
                    secondary_button(
                        "Open the sample level", icon=ft.Icons.LANDSCAPE_OUTLINED,
                        on_click=partial(self._open_file, result.sample),
                    ),
                ],
            ),
            ft.Text(result.summary() + (" " + " ".join(result.notes) if result.notes else ""), size=13, color=COLORS.text_muted),
            *[
                ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    controls=[
                        ft.Icon(ft.Icons.WARNING_AMBER_OUTLINED, color=COLORS.warning, size=18),
                        ft.Text(problem + " Press Make map again to retry.", size=12, color=COLORS.warning, expand=True, selectable=True),
                    ],
                )
                for problem in result.problems
            ],
            self._wide_picture(result.preview or result.sample, "The sample level could not be shown."),
            ft.Text("How to use them in Godot", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
            ft.Text(
                "1. Copy the tilesets folder (it holds the folder " + slug + ") into your Godot project's main folder.\n"
                "2. Open sample_level.tscn to see the blocks in a small level.\n"
                "3. In your own level, add a TileMapLayer and pick " + result.tileset.name + " as its Tile Set, then "
                "paint with the blocks. They are already solid; platforms can be jumped through from below."
                + (
                    "\n4. Drag background/background.tscn into the level as its first child. Its layers repeat "
                    "sideways and scroll slower than the level, so they look far away."
                    if result.background
                    else ""
                )
                + (
                    "\n" + ("5" if result.background else "4") + ". Drag props from the props folder into the level. "
                    "Each stands on the point where you drop it."
                    if result.props
                    else ""
                ),
                size=12,
                color=COLORS.text_muted,
                selectable=True,
            ),
            ft.Divider(height=1, color=COLORS.border),
            ft.Text("Where they were cut from", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
            self._wide_picture(result.marked, "The drawing could not be shown."),
            ft.Row(
                spacing=8,
                controls=[
                    secondary_button("Open the drawing", icon=ft.Icons.IMAGE_OUTLINED, on_click=partial(self._open_file, result.drawing)),
                    ghost_button("Show in folder", icon=ft.Icons.FOLDER_OUTLINED, on_click=partial(self._open_file, result.drawing.parent)),
                ],
            ),
            ft.Row(
                spacing=6,
                wrap=True,
                controls=[
                    ft.Column(
                        spacing=2,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            self._picture_tile(path, TILE_THUMB),
                            ft.Text(name.replace("_", " "), size=9, color=COLORS.text_dim),
                        ],
                    )
                    for name, path in result.tiles.items()
                ],
            ),
        ]
        if result.props:
            controls += [
                ft.Divider(height=1, color=COLORS.border),
                ft.Text("Props", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Row(
                    spacing=10,
                    wrap=True,
                    controls=[
                        ft.Column(
                            spacing=2,
                            tight=True,
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                self._picture_tile(path, TILE_THUMB + 24),
                                ft.Text(name.replace("-", " "), size=9, color=COLORS.text_dim),
                            ],
                        )
                        for name, path in result.props.items()
                    ],
                ),
            ]
            if result.props_marked is not None:
                controls.append(self._wide_picture(result.props_marked, "The props drawing could not be shown."))
        if result.layers:
            controls += [
                ft.Divider(height=1, color=COLORS.border),
                ft.Text("Background layers", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                *[self._wide_picture(path, f"The {key} layer could not be shown.") for key, path in result.layers.items()],
            ]
        return self._card(*controls, spacing=12)

    def _wide_picture(self, path: Path, missing: str) -> ft.Control:
        data = marked_preview(path, REEL_WIDTH)
        if data is None:
            return ft.Text(missing, size=12, color=COLORS.text_dim)
        return stage(ft.Image(src=data, fit=ft.BoxFit.CONTAIN, width=REEL_WIDTH), width=REEL_WIDTH + 12, radius=10, padding=6)

    def _open_file(self, path: Path, _event: object = None) -> None:
        try:
            open_path(path)
        except OSError as exc:
            self.app.show_snack(f"Could not open {path.name}: {exc}", kind="error")

    def dispose(self) -> None:
        self._disposed = True
        if _JOB is not None:
            _JOB.unlisten(self._job_listener)


async def _run_job(app: "FactoryApp", project: Project, job: MapJob, generator, attempts: int) -> None:
    def log(message: str) -> None:
        job.status = message
        phase = phase_for(message)
        if phase is not None:
            job.phase = phase
        job.notify()

    try:
        job.result = await asyncio.to_thread(
            map_service.run_map,
            project,
            job.recipe,
            generator,
            attempts=attempts,
            log=log,
            cancel_event=job.cancel_event,
        )
    except MapCancelled as exc:
        job.cancelled = True
        job.error = str(exc)
    except (GenerationError, ProjectError, ProcessingError, ValueError) as exc:
        job.error = str(exc)
    except Exception as exc:  # unexpected boundary; keep the app alive
        logger.exception("New map run failed")
        job.error = f"Unexpected error: {exc}"
    job.running = False
    job.notify()
    if job.result is not None and job.error is None:
        app.show_snack(f"{job.recipe.name} is ready", kind="success")


__all__ = [
    "NewMapView",
    "draft_to_recipe",
    "phase_for",
    "recipe_to_draft",
    "size_note",
    "suggested_tile_size",
]
