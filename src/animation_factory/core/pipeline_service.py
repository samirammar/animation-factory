"""Run one animation clip from a recipe all the way to a Godot export.

A recipe (JSON) names the character and animation, its timing, the
reference images (model sheet), and where the frames come from:

* a **video** (the default in the app): one motion description. The video
  route animates the character's reference image, the video is saved next
  to the frames, the cleanest repeating stretch is found and the frames
  are cut from it evenly. Motion from a video model is smoother and more
  consistent than separately drawn frames. A video file the user already
  has works the same way.
* a **sprite sheet**: the same motion description, drawn by the image route
  from Settings (the one that designs characters) as every pose of the
  movement in one image. Drawing all poses together keeps the character the
  same from frame to frame. The sheet is saved next to the frames, cut into
  its poses (loose bits joined, touching poses split at the gaps) and a
  marked copy shows every cut. A sheet the user already has works the same
  way.
* or one entry per **frame**: a prompt plus an optional pose guide, or an
  existing image to use as is.

The pipeline:

1. makes the frames: cuts them from the video or the sheet, or generates
   every missing frame with the image route chosen in Settings (anything
   already on disk is reused, so a rerun does not pay twice),
2. imports the frames, then processes them (background key, shared scale,
   pivot alignment),
3. runs the quality checks and regenerates the frames they flag, up to the
   attempts limit (a sheet with problems is drawn again and the better sheet
   is kept),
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
from .constants import EXPORTS_DIR, PROJECT_FILE_NAME, WORKING_DIR
from .generation_service import (
    VIDEO_DURATIONS,
    GenerationError,
    GenerationRequest,
    ImageGenerator,
    VideoGenerator,
    VideoRequest,
    generate_video_with_retries,
    generate_with_retries,
)
from .godot_export_service import ExportTarget, export_godot
from .models import (
    default_top_margin,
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
from ..processing import sheet_cutter, video_frames
from ..processing.background import SCREEN_COLORS, choose_screen_color, sample_border_color
from ..processing.errors import FrameDetectionError, VideoFramesError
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


VIDEO_FILE_TYPES = (".mp4", ".mov", ".m4v", ".webm")


class VideoRecipe(BaseModel):
    """Cut the clip's frames from one video of the whole movement."""

    model_config = ConfigDict(extra="forbid")

    # What the character does, such as "running at full speed".
    motion: str = ""
    frame_count: int = Field(default=8, ge=2, le=64)
    duration_s: int = 8
    # Use this video instead of generating one.
    file: str | None = None
    # The image the video starts from; the first reference image if unset.
    start_image: str | None = None

    @field_validator("duration_s")
    @classmethod
    def _check_duration(cls, value: int) -> int:
        if value not in VIDEO_DURATIONS:
            raise ValueError("duration_s must be 4, 6 or 8")
        return value

    @field_validator("file")
    @classmethod
    def _check_file(cls, value: str | None) -> str | None:
        if value and Path(value).suffix.lower() not in VIDEO_FILE_TYPES:
            raise ValueError("the video file must be .mp4, .mov, .m4v or .webm")
        return value or None

    @model_validator(mode="after")
    def _needs_something(self) -> VideoRecipe:
        if not self.file and not self.motion.strip():
            raise ValueError("a video needs a motion description or a video file")
        return self


class SheetRecipe(BaseModel):
    """Cut the clip's frames from one sprite sheet of the whole movement."""

    model_config = ConfigDict(extra="forbid")

    # What the character does, such as "running at full speed".
    motion: str = ""
    frame_count: int = Field(
        default=8, ge=sheet_cutter.MIN_SHEET_FRAMES, le=sheet_cutter.MAX_SHEET_FRAMES
    )
    # Use this sheet image instead of drawing one.
    file: str | None = None

    @field_validator("file")
    @classmethod
    def _check_file(cls, value: str | None) -> str | None:
        if value and Path(value).suffix.lower() not in sheet_cutter.SHEET_IMAGE_TYPES:
            raise ValueError("the sheet must be a .png, .jpg, .jpeg or .webp image")
        return value or None

    @model_validator(mode="after")
    def _needs_something(self) -> SheetRecipe:
        if not self.file and not self.motion.strip():
            raise ValueError("a sprite sheet needs a motion description or a sheet image")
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
    video: VideoRecipe | None = None
    sheet: SheetRecipe | None = None
    frames: list[FrameRecipe] = Field(default_factory=list, max_length=500)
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

    @model_validator(mode="after")
    def _needs_frames_or_video(self) -> ClipRecipe:
        if self.video is None and self.sheet is None and not self.frames:
            raise ValueError("a recipe needs a video, a sprite sheet or at least one frame")
        if self.sheet is not None and (self.video is not None or self.frames):
            raise ValueError("a recipe with a sprite sheet cannot also have a video or frames")
        return self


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
    video_files = [recipe.video.file, recipe.video.start_image] if recipe.video else []
    if recipe.sheet is not None:
        video_files.append(recipe.sheet.file)
    refs = [
        ref
        for ref in [
            *recipe.references,
            *(f.pose for f in recipe.frames if f.pose),
            *(f.image for f in recipe.frames if f.image),
            *video_files,
        ]
        if ref
    ]
    # Paths start from the recipe's folder. Recipes the New clip screen saves
    # in a project's recipes/ folder use paths from the project folder.
    bases = [recipe_path.parent]
    bases += [p for p in recipe_path.parents if (p / PROJECT_FILE_NAME).is_file()][:1]
    base = recipe_path.parent
    missing = [ref for ref in refs if not (base / ref).is_file()]
    for candidate in bases[1:]:
        if missing and all((candidate / ref).is_file() for ref in refs):
            base, missing = candidate, []
    if missing:
        raise ProjectValidationError(
            f"Recipe {recipe_path.name} points at missing files: {', '.join(missing[:5])}"
        )
    return recipe, base


# ------------------------------------------------------------------ result


@dataclass
class VideoCut:
    """Where a clip's frames came from in its video."""

    path: Path
    fps: float
    indices: list[int]
    # "generated" (made this run), "file" (the user's own video) or "earlier".
    origin: str = "earlier"
    total: int = 0  # video frames read
    cycle_start: int | None = None
    cycle_period: int | None = None
    match_percent: int | None = None

    @property
    def cycle_seconds(self) -> float | None:
        return None if self.cycle_period is None else self.cycle_period / self.fps

    def describe(self) -> str:
        if self.cycle_period is None:
            return (
                f"No clean repeat was found, so the {len(self.indices)} frames are spread over "
                "the whole movement."
            )
        return (
            f"Found a repeating cycle of {self.cycle_seconds:.2f} s ({self.cycle_period} video "
            f"frames, {self.match_percent}% loop match) and cut {len(self.indices)} frames from it."
        )


@dataclass
class SheetInfo:
    """Where a clip's frames came from in its sprite sheet."""

    path: Path
    marked: Path | None
    columns: int
    rows: int
    method: str = "figures"
    # "generated" (drawn this run), "file" (the user's own sheet) or "earlier".
    origin: str = "earlier"
    tries: int = 1  # sheets drawn this run
    kept: int = 1  # which of them the frames come from
    joined: int = 0
    dropped: int = 0

    def describe(self) -> str:
        how = (
            "each pose stood apart"
            if self.method == "figures"
            else "some poses touched, so they were split at the gaps between them"
        )
        text = f"Cut the sheet into its poses: {how}."
        if self.joined:
            text += f" {self.joined} loose {'bit was' if self.joined == 1 else 'bits were'} joined to a pose."
        if self.tries > 1:
            text += f" Drew {self.tries} sheets and used sheet {self.kept}, the one with the fewest problems."
        return text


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
    video: VideoCut | None = None
    sheet: SheetInfo | None = None

    def summary(self) -> str:
        if self.sheet is not None:
            made = {
                "generated": "drawn this run",
                "file": "your sheet",
                "earlier": "drawn earlier",
            }[self.sheet.origin]
            lines = [
                f"{len(self.frames)} frames cut from a sprite sheet ({made}), "
                f"{self.rounds} quality {'round' if self.rounds == 1 else 'rounds'}",
                self.sheet.describe(),
                f"Sheet: {self.sheet.path}",
            ]
        elif self.video is not None:
            made = {
                "generated": "made this run",
                "file": "your video file",
                "earlier": "made earlier",
            }[self.video.origin]
            lines = [
                f"{len(self.frames)} frames cut from a video ({made}), "
                f"{self.rounds} quality {'round' if self.rounds == 1 else 'rounds'}",
                self.video.describe(),
                f"Video: {self.video.path}",
            ]
        else:
            lines = [
                f"{len(self.frames)} frames ({self.generated} generated, {self.reused} reused), "
                f"{self.rounds} quality {'round' if self.rounds == 1 else 'rounds'}",
            ]
        lines += [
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
            top_margin=default_top_margin(recipe.frame_height or project.frame_height),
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


VIDEO_NAME = "source"
START_FRAME_NAME = "start_frame.png"
CUT_INFO_NAME = "cut.json"


def video_prompt(recipe: ClipRecipe, color: str) -> str:
    """Ask for the movement as a steady shot the frames can be cut from."""
    assert recipe.video is not None
    name = SCREEN_COLORS.get(color, color)
    motion = recipe.video.motion.strip().rstrip(".")
    parts = [f"Generate a video. Animate this exact character: {motion}."]
    if recipe.loop:
        parts.append(
            "Show the movement as a steady, natural, repeating cycle, like on a treadmill: the "
            "character moves in place and does not travel across the picture."
        )
    else:
        parts.append("Show the whole movement once, from start to finish, at a natural speed.")
    parts.append(
        "The camera does not move, zoom or cut. The full body stays in view the whole time, seen "
        "from the side as in the image. Keep the same face, outfit, colors and proportions."
    )
    if recipe.style_prompt.strip():
        parts.append(recipe.style_prompt.strip().rstrip(".") + ".")
    parts.append(
        f"The background stays plain flat pure {name} {color} the whole time: no ground, no "
        "shadow, no other objects, no text. Silent."
    )
    return " ".join(parts)


def _video_source(folder: Path) -> Path | None:
    found = sorted(p for p in folder.glob(f"{VIDEO_NAME}.*") if p.suffix.lower() in VIDEO_FILE_TYPES)
    return found[0] if found else None


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def _save_frame(rgb, target: Path) -> None:
    tmp = target.with_suffix(".part")
    Image.fromarray(rgb, "RGB").save(tmp, format="PNG")
    tmp.replace(target)


def _get_video(
    recipe: ClipRecipe,
    base: Path,
    folder: Path,
    generator: VideoGenerator | None,
    *,
    attempts: int,
    regenerate: bool,
    log: Log,
) -> tuple[Path, str]:
    """The clip's video and where it came from: "file", "earlier" or "generated"."""
    assert recipe.video is not None
    existing = _video_source(folder)
    if recipe.video.file:
        source = (base / recipe.video.file).resolve()
        target = folder / f"{VIDEO_NAME}{source.suffix.lower()}"
        if existing is not None and existing != target:
            existing.unlink()
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            shutil.copyfile(source, target)
        log(f"Using the video {source.name}.")
        return target, "file"
    if existing is not None and not regenerate:
        log("Reusing the video made earlier.")
        return existing, "earlier"
    if generator is None:
        raise GenerationError("The clip's video has not been made yet and generation is off.")
    start = recipe.video.start_image or (recipe.references[0] if recipe.references else None)
    if not start:
        raise GenerationError(
            "Add a reference image of the character on the Characters screen first: "
            "the video starts from it."
        )
    with Image.open(base / start) as reference:
        start_frame = video_frames.make_start_frame(reference, recipe.background.color)
    start_path = folder / START_FRAME_NAME
    start_frame.save(start_path, format="PNG")
    log(f"Asking for the video ({recipe.video.duration_s} seconds)…")
    data = generate_video_with_retries(
        generator,
        VideoRequest(
            video_prompt(recipe, recipe.background.color),
            image=start_path,
            duration_s=recipe.video.duration_s,
        ),
        attempts,
    )
    if existing is not None:
        _archive(existing)
    target = folder / f"{VIDEO_NAME}.mp4"
    _write_atomic(target, data)
    return target, "generated"


def _cut_video(
    recipe: ClipRecipe,
    video_path: Path,
    folder: Path,
    log: Log,
) -> tuple[ClipRecipe, VideoCut, list]:
    """Find the cycle, choose the frames and match the key to the video's backdrop."""
    assert recipe.video is not None
    log("Reading the video and looking for a clean cycle…")
    try:
        decoded = video_frames.read_video(video_path)
        screen = video_frames.detect_screen_color(decoded.frames)
        features, _ = video_frames.frame_features(decoded.frames, screen)
    except VideoFramesError as exc:
        raise GenerationError(str(exc)) from exc
    distances = video_frames.distance_matrix(features)
    count = recipe.video.frame_count
    cut = VideoCut(video_path, decoded.fps, [], total=len(decoded.frames))
    cycle = video_frames.find_cycle(distances, decoded.fps) if recipe.loop else None
    if cycle is not None:
        cut.indices = video_frames.pick_frames(cycle.start, cycle.period, count)
        cut.cycle_start, cut.cycle_period = cycle.start, cycle.period
        cut.match_percent = cycle.match_percent
    else:
        first, last = video_frames.moving_range(distances)
        cut.indices = video_frames.pick_frames(first, last - first + 1, count)
    if len(cut.indices) < count:
        log(f"The cycle only has {len(cut.indices)} different video frames, so the clip has that many.")
    # Key the frames against the backdrop the video really has.
    if screen is not None:
        background = BackgroundRemovalConfig(mode=BackgroundRemovalMode.SCREEN, color=screen, tolerance=35)
    else:
        border = sample_border_color(Image.fromarray(decoded.frames[cut.indices[0]], "RGB"))
        background = BackgroundRemovalConfig(mode=BackgroundRemovalMode.COLOR, color=border, tolerance=12)
        log(f"The video is not on a screen color; keying out its backdrop {border} instead.")
    recipe = recipe.model_copy(update={"background": background})
    log(cut.describe())
    info = {
        "video": video_path.name,
        "fps": decoded.fps,
        "source_fps": decoded.source_fps,
        "frames_read": len(decoded.frames),
        "indices": cut.indices,
        "cycle": None
        if cycle is None
        else {
            "start": cycle.start,
            "period": cycle.period,
            "seconds": round(cycle.seconds, 3),
            "match_percent": cycle.match_percent,
        },
        "background": background.model_dump(mode="json"),
    }
    _write_atomic(folder / CUT_INFO_NAME, json.dumps(info, indent=2).encode("utf-8"))
    return recipe, cut, decoded.frames


def _neighbour(cut: VideoCut, position: int, total: int, tried: set[int]) -> int | None:
    """A video frame next to the one at ``position`` that has not been used yet."""
    current = cut.indices[position]
    low, high = 0, total - 1
    if cut.cycle_period is not None and cut.cycle_start is not None:
        low, high = cut.cycle_start, cut.cycle_start + cut.cycle_period - 1
    for step in (1, -1, 2, -2):
        candidate = current + step
        if low <= candidate <= high and candidate not in cut.indices and candidate not in tried:
            return candidate
    return None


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
    video_generator: VideoGenerator | None = None,
    attempts: int = 3,
    regenerate: bool = False,
    export: bool = True,
    log: Log = logger.info,
    on_frame: FrameReady | None = None,
    cancel_event: threading.Event | None = None,
) -> PipelineResult:
    """Run the whole clip. ``generator=None`` only uses frames already on disk.

    Recipes with a ``video`` use ``video_generator`` instead (``None`` only
    reuses the video already made or the recipe's own video file). Recipes
    with a ``sheet`` draw it with ``generator``, the image route.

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

    if recipe.sheet is not None:
        return _run_sheet_clip(
            manager, project, recipe, base, folder, generator,
            attempts=attempts, regenerate=regenerate, export=export, log=log,
            ready=on_frame, check_cancel=check_cancel,
        )
    if recipe.video is not None:
        return _run_video_clip(
            manager, project, recipe, base, folder, video_generator,
            attempts=attempts, regenerate=regenerate, export=export, log=log,
            ready=on_frame, check_cancel=check_cancel,
        )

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
    if export:
        _export(manager, project, recipe, result, log)
    return result


def _export(manager: ProjectManager, project: Project, recipe: ClipRecipe, result: PipelineResult, log: Log) -> None:
    """Sheet, Godot export and preview video for a finished clip."""
    assert project.directory is not None
    character_id, animation_id = result.character_id, result.animation_id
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


def _run_video_clip(
    manager: ProjectManager,
    project: Project,
    recipe: ClipRecipe,
    base: Path,
    folder: Path,
    generator: VideoGenerator | None,
    *,
    attempts: int,
    regenerate: bool,
    export: bool,
    log: Log,
    ready: FrameReady | None,
    check_cancel: Callable[[], None],
) -> PipelineResult:
    """Video clips: get the video, cut the frames, check them, swap flagged ones."""
    assert recipe.video is not None
    check_cancel()
    video_path, origin = _get_video(
        recipe, base, folder, generator, attempts=attempts, regenerate=regenerate, log=log
    )
    check_cancel()
    recipe, cut, decoded = _cut_video(recipe, video_path, folder, log)
    cut.origin = origin
    made = origin == "generated"
    for stale in folder.glob("frame_*.png"):
        stale.unlink()
    frames = [_frame_path(folder, i) for i in range(len(cut.indices))]
    for position, (index, target) in enumerate(zip(cut.indices, frames)):
        _save_frame(decoded[index], target)
        if ready is not None:
            ready(position, target)

    character_id, animation_id = _ensure_targets(project, recipe)
    result = PipelineResult(character_id, animation_id, frames, video=cut)
    result.generated = len(frames) if made else 0
    result.reused = 0 if made else len(frames)

    tried: set[int] = set()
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
        swaps = []
        for position in flagged:
            candidate = _neighbour(cut, position, len(decoded), tried)
            if candidate is not None:
                swaps.append((position, candidate))
        if not swaps or round_no == attempts:
            break
        for position, candidate in swaps:
            log(f"Frame {position + 1} was flagged; using the video frame next to it instead.")
            tried.add(cut.indices[position])
            cut.indices[position] = candidate
            _archive(frames[position])
            _save_frame(decoded[candidate], frames[position])
            if ready is not None:
                ready(position, frames[position])
    result.unresolved_frames = flagged
    manager.save_project(project)
    if export:
        _export(manager, project, recipe, result, log)
    return result


# ----------------------------------------------------------- sprite sheets

SHEET_NAME = "sheet.png"
SHEET_MARKED_NAME = "sheet_cut.png"
SHEET_INFO_NAME = "sheet_cut.json"


def sheet_prompt(recipe: ClipRecipe, color: str) -> str:
    """Ask for every pose of the movement in one image the cutter can read."""
    assert recipe.sheet is not None
    count = recipe.sheet.frame_count
    columns, rows = sheet_cutter.sheet_layout(count)
    empty = columns * rows - count
    motion = recipe.sheet.motion.strip().rstrip(".")
    parts = ["Generate an image."]
    if recipe.references:
        parts.append(
            "The attached images show the character. Draw this exact character: same face, "
            "outfit, colors and proportions. Use them only for how the character looks."
        )
    parts.append(f"Draw a sprite sheet for a 2D game: the character {motion}, as {count} animation frames.")
    layout = (
        f"Lay the frames out in a grid of {columns} columns and {rows} "
        f"{'row' if rows == 1 else 'rows'}, read left to right, top to bottom"
    )
    if empty:
        layout += f", and leave the last {'cell' if empty == 1 else f'{empty} cells'} empty"
    parts.append(layout + ".")
    facing = "facing the same way as in the attached image" if recipe.references else "facing right"
    parts.append(
        f"Every frame shows the whole body at the same size and scale, seen from the side and "
        f"{facing}, with the feet on the same ground line in each cell."
    )
    parts.append(
        "Leave clear empty space around every frame: no frame touches another frame or the edge "
        "of the image."
    )
    if recipe.loop:
        parts.append(
            "The frames are evenly spaced steps through one complete cycle of the movement, and "
            "the last frame leads smoothly back into the first."
        )
    else:
        parts.append("The frames are evenly spaced steps through the whole movement, from start to finish.")
    parts.append(
        "Only the pose changes from frame to frame. No numbers, labels, frame borders, grid "
        "lines, shadows, ground or text."
    )
    if recipe.style_prompt.strip():
        parts.append(recipe.style_prompt.strip().rstrip(".") + ".")
    parts.append(screen_prompt(color))
    return "\n\n".join(parts)


def _get_sheet(
    recipe: ClipRecipe,
    base: Path,
    folder: Path,
    generator: ImageGenerator | None,
    *,
    attempts: int,
    fresh: bool,
    log: Log,
) -> tuple[Path, str]:
    """The clip's sheet and where it came from: "file", "earlier" or "generated"."""
    assert recipe.sheet is not None
    target = folder / SHEET_NAME
    if recipe.sheet.file:
        source = (base / recipe.sheet.file).resolve()
        with Image.open(source) as image:
            image.load()
            sheet = image.convert("RGBA") if "A" in image.getbands() else image.convert("RGB")
        sheet.save(target.with_name(SHEET_NAME + ".part"), format="PNG")
        target.with_name(SHEET_NAME + ".part").replace(target)
        log(f"Using the sheet {source.name}.")
        return target, "file"
    if target.is_file() and not fresh:
        log("Reusing the sprite sheet drawn earlier.")
        return target, "earlier"
    if generator is None:
        raise GenerationError("The clip's sprite sheet has not been drawn yet and generation is off.")
    columns, rows = sheet_cutter.sheet_layout(recipe.sheet.frame_count)
    log(f"Asking for the sprite sheet ({recipe.sheet.frame_count} poses, {columns} × {rows})…")
    png = generate_with_retries(
        generator,
        GenerationRequest(
            sheet_prompt(recipe, recipe.background.color),
            tuple(base / ref for ref in recipe.references),
        ),
        attempts,
    )
    _archive(target)
    _write_atomic(target, png)
    return target, "generated"


def _cut_sheet(
    recipe: ClipRecipe, sheet_path: Path, folder: Path, log: Log
) -> tuple[ClipRecipe, SheetInfo, list[Image.Image]]:
    """Cut the poses and match the key to the sheet's real backdrop."""
    assert recipe.sheet is not None
    count = recipe.sheet.frame_count
    columns, rows = sheet_cutter.sheet_layout(count)
    log("Cutting the sheet into its poses…")
    with Image.open(sheet_path) as image:
        image.load()
        cut = sheet_cutter.cut_sheet(image, count, columns=columns, rows=rows)
        marked = sheet_cutter.mark_sheet(image, cut.regions)
    if cut.backdrop is None:
        background = BackgroundRemovalConfig(mode=BackgroundRemovalMode.NONE)
    elif cut.screen:
        background = BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.SCREEN, color=cut.backdrop, tolerance=35
        )
    else:
        background = BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color=cut.backdrop, tolerance=24
        )
        log(f"The sheet is not on a screen color; keying out its backdrop {cut.backdrop} instead.")
    marked_path = folder / SHEET_MARKED_NAME
    marked.save(marked_path.with_name(SHEET_MARKED_NAME + ".part"), format="PNG")
    marked_path.with_name(SHEET_MARKED_NAME + ".part").replace(marked_path)
    info = SheetInfo(
        sheet_path, marked_path, columns, rows, cut.method, joined=cut.joined, dropped=cut.dropped
    )
    log(cut.describe())
    record = {
        "sheet": sheet_path.name,
        "layout": {"columns": columns, "rows": rows},
        "method": cut.method,
        "joined": cut.joined,
        "dropped": cut.dropped,
        "regions": [region.as_dict() for region in cut.regions],
        "background": background.model_dump(mode="json"),
    }
    _write_atomic(folder / SHEET_INFO_NAME, json.dumps(record, indent=2).encode("utf-8"))
    return recipe.model_copy(update={"background": background}), info, cut.frames


def _flagged(recipe: ClipRecipe, report) -> list[int]:
    return sorted(
        {
            issue.frame_index
            for issue in report.issues
            if issue.frame_index is not None
            and (issue.severity in recipe.regenerate_on or issue.check in ALWAYS_REGENERATE)
        }
    )


def _run_sheet_clip(
    manager: ProjectManager,
    project: Project,
    recipe: ClipRecipe,
    base: Path,
    folder: Path,
    generator: ImageGenerator | None,
    *,
    attempts: int,
    regenerate: bool,
    export: bool,
    log: Log,
    ready: FrameReady | None,
    check_cancel: Callable[[], None],
) -> PipelineResult:
    """Sheet clips: draw (or take) the sheet, cut it, check; draw again and keep the better."""
    assert recipe.sheet is not None
    attempts = max(1, attempts)
    count = recipe.sheet.frame_count
    frames = [_frame_path(folder, i) for i in range(count)]
    sheet_copy = folder / "sheet.best.png"
    best: tuple[tuple[int, int], int] | None = None  # ((problems, warnings), try number)
    drawn = 0
    fresh = regenerate
    result: PipelineResult | None = None
    character_id = animation_id = ""
    last_try = 0

    def cut_and_check(sheet_path: Path, origin: str) -> tuple[PipelineResult, list[int]]:
        nonlocal character_id, animation_id
        cut_recipe, info, images = _cut_sheet(recipe, sheet_path, folder, log)
        for stale in folder.glob("frame_*.png"):
            stale.unlink()
        for position, (image, target) in enumerate(zip(images, frames)):
            tmp = target.with_suffix(".part")
            image.save(tmp, format="PNG")
            tmp.replace(target)
            if ready is not None:
                ready(position, target)
        if not character_id:
            character_id, animation_id = _ensure_targets(project, cut_recipe)
        check_cancel()
        log("Processing and checking (round 1)…")
        character_id, animation_id, report = _import_and_check(
            manager, project, character_id, animation_id, frames, cut_recipe
        )
        info.origin = origin
        outcome = PipelineResult(character_id, animation_id, list(frames), sheet=info, rounds=1)
        outcome.errors, outcome.warnings = report.error_count, report.warning_count
        outcome.generated = count if origin == "generated" else 0
        outcome.reused = 0 if origin == "generated" else count
        return outcome, _flagged(cut_recipe, report)

    for try_no in range(1, attempts + 1):
        check_cancel()
        sheet_path, origin = _get_sheet(
            recipe, base, folder, generator, attempts=attempts, fresh=fresh, log=log
        )
        drawn += origin == "generated"
        can_redraw = generator is not None and recipe.sheet.file is None and try_no < attempts
        check_cancel()
        try:
            outcome, flagged = cut_and_check(sheet_path, origin)
        except FrameDetectionError as exc:
            if can_redraw:
                log(f"{exc} Asking for a new sheet…")
                fresh = True
                continue
            hint = (
                " Set the frame count to the number of poses on your sheet."
                if recipe.sheet.file
                else " Try again, or describe the movement more simply."
            )
            raise GenerationError(f"{exc}{hint}") from exc
        last_try = try_no
        score = (len(flagged), outcome.warnings)
        if best is None or score < best[0]:
            best = (score, try_no)
            shutil.copyfile(sheet_path, sheet_copy)
        result = outcome
        result.unresolved_frames = flagged
        if not flagged or not can_redraw:
            break
        log(
            f"{len(flagged)} {'frame was' if len(flagged) == 1 else 'frames were'} flagged; "
            "drawing a new sheet and keeping the better one…"
        )
        fresh = True
    if result is None or best is None:
        raise GenerationError("No usable sprite sheet was made.")
    if best[1] != last_try:
        log(f"Going back to sheet {best[1]}: it had fewer problems.")
        target = folder / SHEET_NAME
        _archive(target)
        shutil.copyfile(sheet_copy, target)
        origin = result.sheet.origin if result.sheet else "generated"
        result, flagged = cut_and_check(target, origin)
        result.unresolved_frames = flagged
    sheet_copy.unlink(missing_ok=True)
    assert result.sheet is not None
    result.sheet.tries = max(1, drawn)
    result.sheet.kept = best[1] if drawn > 1 else 1
    manager.save_project(project)
    if export:
        _export(manager, project, recipe, result, log)
    return result
