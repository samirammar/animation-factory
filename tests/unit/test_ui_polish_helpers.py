"""Small pure helpers added during the app-wide design pass."""

from __future__ import annotations

import io

from PIL import Image

from animation_factory.features.characters.view import filmstrip_indices
from animation_factory.ui.components.thumbnails import render_thumbnail


def test_filmstrip_indices_keeps_every_frame_when_short() -> None:
    assert filmstrip_indices(0) == []
    assert filmstrip_indices(4, limit=10) == [0, 1, 2, 3]


def test_filmstrip_indices_samples_evenly_with_first_and_last() -> None:
    picked = filmstrip_indices(60, limit=10)
    assert len(picked) == 10
    assert picked[0] == 0 and picked[-1] == 59
    assert picked == sorted(set(picked))


def test_transparent_thumbnail_leaves_corners_clear() -> None:
    sprite = Image.new("RGBA", (10, 20), (200, 50, 50, 255))
    data = render_thumbnail(sprite, size=36, checkerboard=False, transparent=True)
    thumb = Image.open(io.BytesIO(data)).convert("RGBA")
    assert thumb.size == (36, 36)
    assert thumb.getpixel((0, 0))[3] == 0
    assert thumb.getpixel((18, 18))[3] == 255


def test_default_thumbnail_is_still_opaque() -> None:
    sprite = Image.new("RGBA", (10, 20), (0, 0, 0, 0))
    thumb = Image.open(io.BytesIO(render_thumbnail(sprite, size=36))).convert("RGBA")
    assert thumb.getpixel((0, 0))[3] == 255


def test_brand_assets_ship_with_the_package() -> None:
    from animation_factory.core.constants import APP_NAME
    from animation_factory.ui.brand import ASSETS_DIR, mark_bytes

    assert APP_NAME == "Komaya"
    for name in ("icon.png", "favicon.png", "mark-64.png"):
        assert (ASSETS_DIR / name).is_file(), name
    mark = Image.open(io.BytesIO(mark_bytes()))
    assert mark.size == (64, 64)


def test_segmented_value_reads_lists_and_sets() -> None:
    from types import SimpleNamespace

    from animation_factory.ui.components.primitives import segmented_value

    assert segmented_value(SimpleNamespace(selected=["api"])) == "api"
    assert segmented_value(SimpleNamespace(selected={"browser"})) == "browser"
    assert segmented_value(SimpleNamespace(selected=set()), "x") == "x"
