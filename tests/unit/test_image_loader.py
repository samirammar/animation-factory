from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from animation_factory.processing.errors import ImageLoadError
from animation_factory.processing.image_loader import (
    inspect_image,
    is_supported_image,
    list_images_in_folder,
    load_rgba,
    natural_sort_key,
    open_image,
    sort_image_paths,
)


def _save_rgba(path: Path, size: tuple[int, int] = (12, 8)) -> None:
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.putpixel((1, 1), (255, 80, 20, 180))
    image.putpixel((4, 5), (30, 200, 120, 255))
    if path.suffix.lower() == ".webp":
        image.save(path, format="WEBP", lossless=True)
    else:
        image.save(path)


@pytest.mark.parametrize(
    ("filename", "fmt"),
    [("a.png", "PNG"), ("a.webp", "WEBP"), ("a.tiff", "TIFF")],
)
def test_lossless_formats_load_with_alpha(tmp_path: Path, filename: str, fmt: str) -> None:
    path = tmp_path / filename
    _save_rgba(path)
    info = inspect_image(path)
    assert info.format == fmt
    assert (info.width, info.height) == (12, 8)
    assert info.has_alpha is True

    rgba = load_rgba(path)
    assert rgba.mode == "RGBA"
    assert rgba.getpixel((0, 0)) == (0, 0, 0, 0)
    assert rgba.getpixel((1, 1)) == (255, 80, 20, 180)


def test_jpeg_is_supported_without_alpha(tmp_path: Path) -> None:
    path = tmp_path / "sheet.jpg"
    Image.new("RGB", (20, 10), (200, 100, 50)).save(path, format="JPEG")
    info = inspect_image(path)
    assert info.format == "JPEG"
    assert info.mode == "RGB"
    assert info.has_alpha is False
    assert load_rgba(path).mode == "RGBA"


def test_inspect_rejects_missing_unsupported_and_corrupt_files(tmp_path: Path) -> None:
    with pytest.raises(ImageLoadError, match="not found"):
        inspect_image(tmp_path / "missing.png")

    bmp = tmp_path / "image.bmp"
    Image.new("RGB", (4, 4)).save(bmp)
    assert is_supported_image(bmp) is False
    with pytest.raises(ImageLoadError, match="Unsupported image type"):
        inspect_image(bmp)

    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"this is not a png")
    with pytest.raises(ImageLoadError, match="Could not read image"):
        inspect_image(corrupt)
    with pytest.raises(ImageLoadError, match="Could not read image"):
        open_image(corrupt)


def test_open_image_returns_independent_copy(tmp_path: Path) -> None:
    path = tmp_path / "a.png"
    _save_rgba(path)
    first = open_image(path)
    second = open_image(path)
    first.putpixel((0, 0), (1, 2, 3, 255))
    assert second.getpixel((0, 0)) == (0, 0, 0, 0)


def test_natural_sorting_orders_numbers_numerically() -> None:
    names = ["frame_10.png", "frame_2.png", "frame_1.png", "Frame_3.png", "frame_02.png"]
    assert sorted(names, key=natural_sort_key) == [
        "frame_1.png",
        "frame_02.png",
        "frame_2.png",
        "Frame_3.png",
        "frame_10.png",
    ]

    paths = [Path(name) for name in names]
    assert [path.name for path in sort_image_paths(paths)] == [
        "frame_1.png",
        "frame_02.png",
        "frame_2.png",
        "Frame_3.png",
        "frame_10.png",
    ]


def test_natural_sorting_handles_digits_and_letters_at_any_position() -> None:
    names = ["2_walk.png", "10_walk.png", "a.png", "01.png"]
    ordered = sorted(names, key=natural_sort_key)
    assert ordered == ["01.png", "2_walk.png", "10_walk.png", "a.png"]


def test_list_images_in_folder_filters_and_sorts(tmp_path: Path) -> None:
    _save_rgba(tmp_path / "frame_10.png")
    _save_rgba(tmp_path / "frame_2.png")
    _save_rgba(tmp_path / "frame_1.png")
    (tmp_path / "notes.txt").write_text("ignore me", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    _save_rgba(nested / "hidden.png")

    found = list_images_in_folder(tmp_path)

    assert [path.name for path in found] == ["frame_1.png", "frame_2.png", "frame_10.png"]
    with pytest.raises(ImageLoadError, match="not found"):
        list_images_in_folder(tmp_path / "missing")
