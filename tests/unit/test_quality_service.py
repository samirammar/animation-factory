from __future__ import annotations

import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from animation_factory.core import (
    character_service,
    frame_editor_service,
    import_service,
    processing_service,
    quality_service,
)
from animation_factory.core.models import (
    AlignmentConfig,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    Project,
    QualityThresholds,
    ScaleMode,
)
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectStorageError,
    ProjectValidationError,
)
from animation_factory.core.quality_service import QualityState
from animation_factory.processing.errors import PipelineError, ProcessingCancelled


def _pattern_frame(kind: int) -> Image.Image:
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


def _prepared_project(
    manager: ProjectManager, tmp_path: Path
) -> tuple[Project, str, str]:
    project = manager.create_project(
        "Quality Lab", parent_dir=tmp_path, frame_width=64, frame_height=64
    )
    character = character_service.add_character(project, name="Hero")
    animation = character_service.add_animation(project, character.id, name="Walk")
    sources = []
    for index in range(4):
        path = tmp_path / f"frame_{index}.png"
        _pattern_frame(index).save(path)
        sources.append(path)
    staged = import_service.stage_import_files(project, sources)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan
        )
    finally:
        import_service.discard_staged_import(project, staged)
    character_service.update_animation_processing(
        project,
        character.id,
        animation.id,
        normalization=NormalizationConfig(
            width=64, height=64, scale_mode=ScaleMode.NONE
        ),
        alignment=AlignmentConfig(
            pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER)
        ),
    )
    processing_service.run_all_stages(project, character.id, animation.id)
    manager.save_project(project)
    return project, character.id, animation.id


def _anim(project: Project, character_id: str, animation_id: str):
    return character_service.get_animation(
        character_service.get_character(project, character_id), animation_id
    )


def test_analyze_clean_animation_save_approve_and_reopen(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _prepared_project(manager, tmp_path)
    progress: list[float] = []
    report = quality_service.analyze_animation(
        project, char_id, anim_id, progress=progress.append
    )
    assert report.animation_id == anim_id
    assert report.frame_count == 4
    assert report.issues == []
    assert report.approved is False
    assert report.fingerprint
    assert report.error_count == report.warning_count == report.info_count == 0
    assert progress and progress[-1] == 1.0
    assert progress == sorted(progress)

    quality_service.save_report(project, char_id, anim_id, report)
    manager.save_project(project)
    assert quality_service.report_is_current(project, char_id, anim_id) is True
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.CLEAN
    summary = quality_service.project_quality_summary(project)
    assert (summary.total_animations, summary.approved_animations, summary.stale_reports) == (1, 0, 0)

    approved = quality_service.set_approval(
        project, char_id, anim_id, approved=True, note="  Reviewed manually  "
    )
    assert approved.approved is True
    assert approved.approval_note == "Reviewed manually"
    assert approved.approved_at is not None
    manager.save_project(project)
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.APPROVED
    summary = quality_service.project_quality_summary(project)
    assert summary.approved_animations == 1

    reopened = manager.open_project(project.directory)
    reopened_report = _anim(reopened, char_id, anim_id).quality_report
    assert reopened_report is not None
    assert reopened_report.approved is True
    assert reopened_report.approval_note == "Reviewed manually"
    assert reopened_report.approved_at is not None
    assert quality_service.report_is_current(reopened, char_id, anim_id) is True
    assert quality_service.animation_quality_state(reopened, char_id, anim_id) is QualityState.APPROVED

    revoked = quality_service.set_approval(reopened, char_id, anim_id, approved=False)
    assert revoked.approved is False and revoked.approved_at is None
    assert revoked.approval_note == ""


def test_report_becomes_stale_after_edits_and_threshold_changes(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _prepared_project(manager, tmp_path)
    report = quality_service.analyze_animation(project, char_id, anim_id)
    quality_service.save_report(project, char_id, anim_id, report)
    quality_service.set_approval(project, char_id, anim_id, approved=True, note="ok")
    manager.save_project(project)
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.APPROVED

    # Editing a frame invalidates staleness and removes approval from the summary.
    animation = _anim(project, char_id, anim_id)
    session = frame_editor_service.FrameEditorSession(project, char_id, anim_id)
    session.rotate_frames([animation.frames[0]], 90)
    manager.save_project(project)
    assert quality_service.report_is_current(project, char_id, anim_id) is False
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.STALE
    with pytest.raises(ProjectValidationError, match="out of date"):
        quality_service.set_approval(project, char_id, anim_id, approved=True)
    summary = quality_service.project_quality_summary(project)
    assert summary.approved_animations == 0 and summary.stale_reports == 1

    # Re-running checks builds a current report without carrying stale approval.
    fresh = quality_service.analyze_animation(project, char_id, anim_id)
    assert fresh.fingerprint != report.fingerprint
    assert fresh.approved is False
    quality_service.save_report(project, char_id, anim_id, fresh)
    manager.save_project(project)
    assert quality_service.report_is_current(project, char_id, anim_id) is True
    quality_service.set_approval(project, char_id, anim_id, approved=True)
    manager.save_project(project)

    # Changing thresholds makes the report outdated as well.
    project.quality_thresholds = QualityThresholds(min_opaque_ratio=0.02)
    manager.save_project(project)
    assert quality_service.report_is_current(project, char_id, anim_id) is False
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.STALE
    summary = quality_service.project_quality_summary(project)
    assert summary.stale_reports == 1 and summary.approved_animations == 0


def test_missing_files_and_empty_animation_reports_errors(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _prepared_project(manager, tmp_path)
    extracted = processing_service.extracted_dir(project, char_id, anim_id)
    (extracted / "frame_0001.png").unlink()

    report = quality_service.analyze_animation(project, char_id, anim_id)
    missing = [issue for issue in report.issues if issue.check == "missing_frame"]
    assert len(missing) == 1
    assert missing[0].frame_index == 1
    assert missing[0].severity.value == "error"
    assert report.error_count == 1
    quality_service.save_report(project, char_id, anim_id, report)
    manager.save_project(project)
    assert quality_service.animation_quality_state(project, char_id, anim_id) is QualityState.ERRORS
    with pytest.raises(ProjectValidationError, match="error-level"):
        quality_service.set_approval(project, char_id, anim_id, approved=True)
    # Revoking approval remains possible; report stays persisted.
    revoked = quality_service.set_approval(project, char_id, anim_id, approved=False)
    assert revoked.approved is False
    manager.save_project(project)
    assert quality_service.report_is_current(project, char_id, anim_id) is True

    # Animation with no frames reports a missing_frames error instead of crashing.
    empty_anim = character_service.add_animation(project, char_id, name="Idle")
    empty_report = quality_service.analyze_animation(project, char_id, empty_anim.id)
    assert [issue.check for issue in empty_report.issues] == ["missing_frames"]
    assert empty_report.frame_count == 0
    assert empty_report.issues[0].severity.value == "error"


def test_processing_failure_and_cancellation_are_reported_cleanly(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, char_id, anim_id = _prepared_project(manager, tmp_path)

    def broken_load(*args, **kwargs):
        raise PipelineError("pipeline exploded")

    monkeypatch.setattr(processing_service, "load_final_frames", broken_load)
    report = quality_service.analyze_animation(project, char_id, anim_id)
    assert [issue.check for issue in report.issues] == ["processing_error"]
    assert report.issues[0].severity.value == "error"
    assert "pipeline exploded" in report.issues[0].message

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessingCancelled):
        quality_service.analyze_animation(project, char_id, anim_id, cancel_event=cancel)


def test_approval_validation_and_threshold_models(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id = _prepared_project(manager, tmp_path)
    with pytest.raises(ProjectValidationError, match="Run quality checks"):
        quality_service.set_approval(project, char_id, anim_id, approved=True)
    report = quality_service.analyze_animation(project, char_id, anim_id)
    quality_service.save_report(project, char_id, anim_id, report)
    with pytest.raises(ProjectValidationError, match="approval_note"):
        quality_service.set_approval(project, char_id, anim_id, approved=True, note="x" * 600)

    wrong = quality_service.analyze_animation(project, char_id, anim_id)
    wrong.animation_id = "another-animation"
    with pytest.raises(ProjectValidationError, match="does not belong"):
        quality_service.save_report(project, char_id, anim_id, wrong)

    with pytest.raises(ValidationError):
        QualityThresholds(min_opaque_ratio=0)
    with pytest.raises(ValidationError):
        QualityThresholds(motion_outlier_factor=0.5)
    thresholds = QualityThresholds()
    spec = quality_service.thresholds_to_spec(thresholds)
    assert spec.duplicate_max_hash_distance == 4
    assert spec.position_drift_px == 4.0

    # Existing report is preserved when re-running on identical state.
    quality_service.set_approval(project, char_id, anim_id, approved=True, note="keep")
    same_state = quality_service.analyze_animation(project, char_id, anim_id)
    assert same_state.approved is True
    assert same_state.approval_note == "keep"
    assert same_state.approved_at is not None

    # Warnings may be manually approved with a note; error-level issues block approval.
    from animation_factory.core.models import QualityIssue, QualitySeverity

    warning_report = same_state.model_copy(deep=True)
    warning_report.issues = [
        QualityIssue(
            animation_id=anim_id,
            check="duplicate_frame",
            severity=QualitySeverity.WARNING,
            message="Potential duplicate frame for review.",
        )
    ]
    warning_report.approved = False
    warning_report.approval_note = ""
    warning_report.approved_at = None
    quality_service.save_report(project, char_id, anim_id, warning_report)
    approved_warning = quality_service.set_approval(
        project, char_id, anim_id, approved=True, note="Checked duplicate manually"
    )
    assert approved_warning.approved is True
    assert approved_warning.warning_count == 1
    error_report = approved_warning.model_copy(deep=True)
    error_report.issues = [
        QualityIssue(
            animation_id=anim_id,
            check="missing_frame",
            severity=QualitySeverity.ERROR,
            message="Missing frame file.",
        )
    ]
    quality_service.save_report(project, char_id, anim_id, error_report)
    with pytest.raises(ProjectValidationError, match="error-level"):
        quality_service.set_approval(project, char_id, anim_id, approved=True, note="try")


def test_export_report_markdown_tracks_state_and_writes_atomically(
    manager: ProjectManager, tmp_path: Path
) -> None:
    from animation_factory.core.models import QualityIssue, QualitySeverity

    project, char_id, anim_id = _prepared_project(manager, tmp_path)
    destination = tmp_path / "exports" / "quality-report"
    with pytest.raises(ProjectValidationError, match="Run quality checks"):
        quality_service.export_report(project, char_id, anim_id, destination)

    report = quality_service.analyze_animation(project, char_id, anim_id)
    quality_service.save_report(project, char_id, anim_id, report)
    quality_service.set_approval(
        project, char_id, anim_id, approved=True, note="Reviewed manually"
    )
    saved = quality_service.export_report(project, char_id, anim_id, destination)
    assert saved == destination.with_suffix(".md")
    text = saved.read_text(encoding="utf-8")
    assert text.startswith("# Quality Report — Hero / Walk\n")
    assert "do not guarantee animation quality" in text
    assert f"- **Status:** {QualityState.APPROVED.label}" in text
    assert "- **Frames checked:** 4" in text
    assert "**Issues:** 0 error(s), 0 warning(s), 0 info" in text
    assert f"`{report.fingerprint}`" in text
    assert "- **Manual approval:** Approved " in text
    assert "Note: Reviewed manually" in text
    assert "| Min opaque ratio | 0.005 |" in text
    assert "No potential issues were detected by the automated checks." in text
    assert "- **Out of date:**" not in text

    # A stale report with a flagged issue exports its warning and staleness.
    stale = report.model_copy(deep=True)
    stale.issues = [
        QualityIssue(
            animation_id=anim_id,
            frame_index=2,
            check="duplicate_frame",
            severity=QualitySeverity.WARNING,
            message="This frame is pixel-identical to an earlier frame.",
            measured_value=0,
            threshold=4,
        )
    ]
    stale.approved = False
    stale.approval_note = ""
    stale.approved_at = None
    quality_service.save_report(project, char_id, anim_id, stale)
    animation = _anim(project, char_id, anim_id)
    frame_editor_service.FrameEditorSession(project, char_id, anim_id).rotate_frames(
        [animation.frames[0]], 90
    )
    assert (
        quality_service.animation_quality_state(project, char_id, anim_id)
        is QualityState.STALE
    )

    quality_service.export_report(project, char_id, anim_id, saved)
    text = saved.read_text(encoding="utf-8")
    assert f"- **Status:** {QualityState.STALE.label}" in text
    assert "- **Out of date:** Yes" in text
    assert "- **Manual approval:** Not approved" in text
    assert "### 1. [Warning] Duplicate frame — Frame #3" in text
    assert "- Measured: 0 · Threshold: 4" in text
    assert "pixel-identical to an earlier frame" in text

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(ProjectStorageError, match="Could not write the quality report"):
        quality_service.export_report(project, char_id, anim_id, blocker / "report.md")
