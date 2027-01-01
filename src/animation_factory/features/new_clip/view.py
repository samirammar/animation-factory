"""New clip: describe a movement; Komaya films it or draws it as a sprite sheet, then cuts the frames.

The screen edits a draft (kept per project while the app runs), saves it as a
recipe inside the project, and runs :func:`pipeline_service.run_pipeline` in a
worker thread. The video comes from the video route chosen in Settings, the
sprite sheet from the image route (the one that designs characters), or the
user brings a video or sheet they already have. A run belongs to the app, not the screen:
switching screens keeps it going, and only Stop ends it.
"""

from __future__ import annotations

import asyncio
import io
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

from ...core import pipeline_service, recipe_service
from ...core.generation_service import GenerationError, make_generator, make_video_generator
from ...core.models import (
    Character,
    GenerationRoute,
    GenerationSettings,
    Project,
    VideoSource,
)
from ...core.pipeline_service import (
    ClipRecipe,
    PipelineCancelled,
    SheetInfo,
    SheetRecipe,
    VideoCut,
    VideoRecipe,
)
from ...processing.sheet_cutter import MAX_SHEET_FRAMES, MIN_SHEET_FRAMES, SHEET_IMAGE_TYPES, sheet_layout
from ...core.project_manager import ProjectError
from ...processing.background import SCREEN_COLORS, remove_screen_color, sample_border_color
from ...processing.errors import ProcessingError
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

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

THUMB = 96
START_THUMB = 148
REF_THUMB = 64
REEL_WIDTH = 560
SCREEN_CHOICES = (("auto", "Auto"), ("#00FF00", "Green"), ("#FF00FF", "Magenta"), ("#0000FF", "Blue"))
DURATION_CHOICES = (("4", "4 s"), ("6", "6 s"), ("8", "8 s"))
SOURCE_CHOICES = (
    ("generate", "Make a video"),
    ("sheet", "Draw a sheet"),
    ("file", "My video"),
    ("sheet_file", "My sheet"),
)
SHEET_SOURCES = ("sheet", "sheet_file")
VIDEO_EXTENSIONS = ("mp4", "mov", "m4v", "webm")

# Quick starts: (button, motion text, loops?)
PRESETS: tuple[tuple[str, str, bool], ...] = (
    ("Run", "running at full speed, knees driving up, arms pumping, long natural strides", True),
    ("Walk", "walking at a relaxed pace, arms swinging gently with each step", True),
    ("Idle", "standing idle, breathing slowly, with small natural shifts of weight", True),
    ("Jump", "crouching, jumping straight up and landing back in the same spot", False),
    ("Attack", "swinging their weapon in one strong strike, then returning to their stance", False),
)
PHASES = (("video", "Video"), ("cycle", "Cycle"), ("frames", "Frames"), ("check", "Check"))
SHEET_PHASES = (("sheet", "Sheet"), ("cut", "Cut"), ("frames", "Frames"), ("check", "Check"))
WAITING_PHASES = ("video", "cycle", "sheet", "cut")


# ------------------------------------------------------------------ draft


@dataclass
class ClipDraft:
    character_id: str | None = None
    name: str = ""
    fps: int = 12
    loop: bool = True
    width: int = 128
    height: int = 128
    style: str = ""
    screen: str = "auto"
    motion: str = ""
    frame_count: int = 8
    duration: int = 8
    source: str = "generate"  # "sheet", "file" or "sheet_file"
    video_file: str | None = None  # project-relative
    sheet_file: str | None = None  # project-relative


_DRAFTS: dict[str, ClipDraft] = {}


def _project_key(project: Project) -> str:
    return str(project.directory)


def draft_for(project: Project) -> ClipDraft:
    key = _project_key(project)
    if key not in _DRAFTS:
        _DRAFTS[key] = ClipDraft(
            fps=project.default_fps, width=project.frame_width, height=project.frame_height
        )
    draft = _DRAFTS[key]
    if draft.character_id is None or not any(c.id == draft.character_id for c in project.characters):
        draft.character_id = project.characters[0].id if project.characters else None
    if not draft.style.strip():
        character = next((c for c in project.characters if c.id == draft.character_id), None)
        if character is not None:
            draft.style = character.art_style
    return draft


def draft_to_recipe(project: Project, draft: ClipDraft) -> ClipRecipe:
    """Build a recipe (paths relative to the project) or raise ``ValueError``."""
    character = next((c for c in project.characters if c.id == draft.character_id), None)
    if character is None:
        raise ValueError("Choose a character.")
    if not draft.name.strip():
        raise ValueError("Give the clip a name, such as Run.")
    if draft.source == "file":
        if not draft.video_file:
            raise ValueError("Choose the video file to cut the frames from.")
    elif draft.source == "sheet_file":
        if not draft.sheet_file:
            raise ValueError("Choose the sprite sheet to cut the frames from.")
    else:
        if not draft.motion.strip():
            raise ValueError("Describe what the character does, such as running at full speed.")
        if not character.reference_images:
            what = "The sheet is drawn from it" if draft.source == "sheet" else "The video starts from it"
            raise ValueError(
                f"{character.name} has no reference image yet. {what}: add one, "
                "or design one with AI, on the Characters screen."
            )
    if draft.source in SHEET_SOURCES and not MIN_SHEET_FRAMES <= draft.frame_count <= MAX_SHEET_FRAMES:
        raise ValueError(
            f"A sprite sheet holds {MIN_SHEET_FRAMES} to {MAX_SHEET_FRAMES} poses; "
            "make a video for longer clips."
        )
    video = sheet = None
    if draft.source in SHEET_SOURCES:
        sheet = SheetRecipe(
            motion=draft.motion.strip(),
            frame_count=draft.frame_count,
            file=draft.sheet_file if draft.source == "sheet_file" else None,
        )
    else:
        video = VideoRecipe(
            motion=draft.motion.strip(),
            frame_count=draft.frame_count,
            duration_s=draft.duration,
            file=draft.video_file if draft.source == "file" else None,
        )
    try:
        return ClipRecipe(
            character=character.name,
            animation=draft.name.strip(),
            fps=draft.fps,
            loop=draft.loop,
            frame_width=draft.width,
            frame_height=draft.height,
            style_prompt=draft.style.strip(),
            references=list(character.reference_images),
            screen_color=draft.screen,
            video=video,
            sheet=sheet,
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise ValueError(f"{where}: {first['msg'].removeprefix('Value error, ')}") from exc


def recipe_to_draft(project: Project, recipe: ClipRecipe) -> ClipDraft:
    character = next((c for c in project.characters if c.name == recipe.character), None)
    draft = ClipDraft(
        character_id=character.id if character else None,
        name=recipe.animation,
        fps=recipe.fps,
        loop=recipe.loop,
        width=recipe.frame_width or project.frame_width,
        height=recipe.frame_height or project.frame_height,
        style=recipe.style_prompt,
        screen=recipe.screen_color,
    )
    if recipe.sheet is not None:
        draft.motion = recipe.sheet.motion
        draft.frame_count = recipe.sheet.frame_count
        draft.sheet_file = recipe.sheet.file
        draft.source = "sheet_file" if recipe.sheet.file else "sheet"
    elif recipe.video is not None:
        draft.motion = recipe.video.motion
        draft.frame_count = recipe.video.frame_count
        draft.duration = recipe.video.duration_s
        draft.video_file = recipe.video.file
        draft.source = "file" if recipe.video.file else "generate"
    elif recipe.frames:
        # An older frame-by-frame clip: start the motion from its pose notes.
        draft.motion = "; ".join(f.prompt.strip().rstrip(".") for f in recipe.frames if f.prompt.strip())[:600]
        draft.frame_count = max(2, min(64, len(recipe.frames)))
    return draft


def marked_preview(path: Path, width: int) -> bytes | None:
    """The marked sheet scaled down for the result card, as PNG bytes."""
    try:
        with Image.open(path) as source:
            image = source.convert("RGB")
    except Exception:  # display boundary: an unreadable sheet shows a note instead
        return None
    if image.width > width * 2:
        image = image.resize((width * 2, max(1, round(image.height * width * 2 / image.width))), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def display_thumbnail(path: Path, size: int) -> bytes | None:
    """Thumbnail cropped to the art; a flat screen background is keyed out first."""
    try:
        with Image.open(path) as source:
            image = source.convert("RGBA")
    except Exception:  # display boundary: unreadable previews fall back to an icon
        return None
    if image.getchannel("A").getextrema()[0] == 255:
        border = sample_border_color(image)
        if border in SCREEN_COLORS or _near_screen(border):
            image = remove_screen_color(image, _nearest_screen(border))
    box = image.getchannel("A").getbbox()
    if box is not None:
        image = image.crop(box)
    return render_thumbnail(image, size=size, checkerboard=False, transparent=True)


def _rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _nearest_screen(color: str) -> str:
    r, g, b = _rgb(color)
    return min(
        SCREEN_COLORS,
        key=lambda c: sum((x - y) ** 2 for x, y in zip(_rgb(c), (r, g, b))),
    )


def _near_screen(color: str) -> bool:
    nearest = _rgb(_nearest_screen(color))
    return sum((x - y) ** 2 for x, y in zip(nearest, _rgb(color))) < 60**2


def route_description(settings: GenerationSettings) -> str:
    source = settings.video_source
    if source is VideoSource.GEMINI_WEBSITE:
        window = "in a visible Chrome window" if settings.browser_visible else "in the background"
        return f"Gemini website (Veo), {window}. Making videos there needs a Google AI plan."
    if source is VideoSource.MCP:
        tool = settings.mcp_tool or "no tool chosen"
        server = settings.mcp_server or "no server chosen"
        return f"MCP server {server}, tool {tool}"
    model = settings.video_model or "no video model chosen"
    if source is VideoSource.OPENAI_STYLE:
        return f"{settings.video_provider.label}, {model}"
    return f"{source.label}, {model}"


def image_route_description(settings: GenerationSettings) -> str:
    """Where sprite sheets (and character designs) are drawn."""
    if settings.route is GenerationRoute.BROWSER:
        window = "in a visible Chrome window" if settings.browser_visible else "in the background"
        return f"Gemini website, {window}. Works on a free account."
    model = settings.model or "no image model chosen"
    return f"{settings.provider.label} API, {model}"


def sheet_layout_text(count: int) -> str:
    try:
        columns, rows = sheet_layout(count)
    except Exception:  # outside the sheet range
        return f"A sheet holds {MIN_SHEET_FRAMES} to {MAX_SHEET_FRAMES} poses."
    return f"Drawn as {columns} × {rows} on one image."


def phase_for(message: str) -> str | None:
    """Which step a pipeline log line belongs to."""
    if message.startswith(("Asking for the sprite sheet", "Reusing the sprite sheet", "Using the sheet")):
        return "sheet"
    if "drawing a new sheet" in message or "Asking for a new sheet" in message:
        return "sheet"
    if message.startswith(("Cutting the sheet", "Going back to sheet")):
        return "cut"
    if message.startswith("Cut ") and "from the sheet" in message:
        return "frames"
    if message.startswith(("Asking for", "Reusing the video", "Using the video")):
        return "video"
    if message.startswith("Reading the video"):
        return "cycle"
    if message.startswith(("Found a repeating", "No clean repeat", "The cycle only has")):
        return "frames"
    if message.startswith("Processing and checking"):
        return "check"
    return None


# -------------------------------------------------------------------- run


class ClipJob:
    """One running clip. Lives at module level so it survives screen changes."""

    def __init__(self, project: Project, recipe: ClipRecipe) -> None:
        self.project_key = _project_key(project)
        self.recipe = recipe
        if recipe.sheet is not None:
            self.total = recipe.sheet.frame_count
        else:
            self.total = recipe.video.frame_count if recipe.video else len(recipe.frames)
        self.phases = SHEET_PHASES if recipe.sheet is not None else PHASES
        self.status = "Starting…"
        self.phase = self.phases[0][0]
        self.frames: dict[int, Path] = {}
        self.running = True
        self.result: pipeline_service.PipelineResult | None = None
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
                logger.exception("New clip listener failed")


_JOB: ClipJob | None = None


# ------------------------------------------------------------- reel widget


def cut_reel(cut: VideoCut, *, width: int = REEL_WIDTH) -> ft.Control:
    """The whole video as a strip: the cycle is highlighted, each cut frame marked."""
    total = max(cut.total, (max(cut.indices) + 1) if cut.indices else 1)
    scale = width / total
    layers: list[ft.Control] = [
        ft.Container(left=0, top=10, width=width, height=26, bgcolor=COLORS.surface_alt, border_radius=6)
    ]
    if cut.cycle_start is not None and cut.cycle_period:
        layers.append(
            ft.Container(
                left=cut.cycle_start * scale,
                top=10,
                width=max(4.0, cut.cycle_period * scale),
                height=26,
                bgcolor=COLORS.accent_soft,
                border=ft.Border.all(1, COLORS.accent),
                border_radius=6,
            )
        )
    for number, index in enumerate(cut.indices, start=1):
        x = (index + 0.5) * scale
        layers.append(ft.Container(left=x - 1, top=6, width=2, height=34, bgcolor=COLORS.playhead, border_radius=1))
        layers.append(
            ft.Container(
                left=x - 10,
                top=42,
                width=20,
                content=ft.Text(str(number), size=10, color=COLORS.text_muted, text_align=ft.TextAlign.CENTER),
            )
        )
    seconds = total / cut.fps if cut.fps else 0
    return ft.Column(
        spacing=4,
        tight=True,
        controls=[
            ft.Stack(controls=layers, width=width, height=58),
            ft.Row(
                width=width,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text("0 s", size=10, color=COLORS.text_dim),
                    ft.Text(f"{seconds:.1f} s, {total} video frames", size=10, color=COLORS.text_dim),
                ],
            ),
        ],
    )


# ------------------------------------------------------------------- view


class NewClipView:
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
        self.generate_button = primary_button("Make clip", icon=ft.Icons.MOVIE_FILTER_OUTLINED, on_click=self._on_generate)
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
                message="New clips are made inside a project, for one of its characters.",
                actions=[primary_button("Go to the dashboard", on_click=partial(self.app.navigate, "dashboard"))],
            )
        if not project.characters:
            return empty_state(
                icon=ft.Icons.GROUPS_OUTLINED,
                title="Add a character first",
                message="Create a character and give it a reference image, drawn by you or designed "
                "with AI. Every clip's video starts from that picture.",
                actions=[primary_button("Go to Characters", on_click=partial(self.app.navigate, "characters"))],
            )
        header = page_header(
            "New clip",
            "Describe the movement. Komaya makes a video of it or draws it as a sprite sheet, then cuts the frames.",
            actions=[self.save_button, self.stop_button, self.generate_button],
        )
        main = ft.Column(
            expand=True,
            spacing=14,
            controls=[
                self.error_text,
                self._build_movement_card(draft),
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

    def _character(self) -> Character | None:
        if self.project is None or self.draft is None:
            return None
        return next((c for c in self.project.characters if c.id == self.draft.character_id), None)

    def _card(self, *controls: ft.Control, spacing: int = 14) -> ft.Container:
        return ft.Container(
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=18,
            content=ft.Column(controls=list(controls), spacing=spacing, tight=True),
        )

    def _build_movement_card(self, draft: ClipDraft) -> ft.Control:
        self.start_tile = ft.Container()
        self._fill_start_tile()
        self.start_label = ft.Text(
            "Drawn from" if draft.source in SHEET_SOURCES else "Starts from", size=11, color=COLORS.text_dim
        )
        self.motion_field = styled_text_field(
            label="What does the character do?",
            value=draft.motion,
            hint_text="Running at full speed, knees driving up, arms pumping",
            multiline=True,
            min_lines=3,
            max_lines=6,
            on_change=self._on_motion,
            expand=True,
        )
        presets = ft.Row(
            spacing=6,
            controls=[
                ft.Text("Quick start", size=12, color=COLORS.text_dim),
                *[
                    compact_text_button(label, on_click=partial(self._on_preset, label, motion, loops))
                    for label, motion, loops in PRESETS
                ],
            ],
        )
        self.source_control = segmented_control(
            options=SOURCE_CHOICES, selected=draft.source, on_change=self._on_source
        )
        self.frame_count_field = styled_text_field(
            label="Poses in the sheet" if draft.source in SHEET_SOURCES else "Frames to cut",
            value=str(draft.frame_count),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_number,
        )
        self.frame_count_field.width = 150
        self.layout_text = ft.Text(
            sheet_layout_text(draft.frame_count),
            size=11,
            color=COLORS.text_dim,
            visible=draft.source == "sheet",
        )
        self.duration_control = segmented_control(
            options=DURATION_CHOICES, selected=str(draft.duration), on_change=self._on_duration
        )
        self.duration_group = ft.Column(
            spacing=6,
            tight=True,
            controls=[ft.Text("Video length", size=12, color=COLORS.text_muted), self.duration_control],
            visible=draft.source == "generate",
        )
        self.file_row = ft.Row(spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self._fill_file_row()
        return self._card(
            ft.Row(
                controls=[
                    ft.Column(
                        spacing=6,
                        tight=True,
                        controls=[self.start_tile, self.start_label],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Column(controls=[self.motion_field, presets], spacing=10, expand=True),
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
                        controls=[ft.Text("Where the frames come from", size=12, color=COLORS.text_muted), self.source_control],
                    ),
                    self.duration_group,
                    ft.Column(spacing=4, tight=True, controls=[self.frame_count_field, self.layout_text]),
                ],
                spacing=24,
                vertical_alignment=ft.CrossAxisAlignment.END,
            ),
            self.file_row,
        )

    def _fill_start_tile(self) -> None:
        character = self._character()
        refs = list(character.reference_images) if character else []
        if refs:
            self.start_tile.content = self._thumb_tile(refs[0], START_THUMB)
            return
        self.start_tile.content = stage(
            ft.Column(
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.PERSON_OUTLINE, size=30, color=COLORS.text_dim),
                    compact_text_button("Design with AI", on_click=partial(self.app.navigate, "characters")),
                ],
            ),
            width=START_THUMB,
            height=START_THUMB,
            radius=10,
        )

    def _fill_file_row(self) -> None:
        assert self.draft is not None
        if self.draft.source == "sheet_file":
            self.file_row.visible = True
            name = Path(self.draft.sheet_file).name if self.draft.sheet_file else "No sheet chosen yet"
            self.file_row.controls = [
                ft.Icon(ft.Icons.GRID_VIEW_OUTLINED, size=16, color=COLORS.text_muted),
                ft.Text(name, size=13, color=COLORS.text if self.draft.sheet_file else COLORS.text_dim),
                secondary_button("Choose sheet", icon=ft.Icons.FOLDER_OPEN_OUTLINED, on_click=self._on_choose_sheet),
                ft.Text(
                    "Any sheet with the poses apart on a plain or transparent background, read left "
                    "to right, top to bottom. Set the pose count to match.",
                    size=11,
                    color=COLORS.text_dim,
                    expand=True,
                ),
            ]
            return
        if self.draft.source != "file":
            self.file_row.visible = False
            return
        self.file_row.visible = True
        name = Path(self.draft.video_file).name if self.draft.video_file else "No video chosen yet"
        self.file_row.controls = [
            ft.Icon(ft.Icons.MOVIE_OUTLINED, size=16, color=COLORS.text_muted),
            ft.Text(name, size=13, color=COLORS.text if self.draft.video_file else COLORS.text_dim),
            secondary_button("Choose video", icon=ft.Icons.FOLDER_OPEN_OUTLINED, on_click=self._on_choose_video),
            ft.Text(
                "Any clip of the character on a plain background works, such as one from another video tool.",
                size=11,
                color=COLORS.text_dim,
                expand=True,
            ),
        ]

    def _build_inspector(self, project: Project, draft: ClipDraft) -> ft.Control:
        self.character_dropdown = styled_dropdown(
            label="Character",
            value=draft.character_id,
            options=[ft.DropdownOption(key=c.id, text=c.name) for c in project.characters],
            on_select=self._on_character,
            expand=True,
        )
        self.name_field = styled_text_field(
            label="Clip name", value=draft.name, hint_text="Run", on_change=self._on_name
        )
        self.fps_field = styled_text_field(
            label="Frames per second",
            value=str(draft.fps),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_number,
            expand=True,
        )
        self.loop_control = segmented_control(
            options=(("loop", "Loop"), ("once", "Play once")),
            selected="loop" if draft.loop else "once",
            on_change=self._on_loop,
        )
        self.width_field = styled_text_field(
            label="Width",
            value=str(draft.width),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_number,
            expand=True,
        )
        self.height_field = styled_text_field(
            label="Height",
            value=str(draft.height),
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_number,
            expand=True,
        )
        self.style_field = styled_text_field(
            label="Style",
            value=draft.style,
            hint_text="Hand-drawn 2D game animation, crisp outlines.",
            multiline=True,
            min_lines=2,
            max_lines=5,
            on_change=self._on_style,
        )
        self.screen_control = segmented_control(
            options=SCREEN_CHOICES, selected=draft.screen, on_change=self._on_screen
        )
        self.references_row = ft.Row(spacing=6)
        self._fill_references()
        settings = self.app.settings_store.settings.generation
        saved = recipe_service.list_recipes(project)
        saved_controls: list[ft.Control] = [
            compact_text_button(
                f"{item.recipe.character}: {item.recipe.animation}",
                on_click=partial(self._on_load_recipe, item.path),
            )
            for item in saved[:8]
        ] or [ft.Text("None yet. Making a clip saves it here.", size=12, color=COLORS.text_dim)]
        return inspector(
            section(
                "Clip",
                self.character_dropdown,
                self.name_field,
                ft.Row(controls=[self.fps_field], spacing=8),
                self.loop_control,
                note="Loop finds one cycle that repeats. Play once spreads the frames over the whole movement.",
            ),
            section(
                "Frame size",
                ft.Row(controls=[self.width_field, self.height_field], spacing=8),
                note="In pixels. Frames are scaled to fit, standing on the bottom edge.",
            ),
            section(
                "Character look",
                self.references_row,
                note="The first image is where the video starts; a sheet is drawn from all of them. "
                "Change them on the Characters screen.",
            ),
            section("Style", self.style_field),
            section(
                "Background",
                self.screen_control,
                note="The flat color the video or sheet is made on, then removed. "
                "Auto picks the one that clashes least with the character.",
            ),
            section(
                "Made with",
                ft.Text(f"Videos: {route_description(settings)}", size=12, color=COLORS.text_muted),
                ft.Text(f"Sheets: {image_route_description(settings)}", size=12, color=COLORS.text_muted),
                ft.Row(
                    controls=[
                        compact_text_button(
                            "Change in Settings", on_click=partial(self.app.navigate, "settings")
                        )
                    ]
                ),
            ),
            section("Saved clips", *saved_controls),
        )

    def _fill_references(self) -> None:
        character = self._character()
        refs = list(character.reference_images) if character else []
        if not refs:
            self.references_row.controls = [
                ft.Text(
                    "No reference image yet. Add one or design one with AI on the Characters screen.",
                    size=12,
                    color=COLORS.warning,
                )
            ]
            return
        self.references_row.controls = [self._thumb_tile(ref, REF_THUMB) for ref in refs[:6]]

    def _thumb_tile(self, relative: str, size: int) -> ft.Control:
        data = self._thumb(relative, size)
        content: ft.Control = (
            ft.Image(src=data, width=size - 6, height=size - 6, fit=ft.BoxFit.CONTAIN)
            if data
            else ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, color=COLORS.text_dim)
        )
        return stage(content, width=size, height=size, radius=8, padding=3)

    def _thumb(self, relative: str, size: int) -> bytes | None:
        assert self.project is not None
        path = Path(relative)
        if not path.is_absolute():
            path = Path(self.project.directory) / relative
        try:
            stamp = path.stat().st_mtime_ns  # re-cut frames keep their name
        except OSError:
            return None
        key = f"{path}@{size}@{stamp}"
        if key not in self._thumbs:
            self._thumbs[key] = display_thumbnail(path, size)
        return self._thumbs[key]

    def _key(self) -> str:
        return _project_key(self.project) if self.project is not None else ""

    # ------------------------------------------------------------- editing

    def _busy(self) -> bool:
        return _JOB is not None and _JOB.running

    def _on_character(self, event: ft.Event[ft.Dropdown]) -> None:
        assert self.draft is not None
        self.draft.character_id = event.control.value
        self._fill_references()
        self._fill_start_tile()
        self.app.page.update()

    def _on_name(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.name = event.control.value or ""

    def _on_style(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.style = event.control.value or ""

    def _on_motion(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.motion = event.control.value or ""

    def _on_preset(self, label: str, motion: str, loops: bool, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.motion = motion
        self.draft.loop = loops
        self.motion_field.value = motion
        self.loop_control.selected = ["loop" if loops else "once"]
        if not self.draft.name.strip():
            self.draft.name = label
            self.name_field.value = label
        self.app.page.update()

    def _on_number(self, _event: object = None) -> None:
        assert self.draft is not None
        for attr, control, low, high in (
            ("fps", self.fps_field, 1, 120),
            ("width", self.width_field, 8, 4096),
            ("height", self.height_field, 8, 4096),
            ("frame_count", self.frame_count_field, 2, MAX_SHEET_FRAMES if self.draft.source in SHEET_SOURCES else 64),
        ):
            try:
                value = int((control.value or "").strip())
                if not low <= value <= high:
                    raise ValueError
                setattr(self.draft, attr, value)
                control.error = None
            except ValueError:
                control.error = f"{low} to {high}"
        self.layout_text.value = sheet_layout_text(self.draft.frame_count)
        self.app.page.update()

    def _on_loop(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.loop = segmented_value(self.loop_control, "loop") == "loop"

    def _on_screen(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.screen = segmented_value(self.screen_control, "auto") or "auto"

    def _on_duration(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.duration = int(segmented_value(self.duration_control, "8") or 8)

    def _on_source(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.source = segmented_value(self.source_control, "generate") or "generate"
        self.duration_group.visible = self.draft.source == "generate"
        sheet = self.draft.source in SHEET_SOURCES
        self.frame_count_field.label = "Poses in the sheet" if sheet else "Frames to cut"
        self.start_label.value = "Drawn from" if sheet else "Starts from"
        self.layout_text.visible = self.draft.source == "sheet"
        self._fill_file_row()
        self._on_number()

    async def _on_choose_video(self, _event: object = None) -> None:
        character = self._character()
        if character is None or self.project is None or self.draft is None:
            return
        files = await self.app.pick_files(
            dialog_title="Choose a video of the character",
            allowed_extensions=list(VIDEO_EXTENSIONS),
        )
        if not files:
            return
        paths = [Path(f.path) for f in files if f.path]
        if not paths:
            set_form_error(self.error_text, "That video has no file path. Choose it in the desktop app.")
            self.app.page.update()
            return
        try:
            relative = await asyncio.to_thread(recipe_service.import_video, self.project, character.id, paths[0])
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        if self._disposed:
            return
        self.draft.video_file = relative
        set_form_error(self.error_text, None)
        self._fill_file_row()
        self.app.page.update()

    async def _on_choose_sheet(self, _event: object = None) -> None:
        character = self._character()
        if character is None or self.project is None or self.draft is None:
            return
        files = await self.app.pick_files(
            dialog_title="Choose a sprite sheet of the character",
            allowed_extensions=[ext.lstrip(".") for ext in SHEET_IMAGE_TYPES],
        )
        if not files:
            return
        paths = [Path(f.path) for f in files if f.path]
        if not paths:
            set_form_error(self.error_text, "That sheet has no file path. Choose it in the desktop app.")
            self.app.page.update()
            return
        try:
            relative = await asyncio.to_thread(recipe_service.import_sheet, self.project, character.id, paths[0])
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        if self._disposed:
            return
        self.draft.sheet_file = relative
        set_form_error(self.error_text, None)
        self._fill_file_row()
        self.app.page.update()

    def _on_load_recipe(self, path: Path, _event: object = None) -> None:
        if self.project is None or self._busy():
            return
        match = next((r for r in recipe_service.list_recipes(self.project) if r.path == path), None)
        if match is None:
            set_form_error(self.error_text, "That saved clip could not be read.")
            self.app.page.update()
            return
        _DRAFTS[self._key()] = recipe_to_draft(self.project, match.recipe)
        self.app.refresh()

    def _recipe_or_error(self) -> ClipRecipe | None:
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
            recipe_service.save_recipe(self.project, recipe)
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        self.app.show_snack(f"Saved {recipe.animation}", kind="success")

    # ----------------------------------------------------------------- run

    def _on_generate(self, _event: object = None) -> None:
        global _JOB
        if self._busy() or self.project is None:
            return
        recipe = self._recipe_or_error()
        if recipe is None:
            return
        settings = self.app.settings_store.settings.generation
        generator = video_generator = None
        try:
            recipe_service.save_recipe(self.project, recipe)
            if recipe.sheet is not None and not recipe.sheet.file:
                generator = make_generator(settings, self.app.settings_store.data_dir)
            if recipe.video is not None and not recipe.video.file:
                video_generator = make_video_generator(settings, self.app.settings_store.data_dir)
        except (ProjectError, GenerationError) as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        job = ClipJob(self.project, recipe)
        _JOB = job
        job.listen(self._job_listener)
        self._sync_from_job()
        self.app.page.update()
        self.app.page.run_task(
            _run_job, self.app, self.project, job, generator, video_generator, settings.max_attempts
        )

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

    def _phase_pills(self, job: ClipJob) -> list[ft.Control]:
        order = [key for key, _ in job.phases]
        current = order.index(job.phase) if job.phase in order else 0
        pills: list[ft.Control] = []
        for position, (key, label) in enumerate(job.phases):
            done = position < current or (not job.running and job.error is None and job.result is not None)
            active = position == current and job.running
            color = COLORS.success if done else COLORS.accent if active else COLORS.text_dim
            icon = ft.Icons.CHECK_CIRCLE if done else ft.Icons.RADIO_BUTTON_CHECKED if active else ft.Icons.RADIO_BUTTON_UNCHECKED
            pills.append(
                ft.Row(
                    spacing=4,
                    tight=True,
                    controls=[ft.Icon(icon, size=14, color=color), ft.Text(label, size=12, color=color)],
                )
            )
            if position < len(job.phases) - 1:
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
            self.progress.value = None if job.phase in WAITING_PHASES else min(1.0, len(job.frames) / max(1, job.total))
        self.result_card.visible = False
        if job is not None and not job.running:
            self.result_card.content = self._result_card(job)
            self.result_card.visible = True

    def _result_card(self, job: ClipJob) -> ft.Control:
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
        if result.errors:
            message = (
                f"{result.errors} problem{'s' if result.errors != 1 else ''} still need a look, "
                f"plus {result.warnings} to review."
            )
            color = COLORS.warning
        else:
            message = f"{len(result.frames)} frames ready with no errors" + (
                f" and {result.warnings} to review." if result.warnings else "."
            )
            color = COLORS.success
        controls: list[ft.Control] = [
            ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE if not result.errors else ft.Icons.ERROR_OUTLINE, color=color, size=18),
                    ft.Text(message, size=13, color=COLORS.text, expand=True),
                    primary_button("Open in Studio", icon=ft.Icons.MOVIE_OUTLINED, on_click=partial(self._open, result, "animation_studio")),
                    secondary_button("Review in Quality Control", icon=ft.Icons.FACT_CHECK_OUTLINED, on_click=partial(self._open, result, "quality_control")),
                ],
            )
        ]
        if result.sheet is not None:
            controls += self._sheet_section(result.sheet)
        cut = result.video
        if cut is not None:
            controls += [
                ft.Divider(height=1, color=COLORS.border),
                ft.Text(cut.describe(), size=13, color=COLORS.text_muted),
                cut_reel(cut),
                ft.Row(
                    spacing=8,
                    controls=[
                        secondary_button("Play the video", icon=ft.Icons.PLAY_CIRCLE_OUTLINE, on_click=partial(self._open_file, cut.path)),
                        ghost_button("Show in folder", icon=ft.Icons.FOLDER_OUTLINED, on_click=partial(self._open_file, cut.path.parent)),
                    ],
                ),
            ]
        tiles = [
            ft.Column(
                spacing=4,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    self._thumb_tile(str(path), THUMB),
                    ft.Text(
                        f"{number}" + (f"  ·  {cut.indices[number - 1] / cut.fps:.2f} s" if cut and number - 1 < len(cut.indices) else ""),
                        size=10,
                        color=COLORS.text_dim,
                    ),
                ],
            )
            for number, path in enumerate(result.frames, start=1)
        ]
        controls.append(ft.Row(controls=tiles, spacing=8, scroll=ft.ScrollMode.AUTO))
        return self._card(*controls, spacing=12)

    def _sheet_section(self, sheet: SheetInfo) -> list[ft.Control]:
        """The sheet with every cut boxed and numbered, plus ways to open it."""
        picture: ft.Control
        data = marked_preview(sheet.marked or sheet.path, REEL_WIDTH)
        if data is not None:
            picture = stage(
                ft.Image(src=data, fit=ft.BoxFit.CONTAIN, width=REEL_WIDTH),
                width=REEL_WIDTH + 12,
                radius=10,
                padding=6,
            )
        else:
            picture = ft.Text("The marked sheet could not be shown.", size=12, color=COLORS.text_dim)
        return [
            ft.Divider(height=1, color=COLORS.border),
            ft.Text(sheet.describe(), size=13, color=COLORS.text_muted),
            picture,
            ft.Row(
                spacing=8,
                controls=[
                    secondary_button("Open the sheet", icon=ft.Icons.IMAGE_OUTLINED, on_click=partial(self._open_file, sheet.path)),
                    ghost_button("Show in folder", icon=ft.Icons.FOLDER_OUTLINED, on_click=partial(self._open_file, sheet.path.parent)),
                ],
            ),
        ]

    def _open_file(self, path: Path, _event: object = None) -> None:
        try:
            open_path(path)
        except OSError as exc:
            self.app.show_snack(f"Could not open {path.name}: {exc}", kind="error")

    def _open(self, result: pipeline_service.PipelineResult, section_id: str, _event: object = None) -> None:
        self.app.select_animation(result.character_id, result.animation_id)
        self.app.navigate(section_id)

    def dispose(self) -> None:
        self._disposed = True
        if _JOB is not None:
            _JOB.unlisten(self._job_listener)


async def _run_job(
    app: "FactoryApp", project: Project, job: ClipJob, generator, video_generator, attempts: int
) -> None:
    def log(message: str) -> None:
        job.status = message
        phase = phase_for(message)
        if phase is not None:
            job.phase = phase
        job.notify()

    def on_frame(index: int, path: Path) -> None:
        job.frames[index] = path
        job.notify()

    try:
        job.result = await asyncio.to_thread(
            pipeline_service.run_pipeline,
            app.manager,
            project,
            job.recipe,
            Path(project.directory),
            generator,
            video_generator=video_generator,
            attempts=attempts,
            export=False,
            log=log,
            on_frame=on_frame,
            cancel_event=job.cancel_event,
        )
    except PipelineCancelled as exc:
        job.cancelled = True
        job.error = str(exc)
    except (GenerationError, ProjectError, ProcessingError, ValueError) as exc:
        job.error = str(exc)
    except Exception as exc:  # unexpected boundary; keep the app alive
        logger.exception("New clip run failed")
        job.error = f"Unexpected error: {exc}"
    job.running = False
    job.notify()
    if app.current_project is project:
        try:
            app.manager.save_project(project)
        except ProjectError:
            logger.exception("Could not save the project after a clip run")
    if job.result is not None and job.error is None:
        app.show_snack(f"{job.recipe.animation} is ready to review", kind="success")


__all__ = [
    "NewClipView",
    "cut_reel",
    "draft_to_recipe",
    "image_route_description",
    "phase_for",
    "recipe_to_draft",
    "sheet_layout_text",
]
