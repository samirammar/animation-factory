"""New map: building blocks (tiles) for a level, drawn by the image route.

A map recipe describes a place ("ancient temple, sandstone with gold trim").
The image route that designs characters draws one picture holding a square
ground block and a floating platform; :mod:`processing.tile_maker` cuts them
into 12 tiles and checks them, and a drawing that cannot be cut is drawn
again. The user may bring their own drawing instead.

Files, for a map called "Temple" (slug ``temple``):

- ``maps/temple.json`` — the recipe, so the map can be made again.
- ``working/maps/temple/`` — ``drawing.png`` (with ``drawing.tryN.png`` for
  earlier tries), ``drawing_cut.png`` with the cut lines, ``tiles/`` (one PNG
  per block) and ``sample_level.png``.
- ``exports/tilesets/temple/`` — ``temple.png`` (all blocks on one image),
  ``temple.tres`` (a Godot TileSet: solid blocks, one-way platforms) and
  ``sample_level.tscn``. Copy the ``tilesets`` folder into the Godot project's
  main folder; the files point to ``res://tilesets/temple/``.

No Flet imports.
"""

from __future__ import annotations

import io
import json
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..processing import godot_tileset, tile_maker
from ..processing.background import SCREEN_COLORS
from ..processing.errors import FrameDetectionError
from ..processing.image_loader import ImageLoadError, inspect_image
from ..utils.files import atomic_write_bytes, atomic_write_json, atomic_write_text, slugify, unique_path
from .character_art_service import pick_screen_color
from .constants import EXPORTS_DIR, SOURCES_DIR, WORKING_DIR
from .generation_service import GenerationError, GenerationRequest, ImageGenerator, generate_with_retries
from .models import Project
from .project_manager import ProjectError, ProjectStorageError, ProjectValidationError

MAPS_DIR = "maps"
TILESETS_DIR = "tilesets"
DRAWING_NAME = "drawing.png"
MARKED_NAME = "drawing_cut.png"
SAMPLE_NAME = "sample_level.png"
INFO_NAME = "tiles.json"
DEFAULT_TILE = 32

Log = Callable[[str], None]


class MapCancelled(Exception):
    """The user stopped the run."""


class MapRecipe(BaseModel):
    """Everything needed to make (or remake) a set of building blocks."""

    model_config = ConfigDict(extra="ignore")

    version: int = 1
    name: str = Field(min_length=1, max_length=80)
    place: str = Field(default="", max_length=600)
    style_prompt: str = Field(default="", max_length=600)
    tile_size: int = Field(default=DEFAULT_TILE, ge=tile_maker.MIN_TILE, le=tile_maker.MAX_TILE)
    screen_color: str = "auto"
    # Project-relative images whose art style the blocks should match (a character's look).
    style_references: list[str] = Field(default_factory=list)
    file: str | None = None  # the user's own drawing, project-relative

    @field_validator("screen_color")
    @classmethod
    def _screen(cls, value: str) -> str:
        if value != "auto" and value not in SCREEN_COLORS:
            raise ValueError("Pick Auto, Green, Magenta or Blue.")
        return value

    @field_validator("file")
    @classmethod
    def _file(cls, value: str | None) -> str | None:
        if value and Path(value).suffix.lower() not in tile_maker.TILE_IMAGE_TYPES:
            raise ValueError("The drawing must be a PNG, JPG or WebP image.")
        return value or None

    @model_validator(mode="after")
    def _needs_something(self) -> "MapRecipe":
        if not self.file and not self.place.strip():
            raise ValueError("Describe the place, or choose a drawing of your own.")
        return self

    @property
    def slug(self) -> str:
        return slugify(self.name, fallback="map")


@dataclass
class MapResult:
    recipe: MapRecipe
    drawing: Path
    marked: Path
    sample: Path
    tiles: dict[str, Path]
    atlas: Path
    tileset: Path
    scene: Path
    origin: str  # "file", "earlier" or "generated"
    tries: int = 1
    notes: list[str] = field(default_factory=list)

    @property
    def export_folder(self) -> Path:
        return self.tileset.parent

    def summary(self) -> str:
        where = {"file": "your drawing", "earlier": "the drawing made earlier", "generated": "a new drawing"}[self.origin]
        text = f"12 building blocks of {self.recipe.tile_size} px from {where}"
        if self.origin == "generated" and self.tries > 1:
            text += f" (drawing {self.tries} was the first that could be cut)"
        return text + "."


# ------------------------------------------------------------------ paths


def _project_dir(project: Project) -> Path:
    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    return Path(project.directory)


def recipe_path(project: Project, name: str) -> Path:
    return _project_dir(project) / MAPS_DIR / f"{slugify(name, fallback='map')}.json"


def work_folder(project: Project, recipe: MapRecipe) -> Path:
    return _project_dir(project) / WORKING_DIR / MAPS_DIR / recipe.slug


def export_folder(project: Project, recipe: MapRecipe) -> Path:
    return _project_dir(project) / EXPORTS_DIR / TILESETS_DIR / recipe.slug


def save_recipe(project: Project, recipe: MapRecipe) -> Path:
    path = recipe_path(project, recipe.name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, recipe.model_dump(mode="json"))
    except OSError as exc:
        raise ProjectStorageError(f"Could not save the map {recipe.name}: {exc}") from exc
    return path


@dataclass(frozen=True)
class SavedMap:
    path: Path
    recipe: MapRecipe
    sample: Path | None  # the last sample level, if the map was made


def list_maps(project: Project) -> list[SavedMap]:
    """Saved maps, newest first. Unreadable files are skipped."""
    root = _project_dir(project) / MAPS_DIR
    if not root.is_dir():
        return []
    found: list[SavedMap] = []
    for path in sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            recipe = MapRecipe.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        sample = work_folder(project, recipe) / SAMPLE_NAME
        found.append(SavedMap(path, recipe, sample if sample.is_file() else None))
    return found


def import_drawing(project: Project, source: str | Path) -> str:
    """Copy the user's drawing into ``sources/maps/``; return its project-relative path."""
    base = _project_dir(project).resolve()
    path = Path(source).expanduser()
    if path.suffix.lower() not in tile_maker.TILE_IMAGE_TYPES:
        raise ProjectValidationError("Choose a .png, .jpg, .jpeg or .webp drawing.")
    try:
        inspect_image(path)
    except ImageLoadError as exc:
        raise ProjectValidationError(str(exc)) from exc
    folder = base / SOURCES_DIR / MAPS_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        destination = unique_path(folder, path.name)
        shutil.copy2(path, destination)
    except OSError as exc:
        raise ProjectStorageError(f"Could not copy the drawing: {exc}") from exc
    return destination.relative_to(base).as_posix()


# ----------------------------------------------------------------- prompt


def screen_color_for(recipe: MapRecipe) -> str:
    if recipe.screen_color != "auto":
        return recipe.screen_color
    return pick_screen_color(recipe.place, recipe.style_prompt)


def tiles_prompt(recipe: MapRecipe, color: str) -> str:
    """Ask for one ground block and one platform the cutter can read."""
    name = SCREEN_COLORS.get(color, color)
    place = recipe.place.strip().rstrip(".")
    parts = ["Generate an image."]
    if recipe.style_references:
        parts.append(
            "The attached image shows a character from the same game. Match its art style, outline "
            "thickness, shading and colour palette. Do not draw the character."
        )
    parts.append(f"Game art for a 2D side-scrolling platformer level: {place}.")
    parts.append(
        "Draw exactly two separate pieces of terrain, side by side, with wide empty space between "
        "them and around them:"
    )
    parts.append(
        "1. On the left, one large SQUARE block of solid ground, as wide as it is tall, filling "
        "about two thirds of the image height. Its top edge is the surface a character walks on. "
        "It has clear left, right and bottom edges. The inside is filled completely with an even, "
        "repeating texture of the ground material, with the same detail and lighting everywhere."
    )
    parts.append(
        "2. On the right, one thin floating platform, about three times as wide as it is tall, made "
        "of the same material with the same top surface."
    )
    parts.append(
        "Straight side view, flat, no perspective and no 3D depth. Even lighting with no dark "
        "corners, so pieces can be repeated. Nothing sticks out far from the pieces: no plants, "
        "no characters, no props, no shadows, no text, no grid lines."
    )
    if recipe.style_prompt.strip():
        parts.append(f"Art style: {recipe.style_prompt.strip().rstrip('.')}.")
    parts.append(
        f"Background: plain flat pure {name} {color} everywhere around the two pieces, no gradient, "
        f"nothing else in the image. Do not use {name} anywhere on the pieces."
    )
    return "\n\n".join(parts)


# -------------------------------------------------------------------- run


def _check(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MapCancelled("Stopped. The drawings made so far are kept in the map's folder.")


def _archive(path: Path) -> None:
    if not path.is_file():
        return
    number = 1
    while (archived := path.with_name(f"{path.stem}.try{number}{path.suffix}")).exists():
        number += 1
    path.replace(archived)


def _save_png(path: Path, image: Image.Image) -> None:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    atomic_write_bytes(path, buffer.getvalue())


def _copy_drawing(source: Path, target: Path) -> None:
    with Image.open(source) as image:
        image.load()
        drawing = image.convert("RGBA") if "A" in image.getbands() else image.convert("RGB")
    _save_png(target, drawing)


def run_map(
    project: Project,
    recipe: MapRecipe,
    generator: ImageGenerator | None,
    *,
    attempts: int = 3,
    fresh: bool = True,
    log: Log | None = None,
    cancel_event: threading.Event | None = None,
) -> MapResult:
    """Draw (or reuse) the picture, cut the blocks, write the Godot files."""
    say = log or (lambda _message: None)
    base = _project_dir(project)
    folder = work_folder(project, recipe)
    folder.mkdir(parents=True, exist_ok=True)
    drawing = folder / DRAWING_NAME
    tries = max(1, attempts)

    origin: str
    cut: tile_maker.TileCut | None = None
    last_error: FrameDetectionError | None = None
    if recipe.file:
        source = (base / recipe.file).resolve()
        if not source.is_file():
            raise ProjectError(f"The drawing {recipe.file} is missing.")
        _copy_drawing(source, drawing)
        say(f"Using the drawing {source.name}.")
        origin = "file"
        say("Cutting the drawing into building blocks…")
        with Image.open(drawing) as image:
            image.load()
            try:
                cut = tile_maker.cut_tiles(image, recipe.tile_size)
            except FrameDetectionError as exc:
                raise FrameDetectionError(
                    f"{exc} Your drawing needs one square ground block and one floating platform, "
                    "apart, on a plain or transparent background."
                ) from exc
        used = 1
    else:
        reuse = drawing.is_file() and not fresh
        if not reuse and generator is None:
            raise GenerationError("This map has not been drawn yet and drawing is off.")
        color = screen_color_for(recipe)
        refs = tuple(base / ref for ref in recipe.style_references[:1] if (base / ref).is_file())
        used = 0
        origin = "earlier" if reuse else "generated"
        for attempt in range(1, tries + 1):
            _check(cancel_event)
            used = attempt
            if reuse and attempt == 1:
                say("Reusing the drawing made earlier.")
            else:
                if generator is None:
                    break
                origin = "generated"
                if attempt == 1:
                    say("Asking for the building blocks drawing…")
                else:
                    say(f"Asking for a new drawing (try {attempt} of {tries})…")
                png = generate_with_retries(generator, GenerationRequest(tiles_prompt(recipe, color), refs), 1)
                _archive(drawing)
                atomic_write_bytes(drawing, png)
            _check(cancel_event)
            say("Cutting the drawing into building blocks…")
            with Image.open(drawing) as image:
                image.load()
                try:
                    cut = tile_maker.cut_tiles(image, recipe.tile_size)
                    break
                except FrameDetectionError as exc:
                    last_error = exc
                    say(f"That drawing could not be cut: {exc}")
        if cut is None:
            assert last_error is not None
            raise FrameDetectionError(
                f"None of the {used} drawings could be cut. Last problem: {last_error} "
                "Try again, or describe the place more simply."
            )

    _check(cancel_event)
    say(cut.describe())
    say("Writing the blocks and the Godot files…")
    with Image.open(drawing) as image:
        image.load()
        marked = tile_maker.mark_drawing(image, cut)
    _save_png(folder / MARKED_NAME, marked)
    tiles_folder = folder / "tiles"
    tiles_folder.mkdir(exist_ok=True)
    tile_paths: dict[str, Path] = {}
    for name, tile in cut.tiles.items():
        path = tiles_folder / f"{name}.png"
        _save_png(path, tile)
        tile_paths[name] = path
    sample = folder / SAMPLE_NAME
    _save_png(sample, tile_maker.sample_level(cut.tiles, recipe.tile_size))

    out = export_folder(project, recipe)
    out.mkdir(parents=True, exist_ok=True)
    res = f"res://{TILESETS_DIR}/{recipe.slug}"
    atlas = out / f"{recipe.slug}.png"
    tileset = out / f"{recipe.slug}.tres"
    scene = out / "sample_level.tscn"
    _save_png(atlas, cut.atlas())
    atomic_write_text(
        tileset,
        godot_tileset.build_tileset_tres(f"{res}/{atlas.name}", recipe.tile_size, cut.solid_tops, cut.solid_bottoms),
    )
    atomic_write_text(scene, godot_tileset.build_sample_scene(f"{res}/{tileset.name}", recipe.name))
    atomic_write_json(
        folder / INFO_NAME,
        {
            "drawing": drawing.name,
            "origin": origin,
            "tries": used,
            "tile_size": recipe.tile_size,
            "block_box": list(cut.block_box),
            "platform_box": list(cut.platform_box),
            "backdrop": cut.backdrop,
            "solid_tops": cut.solid_tops,
            "solid_bottoms": cut.solid_bottoms,
        },
    )
    say(f"Saved the Godot TileSet {tileset.name} and a sample level.")
    return MapResult(
        recipe=recipe,
        drawing=drawing,
        marked=folder / MARKED_NAME,
        sample=sample,
        tiles=tile_paths,
        atlas=atlas,
        tileset=tileset,
        scene=scene,
        origin=origin,
        tries=used,
        notes=list(cut.notes),
    )


__all__ = [
    "DEFAULT_TILE",
    "MAPS_DIR",
    "MapCancelled",
    "MapRecipe",
    "MapResult",
    "SavedMap",
    "export_folder",
    "import_drawing",
    "list_maps",
    "recipe_path",
    "run_map",
    "save_recipe",
    "screen_color_for",
    "tiles_prompt",
    "work_folder",
]
