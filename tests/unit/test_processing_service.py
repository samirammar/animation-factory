from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from animation_factory.core import character_service, import_service, processing_service
from animation_factory.core.models import (
    AlignmentConfig,
    BackgroundRemovalConfig,
    BackgroundRemovalMode,
    FrameOffset,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    ProcessingConfig,
    ProcessingStage,
    Project,
    ScaleMode,
)
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectValidationError,
)
from animation_factory.processing.errors import PipelineError, ProcessingCancelled
from animation_factory.processing.image_loader import load_rgba

BLUE = (40, 100, 220, 255)
GREEN = (40, 190, 110, 255)
WHITE = (255, 255, 255, 255)


def _source_frame(path: Path, color: tuple[int, int, int, int], rect: tuple[int, int, int, int]) -> Path:
    image = Image.new("RGBA", (24, 24), WHITE)
    left, top, right, bottom = rect
    ImageDraw.Draw(image).rectangle([left, top, right - 1, bottom - 1], fill=color)
    image.save(path)
    return path


def _prepare_animation(
    manager: ProjectManager, tmp_path: Path
) -> tuple[Project, str, str, list[Path], dict[str, str]]:
    project = manager.create_project(
        "Pipeline Lab", parent_dir=tmp_path, frame_width=32, frame_height=32
    )
    character = character_service.add_character(
        project,
        name="Hero",
        pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER),
    )
    animation = character_service.add_animation(project, character.id, name="Walk")
    sources = [
        _source_frame(tmp_path / "frame_1.png", BLUE, (4, 4, 12, 12)),   # content 8x8
        _source_frame(tmp_path / "frame_2.png", GREEN, (10, 8, 16, 14)),  # content 6x6
    ]
    staged = import_service.stage_import_files(project, sources)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan
        )
    finally:
        import_service.discard_staged_import(project, staged)

    extracted = processing_service.extracted_dir(project, character.id, animation.id)
    originals = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(extracted.glob("frame_*.png"))
    }
    return project, character.id, animation.id, sources, originals


def _configure(
    manager: ProjectManager,
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    background: BackgroundRemovalConfig | None = None,
    normalization: NormalizationConfig | None = None,
    alignment: AlignmentConfig | None = None,
) -> None:
    character_service.update_animation_processing(
        project,
        character_id,
        animation_id,
        background=background
        or BackgroundRemovalConfig(mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=0),
        normalization=normalization
        or NormalizationConfig(width=32, height=32, scale_mode=ScaleMode.FIT, allow_upscale=False),
        alignment=alignment
        or AlignmentConfig(pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER)),
    )
    manager.save_project(project)


def _statuses(project: Project, character_id: str, animation_id: str) -> dict[ProcessingStage, processing_service.StageStatus]:
    return {
        status.stage: status
        for status in processing_service.all_stage_statuses(project, character_id, animation_id)
    }


def _bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    return image.getchannel("A").getbbox()


def test_preview_is_non_destructive_and_shows_before_after(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)

    preview = processing_service.preview_pipeline(project, char_id, anim_id)
    assert len(preview.frames) == 2
    assert preview.shared_scale == pytest.approx(1.0)
    assert (preview.width, preview.height) == (32, 32)
    first = preview.frames[0]
    assert first.original.getpixel((0, 0)) == WHITE  # before: opaque background
    assert first.processed.getpixel((0, 0))[3] == 0  # after: background keyed out
    assert first.processed.getpixel((12, 24)) == BLUE
    assert first.bbox == (12, 24, 20, 32)
    assert preview.frames[1].bbox == (13, 26, 19, 32)
    assert preview.clipped_count == 0 and preview.empty_count == 0

    # Preview does not write stage output directories.
    for stage in processing_service.STAGES:
        assert not processing_service.stage_dir(project, char_id, anim_id, stage).exists()
    extracted = processing_service.extracted_dir(project, char_id, anim_id)
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(extracted.glob("frame_*.png"))
    } == originals


def test_stages_run_independently_and_write_expected_outputs(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)

    # Stage 1: background removal only.
    bg_manifest = processing_service.run_stage(
        project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
    )
    assert bg_manifest["stage"] == "background_removal"
    bg_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
    )
    assert sorted(path.name for path in bg_dir.glob("frame_*.png")) == [
        "frame_0000.png",
        "frame_0001.png",
    ]
    bg_frame = load_rgba(bg_dir / "frame_0000.png")
    assert bg_frame.size == (24, 24)
    assert bg_frame.getpixel((0, 0))[3] == 0
    assert bg_frame.getpixel((4, 4)) == BLUE

    statuses = _statuses(project, char_id, anim_id)
    assert statuses[ProcessingStage.BACKGROUND_REMOVAL].fresh is True
    assert statuses[ProcessingStage.NORMALIZATION].fresh is False
    assert statuses[ProcessingStage.PIVOT_ALIGNMENT].fresh is False
    assert not processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.NORMALIZATION
    ).exists()

    # Stage 2: normalization only; background is re-derived in memory.
    norm_manifest = processing_service.run_stage(
        project, char_id, anim_id, ProcessingStage.NORMALIZATION
    )
    assert norm_manifest["stage"] == "normalization"
    assert norm_manifest["scale"] == pytest.approx(1.0)
    norm_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.NORMALIZATION
    )
    norm_frame = load_rgba(norm_dir / "frame_0000.png")
    assert norm_frame.size == (32, 32)
    assert _bbox(norm_frame) == (12, 12, 20, 20)
    assert _bbox(load_rgba(norm_dir / "frame_0001.png")) == (13, 13, 19, 19)

    statuses = _statuses(project, char_id, anim_id)
    assert statuses[ProcessingStage.BACKGROUND_REMOVAL].fresh is True
    assert statuses[ProcessingStage.NORMALIZATION].fresh is True
    assert statuses[ProcessingStage.PIVOT_ALIGNMENT].fresh is False

    # Stage 3: pivot alignment only; recomputes from normalized outputs.
    align_manifest = processing_service.run_stage(
        project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT
    )
    assert align_manifest["stage"] == "pivot_alignment"
    align_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT
    )
    aligned0 = load_rgba(align_dir / "frame_0000.png")
    aligned1 = load_rgba(align_dir / "frame_0001.png")
    assert _bbox(aligned0) == (12, 24, 20, 32)
    assert _bbox(aligned1) == (13, 26, 19, 32)
    assert all(status.fresh for status in _statuses(project, char_id, anim_id).values())
    assert all(status.frame_count == 2 for status in _statuses(project, char_id, anim_id).values())

    # Source extracted files are untouched after all processing.
    extracted = processing_service.extracted_dir(project, char_id, anim_id)
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(extracted.glob("frame_*.png"))
    } == originals


def test_changing_settings_invalidates_only_dependent_stages(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)
    processing_service.run_all_stages(project, char_id, anim_id)
    assert all(status.fresh for status in _statuses(project, char_id, anim_id).values())

    # Alignment-only change: background and normalization outputs stay valid.
    character_service.update_animation_processing(
        project,
        char_id,
        anim_id,
        alignment=AlignmentConfig(
            pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER), offset_x=2
        ),
    )
    manager.save_project(project)
    statuses = _statuses(project, char_id, anim_id)
    assert statuses[ProcessingStage.BACKGROUND_REMOVAL].fresh is True
    assert statuses[ProcessingStage.NORMALIZATION].fresh is True
    assert statuses[ProcessingStage.PIVOT_ALIGNMENT].fresh is False

    processing_service.run_stage(project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT)
    align_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT
    )
    assert _bbox(load_rgba(align_dir / "frame_0000.png")) == (14, 24, 22, 32)
    assert _bbox(load_rgba(align_dir / "frame_0001.png")) == (15, 26, 21, 32)
    assert all(status.fresh for status in _statuses(project, char_id, anim_id).values())

    # Background change invalidates every downstream stage.
    character_service.update_animation_processing(
        project,
        char_id,
        anim_id,
        background=BackgroundRemovalConfig(mode=BackgroundRemovalMode.NONE),
    )
    manager.save_project(project)
    statuses = _statuses(project, char_id, anim_id)
    assert all(not status.fresh for status in statuses.values())


def test_per_frame_offsets_apply_to_one_frame_and_clear(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)
    processing_service.run_all_stages(project, char_id, anim_id)
    character = character_service.get_character(project, char_id)
    animation = character_service.get_animation(character, anim_id)
    first_id = animation.frames[0]

    updated = character_service.set_frame_offset(project, char_id, anim_id, first_id, -2, -4)
    manager.save_project(project)
    assert updated.processing.alignment.frame_offsets[first_id] == FrameOffset(x=-2, y=-4)
    statuses = _statuses(project, char_id, anim_id)
    assert statuses[ProcessingStage.BACKGROUND_REMOVAL].fresh is True
    assert statuses[ProcessingStage.NORMALIZATION].fresh is True
    assert statuses[ProcessingStage.PIVOT_ALIGNMENT].fresh is False

    processing_service.run_stage(project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT)
    align_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT
    )
    assert _bbox(load_rgba(align_dir / "frame_0000.png")) == (10, 20, 18, 28)
    assert _bbox(load_rgba(align_dir / "frame_0001.png")) == (13, 26, 19, 32)

    cleared = character_service.clear_frame_offsets(project, char_id, anim_id)
    manager.save_project(project)
    assert cleared.processing.alignment.frame_offsets == {}
    processing_service.run_stage(project, char_id, anim_id, ProcessingStage.PIVOT_ALIGNMENT)
    assert _bbox(load_rgba(align_dir / "frame_0000.png")) == (12, 24, 20, 32)

    # Setting (0, 0) also clears the stored offset.
    character_service.set_frame_offset(project, char_id, anim_id, first_id, 3, 1)
    cleared_zero = character_service.set_frame_offset(
        project, char_id, anim_id, first_id, 0, 0
    )
    assert cleared_zero.processing.alignment.frame_offsets == {}
    with pytest.raises(ProjectValidationError, match="Frame not found"):
        character_service.set_frame_offset(project, char_id, anim_id, "missing", 1, 1)


def test_configuration_and_offsets_survive_project_reopen(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)
    character = character_service.get_character(project, char_id)
    animation = character_service.get_animation(character, anim_id)
    first_id = animation.frames[0]
    character_service.set_frame_offset(project, char_id, anim_id, first_id, 4, -1)
    manager.save_project(project)
    processing_service.run_all_stages(project, char_id, anim_id)

    reopened = manager.open_project(project.directory)
    reopened_char = character_service.get_character(reopened, char_id)
    reopened_anim = character_service.get_animation(reopened_char, anim_id)
    processing = reopened_anim.processing
    assert processing.background.mode is BackgroundRemovalMode.COLOR
    assert processing.background.color == "#FFFFFF"
    assert processing.background.tolerance == 0
    assert processing.normalization.width == 32
    assert processing.normalization.scale_mode is ScaleMode.FIT
    assert processing.alignment.pivot.mode is PivotMode.BOTTOM_CENTER
    assert processing.alignment.frame_offsets[first_id] == FrameOffset(x=4, y=-1)
    assert reopened_anim.frames == animation.frames
    assert all(status.fresh for status in _statuses(reopened, char_id, anim_id).values())


def test_duplicate_animation_copies_processing_and_remaps_frame_offsets(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)
    character = character_service.get_character(project, char_id)
    animation = character_service.get_animation(character, anim_id)
    old_first = animation.frames[0]
    character_service.set_frame_offset(project, char_id, anim_id, old_first, 5, 6)

    duplicate = character_service.duplicate_animation(project, char_id, anim_id)
    manager.save_project(project)
    assert len(duplicate.frames) == 2
    assert set(duplicate.frames).isdisjoint({old_first, animation.frames[1]})
    assert duplicate.processing.background == animation.processing.background
    assert duplicate.processing.normalization == animation.processing.normalization
    assert duplicate.processing.alignment.pivot == animation.processing.alignment.pivot
    assert duplicate.processing.alignment.frame_offsets == {
        duplicate.frames[0]: FrameOffset(x=5, y=6)
    }
    # Derived stage outputs are not copied; the duplicate starts needing processing.
    assert not processing_service.stage_dir(
        project, char_id, duplicate.id, ProcessingStage.PIVOT_ALIGNMENT
    ).exists()


def test_cancellation_and_missing_frames_fail_cleanly(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, anim_id)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        processing_service.run_stage(
            project,
            char_id,
            anim_id,
            ProcessingStage.BACKGROUND_REMOVAL,
            cancel_event=cancel,
        )
    assert not processing_service.stage_manifest_path(
        project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
    ).exists()
    extracted = processing_service.extracted_dir(project, char_id, anim_id)
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(extracted.glob("frame_*.png"))
    } == originals

    character = character_service.get_character(project, char_id)
    empty = character_service.add_animation(project, char_id, name="Idle")
    with pytest.raises(PipelineError, match="no extracted frames"):
        processing_service.run_all_stages(project, char_id, empty.id)
    with pytest.raises(PipelineError, match="no extracted frames"):
        processing_service.preview_pipeline(project, char_id, empty.id)


def _add_animation_with_frames(
    manager: ProjectManager,
    project: Project,
    character_id: str,
    tmp_path: Path,
    name: str,
    source_paths: list[Path],
) -> str:
    animation = character_service.add_animation(project, character_id, name=name)
    staged = import_service.stage_import_files(project, source_paths)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(
            manager, project, character_id, animation.id, plan
        )
    finally:
        import_service.discard_staged_import(project, staged)
    _configure(manager, project, character_id, animation.id)
    return animation.id


def test_batch_processing_continues_after_failure_and_reports_summary(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, walk_id, sources, originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, walk_id)
    run_id = _add_animation_with_frames(
        manager, project, char_id, tmp_path, "Run", sources
    )
    idle_id = character_service.add_animation(project, char_id, name="Idle").id
    manager.save_project(project)

    progress_values: list[float] = []
    result = processing_service.run_batch_stages(
        project,
        [(char_id, walk_id), (char_id, run_id), (char_id, idle_id)],
        progress=progress_values.append,
    )

    assert result.total == 3
    assert result.cancelled is False
    assert result.succeeded == ((char_id, walk_id), (char_id, run_id))
    assert result.succeeded_count == 2
    assert result.failed_count == 1
    failure = result.failures[0]
    assert failure.animation_id == idle_id
    assert failure.animation_name == "Idle"
    assert "no extracted frames" in failure.error
    assert progress_values == sorted(progress_values)
    assert progress_values[-1] == pytest.approx(1.0)
    for animation_id in (walk_id, run_id):
        assert all(
            status.fresh
            for status in _statuses(project, char_id, animation_id).values()
        )
    extracted = processing_service.extracted_dir(project, char_id, walk_id)
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(extracted.glob("frame_*.png"))
    } == originals


def test_batch_processing_cancels_between_animations(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, walk_id, sources, _originals = _prepare_animation(manager, tmp_path)
    _configure(manager, project, char_id, walk_id)
    run_id = _add_animation_with_frames(
        manager, project, char_id, tmp_path, "Run", sources
    )
    manager.save_project(project)
    cancel = threading.Event()

    def on_progress(value: float) -> None:
        if value >= 0.5:
            cancel.set()

    result = processing_service.run_batch_stages(
        project,
        [(char_id, walk_id), (char_id, run_id)],
        progress=on_progress,
        cancel_event=cancel,
    )
    assert result.cancelled is True
    assert result.succeeded == ((char_id, walk_id),)
    assert result.failures == ()
    assert all(
        status.fresh for status in _statuses(project, char_id, walk_id).values()
    )
    assert all(
        not status.fresh for status in _statuses(project, char_id, run_id).values()
    )
    with pytest.raises(PipelineError, match="No animations"):
        processing_service.run_batch_stages(project, [])


def test_processing_job_history_is_trimmed_without_dropping_active_jobs(
    manager: ProjectManager,
) -> None:
    from animation_factory.core.models import JobStatus, ProcessingJob

    project = manager.create_project("Jobs Lab")
    finished = [
        ProcessingJob(label=f"done {index}", stage="batch", status=JobStatus.COMPLETED)
        for index in range(12)
    ]
    active = [
        ProcessingJob(label="running", stage="batch", status=JobStatus.RUNNING),
        ProcessingJob(label="pending", stage="batch", status=JobStatus.PENDING),
    ]
    for job in (*finished, *active):
        processing_service.register_job(project, job)
    processing_service.trim_processing_jobs(project, max_finished=5)
    remaining = project.processing_jobs
    assert len(remaining) == 7
    assert active[0] in remaining and active[1] in remaining
    kept_finished = [job for job in remaining if job.status is JobStatus.COMPLETED]
    assert len(kept_finished) == 5
    assert {job.label for job in kept_finished} == {f"done {i}" for i in range(7, 12)}


def test_processing_models_validate_values(manager: ProjectManager) -> None:
    project = manager.create_project("Validation Lab", frame_width=64, frame_height=96)
    character = character_service.add_character(
        project,
        name="Hero",
        pivot=PivotConfig(mode=PivotMode.CUSTOM, x=0.25, y=0.9),
        frame_width=48,
        frame_height=80,
    )
    animation = character_service.add_animation(project, character.id, name="Idle")
    assert animation.processing.normalization.width == 48
    assert animation.processing.normalization.height == 80
    assert animation.processing.alignment.pivot.mode is PivotMode.CUSTOM
    assert animation.processing.alignment.pivot.x == 0.25
    assert animation.processing.background.mode is BackgroundRemovalMode.NONE

    defaults = character_service.default_processing_config(project, character)
    assert defaults.normalization.width == 48

    with pytest.raises(ValidationError):
        BackgroundRemovalConfig(color="white")
    with pytest.raises(ValidationError):
        BackgroundRemovalConfig(mode=BackgroundRemovalMode.COLOR, tolerance=101)
    with pytest.raises(ValidationError):
        NormalizationConfig(width=4, height=32)
    with pytest.raises(ValidationError):
        PivotConfig(mode=PivotMode.CUSTOM, x=0.5)
    with pytest.raises(ValidationError):
        FrameOffset(x=99999, y=0)
    normalized = BackgroundRemovalConfig(color="#abc")
    assert normalized.color == "#AABBCC"
    config = ProcessingConfig()
    assert config.background.mode is BackgroundRemovalMode.NONE


def test_failed_or_cancelled_stage_write_preserves_previous_output(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(
        manager, tmp_path
    )
    _configure(
        manager,
        project,
        char_id,
        anim_id,
        background=BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=0
        ),
    )
    first = processing_service.run_stage(
        project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
    )
    out_dir = processing_service.stage_dir(
        project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
    )
    hashes_before = {
        child.name: hashlib.sha256(child.read_bytes()).hexdigest()
        for child in sorted(out_dir.iterdir())
        if child.is_file()
    }
    manifest_before = (out_dir / "manifest.json").read_bytes()

    # Change settings so a new fingerprint is written, then fail while writing
    # the new manifest: the previous stage output must stay intact.
    _configure(
        manager,
        project,
        char_id,
        anim_id,
        background=BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=20
        ),
    )

    def failing_manifest(*args, **kwargs):
        raise OSError("disk full (simulated)")

    monkeypatch.setattr(processing_service, "atomic_write_json", failing_manifest)
    with pytest.raises(PipelineError, match="Could not write stage manifest"):
        processing_service.run_stage(
            project, char_id, anim_id, ProcessingStage.BACKGROUND_REMOVAL
        )
    monkeypatch.undo()
    assert (out_dir / "manifest.json").read_bytes() == manifest_before
    assert {
        child.name: hashlib.sha256(child.read_bytes()).hexdigest()
        for child in sorted(out_dir.iterdir())
        if child.is_file()
    } == hashes_before
    assert not [p for p in out_dir.parent.iterdir() if p.name.startswith(".")]
    assert first["fingerprint"] == processing_service._read_stage_manifest(
        out_dir / "manifest.json"
    )["fingerprint"]

    # Cancel after one frame has been written into staging: existing output
    # remains untouched and no staging directory is left behind.
    _configure(
        manager,
        project,
        char_id,
        anim_id,
        background=BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=35
        ),
    )
    cancel = threading.Event()

    def cancel_after_first_write(value: float) -> None:
        if value > 0.75:
            cancel.set()

    with pytest.raises(ProcessingCancelled):
        processing_service.run_stage(
            project,
            char_id,
            anim_id,
            ProcessingStage.BACKGROUND_REMOVAL,
            progress=cancel_after_first_write,
            cancel_event=cancel,
        )
    assert (out_dir / "manifest.json").read_bytes() == manifest_before
    assert {
        child.name: hashlib.sha256(child.read_bytes()).hexdigest()
        for child in sorted(out_dir.iterdir())
        if child.is_file()
    } == hashes_before
    assert not [p for p in out_dir.parent.iterdir() if p.name.startswith(".")]


def test_abandoned_stage_staging_and_backup_are_recovered(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, _sources, _originals = _prepare_animation(
        manager, tmp_path
    )
    _configure(manager, project, char_id, anim_id)
    stage = ProcessingStage.NORMALIZATION
    processing_service.run_stage(project, char_id, anim_id, stage)
    out_dir = processing_service.stage_dir(project, char_id, anim_id, stage)
    parent = out_dir.parent
    stale_staging = parent / f".{stage.value}_staging_abandoned"
    stale_staging.mkdir()
    (stale_staging / "partial.txt").write_text("partial", encoding="utf-8")
    # Simulate a crash after moving the old output aside but before the swap.
    crashed_backup = parent / f".{stage.value}_old_abandoned"
    out_dir.rename(crashed_backup)

    manifest = processing_service.run_stage(project, char_id, anim_id, stage)
    assert manifest["stage"] == stage.value
    assert out_dir.is_dir()
    assert not stale_staging.exists()
    assert not crashed_backup.exists()
    assert not [child for child in parent.iterdir() if child.name.startswith(".")]
    status = processing_service.stage_status(project, char_id, anim_id, stage)
    assert status.fresh is True
