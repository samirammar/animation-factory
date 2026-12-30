"""Reusable processing pipeline over extracted frames.

Each stage is deterministic and can be run on its own:

``BACKGROUND_REMOVAL`` -> ``NORMALIZATION`` -> ``PIVOT_ALIGNMENT``

Running a later stage re-derives stale earlier stages in memory (or reuses
fresh stage output when its fingerprint matches) and writes only the stage the
caller requested. Original extracted frames under ``working/.../extracted`` are
only ever read, so any stage can be re-run or reset without losing source
pixels.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from ..processing.alignment import AlignmentOutcome, AlignmentSpec, align_frame
from ..processing.background import apply_background_removal
from ..processing.errors import PipelineError, ProcessingCancelled, ProcessingError
from ..processing.image_loader import ImageLoadError, load_rgba
from ..processing.normalization import (
    NormalizationSpec,
    compute_shared_scale,
    match_character_size,
    normalize_frame,
)
from ..utils.files import atomic_write_json, read_json
from .character_service import get_animation, get_character
from .constants import WORKING_DIR
from .project_manager import ProjectError
from .models import (
    BackgroundRemovalMode,
    Character,
    AlignmentConfig,
    Animation,
    JobStatus,
    ProcessingConfig,
    ProcessingStage,
    ProcessingJob,
    Project,
    utcnow,
)

ProgressCallback = Callable[[float], None]

logger = logging.getLogger(__name__)

STAGES: tuple[ProcessingStage, ...] = (
    ProcessingStage.BACKGROUND_REMOVAL,
    ProcessingStage.NORMALIZATION,
    ProcessingStage.PIVOT_ALIGNMENT,
)
STAGE_MANIFEST_SCHEMA_VERSION = 1
_ALGORITHM_VERSION = 1
MAX_FINISHED_JOBS = 15


@dataclass(frozen=True)
class SourceFrame:
    id: str
    file: str
    path: Path


@dataclass(frozen=True)
class SourceBundle:
    frames: list[SourceFrame]
    manifest_digest: str


@dataclass(frozen=True)
class StageStatus:
    stage: ProcessingStage
    fresh: bool
    updated_at: str | None
    frame_count: int
    clipped_count: int
    warnings: tuple[str, ...]
    manifest: dict[str, Any] | None = None


@dataclass(frozen=True)
class BatchFailure:
    character_id: str
    animation_id: str
    animation_name: str
    error: str


@dataclass(frozen=True)
class BatchResult:
    total: int
    succeeded: tuple[tuple[str, str], ...]
    failures: tuple[BatchFailure, ...]
    cancelled: bool

    @property
    def succeeded_count(self) -> int:
        return len(self.succeeded)

    @property
    def failed_count(self) -> int:
        return len(self.failures)


@dataclass(frozen=True)
class FinalFrame:
    id: str
    image: Image.Image


@dataclass(frozen=True)
class FinalFrameSet:
    frames: list[FinalFrame]
    width: int
    height: int
    used_stage_outputs: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class FramePreview:
    frame_id: str
    original: Image.Image
    processed: Image.Image
    bbox: tuple[int, int, int, int] | None
    shift_x: int
    shift_y: int
    clipped: bool
    empty: bool


@dataclass(frozen=True)
class ProcessingPreview:
    frames: list[FramePreview]
    width: int
    height: int
    shared_scale: float
    config: ProcessingConfig

    @property
    def clipped_count(self) -> int:
        return sum(1 for frame in self.frames if frame.clipped)

    @property
    def empty_count(self) -> int:
        return sum(1 for frame in self.frames if frame.empty)


def trim_processing_jobs(project: Project, *, max_finished: int = MAX_FINISHED_JOBS) -> None:
    """Keep active jobs plus the most recent finished jobs in ``project``."""
    jobs = list(project.processing_jobs)
    active = [
        job for job in jobs if job.status in (JobStatus.PENDING, JobStatus.RUNNING)
    ]
    finished = sorted(
        (job for job in jobs if job not in active),
        key=lambda job: job.created_at,
        reverse=True,
    )[:max_finished]
    keep_ids = {id(job) for job in (*active, *finished)}
    project.processing_jobs = [job for job in jobs if id(job) in keep_ids]


def register_job(project: Project, job: ProcessingJob) -> None:
    """Append a job and trim old finished job history."""
    project.processing_jobs.append(job)
    trim_processing_jobs(project)


def _require_directory(project: Project) -> Path:
    if project.directory is None:
        raise PipelineError("The project is not bound to a folder.")
    return project.directory


def animation_work_dir(project: Project, character_id: str, animation_id: str) -> Path:
    return _require_directory(project) / WORKING_DIR / character_id / animation_id


def extracted_dir(project: Project, character_id: str, animation_id: str) -> Path:
    return animation_work_dir(project, character_id, animation_id) / "extracted"


def stage_dir(
    project: Project, character_id: str, animation_id: str, stage: ProcessingStage
) -> Path:
    return animation_work_dir(project, character_id, animation_id) / "stages" / stage.value


def stage_manifest_path(
    project: Project, character_id: str, animation_id: str, stage: ProcessingStage
) -> Path:
    return stage_dir(project, character_id, animation_id, stage) / "manifest.json"


def _resolve_project_relative(project: Project, relative_path: str, label: str) -> Path:
    project_dir = _require_directory(project).resolve()
    candidate = (project_dir / relative_path).resolve()
    if not candidate.is_relative_to(project_dir):
        raise PipelineError(f"{label} path resolves outside the project folder.")
    return candidate


def load_source_bundle(project: Project, character_id: str, animation_id: str) -> SourceBundle:
    """Resolve effective frame files in the animation's authoritative frame order.

    Frames with an ``edited_path`` use the immutable edited blob from the Frame
    Editor; all other frames use the original extracted PNG. Extracted files are
    only read here, never modified.
    """
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    if not animation.frames:
        raise PipelineError(
            f"Animation '{animation.name}' has no extracted frames to process."
        )
    base = extracted_dir(project, character_id, animation_id)
    manifest_file = base / "manifest.json"
    raw_manifest = b""
    entries_by_id: dict[str, dict[str, Any]] = {}
    if manifest_file.is_file():
        try:
            raw_manifest = manifest_file.read_bytes()
            data = json.loads(raw_manifest.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise PipelineError(f"Could not read the extracted frame manifest: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("frames"), list):
            raise PipelineError("The extracted frame manifest has an unexpected structure.")
        for entry in data["frames"]:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                entries_by_id[entry["id"]] = entry

    frames: list[SourceFrame] = []
    for frame_id in animation.frames:
        meta = animation.frame_meta.get(frame_id)
        if meta is not None and meta.edited_path:
            edited_path = _resolve_project_relative(
                project, meta.edited_path, f"Edited frame '{frame_id}'"
            )
            if not edited_path.is_file():
                raise PipelineError(
                    f"Edited frame file is missing: {meta.edited_path}."
                )
            frames.append(SourceFrame(id=frame_id, file=meta.edited_path, path=edited_path))
            continue
        if not manifest_file.is_file():
            raise PipelineError(
                f"Extracted frame manifest is missing for '{animation.name}'. "
                "Import frames for this animation first."
            )
        entry = entries_by_id.get(frame_id)
        if entry is None:
            raise PipelineError(
                f"Frame '{frame_id}' is listed in the animation but missing from the manifest."
            )
        file_name = entry.get("file")
        if not isinstance(file_name, str) or not file_name or Path(file_name).name != file_name:
            raise PipelineError(f"Frame '{frame_id}' has an invalid file reference.")
        path = base / file_name
        if not path.is_file():
            raise PipelineError(
                f"Extracted frame file is missing: working/.../extracted/{file_name}."
            )
        frames.append(SourceFrame(id=frame_id, file=file_name, path=path))

    digest = hashlib.sha256(raw_manifest).hexdigest()
    return SourceBundle(frames=frames, manifest_digest=digest)


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def _stage_settings(stage: ProcessingStage, config: ProcessingConfig) -> dict[str, Any]:
    if stage is ProcessingStage.BACKGROUND_REMOVAL:
        return {"background": config.background.model_dump(mode="json")}
    if stage is ProcessingStage.NORMALIZATION:
        return {
            "background": config.background.model_dump(mode="json"),
            "normalization": config.normalization.model_dump(mode="json"),
        }
    return {"processing": config.model_dump(mode="json")}


def _fingerprint(
    stage: ProcessingStage,
    bundle: SourceBundle,
    config: ProcessingConfig,
) -> str:
    payload = {
        "algorithm_version": _ALGORITHM_VERSION,
        "stage": stage.value,
        "source_digest": bundle.manifest_digest,
        "frames": [[frame.id, frame.file] for frame in bundle.frames],
        "settings": _stage_settings(stage, config),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_stage_manifest(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _load_base_image(frame: SourceFrame) -> Image.Image:
    try:
        return load_rgba(frame.path)
    except ImageLoadError as exc:
        raise PipelineError(str(exc)) from exc


def _compute_background_stage(
    images: Sequence[Image.Image],
    config: ProcessingConfig,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> tuple[list[Image.Image], list[dict[str, Any]], dict[str, Any]]:
    background = config.background
    outputs: list[Image.Image] = []
    metadata: list[dict[str, Any]] = []
    total = len(images)
    for index, image in enumerate(images):
        _check_cancel(cancel_event)
        result = apply_background_removal(
            image,
            mode=background.mode.value,
            color=background.color,
            tolerance=background.tolerance,
            cancel_event=cancel_event,
        )
        outputs.append(result)
        metadata.append({"empty": result.getchannel("A").getbbox() is None})
        _report(progress, (index + 1) / total if total else 1.0)
    return outputs, metadata, {"mode": background.mode.value, "tolerance": background.tolerance}


def _compute_normalization_stage(
    images: Sequence[Image.Image],
    config: ProcessingConfig,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> tuple[list[Image.Image], list[dict[str, Any]], dict[str, Any]]:
    normalization = config.normalization
    spec = NormalizationSpec(
        width=normalization.width,
        height=normalization.height,
        scale_mode=normalization.scale_mode.value,
        allow_upscale=normalization.allow_upscale,
        top_margin=normalization.top_margin,
    )
    _check_cancel(cancel_event)
    images = match_character_size(images, spec)
    scale = compute_shared_scale(images, spec)
    outputs: list[Image.Image] = []
    metadata: list[dict[str, Any]] = []
    total = len(images)
    for index, image in enumerate(images):
        _check_cancel(cancel_event)
        result = normalize_frame(image, spec, scale=scale, cancel_event=cancel_event)
        outputs.append(result)
        metadata.append({"empty": result.getchannel("A").getbbox() is None})
        _report(progress, (index + 1) / total if total else 1.0)
    return outputs, metadata, {"width": spec.width, "height": spec.height, "scale": scale}


def _compute_alignment_stage(
    images: Sequence[Image.Image],
    frame_ids: Sequence[str],
    config: ProcessingConfig,
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> tuple[list[Image.Image], list[dict[str, Any]], dict[str, Any]]:
    alignment = config.alignment
    spec = AlignmentSpec(
        width=config.normalization.width,
        height=config.normalization.height,
        pivot_mode=alignment.pivot.mode.value,
        pivot_x=alignment.pivot.x,
        pivot_y=alignment.pivot.y,
        foot_contact=alignment.foot_contact,
        offset_x=alignment.offset_x,
        offset_y=alignment.offset_y,
    )
    outputs: list[Image.Image] = []
    metadata: list[dict[str, Any]] = []
    total = len(images)
    for index, (image, frame_id) in enumerate(zip(images, frame_ids)):
        _check_cancel(cancel_event)
        offset = alignment.frame_offsets.get(frame_id)
        outcome: AlignmentOutcome = align_frame(
            image,
            spec,
            frame_offset_x=offset.x if offset else 0,
            frame_offset_y=offset.y if offset else 0,
            cancel_event=cancel_event,
        )
        outputs.append(outcome.image)
        metadata.append(
            {
                "empty": outcome.empty,
                "clipped": outcome.clipped,
                "shift_x": outcome.shift_x,
                "shift_y": outcome.shift_y,
                "bbox_before": list(outcome.bbox_before) if outcome.bbox_before else None,
                "bbox_after": list(outcome.bbox_after) if outcome.bbox_after else None,
            }
        )
        _report(progress, (index + 1) / total if total else 1.0)
    return outputs, metadata, {"pivot_mode": spec.pivot_mode, "foot_contact": spec.foot_contact}


def _recover_stage_leftovers(
    parent: Path, out_dir: Path, stage: ProcessingStage
) -> None:
    """Clean abandoned staging folders and restore an interrupted swap backup."""
    for child in parent.glob(f".{stage.value}_staging_*"):
        try:
            shutil.rmtree(child)
        except OSError as exc:
            logger.warning("Could not remove abandoned stage staging '%s': %s", child, exc)
    backups = sorted(parent.glob(f".{stage.value}_old_*"))
    if not backups:
        return
    if not out_dir.exists():
        try:
            os.replace(backups[0], out_dir)
            logger.warning(
                "Recovered previous '%s' stage output from interrupted swap.", stage.value
            )
            backups = backups[1:]
        except OSError as exc:
            logger.error(
                "Could not restore interrupted '%s' stage backup '%s': %s",
                stage.value,
                backups[0],
                exc,
            )
            return
    for old in backups:
        try:
            shutil.rmtree(old)
        except OSError as exc:
            logger.warning("Could not remove old stage backup '%s': %s", old, exc)


def _write_stage(
    project: Project,
    character: Character,
    animation: Animation,
    stage: ProcessingStage,
    bundle: SourceBundle,
    config: ProcessingConfig,
    fingerprint: str,
    images: Sequence[Image.Image],
    metadata: Sequence[dict[str, Any]],
    extra: dict[str, Any],
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    """Write a stage into a sibling staging folder, then swap atomically.

    A failed or cancelled write never modifies an existing stage output or its
    manifest: the previous directory is moved aside only for the final swap and
    restored if the swap fails.
    """
    out_dir = stage_dir(project, character.id, animation.id, stage)
    parent = out_dir.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PipelineError(f"Could not create stage output folder: {exc}") from exc
    _recover_stage_leftovers(parent, out_dir, stage)
    try:
        staging = Path(
            tempfile.mkdtemp(prefix=f".{stage.value}_staging_", dir=parent)
        )
    except OSError as exc:
        raise PipelineError(f"Could not create stage staging folder: {exc}") from exc
    backup = parent / f".{stage.value}_old_{uuid.uuid4().hex}"

    try:
        entries: list[dict[str, Any]] = []
        total = len(images)
        for index, (frame, image, meta) in enumerate(zip(bundle.frames, images, metadata)):
            _check_cancel(cancel_event)
            file_name = f"frame_{index:04d}.png"
            try:
                image.save(staging / file_name, format="PNG")
            except OSError as exc:
                raise PipelineError(f"Could not write stage frame: {exc}") from exc
            entries.append(
                {
                    "id": frame.id,
                    "index": index,
                    "file": file_name,
                    "source_file": frame.file,
                    "width": image.width,
                    "height": image.height,
                    **meta,
                }
            )
            _report(progress, 0.85 * (index + 1) / total if total else 0.85)

        warnings: list[str] = []
        if stage is ProcessingStage.PIVOT_ALIGNMENT:
            clipped = [entry["index"] for entry in entries if entry.get("clipped")]
            if clipped:
                preview = ", ".join(f"#{index + 1}" for index in clipped[:5])
                more = f" and {len(clipped) - 5} more" if len(clipped) > 5 else ""
                warnings.append(
                    f"{len(clipped)} frame{'s' if len(clipped) != 1 else ''} extend beyond the "
                    f"canvas after alignment (frames {preview}{more})."
                )
        manifest: dict[str, Any] = {
            "schema_version": STAGE_MANIFEST_SCHEMA_VERSION,
            "stage": stage.value,
            "fingerprint": fingerprint,
            "character_id": character.id,
            "animation_id": animation.id,
            "updated_at": utcnow().isoformat(),
            "frame_count": len(entries),
            "settings": _stage_settings(stage, config),
            **extra,
            "warnings": warnings,
            "frames": entries,
        }
        try:
            atomic_write_json(staging / "manifest.json", manifest)
        except OSError as exc:
            raise PipelineError(f"Could not write stage manifest: {exc}") from exc
        _check_cancel(cancel_event)

        if out_dir.exists():
            os.replace(out_dir, backup)
        try:
            os.replace(staging, out_dir)
        except BaseException:
            if backup.exists() and not out_dir.exists():
                os.replace(backup, out_dir)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        _report(progress, 1.0)
        return manifest
    except BaseException as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if backup.exists():
            if not out_dir.exists():
                try:
                    os.replace(backup, out_dir)
                except OSError as restore_exc:
                    logger.error(
                        "Could not restore previous '%s' stage output for '%s': %s",
                        stage.value,
                        animation.id,
                        restore_exc,
                    )
            else:
                shutil.rmtree(backup, ignore_errors=True)
        if isinstance(exc, OSError):
            raise PipelineError(
                f"Could not publish stage '{stage.value}': {exc}"
            ) from exc
        raise


def _stage_entries_match(
    directory: Path, manifest: dict[str, Any], bundle: SourceBundle
) -> bool:
    entries = manifest.get("frames")
    if not isinstance(entries, list) or len(entries) != len(bundle.frames):
        return False
    for frame, entry in zip(bundle.frames, entries):
        if not isinstance(entry, dict) or entry.get("id") != frame.id:
            return False
        file_name = entry.get("file")
        if not isinstance(file_name, str) or Path(file_name).name != file_name:
            return False
        if not (directory / file_name).is_file():
            return False
    return True


def _try_load_fresh_stage(
    project: Project,
    character_id: str,
    animation_id: str,
    stage: ProcessingStage,
    bundle: SourceBundle,
    fingerprint: str,
) -> list[Image.Image] | None:
    directory = stage_dir(project, character_id, animation_id, stage)
    manifest = _read_stage_manifest(directory / "manifest.json")
    if manifest is None or manifest.get("fingerprint") != fingerprint:
        return None
    if not _stage_entries_match(directory, manifest, bundle):
        return None
    images: list[Image.Image] = []
    entries = manifest["frames"]
    for entry in entries:
        try:
            images.append(load_rgba(directory / entry["file"]))
        except ImageLoadError as exc:
            logger.debug(
                "Stage '%s' failed freshness check reading '%s': %s",
                stage.value,
                entry["file"],
                exc,
            )
            return None
    return images


def _sub_progress(
    progress: ProgressCallback | None, start: float, end: float
) -> ProgressCallback | None:
    if progress is None:
        return None
    span = end - start

    def report(value: float) -> None:
        progress(start + span * max(0.0, min(1.0, value)))

    return report


def _resolve_pipeline_targets(
    project: Project,
    character: Character,
    animation: Animation,
    bundle: SourceBundle,
    requested: Sequence[ProcessingStage],
    progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> dict[ProcessingStage, dict[str, Any]]:
    config = animation.processing
    ordered_requested = [stage for stage in STAGES if stage in requested]
    if not ordered_requested:
        raise PipelineError("No processing stage was selected.")
    last_stage = ordered_requested[-1]
    last_index = STAGES.index(last_stage)

    written: dict[ProcessingStage, dict[str, Any]] = {}
    images: list[Image.Image] | None = None
    span = 1.0 / (last_index + 1)

    for stage_index, stage in enumerate(STAGES[: last_index + 1]):
        _check_cancel(cancel_event)
        fingerprint = _fingerprint(stage, bundle, config)
        window_start = stage_index * span
        window_end = (stage_index + 1) * span
        local_progress = _sub_progress(progress, window_start, window_end)
        is_requested = stage in ordered_requested
        if not is_requested:
            cached = _try_load_fresh_stage(
                project, character.id, animation.id, stage, bundle, fingerprint
            )
            if cached is not None:
                images = cached
                continue

        if images is None:
            base_images: list[Image.Image] = []
            for frame in bundle.frames:
                _check_cancel(cancel_event)
                base_images.append(_load_base_image(frame))
            images = base_images

        # Compute and write phases share the stage's progress window so the
        # reported progress never moves backwards within a stage.
        if is_requested:
            compute_progress = _sub_progress(local_progress, 0.0, 0.7)
            write_progress = _sub_progress(local_progress, 0.7, 1.0)
        else:
            compute_progress = local_progress
            write_progress = None

        if stage is ProcessingStage.BACKGROUND_REMOVAL:
            outputs, metadata, extra = _compute_background_stage(
                images, config, compute_progress, cancel_event
            )
        elif stage is ProcessingStage.NORMALIZATION:
            outputs, metadata, extra = _compute_normalization_stage(
                images, config, compute_progress, cancel_event
            )
        else:
            outputs, metadata, extra = _compute_alignment_stage(
                images,
                [frame.id for frame in bundle.frames],
                config,
                compute_progress,
                cancel_event,
            )

        if is_requested:
            written[stage] = _write_stage(
                project,
                character,
                animation,
                stage,
                bundle,
                config,
                fingerprint,
                outputs,
                metadata,
                extra,
                write_progress,
                cancel_event,
            )
        images = outputs

    if progress is not None:
        progress(1.0)
    return written


def run_stage(
    project: Project,
    character_id: str,
    animation_id: str,
    stage: ProcessingStage,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one processing stage and write its output; earlier stages are re-derived if stale."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    bundle = load_source_bundle(project, character_id, animation_id)
    manifests = _resolve_pipeline_targets(
        project, character, animation, bundle, [stage], progress, cancel_event
    )
    return manifests[stage]


def run_all_stages(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, dict[str, Any]]:
    """Run and write every processing stage in pipeline order."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    bundle = load_source_bundle(project, character_id, animation_id)
    return _resolve_pipeline_targets(
        project, character, animation, bundle, list(STAGES), progress, cancel_event
    )


def run_batch_stages(
    project: Project,
    targets: Sequence[tuple[str, str]],
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> BatchResult:
    """Run all stages for several ``(character_id, animation_id)`` targets.

    Each animation uses its own saved processing profile. A failure in one
    animation is recorded and the batch continues with the rest. Cancellation
    stops at the next frame boundary/next animation and keeps completed outputs.
    """
    unique_targets = list(dict.fromkeys(targets))
    total = len(unique_targets)
    if total == 0:
        raise PipelineError("No animations were selected for batch processing.")

    succeeded: list[tuple[str, str]] = []
    failures: list[BatchFailure] = []
    cancelled = False

    for index, (character_id, animation_id) in enumerate(unique_targets):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        def local_progress(value: float, *, _index: int = index) -> None:
            if progress is not None:
                clamped = max(0.0, min(1.0, value))
                progress((_index + clamped) / total)

        animation_name = animation_id
        try:
            character = get_character(project, character_id)
            animation = get_animation(character, animation_id)
            animation_name = animation.name
            run_all_stages(
                project,
                character_id,
                animation_id,
                progress=local_progress,
                cancel_event=cancel_event,
            )
        except ProcessingCancelled:
            cancelled = True
            break
        except (ProcessingError, ProjectError, OSError, ValueError) as exc:
            failures.append(
                BatchFailure(
                    character_id=character_id,
                    animation_id=animation_id,
                    animation_name=animation_name,
                    error=str(exc),
                )
            )
        else:
            succeeded.append((character_id, animation_id))
        if progress is not None:
            progress((index + 1) / total)

    if not cancelled and progress is not None:
        progress(1.0)
    return BatchResult(
        total=total,
        succeeded=tuple(succeeded),
        failures=tuple(failures),
        cancelled=cancelled,
    )


def _stage_status_from_bundle(
    project: Project,
    character_id: str,
    animation_id: str,
    animation: Animation,
    stage: ProcessingStage,
    bundle: SourceBundle,
) -> StageStatus:
    fingerprint = _fingerprint(stage, bundle, animation.processing)
    directory = stage_dir(project, character_id, animation_id, stage)
    manifest = _read_stage_manifest(directory / "manifest.json")
    if manifest is None:
        return StageStatus(
            stage=stage,
            fresh=False,
            updated_at=None,
            frame_count=len(bundle.frames),
            clipped_count=0,
            warnings=(),
        )
    # Freshness only checks metadata and that output files exist; thumbnails and
    # later stages load pixels lazily so opening the UI never decodes every PNG.
    fresh = manifest.get("fingerprint") == fingerprint and _stage_entries_match(
        directory, manifest, bundle
    )
    entries = manifest.get("frames") if isinstance(manifest.get("frames"), list) else []
    warnings = manifest.get("warnings") if isinstance(manifest.get("warnings"), list) else []
    clipped = sum(
        1 for entry in entries if isinstance(entry, dict) and entry.get("clipped")
    )
    updated_at = manifest.get("updated_at") if isinstance(manifest.get("updated_at"), str) else None
    return StageStatus(
        stage=stage,
        fresh=fresh,
        updated_at=updated_at,
        frame_count=len(bundle.frames),
        clipped_count=clipped,
        warnings=tuple(str(item) for item in warnings),
        manifest=manifest if fresh else None,
    )


def stage_status(
    project: Project, character_id: str, animation_id: str, stage: ProcessingStage
) -> StageStatus:
    """Report whether a stage's outputs match the current frames and settings."""
    animation = get_animation(get_character(project, character_id), animation_id)
    try:
        bundle = load_source_bundle(project, character_id, animation_id)
    except ProcessingError:
        return StageStatus(
            stage=stage,
            fresh=False,
            updated_at=None,
            frame_count=len(animation.frames),
            clipped_count=0,
            warnings=(),
        )
    return _stage_status_from_bundle(
        project, character_id, animation_id, animation, stage, bundle
    )


def all_stage_statuses(
    project: Project, character_id: str, animation_id: str
) -> list[StageStatus]:
    animation = get_animation(get_character(project, character_id), animation_id)
    try:
        bundle = load_source_bundle(project, character_id, animation_id)
    except ProcessingError:
        return [
            StageStatus(
                stage=stage,
                fresh=False,
                updated_at=None,
                frame_count=len(animation.frames),
                clipped_count=0,
                warnings=(),
            )
            for stage in STAGES
        ]
    return [
        _stage_status_from_bundle(
            project, character_id, animation_id, animation, stage, bundle
        )
        for stage in STAGES
    ]


def alignment_spec(config: ProcessingConfig) -> AlignmentSpec:
    normalization = config.normalization
    alignment = config.alignment
    return AlignmentSpec(
        width=normalization.width,
        height=normalization.height,
        pivot_mode=alignment.pivot.mode.value,
        pivot_x=alignment.pivot.x,
        pivot_y=alignment.pivot.y,
        foot_contact=alignment.foot_contact,
        offset_x=alignment.offset_x,
        offset_y=alignment.offset_y,
    )


def load_final_frames(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> FinalFrameSet:
    """Load final frames for Animation Studio preview.

    Fresh pivot-alignment outputs are read directly from disk. When stages are
    missing or stale (for example right after Frame Editor edits), the current
    pipeline is evaluated in memory without writing any files so the studio
    preview still matches what an export would produce.
    """
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    if not animation.frames:
        raise PipelineError(
            f"Animation '{animation.name}' has no frames to preview."
        )
    statuses = all_stage_statuses(project, character_id, animation_id)
    if all(status.fresh for status in statuses):
        bundle = load_source_bundle(project, character_id, animation_id)
        fingerprint = _fingerprint(
            ProcessingStage.PIVOT_ALIGNMENT, bundle, animation.processing
        )
        images = _try_load_fresh_stage(
            project,
            character_id,
            animation_id,
            ProcessingStage.PIVOT_ALIGNMENT,
            bundle,
            fingerprint,
        )
        if images is not None:
            warnings = tuple(w for status in statuses for w in status.warnings)
            normalization = animation.processing.normalization
            if progress is not None:
                progress(1.0)
            return FinalFrameSet(
                frames=[
                    FinalFrame(id=frame.id, image=image)
                    for frame, image in zip(bundle.frames, images)
                ],
                width=normalization.width,
                height=normalization.height,
                used_stage_outputs=True,
                warnings=warnings,
            )
    preview = preview_pipeline(
        project,
        character_id,
        animation_id,
        progress=progress,
        cancel_event=cancel_event,
    )
    warnings: list[str] = []
    if preview.clipped_count:
        warnings.append(
            f"{preview.clipped_count} frame{'s' if preview.clipped_count != 1 else ''} "
            "extend beyond the canvas after alignment."
        )
    if preview.empty_count:
        warnings.append(
            f"{preview.empty_count} frame{'s' if preview.empty_count != 1 else ''} "
            "are empty after processing."
        )
    return FinalFrameSet(
        frames=[
            FinalFrame(id=frame.frame_id, image=frame.processed)
            for frame in preview.frames
        ],
        width=preview.width,
        height=preview.height,
        used_stage_outputs=False,
        warnings=tuple(warnings),
    )


def preview_pipeline(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    config: ProcessingConfig | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ProcessingPreview:
    """Compute an in-memory before/after preview without writing any files."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    active = config if config is not None else animation.processing
    bundle = load_source_bundle(project, character_id, animation_id)

    base_progress = _sub_progress(progress, 0.0, 0.15)
    bg_progress = _sub_progress(progress, 0.15, 0.45)
    norm_progress = _sub_progress(progress, 0.45, 0.72)
    align_progress = _sub_progress(progress, 0.72, 1.0)

    originals: list[Image.Image] = []
    for index, frame in enumerate(bundle.frames):
        _check_cancel(cancel_event)
        originals.append(_load_base_image(frame))
        if base_progress is not None:
            base_progress((index + 1) / len(bundle.frames))

    background_config = active.background
    bg_fingerprint = _fingerprint(ProcessingStage.BACKGROUND_REMOVAL, bundle, active)
    background_images = (
        _try_load_fresh_stage(
            project, character_id, animation_id,
            ProcessingStage.BACKGROUND_REMOVAL, bundle, bg_fingerprint,
        )
        if background_config.mode is not BackgroundRemovalMode.NONE
        else None
    )
    if background_images is None:
        background_images, _bg_meta, _bg_extra = _compute_background_stage(
            originals, active, bg_progress, cancel_event
        )
    elif bg_progress is not None:
        bg_progress(1.0)

    normalization = active.normalization
    spec = NormalizationSpec(
        width=normalization.width,
        height=normalization.height,
        scale_mode=normalization.scale_mode.value,
        allow_upscale=normalization.allow_upscale,
        top_margin=normalization.top_margin,
    )
    _check_cancel(cancel_event)
    background_images = match_character_size(background_images, spec)
    shared_scale = compute_shared_scale(background_images, spec)
    normalized: list[Image.Image] = []
    for index, image in enumerate(background_images):
        _check_cancel(cancel_event)
        normalized.append(
            normalize_frame(image, spec, scale=shared_scale, cancel_event=cancel_event)
        )
        if norm_progress is not None:
            norm_progress((index + 1) / len(background_images))

    spec_alignment = alignment_spec(active)
    framesout: list[FramePreview] = []
    for index, (source_frame, original, image) in enumerate(
        zip(bundle.frames, originals, normalized)
    ):
        _check_cancel(cancel_event)
        offset = active.alignment.frame_offsets.get(source_frame.id)
        outcome = align_frame(
            image,
            spec_alignment,
            frame_offset_x=offset.x if offset else 0,
            frame_offset_y=offset.y if offset else 0,
            cancel_event=cancel_event,
        )
        framesout.append(
            FramePreview(
                frame_id=source_frame.id,
                original=original,
                processed=outcome.image,
                bbox=outcome.bbox_after,
                shift_x=outcome.shift_x,
                shift_y=outcome.shift_y,
                clipped=outcome.clipped,
                empty=outcome.empty,
            )
        )
        if align_progress is not None:
            align_progress((index + 1) / len(normalized))

    if progress is not None:
        progress(1.0)
    return ProcessingPreview(
        frames=framesout,
        width=spec.width,
        height=spec.height,
        shared_scale=shared_scale,
        config=active,
    )


__all__ = [
    "STAGES",
    "MAX_FINISHED_JOBS",
    "BatchFailure",
    "BatchResult",
    "FinalFrame",
    "FinalFrameSet",
    "alignment_spec",
    "FramePreview",
    "ProcessingPreview",
    "SourceBundle",
    "SourceFrame",
    "StageStatus",
    "all_stage_statuses",
    "animation_work_dir",
    "extracted_dir",
    "load_final_frames",
    "load_source_bundle",
    "preview_pipeline",
    "register_job",
    "run_all_stages",
    "run_batch_stages",
    "run_stage",
    "stage_dir",
    "stage_manifest_path",
    "stage_status",
    "trim_processing_jobs",
]
