"""Frame planning, quality flags, and PNG extraction with cancellation."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .errors import ExtractionError, ProcessingCancelled
from .frame_detector import FrameRegion

ProgressCallback = Callable[[float], None]


@dataclass
class PlannedFrame:
    """One frame ready to preview or write, after optional transparent-margin trim."""

    index: int
    image: Image.Image
    source_file: str
    source_mode: str
    region: FrameRegion | None
    is_empty: bool
    duplicate_of: int | None
    trimmed: bool

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height


@dataclass
class ExtractionPlan:
    source_mode: str
    source_files: list[str]
    frames: list[PlannedFrame]

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def empty_count(self) -> int:
        return sum(1 for frame in self.frames if frame.is_empty)

    @property
    def duplicate_count(self) -> int:
        return sum(1 for frame in self.frames if frame.duplicate_of is not None)


@dataclass(frozen=True)
class WrittenFrame:
    id: str
    index: int
    file: str
    path: Path
    width: int
    height: int
    source_file: str
    source_mode: str
    region: dict[str, int] | None
    is_empty: bool
    duplicate_of: str | None
    trimmed: bool


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def content_bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    """Bounding box of non-transparent pixels, or ``None`` if fully transparent."""
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    return rgba.getchannel("A").getbbox()


def plan_frames_from_sheet(
    image: Image.Image,
    regions: Sequence[FrameRegion],
    *,
    source_file: str,
    trim_transparent: bool = False,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ExtractionPlan:
    """Crop ``regions`` from a sheet and flag empty / duplicate frames."""
    if not regions:
        raise ExtractionError("No frame regions to extract.")
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    entries: list[tuple[str, Image.Image, FrameRegion | None]] = []
    for index, region in enumerate(regions):
        if region.right > rgba.width or region.bottom > rgba.height:
            raise ExtractionError(
                f"Frame region {index + 1} ({region.x}, {region.y}, {region.width}, "
                f"{region.height}) lies outside the {rgba.width}×{rgba.height} image."
            )
        cropped = rgba.crop((region.x, region.y, region.right, region.bottom))
        entries.append((source_file, cropped, region))
    return _build_plan(
        entries,
        source_mode="sprite_sheet",
        source_files=[source_file],
        trim_transparent=trim_transparent,
        progress=progress,
        cancel_event=cancel_event,
    )


def plan_frames_from_images(
    sources: Sequence[tuple[str, Image.Image]],
    *,
    trim_transparent: bool = False,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ExtractionPlan:
    """Plan frames from individually supplied images, preserving their order."""
    if not sources:
        raise ExtractionError("No images to extract.")
    entries: list[tuple[str, Image.Image, FrameRegion | None]] = []
    for label, image in sources:
        entries.append((label, image if image.mode == "RGBA" else image.convert("RGBA"), None))
    return _build_plan(
        entries,
        source_mode="individual_frames",
        source_files=[label for label, _image in sources],
        trim_transparent=trim_transparent,
        progress=progress,
        cancel_event=cancel_event,
    )


def _build_plan(
    entries: Sequence[tuple[str, Image.Image, FrameRegion | None]],
    *,
    source_mode: str,
    source_files: list[str],
    trim_transparent: bool,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> ExtractionPlan:
    frames: list[PlannedFrame] = []
    seen_hashes: dict[str, int] = {}
    total = len(entries)

    for index, (source_file, rgba, region) in enumerate(entries):
        _check_cancel(cancel_event)
        bbox = content_bbox(rgba)
        is_empty = bbox is None
        trimmed = False
        output = rgba
        if trim_transparent and bbox is not None:
            if bbox != (0, 0, rgba.width, rgba.height):
                output = rgba.crop(bbox)
                trimmed = True

        digest = hashlib.sha256(
            f"{output.width}x{output.height}:".encode("ascii") + output.tobytes()
        ).hexdigest()
        duplicate_of = seen_hashes.get(digest)
        if duplicate_of is None:
            seen_hashes[digest] = index

        frames.append(
            PlannedFrame(
                index=index,
                image=output,
                source_file=source_file,
                source_mode=source_mode,
                region=region,
                is_empty=is_empty,
                duplicate_of=duplicate_of,
                trimmed=trimmed,
            )
        )
        _report(progress, (index + 1) / total)

    return ExtractionPlan(source_mode=source_mode, source_files=source_files, frames=frames)


def write_frames(
    plan: ExtractionPlan,
    output_dir: str | Path,
    frame_ids: Sequence[str],
    *,
    start_index: int = 0,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[WrittenFrame]:
    """Write planned frames as lossless PNGs; clean up on cancel or failure.

    Each frame is first written to a temporary ``.png`` file and then moved
    into place, so a reader never observes a half-written image.
    """
    if len(frame_ids) != len(plan.frames):
        raise ExtractionError("A frame id is required for every planned frame.")

    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    written_paths: list[Path] = []
    written: list[WrittenFrame] = []
    total = len(plan.frames)
    next_index = start_index

    try:
        for position, (frame, frame_id) in enumerate(zip(plan.frames, frame_ids)):
            _check_cancel(cancel_event)
            while (target_dir / f"frame_{next_index:04d}.png").exists():
                next_index += 1
            index = next_index
            next_index += 1
            file_name = f"frame_{index:04d}.png"
            target = target_dir / file_name
            temp = target_dir / f".tmp-{frame_id}-{index}.png"
            try:
                frame.image.save(temp, format="PNG")
                os.replace(temp, target)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
            written_paths.append(target)
            written.append(
                WrittenFrame(
                    id=frame_id,
                    index=index,
                    file=file_name,
                    path=target,
                    width=frame.width,
                    height=frame.height,
                    source_file=frame.source_file,
                    source_mode=frame.source_mode,
                    region=frame.region.as_dict() if frame.region is not None else None,
                    is_empty=frame.is_empty,
                    duplicate_of=(
                        frame_ids[frame.duplicate_of] if frame.duplicate_of is not None else None
                    ),
                    trimmed=frame.trimmed,
                )
            )
            _report(progress, (position + 1) / total)
    except BaseException:
        for path in written_paths:
            path.unlink(missing_ok=True)
        raise
    return written
