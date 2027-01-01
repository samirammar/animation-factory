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

Two extras, on by default, each drawn as its own picture:

- Background layers: ``far.png`` (sky and horizon) and ``middle.png``
  (things standing on the screen colour) in the working folder; the cut
  layers and ``background.tscn`` (one repeating Parallax2D per layer) in
  ``exports/tilesets/temple/background/``.
- Props: ``props.png`` (objects in a row) and ``props_cut.png``; one PNG and
  one scene per prop in ``exports/tilesets/temple/props/``.

``scene_preview.png`` puts blocks, layers and props together. A failed extra
does not lose the blocks: it is reported in ``MapResult.problems``.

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

from ..processing import godot_scenery, godot_tileset, scenery, tile_maker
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
FAR_NAME = "far.png"
MIDDLE_NAME = "middle.png"
PROPS_NAME = "props.png"
PROPS_MARKED_NAME = "props_cut.png"
PREVIEW_NAME = "scene_preview.png"
SCREEN_HEIGHT = 720
FAR_SCROLL = 0.15
MIDDLE_SCROLL = 0.45
MIDDLE_SHARE = 0.42  # middle layer height, share of the screen
GROUND_SHARE = 0.8  # where the middle layer stands, share of the screen from the top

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
    make_background: bool = True
    far_scenery: str = Field(default="", max_length=400)
    middle_scenery: str = Field(default="", max_length=400)
    make_props: bool = True
    props: str = Field(default="", max_length=400)  # names, separated by commas
    prop_height: int = Field(default=3, ge=1, le=8)  # the tallest prop, in blocks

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

    @property
    def prop_names(self) -> list[str]:
        names = [part.strip() for part in self.props.replace("\n", ",").split(",")]
        return [name for name in names if name][: scenery.MAX_PROPS]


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
    background: Path | None = None  # background.tscn
    layers: dict[str, Path] = field(default_factory=dict)  # "far"/"middle" → PNG
    props: dict[str, Path] = field(default_factory=dict)  # prop file name → PNG
    props_marked: Path | None = None
    preview: Path | None = None
    problems: list[str] = field(default_factory=list)  # extras that could not be made

    @property
    def export_folder(self) -> Path:
        return self.tileset.parent

    def summary(self) -> str:
        where = {"file": "your drawing", "earlier": "the drawing made earlier", "generated": "a new drawing"}[self.origin]
        text = f"12 building blocks of {self.recipe.tile_size} px from {where}"
        if self.origin == "generated" and self.tries > 1:
            text += f" (drawing {self.tries} was the first that could be cut)"
        text += "."
        if self.layers:
            text += f" {len(self.layers)} background layers."
        if self.props:
            text += f" {len(self.props)} props."
        return text

    def headline(self) -> str:
        parts = ["12 building blocks"]
        if self.layers:
            parts.append("background layers")
        if self.props:
            parts.append(f"{len(self.props)} props")
        joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        return joined + " ready for Godot."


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


def _style_lines(recipe: MapRecipe) -> list[str]:
    parts = ["Generate an image."]
    if recipe.style_references:
        parts.append(
            "The attached image shows a character from the same game. Match its art style, outline "
            "thickness, shading and colour palette. Do not draw the character."
        )
    return parts


def _place(recipe: MapRecipe) -> str:
    return recipe.place.strip().rstrip(".") or recipe.name


def far_prompt(recipe: MapRecipe) -> str:
    """The far layer: a wide, soft painting of the sky and the horizon."""
    view = recipe.far_scenery.strip().rstrip(".") or f"the sky and the far horizon of {_place(recipe)}"
    parts = _style_lines(recipe)
    parts.append(f"A wide 16:9 background painting for a 2D side-scrolling platformer level set in {_place(recipe)}.")
    parts.append(
        f"Show only what is far away: {view}. The bottom third is the far ground fading into haze; "
        "nothing stands close to the viewer."
    )
    parts.append(
        "Soft, slightly hazy colours with lower contrast than the foreground, so a character stays easy "
        "to see in front of it. Straight side view. The left and right edges continue into each other, "
        "with nothing large cut off at either edge."
    )
    if recipe.style_prompt.strip():
        parts.append(f"Art style: {recipe.style_prompt.strip().rstrip('.')}.")
    parts.append("No characters, no text, no frame, no border, no ground blocks or platforms.")
    return "\n\n".join(parts)


def middle_prompt(recipe: MapRecipe, color: str) -> str:
    """The middle layer: things standing on the bottom edge, on the screen colour."""
    name = SCREEN_COLORS.get(color, color)
    things = recipe.middle_scenery.strip().rstrip(".") or f"buildings, trees and rocks that belong in {_place(recipe)}"
    parts = _style_lines(recipe)
    parts.append(f"A wide 16:9 background layer for a 2D side-scrolling platformer level set in {_place(recipe)}.")
    parts.append(
        f"Draw a row of {things}, all standing on the bottom edge of the image, at different heights, "
        "with clear gaps of empty background between them. Leave empty background at the left and right "
        "edges too."
    )
    parts.append(
        "They are in the middle distance: slightly hazy colours, a little less detail and contrast than "
        "the foreground. Straight side view, flat, no perspective."
    )
    if recipe.style_prompt.strip():
        parts.append(f"Art style: {recipe.style_prompt.strip().rstrip('.')}.")
    parts.append(
        f"Background: plain flat pure {name} {color} everywhere else, including the sky, no gradient, no "
        f"ground strip, no shadows, no characters, no text. Do not use {name} anywhere on the things drawn."
    )
    return "\n\n".join(parts)


def props_prompt(recipe: MapRecipe, color: str) -> str:
    """Props: separate objects in one row, drawn to scale, on the screen colour."""
    name = SCREEN_COLORS.get(color, color)
    names = recipe.prop_names
    parts = _style_lines(recipe)
    parts.append(f"Game art for a 2D side-scrolling platformer level set in {_place(recipe)}.")
    if names:
        listed = "; ".join(f"{number}. {item}" for number, item in enumerate(names, start=1))
        parts.append(f"Draw these {len(names)} separate objects in one row, left to right, in this order: {listed}.")
    else:
        parts.append(
            "Draw five separate objects that belong in this place, in one row, such as a wall torch, a statue, "
            "a pot and a plant."
        )
    parts.append(
        "Each object stands upright, seen straight from the side, drawn to scale with the others. Wide empty "
        "space between them so none touch or overlap. Each one is complete, nothing cut off."
    )
    if recipe.style_prompt.strip():
        parts.append(f"Art style: {recipe.style_prompt.strip().rstrip('.')}.")
    parts.append(
        f"Background: plain flat pure {name} {color} everywhere around the objects, no gradient, no floor, no "
        f"shadows, no characters, no text. Do not use {name} anywhere on the objects."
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
    result = MapResult(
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
    refs = tuple(base / ref for ref in recipe.style_references[:1] if (base / ref).is_file())
    extras = _Extras(folder, out, res, refs, generator, not fresh, tries, say, cancel_event)
    if recipe.make_background:
        _make_background(recipe, extras, result)
    if recipe.make_props:
        _make_props(recipe, extras, result)
    if result.layers or result.props:
        _save_png(folder / PREVIEW_NAME, scene_preview(result, cut.tiles))
        result.preview = folder / PREVIEW_NAME
    say("Saved everything for Godot.")
    return result


# ----------------------------------------------------------------- extras


@dataclass
class _Extras:
    folder: Path
    out: Path
    res: str
    refs: tuple[Path, ...]
    generator: ImageGenerator | None
    reuse: bool
    tries: int
    say: Log
    cancel_event: threading.Event | None


def _draw_extra(extras: _Extras, name: str, prompt: str, label: str, check: Callable[[Image.Image], object]):
    """Draw (or reuse) one extra picture and return ``check(picture)``, drawing again if it fails."""
    path = extras.folder / name
    last: FrameDetectionError | None = None
    for attempt in range(1, extras.tries + 1):
        _check(extras.cancel_event)
        if extras.reuse and attempt == 1 and path.is_file():
            extras.say(f"{label}: reusing the drawing made earlier.")
        else:
            if extras.generator is None:
                raise GenerationError(f"{label}: not drawn yet, and drawing is off.")
            if attempt == 1:
                extras.say(f"{label}: asking for the drawing…")
            else:
                extras.say(f"{label}: asking for a new drawing (try {attempt} of {extras.tries})…")
            png = generate_with_retries(extras.generator, GenerationRequest(prompt, extras.refs), 1)
            _archive(path)
            atomic_write_bytes(path, png)
        _check(extras.cancel_event)
        extras.say(f"{label}: cutting the drawing…")
        with Image.open(path) as image:
            image.load()
            try:
                return check(image)
            except FrameDetectionError as exc:
                last = exc
                extras.say(f"{label}: that drawing could not be used: {exc}")
    raise FrameDetectionError(f"none of the drawings could be used. Last problem: {last}")


def _clear_pictures(folder: Path, *suffixes: str) -> None:
    """Remove pictures and scenes Komaya wrote here before (the folder is Komaya's own)."""
    if folder.is_dir():
        for path in folder.iterdir():
            if path.is_file() and path.suffix.lower() in suffixes:
                path.unlink()


def _make_background(recipe: MapRecipe, extras: _Extras, result: MapResult) -> None:
    middle_height = round(SCREEN_HEIGHT * MIDDLE_SHARE)
    try:
        far = _draw_extra(
            extras, FAR_NAME, far_prompt(recipe), "Background (far)",
            lambda image: scenery.far_layer(image, SCREEN_HEIGHT),
        )
        middle = _draw_extra(
            extras, MIDDLE_NAME, middle_prompt(recipe, screen_color_for(recipe)), "Background (middle)",
            lambda image: scenery.middle_layer(image, middle_height),
        )
    except (FrameDetectionError, GenerationError) as exc:
        problem = f"The background layers could not be made: {exc}"
        result.problems.append(problem)
        extras.say(problem)
        return
    for note in far.notes + middle.notes:
        extras.say(note)
    folder = extras.out / "background"
    folder.mkdir(parents=True, exist_ok=True)
    layers = {"far": far, "middle": middle}
    specs = []
    for key, layer in layers.items():
        path = folder / f"{key}.png"
        _save_png(path, layer.image)
        result.layers[key] = path
        width, height = layer.size
        top = 0 if key == "far" else round(SCREEN_HEIGHT * GROUND_SHARE) - height
        scroll = FAR_SCROLL if key == "far" else MIDDLE_SCROLL
        specs.append(godot_scenery.LayerSpec(key.title(), f"{extras.res}/background/{path.name}", width, height, scroll, top))
    scene = folder / "background.tscn"
    atomic_write_text(scene, godot_scenery.build_background_scene(specs))
    result.background = scene
    extras.say("Background: saved two repeating layers and background.tscn.")


def _prop_files(recipe: MapRecipe, count: int) -> tuple[list[str], str | None]:
    names = recipe.prop_names
    note = None
    if names and len(names) != count:
        note = f"Asked for {len(names)} props but found {count}, so they are numbered."
    if not names or len(names) != count:
        names = [f"prop {number}" for number in range(1, count + 1)]
    files, seen = [], set()
    for number, name in enumerate(names, start=1):
        stem = slugify(name, fallback=f"prop-{number}")
        while stem in seen:
            stem = f"{stem}-{number}"
        seen.add(stem)
        files.append(stem)
    return files, note


def _make_props(recipe: MapRecipe, extras: _Extras, result: MapResult) -> None:
    tallest = recipe.prop_height * recipe.tile_size
    try:
        cut = _draw_extra(
            extras, PROPS_NAME, props_prompt(recipe, screen_color_for(recipe)), "Props",
            lambda image: scenery.cut_props(image, tallest),
        )
    except (FrameDetectionError, GenerationError) as exc:
        problem = f"The props could not be made: {exc}"
        result.problems.append(problem)
        extras.say(problem)
        return
    files, note = _prop_files(recipe, len(cut.props))
    for line in cut.notes + ([note] if note else []):
        result.notes.append(line)
        extras.say(line)
    with Image.open(extras.folder / PROPS_NAME) as image:
        image.load()
        marked = scenery.mark_props(image, cut)
    _save_png(extras.folder / PROPS_MARKED_NAME, marked)
    result.props_marked = extras.folder / PROPS_MARKED_NAME
    folder = extras.out / "props"
    folder.mkdir(parents=True, exist_ok=True)
    _clear_pictures(folder, ".png", ".tscn")
    for stem, prop in zip(files, cut.props):
        path = folder / f"{stem}.png"
        _save_png(path, prop.image)
        width, height = prop.image.size
        atomic_write_text(
            folder / f"{stem}.tscn",
            godot_scenery.build_prop_scene(f"{extras.res}/props/{path.name}", stem, width, height),
        )
        result.props[stem] = path
    extras.say(f"Props: saved {len(cut.props)} props, each with its own scene.")


def scene_preview(result: MapResult, tiles: dict[str, Image.Image]) -> Image.Image:
    """One screen of the level: the layers, a strip of ground and the props standing on it."""
    width, height = godot_scenery.SCREEN_WIDTH, SCREEN_HEIGHT
    canvas = Image.new("RGBA", (width, height), (36, 40, 56, 255))
    ground = round(height * GROUND_SHARE)
    for key in ("far", "middle"):
        path = result.layers.get(key)
        if path is None:
            continue
        with Image.open(path) as opened:
            layer = opened.convert("RGBA")
        top = 0 if key == "far" else ground - layer.height
        for left in range(0, width, layer.width):
            canvas.alpha_composite(layer, (left, top))
    size = result.recipe.tile_size
    for row, top in enumerate(range(ground, height, size)):
        tile = tiles["top" if row == 0 else "middle"].convert("RGBA")
        for left in range(0, width, size):
            canvas.alpha_composite(tile, (left, top))
    if result.props:
        step = width / (len(result.props) + 1)
        for number, path in enumerate(result.props.values(), start=1):
            with Image.open(path) as opened:
                prop = opened.convert("RGBA")
            left = round(step * number - prop.width / 2)
            canvas.alpha_composite(prop, (max(0, min(width - prop.width, left)), max(0, ground - prop.height)))
    return canvas.convert("RGB")


__all__ = [
    "DEFAULT_TILE",
    "MAPS_DIR",
    "MapCancelled",
    "MapRecipe",
    "MapResult",
    "SavedMap",
    "export_folder",
    "far_prompt",
    "middle_prompt",
    "props_prompt",
    "scene_preview",
    "import_drawing",
    "list_maps",
    "recipe_path",
    "run_map",
    "save_recipe",
    "screen_color_for",
    "tiles_prompt",
    "work_folder",
]
