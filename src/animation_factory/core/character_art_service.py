"""Design a character with the image route chosen in Settings.

The user describes the character in words; the image model draws one
full-body, side-view, standing pose on a flat screen colour. Komaya keys the
colour out, trims the picture and, once the user accepts it, adds it as the
character's reference image. That standing pose is also the first frame the
video route animates, so one good drawing feeds every clip.

Both files are kept in ``sources/characters/<id>/generated/``: the drawing
as it came back (on its screen colour) and the transparent version.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image

from ..processing.background import SCREEN_COLORS, remove_screen_color
from . import character_service
from .constants import SOURCES_DIR
from .generation_service import (
    GenerationError,
    GenerationRequest,
    ImageGenerator,
    generate_with_retries,
)
from .models import Project, normalize_hex_color
from .project_manager import ProjectValidationError

GENERATED_FOLDER = "generated"
CHARACTER_POSE = (
    "One character only, full body from head to feet, seen from the side and facing right, "
    "standing in a relaxed neutral pose with the arms slightly away from the body and both feet "
    "on the ground. The whole figure is in the picture with empty space all around it."
)
# Colour words that would vanish on a screen of the same colour.
_CLASHES = {
    "#00FF00": ("green", "lime", "emerald", "olive", "jade", "mint", "leaf", "frog", "goblin", "orc"),
    "#FF00FF": ("magenta", "pink", "purple", "violet", "fuchsia", "lilac"),
    "#0000FF": ("blue", "navy", "azure", "cobalt", "sapphire"),
}
Log = Callable[[str], None]


@dataclass(frozen=True)
class CharacterArt:
    """One drawing: as returned (``original``) and keyed (``transparent``)."""

    original: Path
    transparent: Path
    color: str


def pick_screen_color(description: str, style: str = "") -> str:
    """The screen colour least likely to clash with the colours the text names."""
    text = f"{description} {style}".casefold()
    words = set(re.findall(r"[a-z]+", text))
    for color in SCREEN_COLORS:
        if not any(word in words or word + "s" in words for word in _CLASHES[color]):
            return color
    return "#00FF00"


def character_prompt(description: str, style: str, color: str) -> str:
    name = SCREEN_COLORS[color]
    parts = [
        "Generate an image.",
        f"A 2D game character: {description.strip().rstrip('.')}.",
        CHARACTER_POSE,
    ]
    if style.strip():
        parts.append(f"Art style: {style.strip().rstrip('.')}.")
    parts.append(
        f"Background: plain flat pure {name} {color} everywhere around the character, no ground, "
        f"no shadow, no gradient, no text, nothing else in the image. Do not use {name} anywhere "
        "on the character."
    )
    return " ".join(parts)


def _folder(project: Project, character_id: str) -> Path:
    assert project.directory is not None
    return project.directory / SOURCES_DIR / "characters" / character_id / GENERATED_FOLDER


def generate_character_art(
    project: Project,
    character_id: str,
    description: str,
    generator: ImageGenerator,
    *,
    style: str = "",
    screen_color: str = "auto",
    attempts: int = 3,
    log: Log | None = None,
) -> CharacterArt:
    """Draw the character and key it out. Nothing is added to the character yet."""
    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    character = character_service.get_character(project, character_id)
    if not description.strip():
        raise ProjectValidationError("Describe the character first, such as what they wear and carry.")
    if screen_color == "auto":
        color = pick_screen_color(description, style)
    else:
        color = normalize_hex_color(screen_color)
        if color not in SCREEN_COLORS:
            raise ProjectValidationError("The background must be green, magenta or blue.")
    if log:
        log(f"Drawing {character.name} on {SCREEN_COLORS[color]}…")
    png = generate_with_retries(
        generator, GenerationRequest(character_prompt(description, style, color)), attempts
    )
    with Image.open(io.BytesIO(png)) as raw:
        image = raw.convert("RGBA")
    keyed = remove_screen_color(image, color)
    box = keyed.getchannel("A").point(lambda a: 255 if a > 127 else 0).getbbox()
    if box is None or (box[2] - box[0]) * (box[3] - box[1]) < 0.01 * image.width * image.height:
        raise GenerationError(
            f"The drawing came back without a clear character on {SCREEN_COLORS[color]}. Try again, "
            "or pick another background color."
        )
    margin = max(8, (box[3] - box[1]) // 20)
    trimmed = keyed.crop(
        (max(0, box[0] - margin), max(0, box[1] - margin), min(image.width, box[2] + margin), min(image.height, box[3] + margin))
    )
    folder = _folder(project, character_id)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    original = folder / f"look_{stamp}.png"
    transparent = folder / f"look_{stamp}_transparent.png"
    for path, picture in ((original, image), (transparent, trimmed)):
        tmp = path.with_suffix(".part")
        picture.save(tmp, format="PNG")
        tmp.replace(path)
    return CharacterArt(original, transparent, color)


def use_character_art(
    project: Project, character_id: str, art: CharacterArt, *, replace: bool = False
) -> str:
    """Make the keyed drawing the character's first reference image.

    The first reference is where clip videos start. With ``replace`` the
    other reference images are taken off the character (their files stay on
    disk); otherwise they follow it. Returns the project-relative path.
    """
    character = character_service.get_character(project, character_id)
    if replace:
        for relative in list(character.reference_images):
            character_service.remove_reference_image(project, character_id, relative)
    added = character_service.import_reference_images(project, character_id, [art.transparent])
    character = character_service.get_character(project, character_id)
    relative = added[0] if added else character.reference_images[-1]
    character.reference_images = [relative, *(p for p in character.reference_images if p != relative)]
    return relative
