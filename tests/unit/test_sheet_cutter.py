"""Cutting AI-drawn sprite sheets into frames."""

from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.errors import FrameDetectionError
from animation_factory.processing.sheet_cutter import count_poses, cut_sheet, mark_sheet, sheet_layout

GREEN = (0, 255, 0)
BODY = (150, 90, 40)


def _figure(draw: ImageDraw.ImageDraw, cx: int, base: int, step: int, *, sword_gap: int | None = None) -> None:
    """A little runner: body, head, legs that swing with ``step``."""
    draw.rectangle((cx - 14, base - 110, cx + 14, base - 30), fill=BODY)
    draw.ellipse((cx - 18, base - 150, cx + 18, base - 110), fill=(210, 160, 110))
    swing = (-25, -8, 8, 25)[step % 4]
    draw.line((cx, base - 30, cx + swing, base), fill=(40, 40, 140), width=10)
    draw.line((cx, base - 30, cx - swing, base), fill=(40, 40, 140), width=10)
    if sword_gap is not None:  # a sword held just off the body: a separate shape
        x = cx + 14 + sword_gap
        draw.rectangle((x, base - 120, x + 6, base - 60), fill=(200, 200, 210))


def _sheet(
    count: int = 8,
    columns: int = 4,
    *,
    spacing: int = 256,
    left: int = 128,
    skip: int | None = None,
    sword_gap: int | None = None,
    background=GREEN,
    mode: str = "RGB",
) -> Image.Image:
    rows = -(-count // columns)
    image = Image.new(mode, (1024, 400 * rows), background)
    draw = ImageDraw.Draw(image)
    for index in range(count):
        if index == skip:
            continue
        row, column = divmod(index, columns)
        # Real sheets drift: nudge every figure a little.
        _figure(draw, left + column * spacing + (index * 7) % 13, 220 + row * 400 + (index * 5) % 9, index, sword_gap=sword_gap)
    return image


def test_layout_has_no_empty_cells_when_it_can_and_stays_narrow() -> None:
    assert sheet_layout(8) == (4, 2)
    assert sheet_layout(6) == (3, 2)
    assert sheet_layout(4) == (2, 2)
    assert sheet_layout(7) == (4, 2)  # 7 in a row would be too small to draw
    assert sheet_layout(12) == (4, 3)
    assert sheet_layout(16) == (4, 4)
    with pytest.raises(FrameDetectionError, match="2 to 16"):
        sheet_layout(17)


def test_separate_poses_are_cut_in_reading_order() -> None:
    cut = cut_sheet(_sheet(), 8)
    assert cut.method == "figures"
    assert cut.screen and cut.backdrop == "#00FF00"
    assert len(cut.frames) == 8
    xs = [region.x for region in cut.regions]
    ys = [region.y for region in cut.regions]
    assert xs[:4] == sorted(xs[:4]) and xs[4:] == sorted(xs[4:])
    assert max(ys[:4]) < min(ys[4:])
    # Frames sit on the sheet's own backdrop, cropped close to the figure.
    frame = cut.frames[0]
    assert frame.mode == "RGB" and frame.getpixel((0, 0)) == GREEN
    assert frame.width < 140 and frame.height < 200


def test_loose_bits_join_the_nearest_pose_and_far_specks_are_left_out() -> None:
    sheet = _sheet(sword_gap=10)
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((500, 360, 512, 372), fill=(0, 0, 0))  # a speck between the rows
    cut = cut_sheet(sheet, 8)
    assert cut.method == "figures"
    assert cut.joined == 8 and cut.dropped == 1
    # Every frame carries its own sword.
    for frame in cut.frames:
        assert (200, 200, 210) in {color for _, color in frame.getcolors(1 << 16)}


def test_touching_poses_are_split_at_the_gaps() -> None:
    sheet = _sheet(spacing=52, left=420)
    draw = ImageDraw.Draw(sheet)
    for row in range(2):  # the poses hold hands
        y = 140 + row * 400
        draw.line((420, y, 420 + 3 * 52 + 14, y), fill=BODY, width=4)
    cut = cut_sheet(sheet, 8)
    assert cut.method == "gaps"
    assert len(cut.frames) == 8
    assert all(35 <= region.width <= 80 for region in cut.regions)


def test_a_missing_pose_is_reported_not_guessed() -> None:
    sheet = _sheet(skip=5)
    assert count_poses(sheet) == 7
    with pytest.raises(FrameDetectionError, match="shows 7 poses, but 8 were asked for"):
        cut_sheet(sheet, 8)


def test_transparent_sheets_give_transparent_frames() -> None:
    cut = cut_sheet(_sheet(background=(0, 0, 0, 0), mode="RGBA"), 8)
    assert cut.backdrop is None and not cut.screen
    assert cut.frames[0].mode == "RGBA"
    assert cut.frames[0].getpixel((0, 0))[3] == 0


def test_other_flat_backdrops_are_found_from_the_border() -> None:
    cut = cut_sheet(_sheet(background=(235, 230, 220)), 8)
    assert cut.backdrop == "#EBE6DC" and not cut.screen
    assert len(cut.frames) == 8


def test_a_frame_holds_only_its_own_pose() -> None:
    # Poses close enough that a padded crop reaches the neighbour.
    cut = cut_sheet(_sheet(spacing=90, left=300), 8)
    frame = cut.frames[1]
    width = frame.width
    # The left and right edges are pure backdrop: nothing of the neighbours.
    for y in range(frame.height):
        assert frame.getpixel((0, y)) == GREEN
        assert frame.getpixel((width - 1, y)) == GREEN


def test_marked_sheet_boxes_every_cut() -> None:
    sheet = _sheet()
    cut = cut_sheet(sheet, 8)
    marked = mark_sheet(sheet, cut.regions)
    assert marked.size == sheet.size
    first = cut.regions[0]
    assert marked.getpixel((first.x, first.y + first.height // 2)) != GREEN


def test_empty_sheets_and_bad_counts_are_refused() -> None:
    with pytest.raises(FrameDetectionError, match="empty"):
        cut_sheet(Image.new("RGB", (512, 512), GREEN), 4)
    with pytest.raises(FrameDetectionError, match="2 to 16"):
        cut_sheet(_sheet(), 1)
