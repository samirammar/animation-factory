"""Deterministic automated quality checks for animation frames.

These checks flag *potential* issues for manual review; they make no claim to
guarantee animation quality. The module is pure (no Flet/core imports), works
on RGBA images or ``None`` placeholders for missing frames, and is usable
headlessly.
"""

from __future__ import annotations

import hashlib
import statistics
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from .errors import ProcessingCancelled

ProgressCallback = Callable[[float], None]


@dataclass(frozen=True)
class QualityThresholdsSpec:
    alpha_content_threshold: int = 16
    min_opaque_ratio: float = 0.005
    duplicate_max_hash_distance: int = 4
    edge_touch_margin_px: int = 0
    max_interior_transparency: float = 0.80
    position_drift_px: float = 4.0
    scale_height_tolerance: float = 0.25
    scale_area_tolerance: float = 0.35
    bbox_variation_tolerance: float = 0.45
    bbox_aspect_tolerance: float = 0.35
    motion_outlier_factor: float = 2.5
    motion_min_difference: float = 0.08


@dataclass(frozen=True)
class QualityIssueData:
    frame_index: int | None
    frame_id: str | None
    check: str
    severity: str  # "info" | "warning" | "error"
    message: str
    measured_value: float | int | str | None = None
    threshold: float | int | str | None = None


@dataclass(frozen=True)
class FrameMetrics:
    index: int
    frame_id: str
    width: int
    height: int
    content_ratio: float
    bbox: tuple[int, int, int, int] | None
    center_x: float
    foot_y: float
    bbox_w: int
    bbox_h: int
    bbox_area: int
    aspect_ratio: float
    exact_hash: str
    perceptual_hash: int
    empty: bool


@dataclass(frozen=True)
class QualityAnalysis:
    issues: tuple[QualityIssueData, ...]
    frames: tuple[FrameMetrics, ...]
    checked_count: int


CHECK_INFO: dict[str, tuple[str, str]] = {
    "missing_frames": (
        "No frames",
        "The animation has no frames, so nothing could be validated.",
    ),
    "missing_frame": (
        "Missing frame",
        "A frame listed by the animation has no readable source image file.",
    ),
    "processing_error": (
        "Processing error",
        "Final frames could not be prepared; check the processing settings.",
    ),
    "empty_frame": (
        "Empty frame",
        "No visible pixels were found in this frame.",
    ),
    "near_empty_frame": (
        "Near-empty frame",
        "Only a tiny fraction of pixels are visible; this may be an accidental blank frame.",
    ),
    "incorrect_dimensions": (
        "Incorrect dimensions",
        "This frame's canvas size differs from the animation's target canvas.",
    ),
    "duplicate_frame": (
        "Duplicate frame",
        "This frame is pixel-identical to an earlier frame; check whether a frame was repeated.",
    ),
    "near_duplicate_frame": (
        "Near-duplicate frame",
        "This frame's perceptual hash is very close to an earlier frame; check for repeated or stalled frames.",
    ),
    "edge_touch": (
        "Content reaches canvas edge",
        "Visible content touches the canvas edge; parts may be clipped or transparency may be unexpected.",
    ),
    "interior_transparency": (
        "Unexpected interior transparency",
        "A large portion of the content bounding box is transparent; check for holes or damaged artwork.",
    ),
    "position_drift": (
        "Position inconsistency",
        "The bounding-box center or foot line drifts from the animation's median position.",
    ),
    "scale_difference": (
        "Large scale difference",
        "The content height or area differs substantially from the animation median; this could cause visible popping.",
    ),
    "bbox_variation": (
        "Unusual bounding-box variation",
        "The content width or aspect ratio differs substantially from the animation median.",
    ),
    "animation_discontinuity": (
        "Potential animation discontinuity",
        "The frame-to-frame visual change is much larger than neighboring transitions; inspect the ordering or missing in-betweens.",
    ),
}


def check_label(check: str) -> str:
    return CHECK_INFO.get(check, (check.replace("_", " ").title(), ""))[0]


def check_explanation(check: str) -> str:
    return CHECK_INFO.get(
        check,
        ("", "Automated checks identify potential issues only; review the frame manually."),
    )[1]


def perceptual_hash(image: Image.Image) -> int:
    """64-bit difference hash over alpha-premultiplied grayscale pixels."""
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float32)
    alpha = rgba[..., 3] / 255.0
    gray = (
        0.299 * rgba[..., 0] + 0.587 * rgba[..., 1] + 0.114 * rgba[..., 2]
    ) * alpha
    small = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode="L").resize(
        (9, 8), Image.Resampling.BILINEAR
    )
    samples = np.asarray(small, dtype=np.int16)
    value = 0
    for y in range(8):
        for x in range(8):
            if samples[y, x] < samples[y, x + 1]:
                value |= 1 << (y * 8 + x)
    return value


def hamming_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def _motion_array(image: Image.Image) -> np.ndarray:
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float32)
    alpha = rgba[..., 3:4] / 255.0
    return (rgba[..., :3] * alpha) / 255.0


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelled("Operation cancelled.")


def _report(progress: ProgressCallback | None, value: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, value)))


def analyze_frames(
    frame_ids: Sequence[str],
    images: Sequence[Image.Image | None],
    *,
    expected_size: tuple[int, int] | None = None,
    thresholds: QualityThresholdsSpec | None = None,
    ignored_edges: Collection[str] = (),
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> QualityAnalysis:
    """Analyze final frames in animation order and return potential issues."""
    if len(frame_ids) != len(images):
        raise ValueError("frame_ids and images must have the same length.")
    spec = thresholds or QualityThresholdsSpec()
    ignored = {edge.lower() for edge in ignored_edges}
    issues: list[QualityIssueData] = []
    metrics: list[FrameMetrics | None] = []
    total = len(frame_ids)
    if total == 0:
        return QualityAnalysis(
            issues=(
                QualityIssueData(
                    frame_index=None,
                    frame_id=None,
                    check="missing_frames",
                    severity="error",
                    message="The animation has no frames to validate.",
                ),
            ),
            frames=(),
            checked_count=0,
        )

    arrays: dict[int, np.ndarray] = {}
    sizes: dict[int, tuple[int, int]] = {}

    for index, (frame_id, image) in enumerate(zip(frame_ids, images)):
        _check_cancel(cancel_event)
        if image is None:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="missing_frame",
                    severity="error",
                    message=f"Frame #{index + 1} is missing or could not be read.",
                )
            )
            metrics.append(None)
            _report(progress, (index + 1) / total)
            continue

        rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8)
        height, width = rgba.shape[:2]
        sizes[index] = (width, height)
        alpha = rgba[..., 3]
        content_mask = alpha >= spec.alpha_content_threshold
        content_ratio = float(content_mask.mean()) if content_mask.size else 0.0
        exact_hash = hashlib.sha256(
            f"{width}x{height}:".encode("ascii") + rgba.tobytes()
        ).hexdigest()
        phash = perceptual_hash(image)

        if expected_size is not None and (width, height) != expected_size:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="incorrect_dimensions",
                    severity="error",
                    message=(
                        f"Frame #{index + 1} is {width}×{height}px but the target "
                        f"canvas is {expected_size[0]}×{expected_size[1]}px."
                    ),
                    measured_value=f"{width}×{height}",
                    threshold=f"{expected_size[0]}×{expected_size[1]}",
                )
            )

        if content_ratio == 0.0:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="empty_frame",
                    severity="warning",
                    message=f"Frame #{index + 1} is completely empty (no visible pixels).",
                    measured_value=0.0,
                    threshold=spec.min_opaque_ratio,
                )
            )
            metrics.append(
                FrameMetrics(
                    index=index,
                    frame_id=frame_id,
                    width=width,
                    height=height,
                    content_ratio=0.0,
                    bbox=None,
                    center_x=0.0,
                    foot_y=0.0,
                    bbox_w=0,
                    bbox_h=0,
                    bbox_area=0,
                    aspect_ratio=0.0,
                    exact_hash=exact_hash,
                    perceptual_hash=phash,
                    empty=True,
                )
            )
            arrays[index] = _motion_array(image)
            _report(progress, (index + 1) / total)
            continue

        ys, xs = np.where(content_mask)
        left = int(xs.min())
        right = int(xs.max()) + 1
        top = int(ys.min())
        bottom = int(ys.max()) + 1
        bbox = (left, top, right, bottom)
        bbox_w = right - left
        bbox_h = bottom - top
        bbox_area = bbox_w * bbox_h
        aspect = bbox_w / bbox_h if bbox_h else 0.0

        if content_ratio < spec.min_opaque_ratio:
            issues.append(
                QualityIssueData(
                    frame_index=index,
                    frame_id=frame_id,
                    check="near_empty_frame",
                    severity="warning",
                    message=(
                        f"Frame #{index + 1} is near-empty: "
                        f"{content_ratio:.2%} of pixels are visible."
                    ),
                    measured_value=round(content_ratio, 5),
                    threshold=spec.min_opaque_ratio,
                )
            )

        edge_distances = {
            "left": left,
            "top": top,
            "right": width - right,
            "bottom": height - bottom,
        }
        active_edges = {
            edge: distance
            for edge, distance in edge_distances.items()
            if edge not in ignored
        }
        if active_edges:
            nearest_edge = min(active_edges, key=active_edges.get)
            nearest_distance = active_edges[nearest_edge]
            if nearest_distance <= spec.edge_touch_margin_px:
                touched = [
                    edge
                    for edge, distance in active_edges.items()
                    if distance <= spec.edge_touch_margin_px
                ]
                issues.append(
                    QualityIssueData(
                        frame_index=index,
                        frame_id=frame_id,
                        check="edge_touch",
                        severity="warning",
                        message=(
                            f"Frame #{index + 1}: content reaches the "
                            f"{', '.join(touched)} canvas edge"
                            + (
                                " (transparency may be unexpected or content may be clipped)."
                            )
                        ),
                        measured_value=int(nearest_distance),
                        threshold=spec.edge_touch_margin_px,
                    )
                )

        interior_alpha = alpha[top:bottom, left:right]
        if bbox_area > 0:
            interior_transparency = 1.0 - float(
                (interior_alpha >= spec.alpha_content_threshold).mean()
            )
            if interior_transparency > spec.max_interior_transparency:
                issues.append(
                    QualityIssueData(
                        frame_index=index,
                        frame_id=frame_id,
                        check="interior_transparency",
                        severity="warning",
                        message=(
                            f"Frame #{index + 1}: "
                            f"{interior_transparency:.0%} of the content bounding box "
                            "is transparent."
                        ),
                        measured_value=round(interior_transparency, 4),
                        threshold=spec.max_interior_transparency,
                    )
                )

        metrics.append(
            FrameMetrics(
                index=index,
                frame_id=frame_id,
                width=width,
                height=height,
                content_ratio=content_ratio,
                bbox=bbox,
                center_x=(left + right) / 2.0,
                foot_y=float(bottom),
                bbox_w=bbox_w,
                bbox_h=bbox_h,
                bbox_area=bbox_area,
                aspect_ratio=aspect,
                exact_hash=exact_hash,
                perceptual_hash=phash,
                empty=False,
            )
        )
        arrays[index] = _motion_array(image)
        _report(progress, (index + 1) / total)

    non_empty = [item for item in metrics if item is not None and not item.empty]

    # Duplicate frames (exact and perceptual near-duplicates).
    exact_seen: dict[str, FrameMetrics] = {}
    previous: list[FrameMetrics] = []
    for item in non_empty:
        if item.exact_hash in exact_seen:
            first = exact_seen[item.exact_hash]
            issues.append(
                QualityIssueData(
                    frame_index=item.index,
                    frame_id=item.frame_id,
                    check="duplicate_frame",
                    severity="warning",
                    message=(
                        f"Frame #{item.index + 1} is pixel-identical to frame "
                        f"#{first.index + 1}."
                    ),
                    measured_value="exact",
                    threshold=0,
                )
            )
        else:
            best: tuple[int, FrameMetrics] | None = None
            for prior in previous:
                if prior.exact_hash == item.exact_hash:
                    continue
                distance = hamming_distance(prior.perceptual_hash, item.perceptual_hash)
                if distance <= spec.duplicate_max_hash_distance and (
                    best is None or distance < best[0]
                ):
                    best = (distance, prior)
            if best is not None:
                distance, prior = best
                issues.append(
                    QualityIssueData(
                        frame_index=item.index,
                        frame_id=item.frame_id,
                        check="near_duplicate_frame",
                        severity="warning",
                        message=(
                            f"Frame #{item.index + 1} is a near duplicate of frame "
                            f"#{prior.index + 1} (perceptual hash distance {distance})."
                        ),
                        measured_value=distance,
                        threshold=spec.duplicate_max_hash_distance,
                    )
                )
            exact_seen[item.exact_hash] = item
        previous.append(item)

    # Position, scale, and bounding-box consistency against animation medians.
    if len(non_empty) >= 2:
        median_center_x = statistics.median(item.center_x for item in non_empty)
        median_foot = statistics.median(item.foot_y for item in non_empty)
        median_h = statistics.median(item.bbox_h for item in non_empty)
        median_w = statistics.median(item.bbox_w for item in non_empty)
        median_area = statistics.median(item.bbox_area for item in non_empty)
        median_aspect = statistics.median(item.aspect_ratio for item in non_empty)

        for item in non_empty:
            drift = max(
                abs(item.center_x - median_center_x),
                abs(item.foot_y - median_foot),
            )
            if drift > spec.position_drift_px:
                issues.append(
                    QualityIssueData(
                        frame_index=item.index,
                        frame_id=item.frame_id,
                        check="position_drift",
                        severity="warning",
                        message=(
                            f"Frame #{item.index + 1}: character position drifts "
                            f"{drift:.1f}px from the animation median "
                            "(bounding-box center X / foot line)."
                        ),
                        measured_value=round(drift, 2),
                        threshold=spec.position_drift_px,
                    )
                )

            height_ratio = abs(item.bbox_h - median_h) / median_h if median_h else 0.0
            area_ratio = abs(item.bbox_area - median_area) / median_area if median_area else 0.0
            if (
                height_ratio > spec.scale_height_tolerance
                or area_ratio > spec.scale_area_tolerance
            ):
                issues.append(
                    QualityIssueData(
                        frame_index=item.index,
                        frame_id=item.frame_id,
                        check="scale_difference",
                        severity="warning",
                        message=(
                            f"Frame #{item.index + 1}: content scale differs from the "
                            f"animation median (height {height_ratio:.0%}, area {area_ratio:.0%})."
                        ),
                        measured_value=round(max(height_ratio, area_ratio), 4),
                        threshold=(
                            f"height ±{spec.scale_height_tolerance:.0%}, "
                            f"area ±{spec.scale_area_tolerance:.0%}"
                        ),
                    )
                )

            width_ratio = abs(item.bbox_w - median_w) / median_w if median_w else 0.0
            aspect_ratio_diff = (
                abs(item.aspect_ratio - median_aspect) / median_aspect
                if median_aspect
                else 0.0
            )
            if (
                width_ratio > spec.bbox_variation_tolerance
                or aspect_ratio_diff > spec.bbox_aspect_tolerance
            ):
                issues.append(
                    QualityIssueData(
                        frame_index=item.index,
                        frame_id=item.frame_id,
                        check="bbox_variation",
                        severity="warning",
                        message=(
                            f"Frame #{item.index + 1}: bounding box differs from the "
                            f"animation median (width {width_ratio:.0%}, "
                            f"aspect {aspect_ratio_diff:.0%})."
                        ),
                        measured_value=round(max(width_ratio, aspect_ratio_diff), 4),
                        threshold=(
                            f"width ±{spec.bbox_variation_tolerance:.0%}, "
                            f"aspect ±{spec.bbox_aspect_tolerance:.0%}"
                        ),
                    )
                )

    # Frame-to-frame visual change outliers (leave-one-out median baseline).
    transitions: list[tuple[int, int, float]] = []
    for index in range(total - 1):
        current = metrics[index]
        following = metrics[index + 1]
        if current is None or following is None:
            continue
        if sizes.get(index) != sizes.get(index + 1):
            continue
        if index not in arrays or index + 1 not in arrays:
            continue
        difference = float(np.abs(arrays[index + 1] - arrays[index]).mean())
        transitions.append((index, index + 1, difference))
    if len(transitions) >= 2:
        values = [item[2] for item in transitions]
        for position, (first_index, second_index, difference) in enumerate(transitions):
            others = values[:position] + values[position + 1 :]
            baseline = statistics.median(others) if others else 0.0
            dynamic_threshold = max(
                spec.motion_min_difference, baseline * spec.motion_outlier_factor
            )
            if difference > dynamic_threshold + 1e-9:
                issues.append(
                    QualityIssueData(
                        frame_index=second_index,
                        frame_id=frame_ids[second_index],
                        check="animation_discontinuity",
                        severity="warning",
                        message=(
                            f"Potential discontinuity between frame #{first_index + 1} "
                            f"and frame #{second_index + 1}: visual change "
                            f"{difference:.3f} is much larger than neighboring "
                            f"transitions (threshold {dynamic_threshold:.3f})."
                        ),
                        measured_value=round(difference, 4),
                        threshold=round(dynamic_threshold, 4),
                    )
                )

    _check_cancel(cancel_event)
    _report(progress, 1.0)
    return QualityAnalysis(
        issues=tuple(issues),
        frames=tuple(item for item in metrics if item is not None),
        checked_count=total,
    )


__all__ = [
    "CHECK_INFO",
    "FrameMetrics",
    "QualityAnalysis",
    "QualityIssueData",
    "QualityThresholdsSpec",
    "analyze_frames",
    "check_explanation",
    "check_label",
    "hamming_distance",
    "perceptual_hash",
]
