from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.errors import FrameDetectionError
from animation_factory.processing.frame_detector import (
    FrameRegion,
    GridSpec,
    detect_components,
    detect_grid,
    foreground_mask,
    parse_manual_regions,
)


def _transparent(width: int, height: int) -> Image.Image:
    return Image.new("RGBA", (width, height), (0, 0, 0, 0))


def _rect(image: Image.Image, x0: int, y0: int, x1: int, y1: int) -> None:
    ImageDraw.Draw(image).rectangle([x0, y0, x1, y1], fill=(230, 60, 40, 255))


def _sheet_4x1() -> Image.Image:
    image = _transparent(200, 100)
    for left in (10, 60, 110, 160):
        _rect(image, left, 10, left + 19, 89)
    return image


def _sheet_2x2() -> Image.Image:
    image = _transparent(80, 80)
    for row in (12, 48):
        for column in (12, 48):
            _rect(image, column, row, column + 19, row + 19)
    return image


def test_detect_grid_on_four_column_sheet() -> None:
    spec = detect_grid(_sheet_4x1())
    assert spec == GridSpec(
        columns=4,
        rows=1,
        cell_width=50,
        cell_height=100,
        spacing_x=0,
        spacing_y=0,
        margin_left=0,
        margin_top=0,
        margin_right=0,
        margin_bottom=0,
    )
    regions = spec.regions(200, 100)
    assert [region.x for region in regions] == [0, 50, 100, 150]
    assert all(region.width == 50 and region.height == 100 for region in regions)


def test_detect_grid_with_margins_and_spacing() -> None:
    spec = detect_grid(_sheet_2x2())
    assert spec.columns == 2
    assert spec.rows == 2
    assert (spec.cell_width, spec.cell_height) == (36, 36)
    assert (spec.margin_left, spec.margin_top) == (4, 4)
    assert (spec.margin_right, spec.margin_bottom) == (4, 4)
    assert spec.spacing_x == 0 and spec.spacing_y == 0

    regions = spec.regions(80, 80)
    assert regions == [
        FrameRegion(4, 4, 36, 36),
        FrameRegion(40, 4, 36, 36),
        FrameRegion(4, 40, 36, 36),
        FrameRegion(40, 40, 36, 36),
    ]
    # Every content rectangle is fully contained in its own cell.
    assert regions[0].x <= 12 and regions[0].right >= 32
    assert regions[1].x <= 48 and regions[1].right >= 68
    assert regions[2].y <= 48 and regions[2].bottom >= 68


def test_detect_grid_on_opaque_sheet_uses_background_border() -> None:
    image = Image.new("RGBA", (120, 60), (255, 255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle([10, 5, 29, 54], fill=(20, 90, 200, 255))
    draw.rectangle([70, 5, 89, 54], fill=(20, 90, 200, 255))

    mask = foreground_mask(image)
    assert mask[5, 10] and not mask[0, 0]

    spec = detect_grid(image)
    assert (spec.columns, spec.rows) == (2, 1)
    assert (spec.cell_width, spec.cell_height) == (60, 60)
    regions = spec.regions(120, 60)
    assert regions[0] == FrameRegion(0, 0, 60, 60)
    assert regions[1] == FrameRegion(60, 0, 60, 60)


def test_detect_grid_rejects_empty_or_irregular_sheet() -> None:
    with pytest.raises(FrameDetectionError, match="No visible content"):
        detect_grid(_transparent(64, 64))

    irregular = _transparent(120, 40)
    _rect(irregular, 2, 5, 11, 34)       # width 10
    _rect(irregular, 40, 5, 89, 34)      # width 50
    _rect(irregular, 107, 5, 116, 34)    # width 10
    with pytest.raises(FrameDetectionError, match="uniform"):
        detect_grid(irregular)


def test_grid_spec_generates_row_major_regions_and_validates_bounds() -> None:
    spec = GridSpec(
        columns=2,
        rows=2,
        cell_width=16,
        cell_height=12,
        spacing_x=2,
        spacing_y=3,
        margin_left=4,
        margin_top=5,
        margin_right=4,
        margin_bottom=5,
    )
    regions = spec.regions(42, 40)
    assert regions == [
        FrameRegion(4, 5, 16, 12),
        FrameRegion(22, 5, 16, 12),
        FrameRegion(4, 20, 16, 12),
        FrameRegion(22, 20, 16, 12),
    ]

    with pytest.raises(FrameDetectionError, match="horizontally"):
        spec.regions(41, 40)
    with pytest.raises(FrameDetectionError, match="vertically"):
        spec.regions(42, 36)
    with pytest.raises(FrameDetectionError, match="at least 1"):
        GridSpec(columns=0, rows=1, cell_width=10, cell_height=10).regions(100, 100)
    with pytest.raises(FrameDetectionError, match="negative"):
        GridSpec(columns=1, rows=1, cell_width=10, cell_height=10, spacing_x=-1).regions(100, 100)


def test_connected_components_detects_and_sorts_regions() -> None:
    image = _transparent(100, 60)
    _rect(image, 50, 5, 59, 14)    # top row, right
    _rect(image, 40, 40, 49, 54)   # bottom row, right
    _rect(image, 5, 40, 14, 49)    # bottom row, left (shorter)

    regions = detect_components(image)

    assert regions == [
        FrameRegion(50, 5, 10, 10),
        FrameRegion(5, 40, 10, 10),
        FrameRegion(40, 40, 10, 15),
    ]


def test_connected_components_merges_nearby_parts_and_filters_noise() -> None:
    image = _transparent(100, 60)
    _rect(image, 5, 5, 14, 14)
    _rect(image, 20, 5, 29, 14)  # 5px gap from previous box
    image.putpixel((80, 50), (255, 255, 255, 255))  # 1px noise

    separate = detect_components(image, min_area=4, merge_gap=0)
    assert separate == [
        FrameRegion(5, 5, 10, 10),
        FrameRegion(20, 5, 10, 10),
    ]

    merged = detect_components(image, min_area=4, merge_gap=5)
    assert merged == [FrameRegion(5, 5, 25, 10)]

    with pytest.raises(FrameDetectionError, match="No connected regions"):
        detect_components(image, min_area=200)


def test_connected_components_errors_on_transparent_image_and_bad_parameters() -> None:
    blank = _transparent(40, 40)
    with pytest.raises(FrameDetectionError, match="No visible content"):
        detect_components(blank)
    with pytest.raises(FrameDetectionError, match="Minimum area"):
        detect_components(blank, min_area=0)
    with pytest.raises(FrameDetectionError, match="Merge gap"):
        detect_components(blank, merge_gap=-1)


def test_parse_manual_regions_preserves_order_and_validates() -> None:
    text = """
    0, 0, 10, 20
    # a comment
    20 5 15 15
    40,0,10,10  # trailing comment
    """
    regions = parse_manual_regions(text, 60, 40)
    assert regions == [
        FrameRegion(0, 0, 10, 20),
        FrameRegion(20, 5, 15, 15),
        FrameRegion(40, 0, 10, 10),
    ]

    with pytest.raises(FrameDetectionError, match="at least one region"):
        parse_manual_regions("  \n# nothing\n", 60, 40)
    with pytest.raises(FrameDetectionError, match="Line 2"):
        parse_manual_regions("0,0,10,10\n1,2,3", 60, 40)
    with pytest.raises(FrameDetectionError, match="whole numbers"):
        parse_manual_regions("0,0,10.5,10", 60, 40)
    with pytest.raises(FrameDetectionError, match="exceeds image bounds"):
        parse_manual_regions("55,0,10,10", 60, 40)
    with pytest.raises(FrameDetectionError, match="at least 1"):
        parse_manual_regions("0,0,0,10", 60, 40)


def test_frame_region_rejects_negative_coordinates() -> None:
    with pytest.raises(ValueError, match="negative"):
        FrameRegion(-1, 0, 10, 10)
    with pytest.raises(ValueError, match="at least 1"):
        FrameRegion(0, 0, 0, 10)
