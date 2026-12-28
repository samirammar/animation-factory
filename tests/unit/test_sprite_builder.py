from __future__ import annotations

import pytest
from PIL import Image

from animation_factory.processing.errors import SpriteSheetError
from animation_factory.processing.sprite_builder import (
    LAYOUT_GRID,
    LAYOUT_HORIZONTAL,
    LAYOUT_VERTICAL,
    MAX_SHEET_PIXELS,
    SheetFrameInput,
    SpriteSheetSpec,
    build_sprite_sheet,
    compute_sheet_layout,
    next_power_of_two,
)


def _frame(frame_id: str, width: int, height: int, seed: int) -> SheetFrameInput:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (
                (seed * 37 + x * 11) % 256,
                (seed * 53 + y * 17) % 256,
                (seed * 71 + x + y) % 256,
                255 if (x + y + seed) % 5 else 90,
            )
    return SheetFrameInput(frame_id=frame_id, image=image)


def _assert_sheet_pixels_exact(frames: list[SheetFrameInput], layout) -> None:
    sheet = Image.new("RGBA", (layout.width, layout.height), (0, 0, 0, 0))
    for frame, rect in zip(frames, layout.rects):
        sheet.paste(frame.image, (rect.x, rect.y))
        assert rect.frame_id == frame.frame_id
        assert (
            sheet.crop((rect.x, rect.y, rect.x + rect.w, rect.y + rect.h))
            .tobytes()
            == frame.image.convert("RGBA").tobytes()
        )
    assert sheet.size == (layout.width, layout.height)
    # No two rectangles overlap.
    for i, first in enumerate(layout.rects):
        for second in layout.rects[i + 1 :]:
            assert (
                first.x + first.w <= second.x
                or second.x + second.w <= first.x
                or first.y + first.h <= second.y
                or second.y + second.h <= first.y
            )


def test_next_power_of_two() -> None:
    assert [next_power_of_two(value) for value in (1, 2, 3, 4, 5, 17)] == [1, 2, 4, 4, 8, 32]
    with pytest.raises(SpriteSheetError):
        next_power_of_two(0)


def test_horizontal_layout_with_spacing_and_margins() -> None:
    frames = [_frame("a", 4, 3, 1), _frame("b", 5, 2, 2), _frame("c", 4, 4, 3)]
    spec = SpriteSheetSpec(
        layout=LAYOUT_HORIZONTAL,
        spacing_x=2,
        spacing_y=1,
        margin_left=3,
        margin_top=1,
        margin_right=2,
        margin_bottom=4,
    )
    layout = compute_sheet_layout(frames, spec)
    assert (layout.columns, layout.rows) == (3, 1)
    assert (layout.cell_width, layout.cell_height) == (5, 4)
    assert layout.width == 3 + 3 * 5 + 2 * 2 + 2  # 24
    assert layout.height == 1 + 1 * 4 + 0 * 1 + 4  # 9
    assert [(r.x, r.y, r.w, r.h) for r in layout.rects] == [
        (3, 1, 4, 3),
        (10, 1, 5, 2),
        (17, 1, 4, 4),
    ]
    _assert_sheet_pixels_exact(frames, layout)


def test_vertical_layout() -> None:
    frames = [_frame("a", 4, 3, 1), _frame("b", 2, 2, 2), _frame("c", 3, 4, 3)]
    spec = SpriteSheetSpec(layout=LAYOUT_VERTICAL, spacing_y=3, margin_top=2, margin_bottom=1)
    layout = compute_sheet_layout(frames, spec)
    assert (layout.columns, layout.rows) == (1, 3)
    assert layout.width == 4
    assert layout.height == 2 + 3 * 4 + 2 * 3 + 1
    assert [(r.x, r.y) for r in layout.rects] == [(0, 2), (0, 9), (0, 16)]
    _assert_sheet_pixels_exact(frames, layout)


def test_grid_layout_max_columns_and_partial_last_row() -> None:
    frames = [_frame(f"f{index}", 2 + index % 2, 3, index) for index in range(5)]
    spec = SpriteSheetSpec(
        layout=LAYOUT_GRID,
        max_columns=2,
        spacing_x=1,
        spacing_y=1,
        margin_left=1,
        margin_top=1,
        margin_right=1,
        margin_bottom=1,
    )
    layout = compute_sheet_layout(frames, spec)
    assert (layout.columns, layout.rows) == (2, 3)
    assert (layout.cell_width, layout.cell_height) == (3, 3)
    assert layout.width == 1 + 2 * 3 + 1 + 1
    assert layout.height == 1 + 3 * 3 + 2 * 1 + 1
    assert [(r.x, r.y) for r in layout.rects] == [(1, 1), (5, 1), (1, 5), (5, 5), (1, 9)]
    _assert_sheet_pixels_exact(frames, layout)
    # Column limit below frame count is honored.
    single_column = compute_sheet_layout(frames, SpriteSheetSpec(layout=LAYOUT_GRID, max_columns=1))
    assert (single_column.columns, single_column.rows) == (1, 5)


def test_power_of_two_sheet_keeps_content_top_left() -> None:
    frames = [_frame("a", 5, 4, 1), _frame("b", 5, 4, 2), _frame("c", 5, 4, 3)]
    spec = SpriteSheetSpec(
        layout=LAYOUT_HORIZONTAL,
        spacing_x=1,
        margin_left=2,
        margin_top=1,
        power_of_two=True,
    )
    layout = compute_sheet_layout(frames, spec)
    base_width = 2 + 3 * 5 + 2 * 1
    base_height = 1 + 4
    assert (layout.base_width, layout.base_height) == (base_width, base_height)
    assert layout.width == next_power_of_two(base_width)
    assert layout.height == next_power_of_two(base_height)
    assert layout.power_of_two_applied is True
    assert layout.rects[0].x == 2 and layout.rects[0].y == 1
    assert layout.rects[-1].x + layout.rects[-1].w == base_width
    # Padding to the right/bottom is fully transparent.
    built = build_sprite_sheet(frames, spec)
    assert built.image.size == (layout.width, layout.height)
    if layout.width > base_width:
        assert built.image.crop((base_width, 0, layout.width, layout.height)).getchannel("A").getbbox() is None
    if layout.height > base_height:
        assert built.image.crop((0, base_height, layout.width, layout.height)).getchannel("A").getbbox() is None


def test_build_sheet_is_pixel_exact_including_transparency() -> None:
    frames = [_frame("a", 4, 4, 7), _frame("b", 4, 4, 11)]
    spec = SpriteSheetSpec(layout=LAYOUT_HORIZONTAL, spacing_x=2, margin_left=1, margin_top=1)
    built = build_sprite_sheet(frames, spec)
    layout = built.layout
    assert built.image.mode == "RGBA"
    for frame, rect in zip(frames, layout.rects):
        region = built.image.crop((rect.x, rect.y, rect.x + rect.w, rect.y + rect.h))
        assert region.tobytes() == frame.image.convert("RGBA").tobytes()
    # Gaps and margins remain transparent.
    assert built.image.getpixel((0, 0))[3] == 0
    assert built.image.getpixel((5, 1))[3] == 0
    # Mutating the sheet does not mutate source frames and vice versa.
    built.image.putpixel((1, 1), (1, 2, 3, 255))
    assert frames[0].image.getpixel((0, 0)) != (1, 2, 3, 255)


def test_single_frame_and_large_frame_count() -> None:
    single = [_frame("only", 7, 5, 1)]
    spec = SpriteSheetSpec(layout=LAYOUT_GRID, max_columns=4, margin_left=2, margin_top=3)
    layout = compute_sheet_layout(single, spec)
    assert (layout.columns, layout.rows, layout.width, layout.height) == (1, 1, 9, 8)
    assert [(r.x, r.y, r.w, r.h) for r in layout.rects] == [(2, 3, 7, 5)]

    many = [_frame(f"f{index}", 4, 4, index) for index in range(60)]
    grid = compute_sheet_layout(many, SpriteSheetSpec(layout=LAYOUT_GRID, max_columns=8))
    assert (grid.columns, grid.rows, grid.width, grid.height) == (8, 8, 32, 32)
    _assert_sheet_pixels_exact(many, grid)


def test_invalid_sheet_requests_raise() -> None:
    with pytest.raises(SpriteSheetError):
        compute_sheet_layout([], SpriteSheetSpec())
    with pytest.raises(SpriteSheetError):
        compute_sheet_layout([_frame("a", 4, 4, 1)], SpriteSheetSpec(layout="diagonal"))
    with pytest.raises(SpriteSheetError):
        compute_sheet_layout([_frame("a", 4, 4, 1)], SpriteSheetSpec(max_columns=0))
    with pytest.raises(SpriteSheetError):
        compute_sheet_layout([_frame("a", 4, 4, 1)], SpriteSheetSpec(margin_left=-1))
    oversized = [_frame("a", 32768, 1, 1), _frame("b", 32768, 1, 2)]
    with pytest.raises(SpriteSheetError):
        compute_sheet_layout(oversized, SpriteSheetSpec(layout=LAYOUT_HORIZONTAL))
    assert MAX_SHEET_PIXELS > 0
