"""Run one animation clip from a recipe all the way to a Godot export.

A recipe (JSON) names the character and animation, its timing, the
reference images (model sheet), and one entry per frame: a prompt plus an
optional pose guide, or an existing image to use as is. The pipeline:

1. generates every missing frame with the image route chosen in Settings
   (frames already on disk are reused, so a rerun does not pay twice),
2. imports the frames, then processes them (background key, shared scale,
   pivot alignment),
3. runs the quality checks and regenerates the frames they flag, up to the
   attempts limit,
4. builds the sprite sheet, exports every animation with frames to Godot,
   and writes a preview video.

It never approves an animation: approval stays a person's decision in
Quality Control.
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import (
    character_service,
    import_service,
    processing_service,
    quality_service,
    sprite_service,
    video_export_service,
)
from .constants import EXPORTS_DIR, WORKING_DIR
from .generation_service import (
    GenerationError,
    GenerationRequest,
    ImageGenerator,
    generate_with_retries,
)
from .godot_export_service import ExportTarget, export_godot
from .models import (
    AlignmentConfig,
    BackgroundRemovalConfig,
    BackgroundRemovalMode,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    PlaybackDirection,
    Project,
    QualitySeverity,
    ScaleMode,
    normalize_hex_color,
)
from ..processing.background import SCREEN_COLORS, choose_screen_color
from .project_manager import ProjectManager, ProjectValidationError

logger = logging.getLogger(__name__)

GENERATED_DIR = "generated"
PREVIEWS_DIR = "previews"

Log = Callable[[str], None]
# Called with (frame index, image path) whenever a frame image is ready.
FrameReady = Callable[[int, Path], None]


class PipelineCancelled(Exception):
    """The user stopped the run; frames made so far stay on disk."""


# ------------------------------------------------------------------ recipe


# A generated frame with these problems is redrawn, whatever the severity.
ALWAYS_REGENERATE = frozenset({"empty_frame"})


class FrameRecipe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = ""
    pose: str | None = None
    image: str | None = None

    @model_validator(mode="after")
    def _needs_something(self) -> FrameRecipe:
        if not self.image and not self.prompt.strip():
            raise ValueError("each frame needs a prompt or an image")
        return self


class ClipRecipe(BaseModel):
    """One clip, as written in a ``*.json`` recipe file."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    character: str = Field(min_length=1, max_length=120)
    animation: str = Field(min_length=1, max_length=120)
    fps: int = Field(default=12, ge=1, le=120)
    loop: bool = True
    direction: PlaybackDirection = PlaybackDirection.FORWARD
    frame_width: int | None = Field(default=None, ge=8, le=4096)
    frame_height: int | None = Field(default=None, ge=8, le=4096)
    scale_mode: ScaleMode = ScaleMode.MATCH
    pivot: PivotMode = PivotMode.BOTTOM_CENTER
    # Generated art is drawn on a flat screen colour and keyed out. "auto"
    # picks the colour that clashes least with the reference images.
    screen_color: str = "auto"
    background: BackgroundRemovalConfig = Field(
        default_factory=lambda: BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.SCREEN, color="#00FF00", tolerance=35
        )
    )
    style_prompt: str = ""
    references: list[str] = Field(default_factory=list)
    frames: list[FrameRecipe] = Field(min_length=1, max_length=500)
    regenerate_on: list[QualitySeverity] = Field(
        default_factory=lambda: [QualitySeverity.ERROR]
    )

    @field_validator("screen_color")
    @classmethod
    def _check_screen_color(cls, value: str) -> str:
        value = value.strip()
        if value.lower() == "auto":
            return "auto"
        color = normalize_hex_color(value)
        if color not in SCREEN_COLORS:
            raise ValueError("screen_color must be auto, #00FF00, #FF00FF or #0000FF")
        return color

    @field_validator("version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("only recipe version 1 is supported")
        return value


def load_recipe(path: str | Path) -> tuple[ClipRecipe, Path]:
    """Read a recipe; returns it with the folder its relative paths start from."""
    recipe_path = Path(path).expanduser().resolve()
    try:
        raw = json.loads(recipe_path.read_text(encoding="utf-8"))
        recipe = ClipRecipe.model_validate(raw)
    except OSError as exc:
        raise ProjectValidationError(f"Could not read recipe {recipe_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProjectValidationError(f"Recipe {recipe_path.name} is not valid JSON: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:5]
        )
        raise ProjectValidationError(f"Recipe {recipe_path.name} is invalid: {problems}") from exc
    base = recipe_path.parent
    missing = [
        ref
        for ref in [*recipe.references, *(f.pose for f in recipe.frames if f.pose), *(f.image for f in recipe.frames if f.image)]
        if ref and not (base / ref).is_file()
    ]
    if missing:
        raise ProjectValidationError(
            f"Recipe {recipe_path.name} points at missing files: {', '.join(missing[:5])}"
        )
    return recipe, base


# ------------------------------------------------------------------ result


@dataclass
class PipelineResult:
    character_id: str
    animation_id: str
    frames: list[Path]
    generated: int = 0
    reused: int = 0
    rounds: int = 0
    errors: int = 0
    warnings: int = 0
    unresolved_frames: list[int] = field(default_factory=list)
    sheet_png: Path | None = None
    export_dir: Path | None = None
    preview: Path | None = None

    def summary(self) -> str:
        lines = [
            f"{len(self.frames)} frames ({self.generated} generated, {self.reused} reused), "
            f"{self.rounds} quality {'round' if self.rounds == 1 else 'rounds'}",
            f"Quality: {self.errors} errors, {self.warnings} warnings. Not approved; "
            "review it in Quality Control.",
        ]
        if self.unresolved_frames:
            lines.append(
                "Still flagged after the last attempt: frames "
                + ", ".join(str(i + 1) for i in self.unresolved_frames)
            )
        if self.sheet_png:
            lines.append(f"Sprite sheet: {self.sheet_png}")
        if self.export_dir:
            lines.append(f"Godot export: {self.export_dir}")
        if self.preview:
            lines.append(f"Preview: {self.preview}")
        return "\n".join(lines)


# ---------------------------------------------------------------- pipeline


def _slug(text: str) -> str:
    keep = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    return "-".join(part for part in keep.split("-") if part) or "clip"


def generated_dir(project: Project, recipe: ClipRecipe) -> Path:
    assert project.directory is not None
    return project.directory / WORKING_DIR / GENERATED_DIR / _slug(recipe.character) / _slug(recipe.animation)


def _frame_path(folder: Path, index: int) -> Path:
    return folder / f"frame_{index + 1:04d}.png"


def _archive(path: Path) -> None:
    """Keep a rejected frame next to its replacement (frame_0003.try1.png …)."""
    if not path.is_file():
        return
    n = 1
    while (target := path.with_name(f"{path.stem}.try{n}{path.suffix}")).exists():
        n += 1
    path.replace(target)


def _ensure_targets(project: Project, recipe: ClipRecipe) -> tuple[str, str]:
    character = next(
        (c for c in project.characters if c.name.casefold() == recipe.character.casefold()), None
    )
    if character is None:
        character = character_service.add_character(project, name=recipe.character)
    animation = next(
        (a for a in character.animations if a.name.casefold() == recipe.animation.casefold()), None
    )
    if animation is not None and animation.frames:
        # Rebuild from the generated frames: the recipe is the source of truth.
        character_service.remove_animation(project, character.id, animation.id)
        import_service.discard_animation_workspace(project, character.id, animation.id)
        animation = None
    if animation is None:
        animation = character_service.add_animation(
            project,
            character.id,
            name=recipe.animation,
            fps=recipe.fps,
            loop=recipe.loop,
            playback_direction=recipe.direction,
        )
    else:
        character_service.update_animation(
            project, character.id, animation.id, fps=recipe.fps, loop=recipe.loop,
            playback_direction=recipe.direction,
        )
    character_service.update_animation_processing(
        project,
        character.id,
        animation.id,
        background=recipe.background,
        normalization=NormalizationConfig(
            width=recipe.frame_width or project.frame_width,
            height=recipe.frame_height or project.frame_height,
            scale_mode=recipe.scale_mode,
        ),
        alignment=AlignmentConfig(pivot=PivotConfig(mode=recipe.pivot)),
    )
    return character.id, animation.id


def screen_prompt(color: str) -> str:
    name = SCREEN_COLORS.get(color, color)
    return (
        f"Background: plain flat pure {name} {color} everywhere around the character, "
        "no ground, no shadow, no gradient, no text, nothing else in the image. "
        f"Do not use {name} anywhere on the character."
    )


def reference_prompt(has_references: bool, has_pose: bool) -> str:
    """Say what the attached images are for, so Gemini doesn't copy their pose."""
    lines = ["Generate an image."]
    if has_references:
        lines.append(
            "The first attached images are the character's model sheet. Draw the same character: "
            "same face, outfit, colors and proportions. Use them only for how the character looks. "
            "Do not copy their pose; draw the new pose described here."
        )
    if has_pose:
        lines.append("The last attached image is a stick figure. Match its pose exactly.")
    return " ".join(lines)


def resolve_screen_color(recipe: ClipRecipe, base: Path, log: Log = logger.info) -> ClipRecipe:
    """Fix the screen colour for this run; "auto" measures the reference images."""
    if recipe.background.mode is not BackgroundRemovalMode.SCREEN:
        return recipe
    color = recipe.screen_color
    if color == "auto":
        references = []
        for ref in recipe.references:
            with Image.open(base / ref) as image:
                references.append(image.convert("RGBA"))
        color = choose_screen_color(references)
        log(f"Screen color: {SCREEN_COLORS[color]} {color} (clashes least with the references)")
    background = recipe.background.model_copy(update={"color": color})
    return recipe.model_copy(update={"background": background})


def _generate_frame(
    generator: ImageGenerator,
    recipe: ClipRecipe,
    base: Path,
    index: int,
    target: Path,
    attempts: int,
) -> None:
    frame = recipe.frames[index]
    parts = [
        reference_prompt(bool(recipe.references), bool(frame.pose)),
        recipe.style_prompt.strip(),
        f"Pose: {frame.prompt.strip()}",
    ]
    if recipe.background.mode is BackgroundRemovalMode.SCREEN:
        parts.append(screen_prompt(recipe.background.color))
    prompt = "\n\n".join(part for part in parts if part)
    images = tuple(base / ref for ref in recipe.references)
    if frame.pose:
        images = (*images, base / frame.pose)
    png = generate_with_retries(generator, GenerationRequest(prompt, images), attempts)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    tmp.write_bytes(png)
    tmp.replace(target)


def _import_and_check(
    manager: ProjectManager,
    project: Project,
    character_id: str,
    animation_id: str,
    frames: list[Path],
    recipe: ClipRecipe,
):
    # Re-import from scratch each round so frame order and ids follow the recipe.
    character = character_service.get_character(project, character_id)
    animation = character_service.get_animation(character, animation_id)
    if animation.frames:
        character_id, animation_id = _ensure_targets(project, recipe)
    staged = import_service.stage_import_files(project, frames)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(manager, project, character_id, animation_id, plan)
    finally:
        import_service.discard_staged_import(project, staged)
    processing_service.run_all_stages(project, character_id, animation_id)
    report = quality_service.analyze_animation(project, character_id, animation_id)
    quality_service.save_report(project, character_id, animation_id, report)
    return character_id, animation_id, report


def run_pipeline(
    manager: ProjectManager,
    project: Project,
    recipe: ClipRecipe,
    base: Path,
    generator: ImageGenerator | None,
    *,
    attempts: int = 3,
    regenerate: bool = False,
    export: bool = True,
    log: Log = logger.info,
    on_frame: FrameReady | None = None,
    cancel_event: threading.Event | None = None,
) -> PipelineResult:
    """Run the whole clip. ``generator=None`` only uses frames already on disk.

    ``cancel_event`` is checked between frames and steps; a running image
    request finishes first. Frames already made are kept for the next run.
    """

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PipelineCancelled("Stopped. Frames made so far are kept for the next run.")

    def ready(index: int) -> None:
        if on_frame is not None:
            on_frame(index, frames[index])

    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    folder = generated_dir(project, recipe)
    folder.mkdir(parents=True, exist_ok=True)
    recipe = resolve_screen_color(recipe, base, log)
    character_id, animation_id = _ensure_targets(project, recipe)
    frames = [_frame_path(folder, i) for i in range(len(recipe.frames))]
    result = PipelineResult(character_id, animation_id, frames)

    # 1. Frames: given images are copied, missing ones generated, others reused.
    for index, (spec, target) in enumerate(zip(recipe.frames, frames)):
        check_cancel()
        if spec.image:
            shutil.copyfile(base / spec.image, target)
            result.reused += 1
            ready(index)
            continue
        if target.is_file() and not regenerate:
            result.reused += 1
            ready(index)
            continue
        if generator is None:
            raise GenerationError(
                f"Frame {index + 1} has not been generated yet and generation is off."
            )
        _archive(target)
        log(f"Generating frame {index + 1} of {len(frames)}…")
        _generate_frame(generator, recipe, base, index, target, attempts)
        result.generated += 1
        ready(index)

    # 2–3. Import, process, check; regenerate flagged frames and try again.
    regenerable = {i for i, spec in enumerate(recipe.frames) if not spec.image}
    flagged: list[int] = []
    for round_no in range(1, max(1, attempts) + 1):
        check_cancel()
        result.rounds = round_no
        log(f"Processing and checking (round {round_no})…")
        character_id, animation_id, report = _import_and_check(
            manager, project, character_id, animation_id, frames, recipe
        )
        result.character_id, result.animation_id = character_id, animation_id
        result.errors, result.warnings = report.error_count, report.warning_count
        flagged = sorted(
            {
                issue.frame_index
                for issue in report.issues
                if issue.frame_index is not None
                and (issue.severity in recipe.regenerate_on or issue.check in ALWAYS_REGENERATE)
            }
        )
        fixable = [i for i in flagged if i in regenerable]
        if not fixable or generator is None or round_no == attempts:
            break
        for index in fixable:
            check_cancel()
            log(f"Frame {index + 1} was flagged; generating it again…")
            _archive(frames[index])
            _generate_frame(generator, recipe, base, index, frames[index], attempts)
            result.generated += 1
            ready(index)
    result.unresolved_frames = flagged
    manager.save_project(project)

    # 4. Sheet, Godot export, preview.
    if export:
        log("Building the sprite sheet…")
        saved = sprite_service.generate_sprite_sheet(project, character_id, animation_id)
        result.sheet_png = saved.png_path
        targets = [
            ExportTarget(c.id, a.id)
            for c in project.characters
            for a in c.animations
            if a.frames
        ]
        log("Exporting to Godot…")
        exported = export_godot(project, targets)
        result.export_dir = exported.target_dir
        preview = project.directory / EXPORTS_DIR / PREVIEWS_DIR / f"{_slug(recipe.character)}_{_slug(recipe.animation)}.mp4"
        animation = character_service.get_animation(
            character_service.get_character(project, character_id), animation_id
        )
        options = video_export_service.VideoExportOptions(
            fps=animation.fps,
            scale=video_export_service.suggest_video_scale(
                recipe.frame_width or project.frame_width, recipe.frame_height or project.frame_height
            ),
        )
        log("Writing the preview video…")
        result.preview = video_export_service.export_video(
            project, character_id, animation_id, preview, options=options
        )
        manager.save_project(project)
    return result
