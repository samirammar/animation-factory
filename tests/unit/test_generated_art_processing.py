"""Green-screen keying and character-size matching for generated art."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from animation_factory.processing.background import apply_background_removal
from animation_factory.processing.normalization import (
    NormalizationSpec,
    match_character_size,
    normalize_frames,
)


def _green_frame(box: tuple[int, int, int, int]) -> Image.Image:
    image = Image.new("RGBA", (200, 200), (0, 255, 0, 255))
    ImageDraw.Draw(image).rectangle(box, fill=(150, 90, 60, 255))
    return image


def test_green_screen_removes_enclosed_green_and_spill() -> None:
    image = _green_frame((40, 40, 160, 160))
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 80, 120, 120), fill=(0, 255, 0, 255))  # a gap inside the figure
    draw.rectangle((40, 40, 160, 42), fill=(150, 175, 120, 255))  # green-tinted edge
    out = np.asarray(apply_background_removal(image, mode="green_screen"))
    assert out[100, 100, 3] == 0  # enclosed gap is cleared
    assert out[5, 5, 3] == 0  # outside is cleared
    assert out[60, 60, 3] == 255 and tuple(out[60, 60, :3]) == (150, 90, 60)
    edge = out[41, 100]
    assert edge[3] == 255 and edge[1] == 150 + 12  # spill pulled back


def test_green_screen_drops_small_specks() -> None:
    image = _green_frame((40, 40, 160, 160))
    ImageDraw.Draw(image).rectangle((2, 2, 5, 5), fill=(200, 0, 0, 255))
    out = np.asarray(apply_background_removal(image, mode="green_screen"))
    assert out[3, 3, 3] == 0


def _figure(size: int) -> Image.Image:
    image = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((10, 10, 10 + size, 10 + size * 2), fill=(200, 0, 0, 255))
    return image


def _area(image: Image.Image) -> int:
    return int((np.asarray(image.getchannel("A")) > 127).sum())


def test_match_mode_evens_out_character_size() -> None:
    frames = [_figure(40), _figure(50), _figure(60)]
    spec = NormalizationSpec(width=128, height=128, scale_mode="match", allow_upscale=True)
    out = normalize_frames(frames, spec).images
    areas = [_area(image) for image in out]
    assert max(areas) / min(areas) < 1.06
    # Fit mode keeps the drawn difference.
    fit = normalize_frames(frames, NormalizationSpec(128, 128, "fit", True)).images
    fit_areas = [_area(image) for image in fit]
    assert max(fit_areas) / min(fit_areas) > 2


def test_match_mode_leaves_other_modes_alone() -> None:
    frames = [_figure(40), _figure(60)]
    assert match_character_size(frames, NormalizationSpec(64, 64, "fit")) == frames
