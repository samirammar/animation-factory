"""New clip: describe each pose, then Komaya draws, cleans up and checks the frames.

The screen edits a draft (kept per project while the app runs), saves it as a
recipe inside the project, and runs :func:`pipeline_service.run_pipeline` in a
worker thread. A run belongs to the app, not the screen: switching screens
keeps it going, and only Stop ends it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
from PIL import Image
from pydantic import ValidationError

from ...core import pipeline_service, recipe_service
from ...core.generation_service import GenerationError, make_generator
from ...core.models import (
    Character,
    GenerationRoute,
    GenerationSettings,
    Project,
)
from ...core.pipeline_service import ClipRecipe, FrameRecipe, PipelineCancelled
from ...core.project_manager import ProjectError
from ...processing.background import SCREEN_COLORS, remove_screen_color, sample_border_color
from ...processing.errors import ProcessingError
from ...processing.image_loader import FILE_PICKER_IMAGE_EXTENSIONS
from ...ui.components.primitives import (
    compact_text_button,
    empty_state,
    form_error_text,
    ghost_button,
    icon_button,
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

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

THUMB = 112
REF_THUMB = 64
SCREEN_CHOICES = (("auto", "Auto"), ("#00FF00", "Green"), ("#FF00FF", "Magenta"), ("#0000FF", "Blue"))


# ------------------------------------------------------------------ draft


@dataclass
class FrameDraft:
    prompt: str = ""
    pose: str | None = None  # project-relative path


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
    frames: list[FrameDraft] = field(default_factory=lambda: [FrameDraft()])


_DRAFTS: dict[str, ClipDraft] = {}


def _project_key(project: Project) -> str:
    return str(project.directory)


def draft_for(project: Project) -> ClipDraft:
    key = _project_key(project)
    if key not in _DRAFTS:
        _DRAFTS[key] = ClipDraft(width=project.frame_width, height=project.frame_height)
    draft = _DRAFTS[key]
    if draft.character_id is None or not any(c.id == draft.character_id for c in project.characters):
        draft.character_id = project.characters[0].id if project.characters else None
    return draft


def draft_to_recipe(project: Project, draft: ClipDraft) -> ClipRecipe:
    """Build a recipe (paths relative to the project) or raise ``ValueError``."""
    character = next((c for c in project.characters if c.id == draft.character_id), None)
    if character is None:
        raise ValueError("Choose a character.")
    if not draft.name.strip():
        raise ValueError("Give the clip a name, such as Run start.")
    frames = [f for f in draft.frames if f.prompt.strip() or f.pose]
    if not frames:
        raise ValueError("Describe at least one frame.")
    for number, frame in enumerate(frames, start=1):
        if not frame.prompt.strip():
            raise ValueError(f"Frame {number} needs a description of the pose.")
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
            frames=[FrameRecipe(prompt=f.prompt.strip(), pose=f.pose) for f in frames],
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise ValueError(f"{where}: {first['msg'].removeprefix('Value error, ')}") from exc


def recipe_to_draft(project: Project, recipe: ClipRecipe) -> ClipDraft:
    character = next((c for c in project.characters if c.name == recipe.character), None)
    return ClipDraft(
        character_id=character.id if character else None,
        name=recipe.animation,
        fps=recipe.fps,
        loop=recipe.loop,
        width=recipe.frame_width or project.frame_width,
        height=recipe.frame_height or project.frame_height,
        style=recipe.style_prompt,
        screen=recipe.screen_color,
        frames=[FrameDraft(prompt=f.prompt, pose=f.pose) for f in recipe.frames] or [FrameDraft()],
    )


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
    if settings.route is GenerationRoute.BROWSER:
        window = "in a visible Chrome window" if settings.browser_visible else "in the background"
        return f"Gemini website, {window}"
    model = settings.model or "no model chosen"
    return f"{settings.provider.label} API, {model}"


# -------------------------------------------------------------------- run


class ClipJob:
    """One running clip. Lives at module level so it survives screen changes."""

    def __init__(self, project: Project, recipe: ClipRecipe) -> None:
        self.project_key = _project_key(project)
        self.recipe = recipe
        self.total = len(recipe.frames)
        self.status = "Starting…"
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


# ------------------------------------------------------------------- view


class NewClipView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        self.draft = draft_for(self.project) if self.project is not None else None
        self._disposed = False
        self._thumbs: dict[str, bytes | None] = {}
        self.error_text = form_error_text()
        self.frames_column = ft.Column(spacing=12, tight=True)
        self.status_text = ft.Text("", size=13, color=COLORS.text_muted)
        self.progress = ft.ProgressBar(value=0, color=COLORS.accent, bgcolor=COLORS.surface_alt, height=4)
        self.progress_row = ft.Column(
            controls=[self.status_text, self.progress], spacing=8, tight=True, visible=False
        )
        self.result_row = ft.Row(spacing=8, visible=False, wrap=True)
        self.generate_button = primary_button(
            "Generate frames", icon=ft.Icons.AUTO_AWESOME, on_click=self._on_generate
        )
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
                message="Create a character and add a few reference images of it. "
                "They are sent with every frame so the art stays on model.",
                actions=[primary_button("Go to Characters", on_click=partial(self.app.navigate, "characters"))],
            )
        header = page_header(
            "New clip",
            "Describe each pose. Komaya draws the frames, cleans them up and checks them.",
            actions=[self.save_button, self.stop_button, self.generate_button],
        )
        self._rebuild_frames()
        main = ft.Column(
            expand=True,
            spacing=14,
            controls=[
                self.progress_row,
                self.result_row,
                self.error_text,
                self.frames_column,
                ft.Row(
                    controls=[
                        secondary_button("Add frame", icon=ft.Icons.ADD, on_click=self._on_add_frame),
                    ]
                ),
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

    def _build_inspector(self, project: Project, draft: ClipDraft) -> ft.Control:
        self.character_dropdown = styled_dropdown(
            label="Character",
            value=draft.character_id,
            options=[ft.DropdownOption(key=c.id, text=c.name) for c in project.characters],
            on_select=self._on_character,
            expand=True,
        )
        self.name_field = styled_text_field(
            label="Clip name", value=draft.name, hint_text="Run start", on_change=self._on_name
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
            label="Style for every frame",
            value=draft.style,
            hint_text="Hand-drawn 2D game sprite, side view facing right, full body. "
            "Keep the design identical to the reference images.",
            multiline=True,
            min_lines=3,
            max_lines=6,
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
        ] or [ft.Text("None yet. Generating saves the clip here.", size=12, color=COLORS.text_dim)]
        return inspector(
            section(
                "Clip",
                self.character_dropdown,
                self.name_field,
                ft.Row(controls=[self.fps_field], spacing=8),
                self.loop_control,
            ),
            section(
                "Frame size",
                ft.Row(controls=[self.width_field, self.height_field], spacing=8),
                note="In pixels. Frames are scaled to fit, standing on the bottom edge.",
            ),
            section(
                "Character look",
                self.references_row,
                note="Sent with every frame. Add or remove them on the Characters screen.",
            ),
            section("Style", self.style_field),
            section(
                "Background",
                self.screen_control,
                note="The flat color the art is drawn on, then removed. "
                "Auto picks the one that clashes least with the character.",
            ),
            section(
                "Generation",
                ft.Text(route_description(settings), size=12, color=COLORS.text_muted),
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
                    "No reference images yet. Without them the character may change from frame to frame.",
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

    def _thumb(self, relative: str, size: int, *, fresh: bool = False) -> bytes | None:
        assert self.project is not None
        path = Path(relative)
        if not path.is_absolute():
            path = Path(self.project.directory) / relative
        try:
            stamp = path.stat().st_mtime_ns  # regenerated frames keep their name
        except OSError:
            return None
        key = f"{path}@{size}@{stamp}"
        if fresh or key not in self._thumbs:
            self._thumbs[key] = display_thumbnail(path, size)
        return self._thumbs[key]

    def _rebuild_frames(self) -> None:
        assert self.draft is not None
        total = len(self.draft.frames)
        self.frames_column.controls = [
            self._frame_row(index, frame, total) for index, frame in enumerate(self.draft.frames)
        ]

    def _frame_image(self, index: int, frame: FrameDraft) -> ft.Control:
        job = _JOB if _JOB is not None and _JOB.project_key == self._key() else None
        generated = job.frames.get(index) if job is not None else None
        if generated is not None:
            return self._thumb_tile(str(generated), THUMB)
        if frame.pose:
            return self._thumb_tile(frame.pose, THUMB)
        return stage(
            ft.Icon(ft.Icons.ACCESSIBILITY_NEW, size=30, color=COLORS.text_dim),
            width=THUMB,
            height=THUMB,
            radius=8,
        )

    def _frame_row(self, index: int, frame: FrameDraft, total: int) -> ft.Control:
        prompt = styled_text_field(
            label=f"Frame {index + 1}",
            value=frame.prompt,
            hint_text="Describe the pose: weight, legs, arms, what the hands hold.",
            multiline=True,
            min_lines=2,
            max_lines=5,
            on_change=partial(self._on_prompt, index),
            expand=True,
        )
        if frame.pose:
            pose_controls: list[ft.Control] = [
                ft.Icon(ft.Icons.GESTURE, size=15, color=COLORS.text_muted),
                ft.Text(Path(frame.pose).name, size=12, color=COLORS.text_muted, expand=True,
                        max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                compact_text_button("Remove pose guide", on_click=partial(self._on_remove_pose, index)),
            ]
        else:
            pose_controls = [
                compact_text_button(
                    "Add pose guide", on_click=partial(self._on_add_pose, index)
                ),
                ft.Text("A stick figure helps the pose come out right.", size=11, color=COLORS.text_dim),
            ]
        tools = ft.Column(
            controls=[
                icon_button(ft.Icons.ARROW_UPWARD, tooltip="Move up",
                            on_click=partial(self._on_move, index, -1), disabled=index == 0),
                icon_button(ft.Icons.ARROW_DOWNWARD, tooltip="Move down",
                            on_click=partial(self._on_move, index, 1), disabled=index == total - 1),
                icon_button(ft.Icons.DELETE_OUTLINE, tooltip="Remove frame",
                            on_click=partial(self._on_remove_frame, index), disabled=total == 1),
            ],
            spacing=0,
            tight=True,
        )
        return ft.Container(
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=14,
            content=ft.Row(
                controls=[
                    self._frame_image(index, frame),
                    ft.Column(
                        controls=[prompt, ft.Row(controls=pose_controls, spacing=8,
                                                 vertical_alignment=ft.CrossAxisAlignment.CENTER)],
                        spacing=8,
                        expand=True,
                    ),
                    tools,
                ],
                spacing=14,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        )

    def _key(self) -> str:
        return _project_key(self.project) if self.project is not None else ""

    # ------------------------------------------------------------- editing

    def _busy(self) -> bool:
        return _JOB is not None and _JOB.running

    def _on_character(self, event: ft.Event[ft.Dropdown]) -> None:
        assert self.draft is not None
        self.draft.character_id = event.control.value
        self._fill_references()
        self.app.page.update()

    def _on_name(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.name = event.control.value or ""

    def _on_style(self, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        self.draft.style = event.control.value or ""

    def _on_prompt(self, index: int, event: ft.Event[ft.TextField]) -> None:
        assert self.draft is not None
        if index < len(self.draft.frames):
            self.draft.frames[index].prompt = event.control.value or ""

    def _on_number(self, _event: object = None) -> None:
        assert self.draft is not None
        for attr, control in (("fps", self.fps_field), ("width", self.width_field), ("height", self.height_field)):
            try:
                setattr(self.draft, attr, int((control.value or "").strip()))
                control.error = None
            except ValueError:
                control.error = "Whole number"
        self.app.page.update()

    def _on_loop(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.loop = segmented_value(self.loop_control, "loop") == "loop"

    def _on_screen(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.screen = segmented_value(self.screen_control, "auto") or "auto"

    def _on_add_frame(self, _event: object = None) -> None:
        assert self.draft is not None
        self.draft.frames.append(FrameDraft())
        self._rebuild_frames()
        self.app.page.update()

    def _on_remove_frame(self, index: int, _event: object = None) -> None:
        assert self.draft is not None
        if len(self.draft.frames) > 1:
            del self.draft.frames[index]
            self._rebuild_frames()
            self.app.page.update()

    def _on_move(self, index: int, step: int, _event: object = None) -> None:
        assert self.draft is not None
        target = index + step
        if 0 <= target < len(self.draft.frames):
            frames = self.draft.frames
            frames[index], frames[target] = frames[target], frames[index]
            self._rebuild_frames()
            self.app.page.update()

    async def _on_add_pose(self, index: int, _event: object = None) -> None:
        character = self._character()
        if character is None or self.project is None or self.draft is None:
            return
        files = await self.app.pick_files(
            dialog_title="Choose a pose guide",
            allowed_extensions=list(FILE_PICKER_IMAGE_EXTENSIONS),
        )
        paths = [Path(f.path) for f in files if f.path]
        if not paths:
            return
        try:
            relative = await asyncio.to_thread(
                recipe_service.import_pose_guide, self.project, character.id, paths[0]
            )
        except ProjectError as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        if self._disposed or index >= len(self.draft.frames):
            return
        self.draft.frames[index].pose = relative
        self._rebuild_frames()
        self.app.page.update()

    def _on_remove_pose(self, index: int, _event: object = None) -> None:
        assert self.draft is not None
        if index < len(self.draft.frames):
            self.draft.frames[index].pose = None
            self._rebuild_frames()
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
        try:
            recipe_service.save_recipe(self.project, recipe)
            generator = make_generator(settings, self.app.settings_store.data_dir)
        except (ProjectError, GenerationError) as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        job = ClipJob(self.project, recipe)
        _JOB = job
        job.listen(self._job_listener)
        self._rebuild_frames()
        self._sync_from_job()
        self.app.page.update()
        self.app.page.run_task(
            _run_job, self.app, self.project, job, generator, settings.max_attempts
        )

    def _on_stop(self, _event: object = None) -> None:
        if _JOB is not None and _JOB.running:
            _JOB.cancel_event.set()
            _JOB.status = "Stopping after the current frame…"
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
        self._rebuild_frames()
        self._sync_from_job()
        self.app.page.update()

    def _sync_from_job(self) -> None:
        job = _JOB if _JOB is not None and _JOB.project_key == self._key() else None
        busy = job is not None and job.running
        self.generate_button.disabled = busy
        self.save_button.disabled = busy
        self.stop_button.disabled = not busy or (job is not None and job.cancel_event.is_set())
        self.progress_row.visible = busy
        if job is not None:
            self.status_text.value = job.status
            self.progress.value = min(1.0, len(job.frames) / max(1, job.total))
        self.result_row.visible = False
        if job is not None and not job.running:
            self.result_row.controls = self._result_controls(job)
            self.result_row.visible = True

    def _result_controls(self, job: ClipJob) -> list[ft.Control]:
        if job.cancelled:
            return [ft.Text(job.error or "Stopped.", size=13, color=COLORS.text_muted)]
        if job.error:
            return [ft.Text(job.error, size=13, color=COLORS.error)]
        result = job.result
        if result is None:
            return []
        if result.errors:
            message = (
                f"{result.errors} problem{'s' if result.errors != 1 else ''} still need a look, "
                f"plus {result.warnings} to review."
            )
            color = COLORS.warning
        else:
            message = (
                f"{len(result.frames)} frames ready with no errors"
                + (f" and {result.warnings} to review." if result.warnings else ".")
            )
            color = COLORS.success
        return [
            ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE if not result.errors else ft.Icons.ERROR_OUTLINE,
                    color=color, size=18),
            ft.Text(message, size=13, color=COLORS.text),
            primary_button(
                "Open in Studio",
                icon=ft.Icons.MOVIE_OUTLINED,
                on_click=partial(self._open, result, "animation_studio"),
            ),
            secondary_button(
                "Review in Quality Control",
                icon=ft.Icons.FACT_CHECK_OUTLINED,
                on_click=partial(self._open, result, "quality_control"),
            ),
        ]

    def _open(self, result: pipeline_service.PipelineResult, section_id: str, _event: object = None) -> None:
        self.app.select_animation(result.character_id, result.animation_id)
        self.app.navigate(section_id)

    def dispose(self) -> None:
        self._disposed = True
        if _JOB is not None:
            _JOB.unlisten(self._job_listener)


async def _run_job(app: "FactoryApp", project: Project, job: ClipJob, generator, attempts: int) -> None:
    def log(message: str) -> None:
        job.status = message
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


__all__ = ["NewClipView", "draft_to_recipe", "recipe_to_draft"]
