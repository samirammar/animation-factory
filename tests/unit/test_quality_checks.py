from __future__ import annotations

import threading

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.errors import ProcessingCancelled
from animation_factory.processing.quality import (
    QualityThresholdsSpec,
    analyze_frames,
    check_explanation,
    check_label,
    hamming_distance,
    perceptual_hash,
)


def _pattern_frame(kind: int) -> Image.Image:
    """Distinct full-opaque patterns inside a fixed padded bbox (clean fixture)."""
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([8, 8, 55, 55], fill=(230, 230, 230, 255))
    if kind == 0:
        for i in range(4):
            draw.rectangle([8 + i * 12, 8, 8 + i * 12 + 5, 55], fill=(25, 25, 25, 255))
    elif kind == 1:
        for i in range(4):
            draw.rectangle([8, 8 + i * 12, 55, 8 + i * 12 + 5], fill=(25, 25, 25, 255))
    elif kind == 2:
        for yy in range(0, 48, 12):
            for xx in range(0, 48, 12):
                if ((xx // 12) + (yy // 12)) % 2 == 0:
                    draw.rectangle(
                        [8 + xx, 8 + yy, 8 + xx + 11, 8 + yy + 11],
                        fill=(25, 25, 25, 255),
                    )
    else:
        draw.polygon([(8, 56), (56, 8), (56, 56)], fill=(25, 25, 25, 255))
        draw.polygon([(8, 8), (28, 8), (8, 28)], fill=(120, 30, 30, 255))
    draw.rectangle(
        [28, 28, 36, 36], fill=(kind * 60 + 30, 100, 200 - kind * 30, 255)
    )
    return image


def _clean_frames() -> list[Image.Image]:
    return [_pattern_frame(i) for i in range(4)]


def _checks(analysis) -> set[str]:
    return {issue.check for issue in analysis.issues}


def _rect_frame(rect: tuple[int, int, int, int], size=(64, 64), color=(200, 60, 60, 255)) -> Image.Image:
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle(
        [rect[0], rect[1], rect[2] - 1, rect[3] - 1], fill=color
    )
    return image


def test_clean_animation_produces_no_potential_issues() -> None:
    frames = _clean_frames()
    hashes = [perceptual_hash(frame) for frame in frames]
    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            assert hamming_distance(hashes[i], hashes[j]) > 4
    analysis = analyze_frames(
        [f"f{i}" for i in range(4)],
        frames,
        expected_size=(64, 64),
    )
    assert analysis.issues == ()
    assert analysis.checked_count == 4
    assert all(not frame.empty for frame in analysis.frames)


def test_missing_frames_and_missing_files_are_reported() -> None:
    no_frames = analyze_frames([], [], expected_size=(64, 64))
    assert [issue.check for issue in no_frames.issues] == ["missing_frames"]
    assert no_frames.issues[0].severity == "error"

    frames = _clean_frames()
    analysis = analyze_frames(
        ["f0", "missing", "f2"],
        [frames[0], None, frames[2]],
    )
    missing = [issue for issue in analysis.issues if issue.check == "missing_frame"]
    assert len(missing) == 1
    assert missing[0].frame_index == 1 and missing[0].frame_id == "missing"
    assert missing[0].severity == "error"


def test_empty_and_near_empty_frames() -> None:
    empty = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    near = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    near.putpixel((30, 30), (255, 255, 255, 255))  # 1/4096 < 0.5%
    analysis = analyze_frames(["empty", "near"], [empty, near])
    by_check = {issue.check: issue for issue in analysis.issues}
    assert "empty_frame" in by_check
    assert by_check["empty_frame"].frame_index == 0
    assert "near_empty_frame" in by_check
    assert by_check["near_empty_frame"].frame_index == 1


def test_incorrect_dimensions() -> None:
    frame = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rectangle([4, 4, 27, 27], fill=(200, 50, 50, 255))
    analysis = analyze_frames(["f0"], [frame], expected_size=(64, 64))
    issue = next(issue for issue in analysis.issues if issue.check == "incorrect_dimensions")
    assert issue.severity == "error"
    assert issue.measured_value == "32×32"
    assert issue.threshold == "64×64"


def test_duplicate_and_near_duplicate_frames() -> None:
    frame = _rect_frame((16, 16, 36, 40))
    duplicate = frame.copy()
    near = frame.copy()
    near.putpixel((20, 24), (240, 240, 240, 255))  # tiny change: different pixels, same dHash

    analysis = analyze_frames(["a", "exact", "near"], [frame, duplicate, near])
    exact = [i for i in analysis.issues if i.check == "duplicate_frame"]
    assert len(exact) == 1 and exact[0].frame_index == 1
    near_issues = [i for i in analysis.issues if i.check == "near_duplicate_frame"]
    assert len(near_issues) == 1 and near_issues[0].frame_index == 2
    assert near_issues[0].measured_value == 0


def test_edge_touch_and_ignored_bottom_edge() -> None:
    touching_left = _rect_frame((0, 20, 20, 40))
    analysis = analyze_frames(["f0"], [touching_left])
    assert "edge_touch" in _checks(analysis)

    touching_bottom = _rect_frame((20, 24, 40, 64))
    raw = analyze_frames(["f0"], [touching_bottom])
    assert "edge_touch" in _checks(raw)
    ignored = analyze_frames(["f0"], [touching_bottom], ignored_edges={"bottom"})
    assert "edge_touch" not in _checks(ignored)

    margin = analyze_frames(["f0"], [touching_left], thresholds=QualityThresholdsSpec(edge_touch_margin_px=18))
    issue = next(i for i in margin.issues if i.check == "edge_touch")
    assert issue.measured_value == 0
    assert issue.threshold == 18


def test_interior_transparency() -> None:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([10, 10, 53, 53], outline=(200, 60, 60, 255), width=1)
    analysis = analyze_frames(["f0"], [image])
    issue = next(i for i in analysis.issues if i.check == "interior_transparency")
    assert issue.frame_index == 0
    assert issue.measured_value > 0.8


def test_position_drift_from_median() -> None:
    frames = [
        _rect_frame((20, 20, 40, 40)),
        _rect_frame((20, 20, 40, 40), color=(200, 80, 60, 255)),
        _rect_frame((20, 20, 40, 40), color=(200, 100, 60, 255)),
        _rect_frame((40, 20, 60, 40)),
    ]
    analysis = analyze_frames(["a", "b", "c", "d"], frames)
    drift = [i for i in analysis.issues if i.check == "position_drift"]
    assert drift and drift[-1].frame_index == 3
    assert drift[-1].measured_value == pytest.approx(20.0)
    assert drift[-1].threshold == 4.0


def test_scale_difference_and_bbox_variation() -> None:
    frames = [
        _rect_frame((20, 20, 40, 40), color=(200, 60, 60, 255)),
        _rect_frame((20, 20, 40, 40), color=(200, 70, 60, 255)),
        _rect_frame((20, 20, 40, 40), color=(200, 80, 60, 255)),
        _rect_frame((14, 10, 46, 40)),  # same center X and foot line, taller & wider
    ]
    analysis = analyze_frames(["a", "b", "c", "d"], frames)
    checks = _checks(analysis)
    assert "scale_difference" in checks
    assert "bbox_variation" in checks
    scale = next(i for i in analysis.issues if i.check == "scale_difference" and i.frame_index == 3)
    assert scale.measured_value > 0.35


def test_animation_discontinuity_outlier() -> None:
    base = _rect_frame((16, 16, 48, 48), color=(180, 80, 80, 255))
    frames = []
    for offset in range(3):
        frame = base.copy()
        frame.putpixel((30 + offset, 30), (255, 255, 255, 255))
        frames.append(frame)
    abrupt = _rect_frame((16, 16, 48, 48), color=(10, 10, 200, 255))
    frames.append(abrupt)
    analysis = analyze_frames(["a", "b", "c", "d"], frames)
    discontinuous = [
        i for i in analysis.issues if i.check == "animation_discontinuity"
    ]
    assert len(discontinuous) == 1
    assert discontinuous[0].frame_index == 3
    assert discontinuous[0].measured_value > discontinuous[0].threshold


def test_progress_cancellation_and_check_metadata() -> None:
    frames = _clean_frames()
    progress_values: list[float] = []
    analysis = analyze_frames(
        [f"f{i}" for i in range(4)], frames, progress=progress_values.append
    )
    assert analysis.checked_count == 4
    assert progress_values[-1] == 1.0
    assert progress_values == sorted(progress_values)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        analyze_frames(["f0"], [frames[0]], cancel_event=cancel)

    assert check_label("duplicate_frame") == "Duplicate frame"
    assert "manual" in check_explanation("unknown_check").lower()
