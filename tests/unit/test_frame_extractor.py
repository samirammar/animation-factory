from __future__ import annotations

import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.processing.errors import (
    ExtractionError,
    ProcessingCancelled,
)
from animation_factory.processing.frame_detector import FrameRegion
from animation_factory.processing.frame_extractor import (
    plan_frames_from_images,
    plan_frames_from_sheet,
    write_frames,
)


def _transparent(width: int, height: int) -> Image.Image:
    return Image.new("RGBA", (width, height), (0, 0, 0, 0))


def _sheet_3_frames() -> Image.Image:
    """30x10 sheet: frame 0 and 1 hold identical content, frame 2 is empty."""
    image = _transparent(30, 10)
    draw = ImageDraw.Draw(image)
    draw.rectangle([2, 2, 6, 5], fill=(255, 40, 40, 255))
    draw.point((4, 2), fill=(0, 0, 255, 128))
    draw.rectangle([12, 2, 16, 5], fill=(255, 40, 40, 255))
    draw.point((14, 2), fill=(0, 0, 255, 128))
    return image


def _regions() -> list[FrameRegion]:
    return [
        FrameRegion(0, 0, 10, 10),
        FrameRegion(10, 0, 10, 10),
        FrameRegion(20, 0, 10, 10),
    ]


def test_plan_sheet_crops_pixels_and_flags_empty_and_duplicates() -> None:
    sheet = _sheet_3_frames()
    progress_values: list[float] = []

    plan = plan_frames_from_sheet(
        sheet,
        _regions(),
        source_file="sources/imports/x/sheet.png",
        trim_transparent=False,
        progress=progress_values.append,
    )

    assert plan.source_mode == "sprite_sheet"
    assert plan.source_files == ["sources/imports/x/sheet.png"]
    assert plan.frame_count == 3
    assert [frame.index for frame in plan.frames] == [0, 1, 2]
    assert [frame.width for frame in plan.frames] == [10, 10, 10]
    assert [frame.height for frame in plan.frames] == [10, 10, 10]
    assert [frame.is_empty for frame in plan.frames] == [False, False, True]
    assert [frame.duplicate_of for frame in plan.frames] == [None, 0, None]
    assert plan.empty_count == 1
    assert plan.duplicate_count == 1
    assert all(frame.trimmed is False for frame in plan.frames)
    assert [frame.region for frame in plan.frames] == _regions()
    assert progress_values == pytest.approx([1 / 3, 2 / 3, 1.0])

    # Cropped pixels match the sheet exactly, including semi-transparent pixels.
    expected = sheet.crop((10, 0, 20, 10))
    assert plan.frames[1].image.tobytes() == expected.tobytes()
    assert plan.frames[1].image.getpixel((4, 2)) == (0, 0, 255, 128)

    # The sheet passed in is not mutated.
    assert sheet.getpixel((12, 2)) == (255, 40, 40, 255)


def test_plan_sheet_trims_transparent_margins_but_keeps_empty_frame_size() -> None:
    sheet = _sheet_3_frames()
    plan = plan_frames_from_sheet(
        sheet,
        _regions(),
        source_file="sheet.png",
        trim_transparent=True,
    )

    first = plan.frames[0]
    second = plan.frames[1]
    empty = plan.frames[2]

    assert (first.width, first.height) == (5, 4)
    assert first.trimmed is True
    assert first.image.tobytes() == second.image.tobytes()  # identical after trimming
    assert first.duplicate_of is None
    assert second.duplicate_of == 0  # duplicate detection happens after trimming
    assert (empty.width, empty.height) == (10, 10)
    assert empty.trimmed is False
    assert empty.is_empty is True


def test_plan_sheet_rejects_empty_regions_and_out_of_bounds() -> None:
    sheet = _transparent(20, 10)
    with pytest.raises(ExtractionError, match="No frame regions"):
        plan_frames_from_sheet(sheet, [], source_file="sheet.png")
    with pytest.raises(ExtractionError, match="outside"):
        plan_frames_from_sheet(
            sheet, [FrameRegion(15, 0, 10, 10)], source_file="sheet.png"
        )


def test_plan_individual_images_preserves_order_and_labels() -> None:
    first = Image.new("RGBA", (6, 6), (255, 0, 0, 255))
    second = Image.new("RGBA", (4, 4), (0, 255, 0, 128))
    third = Image.new("RGBA", (6, 6), (255, 0, 0, 255))

    plan = plan_frames_from_images(
        [("sources/a.png", first), ("sources/b.png", second), ("sources/c.png", third)],
        trim_transparent=False,
    )

    assert plan.source_mode == "individual_frames"
    assert plan.source_files == ["sources/a.png", "sources/b.png", "sources/c.png"]
    assert [frame.source_file for frame in plan.frames] == plan.source_files
    assert [frame.region for frame in plan.frames] == [None, None, None]
    assert [frame.duplicate_of for frame in plan.frames] == [None, None, 0]
    assert [frame.is_empty for frame in plan.frames] == [False, False, False]
    with pytest.raises(ExtractionError, match="No images"):
        plan_frames_from_images([])


def test_same_pixels_different_dimensions_are_not_duplicates() -> None:
    small = Image.new("RGBA", (2, 2), (10, 20, 30, 255))
    large = Image.new("RGBA", (3, 3), (10, 20, 30, 255))
    plan = plan_frames_from_images([("a.png", small), ("b.png", large)])
    assert [frame.duplicate_of for frame in plan.frames] == [None, None]


def test_planning_honours_cancellation() -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        plan_frames_from_sheet(
            _sheet_3_frames(), _regions(), source_file="sheet.png", cancel_event=cancel
        )


def test_write_frames_saves_pngs_with_index_and_metadata(tmp_path: Path) -> None:
    sheet = _sheet_3_frames()
    plan = plan_frames_from_sheet(
        sheet, _regions(), source_file="sources/imports/x/sheet.png", trim_transparent=False
    )
    ids = ["id-a", "id-b", "id-c"]
    progress: list[float] = []

    records = write_frames(
        plan, tmp_path / "extracted", ids, start_index=2, progress=progress.append
    )

    assert [record.file for record in records] == [
        "frame_0002.png",
        "frame_0003.png",
        "frame_0004.png",
    ]
    assert [record.index for record in records] == [2, 3, 4]
    assert [record.id for record in records] == ids
    assert [record.duplicate_of for record in records] == [None, "id-a", None]
    assert [record.is_empty for record in records] == [False, False, True]
    assert records[0].region == {"x": 0, "y": 0, "width": 10, "height": 10}
    assert records[0].source_file == "sources/imports/x/sheet.png"
    assert progress == pytest.approx([1 / 3, 2 / 3, 1.0])

    # Files contain exactly the planned RGBA pixels.
    for record, frame in zip(records, plan.frames):
        with Image.open(record.path) as saved:
            assert saved.mode == "RGBA"
            assert saved.tobytes() == frame.image.tobytes()
    # Temporary .tmp files are gone.
    assert sorted(path.name for path in (tmp_path / "extracted").glob("*.tmp")) == []


def test_write_frames_skips_existing_file_names(tmp_path: Path) -> None:
    output = tmp_path / "extracted"
    output.mkdir()
    (output / "frame_0000.png").write_bytes(b"sentinel")

    plan = plan_frames_from_images([("a.png", Image.new("RGBA", (2, 2), (9, 9, 9, 255)))])
    records = write_frames(plan, output, ["new-id"], start_index=0)

    assert records[0].file == "frame_0001.png"
    assert records[0].index == 1
    assert (output / "frame_0000.png").read_bytes() == b"sentinel"


def test_write_frames_cleans_up_after_midway_cancellation(tmp_path: Path) -> None:
    sheet = _sheet_3_frames()
    plan = plan_frames_from_sheet(
        sheet, _regions(), source_file="sheet.png", trim_transparent=False
    )
    cancel = threading.Event()

    def cancel_after_first(value: float) -> None:
        if value >= 1 / 3:
            cancel.set()

    output = tmp_path / "extracted"
    with pytest.raises(ProcessingCancelled):
        write_frames(
            plan,
            output,
            ["a", "b", "c"],
            progress=cancel_after_first,
            cancel_event=cancel,
        )

    assert not any(path.exists() for path in output.glob("*.png"))
    assert not any(path.exists() for path in output.glob("*.tmp"))


def test_write_frames_requires_matching_ids(tmp_path: Path) -> None:
    plan = plan_frames_from_images([("a.png", Image.new("RGBA", (2, 2), (9, 9, 9, 255)))])
    with pytest.raises(ExtractionError, match="frame id"):
        write_frames(plan, tmp_path / "out", [])
