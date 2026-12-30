from __future__ import annotations

import threading

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.alignment import (
    AlignmentSpec,
    align_frame,
    source_anchor,
    target_point,
)
from animation_factory.processing.errors import (
    AlignmentError,
    NormalizationError,
    ProcessingCancelled,
)
from animation_factory.processing.normalization import (
    NormalizationSpec,
    compute_shared_scale,
    normalize_frame,
    normalize_frames,
)

RED = (220, 40, 40, 255)
GREEN = (40, 200, 100, 255)


def _frame(width: int, height: int, rect: tuple[int, int, int, int] | None = None, color=RED) -> Image.Image:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if rect is not None:
        left, top, right, bottom = rect
        ImageDraw.Draw(image).rectangle([left, top, right - 1, bottom - 1], fill=color)
    return image


def _bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    return image.getchannel("A").getbbox()


def test_fit_mode_uses_one_shared_scale_for_every_frame() -> None:
    frames = [
        _frame(60, 70, (5, 3, 45, 67)),   # content 40x64
        _frame(30, 40, (2, 4, 22, 36)),   # content 20x32 (half size)
    ]
    spec = NormalizationSpec(width=128, height=128, scale_mode="fit", allow_upscale=True)

    assert compute_shared_scale(frames, spec) == pytest.approx(2.0)
    batch = normalize_frames(frames, spec)
    assert batch.scale == pytest.approx(2.0)

    first_bbox = _bbox(batch.images[0])
    second_bbox = _bbox(batch.images[1])
    assert first_bbox is not None and second_bbox is not None
    # Both frames are scaled by the same 2x factor (allowing 1px edge anti-aliasing).
    first_w, first_h = first_bbox[2] - first_bbox[0], first_bbox[3] - first_bbox[1]
    second_w, second_h = second_bbox[2] - second_bbox[0], second_bbox[3] - second_bbox[1]
    assert abs(first_w - 80) <= 2 and abs(first_h - 128) <= 2
    assert abs(second_w - 40) <= 2 and abs(second_h - 64) <= 2
    assert abs(first_w / first_h - 40 / 64) < 0.03
    assert abs(second_w / second_h - 20 / 32) < 0.03
    assert abs(first_h - 2 * second_h) <= 6
    # Content is centered on the canvas.
    assert abs(first_bbox[0] + first_bbox[2] - 128) <= 1
    assert abs(second_bbox[0] + second_bbox[2] - 128) <= 1
    assert batch.images[0].size == (128, 128)


def test_fit_mode_never_upscales_unless_requested() -> None:
    frame = _frame(30, 30, (5, 5, 25, 25))
    spec = NormalizationSpec(width=128, height=128, scale_mode="fit", allow_upscale=False)
    assert compute_shared_scale([frame], spec) == 1.0
    output = normalize_frame(frame, spec)
    bbox = _bbox(output)
    assert bbox == (54, 54, 74, 74)  # 20x20 unchanged, centred in 128x128


def test_fit_mode_downscales_large_frames_uniformly() -> None:
    frames = [
        _frame(220, 120, (10, 10, 210, 110)),  # content 200x100
        _frame(120, 120, (10, 10, 110, 110)),  # content 100x100
    ]
    spec = NormalizationSpec(width=64, height=64, scale_mode="fit", allow_upscale=False)
    batch = normalize_frames(frames, spec)
    assert batch.scale == pytest.approx(0.32)
    assert all(image.size == (64, 64) for image in batch.images)
    first = _bbox(batch.images[0])
    second = _bbox(batch.images[1])
    assert first is not None and second is not None
    assert abs((first[2] - first[0]) - 64) <= 2
    assert abs((first[3] - first[1]) - 32) <= 2
    assert abs((second[2] - second[0]) - 32) <= 2
    assert abs((second[3] - second[1]) - 32) <= 2


def test_canvas_only_mode_centres_without_resampling_and_rejects_overflow() -> None:
    frame = _frame(40, 40, (10, 5, 20, 25), color=GREEN)
    spec = NormalizationSpec(width=30, height=30, scale_mode="none")
    output = normalize_frame(frame, spec)
    assert output.size == (30, 30)
    # Content 10x20 centered: left=10, top=5, right=20, bottom=25.
    assert _bbox(output) == (10, 5, 20, 25)
    assert output.getpixel((10, 5)) == GREEN

    overflowing = _frame(50, 50, (0, 0, 40, 10))
    with pytest.raises(NormalizationError, match="does not fit"):
        normalize_frame(overflowing, spec)


def test_empty_frame_becomes_blank_canvas_and_cancel_is_honoured() -> None:
    empty = _frame(16, 16)
    spec = NormalizationSpec(width=32, height=32, scale_mode="fit")
    output = normalize_frame(empty, spec)
    assert output.size == (32, 32)
    assert _bbox(output) is None

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        normalize_frames([empty], spec, cancel_event=cancel)


def test_alignment_pivot_modes_place_content_correctly() -> None:
    image = _frame(44, 50, (10, 5, 30, 25), color=GREEN)

    bottom_center = align_frame(
        image, AlignmentSpec(width=44, height=50, pivot_mode="bottom_center")
    )
    assert bottom_center.bbox_before == (10, 5, 30, 25)
    assert bottom_center.bbox_after == (12, 30, 32, 50)
    assert bottom_center.shift_x == 2 and bottom_center.shift_y == 25
    assert bottom_center.clipped is False

    center = align_frame(image, AlignmentSpec(width=44, height=50, pivot_mode="center"))
    assert center.bbox_after == (12, 15, 32, 35)

    bottom_left = align_frame(
        image, AlignmentSpec(width=44, height=50, pivot_mode="bottom_left")
    )
    assert bottom_left.bbox_after == (0, 30, 20, 50)

    bottom_right = align_frame(
        image, AlignmentSpec(width=44, height=50, pivot_mode="bottom_right")
    )
    assert bottom_right.bbox_after == (24, 30, 44, 50)

    custom = align_frame(
        image,
        AlignmentSpec(
            width=44, height=50, pivot_mode="custom", pivot_x=0.5, pivot_y=0.8
        ),
    )
    assert custom.bbox_after == (12, 20, 32, 40)


def test_foot_contact_snaps_lowest_pixel_to_canvas_bottom() -> None:
    image = _frame(44, 50, (10, 5, 30, 25), color=GREEN)
    spec = AlignmentSpec(
        width=44, height=50, pivot_mode="center", foot_contact=True
    )
    assert target_point(spec) == (22.0, 50.0)
    assert source_anchor((10, 5, 30, 25), spec) == (20.0, 25.0)
    outcome = align_frame(image, spec)
    assert outcome.bbox_after == (12, 30, 32, 50)

    custom_foot = AlignmentSpec(
        width=44,
        height=50,
        pivot_mode="custom",
        pivot_x=0.25,
        pivot_y=0.2,
        foot_contact=True,
    )
    assert target_point(custom_foot) == (11.0, 50.0)
    assert align_frame(image, custom_foot).bbox_after == (1, 30, 21, 50)


def test_global_and_per_frame_offsets_and_clipping_flag() -> None:
    image = _frame(44, 50, (10, 5, 30, 25), color=GREEN)
    spec = AlignmentSpec(
        width=44,
        height=50,
        pivot_mode="bottom_center",
        offset_x=3,
        offset_y=-2,
    )
    outcome = align_frame(image, spec, frame_offset_x=-1, frame_offset_y=-4)
    # base shift (2, 25) + global (3, -2) + frame (-1, -4) = (4, 19)
    assert (outcome.shift_x, outcome.shift_y) == (4, 19)
    assert outcome.bbox_after == (14, 24, 34, 44)

    clipped = align_frame(
        _frame(20, 20, (5, 5, 15, 15), color=GREEN),
        AlignmentSpec(
            width=20,
            height=20,
            pivot_mode="bottom_center",
            offset_x=12,
        ),
    )
    assert clipped.clipped is True
    assert clipped.bbox_after == (17, 10, 20, 20)

    fully_clipped = align_frame(
        _frame(20, 20, (5, 5, 15, 15), color=GREEN),
        AlignmentSpec(
            width=20,
            height=20,
            pivot_mode="bottom_center",
            offset_x=20,
        ),
    )
    assert fully_clipped.clipped is True
    assert fully_clipped.empty is False
    assert fully_clipped.bbox_after is None
    assert _bbox(fully_clipped.image) is None


def test_alignment_empty_frame_and_invalid_specs() -> None:
    empty = _frame(20, 20)
    outcome = align_frame(
        empty, AlignmentSpec(width=20, height=20, pivot_mode="bottom_center")
    )
    assert outcome.empty is True and outcome.clipped is False
    assert outcome.bbox_before is None and outcome.bbox_after is None
    assert _bbox(outcome.image) is None

    with pytest.raises(AlignmentError, match="Custom pivot"):
        AlignmentSpec(width=20, height=20, pivot_mode="custom").validate()
    with pytest.raises(AlignmentError, match="Unknown pivot"):
        AlignmentSpec(width=20, height=20, pivot_mode="sideways").validate()
    with pytest.raises(AlignmentError, match="normalized frame"):
        align_frame(
            _frame(10, 10, (0, 0, 5, 5)),
            AlignmentSpec(width=20, height=20, pivot_mode="bottom_center"),
        )
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        align_frame(
            _frame(20, 20, (0, 0, 5, 5)),
            AlignmentSpec(width=20, height=20, pivot_mode="bottom_center"),
            cancel_event=cancel,
        )


def test_top_margin_keeps_the_tallest_frame_off_the_top_edge() -> None:
    tall = _frame(40, 100, (10, 0, 30, 100))
    short = _frame(40, 100, (10, 20, 30, 100))
    spec = NormalizationSpec(width=64, height=64, scale_mode="fit", top_margin=5)
    scale = compute_shared_scale([tall, short], spec)
    assert scale == pytest.approx(59 / 100)
    out = normalize_frame(tall, spec, scale=scale)
    bbox = _bbox(out)
    assert bbox is not None and bbox[3] - bbox[1] <= 59
    no_margin = NormalizationSpec(width=64, height=64, scale_mode="fit")
    assert compute_shared_scale([tall], no_margin) == pytest.approx(64 / 100)


def test_top_margin_must_fit_the_canvas() -> None:
    with pytest.raises(NormalizationError, match="top margin"):
        NormalizationSpec(width=8, height=8, top_margin=8).validate()
