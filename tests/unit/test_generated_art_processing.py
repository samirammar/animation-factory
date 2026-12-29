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
    out = np.asarray(apply_background_removal(image, mode="screen", color="#00FF00"))
    assert out[100, 100, 3] == 0  # enclosed gap is cleared
    assert out[5, 5, 3] == 0  # outside is cleared
    assert out[60, 60, 3] == 255 and tuple(out[60, 60, :3]) == (150, 90, 60)
    edge = out[41, 100]
    assert edge[3] == 255 and edge[1] == 150 + 12  # spill pulled back


def test_green_screen_drops_small_specks() -> None:
    image = _green_frame((40, 40, 160, 160))
    ImageDraw.Draw(image).rectangle((2, 2, 5, 5), fill=(200, 0, 0, 255))
    out = np.asarray(apply_background_removal(image, mode="screen", color="#00FF00"))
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


def test_screen_key_works_with_magenta() -> None:
    image = Image.new("RGBA", (200, 200), (255, 0, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 160, 160), fill=(40, 200, 60, 255))  # a green character
    draw.rectangle((80, 80, 120, 120), fill=(255, 0, 255, 255))
    out = np.asarray(apply_background_removal(image, mode="screen", color="#FF00FF"))
    assert out[100, 100, 3] == 0 and out[5, 5, 3] == 0
    assert out[60, 60, 3] == 255 and tuple(out[60, 60, :3]) == (40, 200, 60)


def _character(fill: tuple[int, int, int]) -> Image.Image:
    image = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((20, 20, 100, 100), fill=(*fill, 255))
    return image


def test_screen_color_avoids_the_character_colors() -> None:
    from animation_factory.processing.background import choose_screen_color

    assert choose_screen_color([_character((40, 220, 60))]) != "#00FF00"  # green character
    assert choose_screen_color([_character((40, 60, 230))]) == "#00FF00"  # blue character
    assert choose_screen_color([_character((230, 40, 220))]) == "#00FF00"  # magenta character
    assert choose_screen_color([]) == "#00FF00"


def test_screen_color_ignores_an_opaque_reference_backdrop() -> None:
    from animation_factory.processing.background import choose_screen_color

    image = Image.new("RGBA", (120, 120), (0, 255, 0, 255))  # character art on green
    ImageDraw.Draw(image).rectangle((20, 20, 100, 100), fill=(200, 150, 120, 255))
    assert choose_screen_color([image]) == "#00FF00"
