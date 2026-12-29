"""Animation Studio review tools: pixel-perfect scaling, onion skin, ground
line, shortcuts. Pure logic and rendering only (no Flet window)."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw

from animation_factory.features.preview.controller import (
    onion_neighbours,
    shortcut_action,
)
from animation_factory.features.preview.state import (
    PreviewPreferences,
    default_pixel_perfect,
)
from animation_factory.ui.components.thumbnails import (
    ONION_NEXT_TINT,
    ONION_PREVIOUS_TINT,
    ground_row,
    render_studio_frame,
    studio_scale,
)

W, H = 760, 460


def _decode(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


def _sprite(x: int = 4, bottom: int = 28) -> Image.Image:
    image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([x, bottom - 10, x + 5, bottom - 1], fill=(250, 250, 250, 255))
    return image


# ----------------------------------------------------------------- scaling


def test_pixel_perfect_scale_snaps_to_whole_numbers() -> None:
    smooth = studio_scale((128, 128), width=W, height=H)
    crisp = studio_scale((128, 128), width=W, height=H, pixel_perfect=True)
    assert 3.3 < smooth < 3.4
    assert crisp == 3.0
    assert studio_scale((128, 128), width=W, height=H, zoom=2.0, pixel_perfect=True) == 6.0
    # Downscaling large art stays smooth/fractional either way.
    big = studio_scale((2000, 2000), width=W, height=H, pixel_perfect=True)
    assert big < 1.0


def test_pixel_perfect_render_has_no_blended_edge_pixels() -> None:
    sprite = _sprite()
    common = dict(width=W, height=H, background="color", background_color="#000000")
    crisp = _decode(render_studio_frame(sprite, pixel_perfect=True, **common))
    smooth = _decode(render_studio_frame(sprite, pixel_perfect=False, **common))

    def grey_levels(array: np.ndarray) -> set[int]:
        # Exclude the faint frame-bounds marker colour (blue channel tinted).
        neutral = array[(array[..., 0] == array[..., 1]) & (array[..., 1] == array[..., 2])]
        return set(np.unique(neutral[..., 0]).tolist())

    assert grey_levels(crisp) <= {0, 250}
    assert len(grey_levels(smooth)) > 2  # LANCZOS produces in-between greys


def test_default_pixel_perfect_follows_frame_size() -> None:
    assert default_pixel_perfect(128, 128) is True
    assert default_pixel_perfect(256, 64) is True
    assert default_pixel_perfect(640, 512) is False
    assert PreviewPreferences().pixel_perfect is None


# -------------------------------------------------------------- onion skin


def test_onion_neighbours_wrap_when_looping() -> None:
    assert onion_neighbours(0, 6, depth=1, loop=True) == [(5, -1, 0.42), (1, 1, 0.42)]
    two = onion_neighbours(0, 6, depth=2, loop=True)
    # Farthest first so nearest ghosts draw on top.
    assert [item[:2] for item in two] == [(4, -2), (2, 2), (5, -1), (1, 1)]


def test_onion_neighbours_stop_at_ends_when_playing_once() -> None:
    assert onion_neighbours(0, 6, depth=2, loop=False) == [(2, 2, 0.22), (1, 1, 0.42)]
    assert onion_neighbours(5, 6, depth=1, loop=False) == [(4, -1, 0.42)]


def test_onion_neighbours_never_duplicate_or_ghost_self() -> None:
    assert onion_neighbours(0, 1, depth=2, loop=True) == []
    assert onion_neighbours(0, 4, depth=0, loop=True) == []
    # 3 frames, depth 2, looping: ±2 wraps onto ±1 neighbours; no repeats.
    targets = [item[0] for item in onion_neighbours(1, 3, depth=2, loop=True)]
    assert sorted(targets) == [0, 2]
    assert onion_neighbours(1, 3, depth=9, loop=True)  # depth is clamped


def test_onion_render_tints_previous_red_and_next_green() -> None:
    current = _sprite(x=13)
    previous = _sprite(x=3)
    later = _sprite(x=23)
    data = render_studio_frame(
        current,
        width=W,
        height=H,
        background="color",
        background_color="#000000",
        pixel_perfect=True,
        onion=[(previous, ONION_PREVIOUS_TINT, 0.6), (later, ONION_NEXT_TINT, 0.6)],
    )
    array = _decode(data).astype(int)
    scale = int(studio_scale((32, 32), width=W, height=H, pixel_perfect=True))
    left = (W - 32 * scale) // 2
    top = (H - 32 * scale) // 2
    row = top + 22 * scale

    def at(x: int) -> np.ndarray:
        return array[row, left + x * scale + 1]

    prev_px, cur_px, next_px = at(5), at(15), at(25)
    assert prev_px[0] > prev_px[1] and prev_px[0] > prev_px[2]
    assert next_px[1] > next_px[0] and next_px[1] > next_px[2]
    assert (cur_px == 250).all()


def test_onion_ignores_ghosts_of_a_different_size() -> None:
    current = _sprite()
    odd = Image.new("RGBA", (10, 10), (255, 0, 0, 255))
    plain = render_studio_frame(current, width=W, height=H)
    with_bad = render_studio_frame(
        current, width=W, height=H, onion=[(odd, ONION_PREVIOUS_TINT, 0.5)]
    )
    assert np.array_equal(_decode(plain), _decode(with_bad))


# ------------------------------------------------------------- ground line


def test_ground_row_finds_lowest_contact_across_frames() -> None:
    frames = [_sprite(bottom=26), _sprite(bottom=30), _sprite(bottom=28)]
    assert ground_row(frames) == 30
    assert ground_row([Image.new("RGBA", (8, 8), (0, 0, 0, 0))]) is None
    # Faint antialias fringe below the threshold does not count as contact.
    fringe = _sprite(bottom=20)
    fringe.putpixel((5, 31), (255, 255, 255, 8))
    assert ground_row([fringe]) == 20


def test_ground_line_is_drawn_at_the_contact_row() -> None:
    sprite = _sprite(bottom=28)
    common = dict(
        width=W, height=H, background="color", background_color="#000000", pixel_perfect=True
    )
    with_line = _decode(render_studio_frame(sprite, ground_y=28, **common)).astype(int)
    without = _decode(render_studio_frame(sprite, **common)).astype(int)
    scale = int(studio_scale((32, 32), width=W, height=H, pixel_perfect=True))
    top = (H - 32 * scale) // 2
    line_y = top + 28 * scale
    diff_rows = np.nonzero(np.abs(with_line - without).sum(axis=(1, 2)))[0]
    assert diff_rows.tolist() == [line_y]
    # Amber guide colour.
    pixel = with_line[line_y, W // 2 + 30]
    assert pixel[0] > pixel[2] and pixel[1] > pixel[2]


# ---------------------------------------------------------------- shortcuts


def test_shortcut_actions() -> None:
    assert shortcut_action(" ") == "toggle_play"
    assert shortcut_action("k") == "toggle_play"
    assert shortcut_action("Arrow Left") == "previous"
    assert shortcut_action("Arrow Right", shift=True) == "next"
    assert shortcut_action(".") == "next"
    assert shortcut_action("Home") == "first"
    assert shortcut_action("End") == "last"
    assert shortcut_action("o") == "onion"
    assert shortcut_action("G") == "ground"
    assert shortcut_action("p") == "pixel"
    assert shortcut_action("X") is None


def test_shortcuts_ignore_app_and_os_chords() -> None:
    assert shortcut_action(" ", meta=True) is None
    assert shortcut_action("o", ctrl=True) is None
    assert shortcut_action("Arrow Left", alt=True) is None


# ------------------------------------------------------- timeline stepping


def test_position_tracks_the_playback_step_for_ping_pong() -> None:
    from animation_factory.core.models import PlaybackDirection
    from animation_factory.features.preview.controller import PreviewController

    controller = PreviewController(4, fps=10, loop=True, direction=PlaybackDirection.PING_PONG)
    assert controller.sequence == (0, 1, 2, 3, 2, 1)
    # Frame 2 appears twice; scrubbing to the return step keeps that position.
    assert controller.set_step(4) == 2
    assert controller.position == 4
    assert controller.set_current_frame(2) == 2
    assert controller.position == 2  # first occurrence
    controller.play(0.0)
    controller.update(0.35)  # 3.5 steps later
    assert controller.position == 5 and controller.current_frame == 1


def test_set_step_clamps_and_pauses_playback() -> None:
    from animation_factory.features.preview.controller import PreviewController

    controller = PreviewController(3, fps=10, loop=False)
    controller.play(0.0)
    assert controller.set_step(99, now=0.05) == 2
    assert controller.is_playing is False
    assert controller.set_step(-5) == 0
    assert PreviewController(0).set_step(3) == 0


def test_stage_render_is_transparent_outside_the_frame() -> None:
    sprite = _sprite()
    data = render_studio_frame(sprite, width=W, height=H, pixel_perfect=True, stage=True)
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    scale = int(studio_scale((32, 32), width=W, height=H, pixel_perfect=True))
    left = (W - 32 * scale) // 2
    top = (H - 32 * scale) // 2
    assert image.getpixel((2, 2))[3] == 0  # stage shows through
    assert image.getpixel((left + 1, top + 1))[3] == 255  # checkerboard inside the frame
