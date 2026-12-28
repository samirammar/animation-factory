"""Image validation, metadata inspection, and natural sorting."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from PIL import Image, UnidentifiedImageError

from .errors import ImageLoadError

SUPPORTED_IMAGE_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
FILE_PICKER_IMAGE_EXTENSIONS: tuple[str, ...] = tuple(
    extension.lstrip(".") for extension in SUPPORTED_IMAGE_EXTENSIONS
)
SUPPORTED_PILLOW_FORMATS: frozenset[str] = frozenset({"PNG", "JPEG", "WEBP", "TIFF"})


@dataclass(frozen=True)
class ImageInfo:
    """Basic, non-mutating description of a readable image file."""

    path: Path
    width: int
    height: int
    format: str
    mode: str
    has_alpha: bool


def is_supported_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS


def natural_sort_key(value: str | Path) -> tuple[tuple[int, object], ...]:
    """Sort key that orders ``frame_2`` before ``frame_10``.

    Text segments compare case-insensitively; numeric segments compare as
    integers. Tokens are tagged so non-matching filename patterns never raise
    ``TypeError`` while comparing.
    """
    text = Path(value).name if isinstance(value, Path) else str(value)
    parts = re.split(r"(\d+)", text)
    key: list[tuple[int, object]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.casefold()))
    key.append((2, text.casefold()))
    return tuple(key)


def inspect_image(path: str | Path) -> ImageInfo:
    """Read image metadata, raising :class:`ImageLoadError` on any problem."""
    image_path = Path(path).expanduser()
    if not image_path.is_file():
        raise ImageLoadError(f"Image file not found: {image_path}")
    if not is_supported_image(image_path):
        suffix = image_path.suffix or "(no extension)"
        raise ImageLoadError(
            f"Unsupported image type '{suffix}' for '{image_path.name}'. "
            "Supported formats: PNG, JPG/JPEG, WEBP, TIFF."
        )
    try:
        with Image.open(image_path) as image:
            image.load()
            image_format = (image.format or "").upper()
            if image_format not in SUPPORTED_PILLOW_FORMATS:
                raise ImageLoadError(
                    f"Unsupported image format '{image_format or 'unknown'}' in '{image_path.name}'."
                )
            width, height = image.size
            if width < 1 or height < 1:
                raise ImageLoadError(f"Image '{image_path.name}' has no pixels.")
            mode = image.mode
            has_alpha = (
                "A" in image.getbands()
                or mode in ("RGBA", "LA", "PA")
                or "transparency" in image.info
            )
            return ImageInfo(
                path=image_path,
                width=width,
                height=height,
                format=image_format,
                mode=mode,
                has_alpha=has_alpha,
            )
    except ImageLoadError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageLoadError(f"Could not read image '{image_path.name}': {exc}") from exc


def open_image(path: str | Path) -> Image.Image:
    """Open and fully decode an image without modifying the file."""
    image_path = Path(path).expanduser()
    if not image_path.is_file():
        raise ImageLoadError(f"Image file not found: {image_path}")
    if not is_supported_image(image_path):
        suffix = image_path.suffix or "(no extension)"
        raise ImageLoadError(
            f"Unsupported image type '{suffix}' for '{image_path.name}'. "
            "Supported formats: PNG, JPG/JPEG, WEBP, TIFF."
        )
    try:
        with Image.open(image_path) as image:
            image.load()
            image_format = (image.format or "").upper()
            if image_format not in SUPPORTED_PILLOW_FORMATS:
                raise ImageLoadError(
                    f"Unsupported image format '{image_format or 'unknown'}' in '{image_path.name}'."
                )
            # Fully decoded by load(); returning it avoids a redundant full-frame
            # copy. Each call opens a fresh image, so callers stay independent.
            return image
    except ImageLoadError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageLoadError(f"Could not read image '{image_path.name}': {exc}") from exc


def load_rgba(path: str | Path) -> Image.Image:
    """Load an image and convert it to RGBA, preserving pixel values."""
    image = open_image(path)
    return image if image.mode == "RGBA" else image.convert("RGBA")


def list_images_in_folder(folder: str | Path) -> list[Path]:
    """Return supported image files directly inside ``folder`` in natural order."""
    directory = Path(folder).expanduser()
    if not directory.is_dir():
        raise ImageLoadError(f"Image folder not found: {directory}")
    images = [
        child
        for child in directory.iterdir()
        if child.is_file() and is_supported_image(child)
    ]
    return sorted(images, key=natural_sort_key)


def sort_image_paths(paths: Sequence[str | Path]) -> list[Path]:
    """Sort image paths naturally by file name, preserving nothing else."""
    return sorted((Path(path) for path in paths), key=natural_sort_key)
