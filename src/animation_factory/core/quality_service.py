"""Quality-control orchestration, persistence, approval, and staleness tracking.

Pure image checks live in :mod:`animation_factory.processing.quality`. This
module adapts them to the project: it resolves final processed frames, reports
missing files without crashing, fingerprints the animation state so reports can
be marked outdated, persists reports on the animation, and manages manual
approval.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..processing.errors import ProcessingCancelled, ProcessingError
from ..processing.quality import (
    QualityIssueData,
    QualityThresholdsSpec,
    analyze_frames,
    check_explanation,
    check_label,
)
from ..utils.files import atomic_write_text, read_json
from . import processing_service
from .character_service import get_animation, get_character
from .constants import WORKING_DIR
from .models import (
    Animation,
    PivotMode,
    Project,
    QualityIssue,
    QualityReport,
    QualitySeverity,
    QualityThresholds,
    utcnow,
)
from .project_manager import (
    ProjectError,
    ProjectStorageError,
    ProjectValidationError,
    format_validation_error,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[float], None]

QUALITY_ENGINE_VERSION = 1


class QualityState(StrEnum):
    UNREVIEWED = "unreviewed"
    STALE = "stale"
    ERRORS = "errors"
    APPROVED = "approved"
    WARNINGS = "warnings"
    CLEAN = "clean"

    @property
    def label(self) -> str:
        return {
            QualityState.UNREVIEWED: "Quality not reviewed",
            QualityState.STALE: "Quality report outdated",
            QualityState.ERRORS: "Quality errors remaining",
            QualityState.APPROVED: "Quality approved",
            QualityState.WARNINGS: "Quality warnings to review",
            QualityState.CLEAN: "Checks clean (not approved)",
        }[self]


@dataclass(frozen=True)
class ProjectQualitySummary:
    total_animations: int
    approved_animations: int
    stale_reports: int
    unreviewed_animations: int


def thresholds_to_spec(thresholds: QualityThresholds) -> QualityThresholdsSpec:
    return QualityThresholdsSpec(
        alpha_content_threshold=thresholds.alpha_content_threshold,
        min_opaque_ratio=thresholds.min_opaque_ratio,
        duplicate_max_hash_distance=thresholds.duplicate_max_hash_distance,
        edge_touch_margin_px=thresholds.edge_touch_margin_px,
        max_interior_transparency=thresholds.max_interior_transparency,
        position_drift_px=thresholds.position_drift_px,
        scale_height_tolerance=thresholds.scale_height_tolerance,
        scale_area_tolerance=thresholds.scale_area_tolerance,
        bbox_variation_tolerance=thresholds.bbox_variation_tolerance,
        bbox_aspect_tolerance=thresholds.bbox_aspect_tolerance,
        motion_outlier_factor=thresholds.motion_outlier_factor,
        motion_min_difference=thresholds.motion_min_difference,
    )


def _project_dir(project: Project) -> Path | None:
    return project.directory.resolve() if project.directory is not None else None


def _load_extracted_entries(
    project: Project, character_id: str, animation_id: str
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return manifest entries by id and whether the manifest was readable."""
    manifest_file = (
        processing_service.extracted_dir(project, character_id, animation_id)
        / "manifest.json"
    )
    if not manifest_file.is_file():
        return {}, False
    try:
        data = read_json(manifest_file)
    except (OSError, ValueError) as exc:
        logger.debug("Could not read extracted manifest '%s': %s", manifest_file, exc)
        return {}, False
    if not isinstance(data, dict) or not isinstance(data.get("frames"), list):
        logger.debug("Malformed extracted manifest '%s'", manifest_file)
        return {}, False
    entries: dict[str, dict[str, Any]] = {}
    for entry in data["frames"]:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            entries[entry["id"]] = entry
    return entries, True


def _safe_project_path(project: Project, relative: str) -> Path | None:
    project_dir = _project_dir(project)
    if project_dir is None:
        return None
    candidate = (project_dir / relative).resolve()
    if not candidate.is_relative_to(project_dir):
        return None
    return candidate


def _source_markers(
    project: Project, character_id: str, animation: Animation
) -> list[list[Any]]:
    """Compact per-frame source identity/existence data for fingerprinting."""
    entries, _readable = _load_extracted_entries(
        project, character_id, animation.id
    )
    extracted_root = (
        f"{WORKING_DIR}/{character_id}/{animation.id}/extracted"
    )
    markers: list[list[Any]] = []
    for frame_id in animation.frames:
        meta = animation.frame_meta.get(frame_id)
        if meta is not None and meta.edited_path:
            path = _safe_project_path(project, meta.edited_path)
            exists = bool(path and path.is_file())
            size = path.stat().st_size if exists and path is not None else 0
            markers.append([frame_id, meta.edited_path, exists, size])
            continue
        entry = entries.get(frame_id)
        file_name = entry.get("file") if entry is not None else None
        if isinstance(file_name, str) and file_name:
            relative = f"{extracted_root}/{file_name}"
            path = _safe_project_path(project, relative)
            exists = bool(path and path.is_file())
            size = path.stat().st_size if exists and path is not None else 0
            markers.append([frame_id, relative, exists, size])
        else:
            markers.append([frame_id, None, False, 0])
    return markers


def animation_fingerprint(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    thresholds: QualityThresholds | None = None,
) -> str:
    """Hash frame state, processing settings, sources, and thresholds."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    active_thresholds = thresholds or project.quality_thresholds
    manifest_file = (
        processing_service.extracted_dir(project, character_id, animation_id)
        / "manifest.json"
    )
    manifest_digest = ""
    if manifest_file.is_file():
        try:
            manifest_digest = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
        except OSError as exc:
            logger.debug("Could not fingerprint manifest '%s': %s", manifest_file, exc)
            manifest_digest = ""
    payload = {
        "quality_engine_version": QUALITY_ENGINE_VERSION,
        "frames": list(animation.frames),
        "frame_meta": {
            frame_id: animation.frame_meta[frame_id].model_dump(mode="json")
            for frame_id in animation.frames
            if frame_id in animation.frame_meta
        },
        "manifest_digest": manifest_digest,
        "source_markers": _source_markers(project, character_id, animation),
        "processing": animation.processing.model_dump(mode="json"),
        "thresholds": active_thresholds.model_dump(mode="json"),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _precheck_missing_frames(
    project: Project,
    character_id: str,
    animation: Animation,
) -> list[QualityIssueData]:
    issues: list[QualityIssueData] = []
    if not animation.frames:
        issues.append(
            QualityIssueData(
                frame_index=None,
                frame_id=None,
                check="missing_frames",
                severity="error",
                message="The animation has no frames to check.",
            )
        )
        return issues
    entries, manifest_readable = _load_extracted_entries(
        project, character_id, animation.id
    )
    extracted_dir = processing_service.extracted_dir(
        project, character_id, animation.id
    )
    for index, frame_id in enumerate(animation.frames):
        meta = animation.frame_meta.get(frame_id)
        if meta is not None and meta.edited_path:
            path = _safe_project_path(project, meta.edited_path)
            if path is None or not path.is_file():
                issues.append(
                    QualityIssueData(
                        frame_index=index,
                        frame_id=frame_id,
                        check="missing_frame",
                        severity="error",
                        message=(
                            f"Frame #{index + 1}: edited frame file is missing: "
                            f"{meta.edited_path}."
                        ),
                    )
                )
            continue
        if not manifest_readable:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="missing_frame",
                    severity="error",
                    message=(
                        f"Frame #{index + 1}: extracted frame manifest is missing or "
                        "unreadable."
                    ),
                )
            )
            continue
        entry = entries.get(frame_id)
        file_name = entry.get("file") if entry is not None else None
        if not isinstance(file_name, str) or not file_name or Path(file_name).name != file_name:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="missing_frame",
                    severity="error",
                    message=f"Frame #{index + 1} has no extracted frame record.",
                )
            )
            continue
        if not (extracted_dir / file_name).is_file():
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="missing_frame",
                    severity="error",
                    message=(
                        f"Frame #{index + 1}: extracted image is missing "
                        f"(working/.../extracted/{file_name})."
                    ),
                )
            )
    return issues


def _ignored_edges(animation: Animation) -> frozenset[str]:
    alignment = animation.processing.alignment
    bottom_anchored = (
        alignment.foot_contact
        or alignment.pivot.mode
        in (
            PivotMode.BOTTOM_CENTER,
            PivotMode.BOTTOM_LEFT,
            PivotMode.BOTTOM_RIGHT,
        )
        or (
            alignment.pivot.mode is PivotMode.CUSTOM
            and alignment.pivot.y is not None
            and alignment.pivot.y >= 0.999
        )
    )
    return frozenset({"bottom"}) if bottom_anchored else frozenset()


def _to_issue(data: QualityIssueData, animation_id: str) -> QualityIssue:
    return QualityIssue(
        animation_id=animation_id,
        frame_index=data.frame_index,
        frame_id=data.frame_id,
        check=data.check,
        severity=QualitySeverity(data.severity),
        message=data.message,
        measured_value=data.measured_value,
        threshold=data.threshold,
    )


def _scaled_progress(
    progress: ProgressCallback | None, start: float, end: float
) -> ProgressCallback | None:
    if progress is None:
        return None
    span = end - start

    def report(value: float) -> None:
        progress(start + span * max(0.0, min(1.0, value)))

    return report


def _build_report(
    animation: Animation,
    *,
    fingerprint: str,
    thresholds: QualityThresholds,
    issues: list[QualityIssue],
    existing: QualityReport | None,
) -> QualityReport:
    has_errors = any(issue.severity is QualitySeverity.ERROR for issue in issues)
    preserve_approval = (
        existing is not None
        and existing.fingerprint == fingerprint
        and existing.approved
        and not has_errors
    )
    return QualityReport(
        animation_id=animation.id,
        fingerprint=fingerprint,
        frame_count=len(animation.frames),
        thresholds=thresholds,
        issues=issues,
        approved=preserve_approval,
        approval_note=existing.approval_note if preserve_approval and existing else "",
        approved_at=existing.approved_at if preserve_approval and existing else None,
    )


def analyze_animation(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    thresholds: QualityThresholds | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> QualityReport:
    """Run all automated checks and return a fresh report (does not save it)."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    active_thresholds = thresholds or project.quality_thresholds
    fingerprint = animation_fingerprint(
        project, character_id, animation_id, thresholds=active_thresholds
    )

    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")

    missing = _precheck_missing_frames(project, character_id, animation)
    if missing:
        issues = [_to_issue(item, animation.id) for item in missing]
        return _build_report(
            animation,
            fingerprint=fingerprint,
            thresholds=active_thresholds,
            issues=issues,
            existing=animation.quality_report,
        )

    try:
        final_frames = processing_service.load_final_frames(
            project,
            character_id,
            animation_id,
            progress=_scaled_progress(progress, 0.0, 0.65),
            cancel_event=cancel_event,
        )
    except ProcessingCancelled:
        raise
    except (ProcessingError, ProjectError, ValueError) as exc:
        issues = [
            _to_issue(
                QualityIssueData(
                    frame_index=None,
                    frame_id=None,
                    check="processing_error",
                    severity="error",
                    message=f"Final frames could not be prepared for checks: {exc}",
                ),
                animation.id,
            )
        ]
        return _build_report(
            animation,
            fingerprint=fingerprint,
            thresholds=active_thresholds,
            issues=issues,
            existing=animation.quality_report,
        )

    images = [frame.image for frame in final_frames.frames]
    analysis = analyze_frames(
        list(animation.frames),
        images,
        expected_size=(final_frames.width, final_frames.height),
        thresholds=thresholds_to_spec(active_thresholds),
        ignored_edges=_ignored_edges(animation),
        progress=_scaled_progress(progress, 0.65, 1.0),
        cancel_event=cancel_event,
    )
    issues = [_to_issue(item, animation.id) for item in analysis.issues]
    return _build_report(
        animation,
        fingerprint=fingerprint,
        thresholds=active_thresholds,
        issues=issues,
        existing=animation.quality_report,
    )


def save_report(
    project: Project,
    character_id: str,
    animation_id: str,
    report: QualityReport,
) -> Animation:
    """Persist a report into the animation's project metadata (in memory)."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    if report.animation_id != animation.id:
        raise ProjectValidationError(
            "Quality report does not belong to the selected animation."
        )
    try:
        animation.quality_report = report.model_copy(deep=True)
    except (ValueError, TypeError) as exc:  # pydantic validation boundary
        raise ProjectValidationError(str(exc)) from exc
    character.updated_at = utcnow()
    return animation


def report_is_current(
    project: Project,
    character_id: str,
    animation_id: str,
) -> bool:
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    report = animation.quality_report
    if report is None:
        return False
    return report.fingerprint == animation_fingerprint(project, character_id, animation_id)


def animation_quality_state(
    project: Project, character_id: str, animation_id: str
) -> QualityState:
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    report = animation.quality_report
    if report is None:
        return QualityState.UNREVIEWED
    if report.fingerprint != animation_fingerprint(project, character_id, animation_id):
        return QualityState.STALE
    if report.has_errors:
        return QualityState.ERRORS
    if report.approved:
        return QualityState.APPROVED
    if report.warning_count > 0 or report.info_count > 0:
        return QualityState.WARNINGS
    return QualityState.CLEAN


def project_quality_summary(project: Project) -> ProjectQualitySummary:
    approved = 0
    stale = 0
    unreviewed = 0
    total = 0
    for character in project.characters:
        for animation in character.animations:
            total += 1
            report = animation.quality_report
            if report is None:
                unreviewed += 1
                continue
            if report.fingerprint != animation_fingerprint(
                project, character.id, animation.id
            ):
                stale += 1
                continue
            if report.approved:
                approved += 1
    return ProjectQualitySummary(
        total_animations=total,
        approved_animations=approved,
        stale_reports=stale,
        unreviewed_animations=unreviewed,
    )


_SEVERITY_RANK: dict[QualitySeverity, int] = {
    QualitySeverity.ERROR: 0,
    QualitySeverity.WARNING: 1,
    QualitySeverity.INFO: 2,
}


def _md_inline(value: str) -> str:
    return " ".join(value.split())


def _format_utc(value: datetime | None) -> str:
    if value is None:
        return "—"
    moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _format_export_value(value: float | int | str | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if abs(value) >= 100:
            return f"{value:.1f}"
        if abs(value) >= 1:
            return f"{value:.2f}".rstrip("0").rstrip(".")
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def render_report_markdown(
    project: Project,
    character_id: str,
    animation_id: str,
) -> str:
    """Render the saved quality report as a portable Markdown document."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    report = animation.quality_report
    if report is None:
        raise ProjectValidationError("Run quality checks before exporting a report.")
    current = report.fingerprint == animation_fingerprint(
        project, character_id, animation_id
    )
    state = animation_quality_state(project, character_id, animation_id)

    lines: list[str] = [
        f"# Quality Report — {_md_inline(character.name)} / {_md_inline(animation.name)}",
        "",
        "> Automated checks flag potential issues for manual review only. "
        "They do not guarantee animation quality.",
        "",
        f"- **Project:** {_md_inline(project.name)}",
        f"- **Character:** {_md_inline(character.name)}",
        f"- **Animation:** {_md_inline(animation.name)}",
        f"- **Status:** {state.label}",
        f"- **Report generated:** {_format_utc(report.generated_at)}",
        f"- **Frames checked:** {report.frame_count}",
        f"- **Issues:** {report.error_count} error(s), "
        f"{report.warning_count} warning(s), {report.info_count} info",
        f"- **Report fingerprint:** `{report.fingerprint}`",
    ]
    if not current:
        lines.append(
            "- **Out of date:** Yes — frames, processing settings, or quality "
            "thresholds changed since this report was generated. Re-run checks "
            "before relying on it."
        )
    if report.approved:
        approval = f"- **Manual approval:** Approved {_format_utc(report.approved_at)}"
        if not current:
            approval += " (out of date — no longer counts)"
        if report.approval_note:
            approval += f" · Note: {_md_inline(report.approval_note)}"
    else:
        approval = "- **Manual approval:** Not approved"
    lines.append(approval)

    lines.extend(["", "## Thresholds", "", "| Setting | Value |", "| --- | --- |"])
    for name, value in report.thresholds.model_dump().items():
        lines.append(
            f"| {name.replace('_', ' ').capitalize()} | {_format_export_value(value)} |"
        )

    issues = sorted(
        report.issues,
        key=lambda issue: (
            _SEVERITY_RANK[issue.severity],
            issue.frame_index if issue.frame_index is not None else -1,
            issue.check,
        ),
    )
    lines.extend(["", f"## Potential Issues ({len(issues)})", ""])
    if not issues:
        lines.append("No potential issues were detected by the automated checks.")
    for index, issue in enumerate(issues, start=1):
        heading = (
            f"### {index}. [{issue.severity.label}] {check_label(issue.check)}"
        )
        if issue.frame_index is not None:
            heading += f" — Frame #{issue.frame_index + 1}"
        lines.extend(["", heading, "", _md_inline(issue.message)])
        details: list[str] = []
        if issue.measured_value is not None or issue.threshold is not None:
            details.append(
                f"Measured: {_format_export_value(issue.measured_value)} · "
                f"Threshold: {_format_export_value(issue.threshold)}"
            )
        explanation = check_explanation(issue.check)
        if explanation:
            details.append(f"Guidance: {explanation}")
        if details:
            lines.append("")
            lines.extend(f"- {detail}" for detail in details)
    lines.extend(["", "---", "", "Generated by Animation Factory."])
    return "\n".join(lines) + "\n"


def export_report(
    project: Project,
    character_id: str,
    animation_id: str,
    destination: str | Path,
) -> Path:
    """Write the saved quality report as Markdown to ``destination`` atomically."""
    text = render_report_markdown(project, character_id, animation_id)
    target = Path(destination).expanduser()
    if not target.suffix:
        target = target.with_suffix(".md")
    try:
        atomic_write_text(target, text)
    except OSError as exc:
        raise ProjectStorageError(f"Could not write the quality report: {exc}") from exc
    return target


def set_approval(
    project: Project,
    character_id: str,
    animation_id: str,
    *,
    approved: bool,
    note: str = "",
) -> QualityReport:
    """Record manual approval (or revoke it) for the current report."""
    character = get_character(project, character_id)
    animation = get_animation(character, animation_id)
    report = animation.quality_report
    if report is None:
        raise ProjectValidationError(
            "Run quality checks before approving this animation."
        )
    if report.fingerprint != animation_fingerprint(project, character_id, animation_id):
        raise ProjectValidationError(
            "The quality report is out of date. Re-run checks before approving."
        )
    if approved and report.has_errors:
        raise ProjectValidationError(
            "Resolve error-level quality issues before approving this animation."
        )
    payload = report.model_dump(mode="json")
    payload.update(
        {
            "approved": bool(approved),
            "approval_note": note.strip(),
            "approved_at": utcnow().isoformat() if approved else None,
        }
    )
    try:
        updated = QualityReport.model_validate(payload)
    except ValueError as exc:  # pydantic ValidationError is a ValueError subclass
        message = (
            format_validation_error(exc)
            if hasattr(exc, "errors")
            else str(exc)
        )
        raise ProjectValidationError(message) from exc
    animation.quality_report = updated
    character.updated_at = utcnow()
    return updated


__all__ = [
    "QUALITY_ENGINE_VERSION",
    "ProjectQualitySummary",
    "QualityState",
    "analyze_animation",
    "animation_fingerprint",
    "animation_quality_state",
    "export_report",
    "project_quality_summary",
    "render_report_markdown",
    "report_is_current",
    "save_report",
    "set_approval",
    "thresholds_to_spec",
]
