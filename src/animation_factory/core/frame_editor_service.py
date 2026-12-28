"""Frame Editor state: non-destructive frame ops, metadata, and undo/redo.

Effective source frames live either in ``working/.../extracted`` (read-only) or
as immutable content-addressed PNG blobs under ``working/.../edited/blobs``.
Project metadata (``Animation.frames``, ``frame_meta`` and alignment offsets)
records the current order, edits, dimensions and pivot overrides. No operation
ever modifies an extracted image or an existing blob.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import ValidationError

from ..processing.errors import FrameOperationError, ImageLoadError, ProcessingError
from ..processing.frame_ops import (
    crop_image,
    flip_horizontal,
    flip_vertical,
    image_to_png_bytes,
    load_image_for_replacement,
    rotate_image,
)
from ..processing.image_loader import load_rgba
from ..utils.files import atomic_write_bytes
from . import character_service, processing_service
from .constants import WORKING_DIR
from .models import (
    Animation,
    FrameMeta,
    FrameOffset,
    PivotConfig,
    Project,
    new_id,
    utcnow,
)
from .project_manager import (
    ProjectError,
    ProjectStorageError,
    ProjectValidationError,
    format_validation_error,
)


@dataclass(frozen=True)
class FrameEditorSnapshot:
    frames: tuple[str, ...]
    frame_meta: dict[str, FrameMeta]
    frame_offsets: dict[str, FrameOffset]


@dataclass(frozen=True)
class _HistoryEntry:
    snapshot: FrameEditorSnapshot
    label: str


def _copymeta(meta: FrameMeta) -> FrameMeta:
    return meta.model_copy(deep=True)


class FrameEditorSession:
    """Mutable editing session for one animation with bounded undo/redo history."""

    def __init__(
        self,
        project: Project,
        character_id: str,
        animation_id: str,
        *,
        max_history: int = 50,
    ) -> None:
        self.project = project
        self.character_id = character_id
        self.animation_id = animation_id
        self.max_history = max(1, max_history)
        self.selected_ids: list[str] = []
        self._undo_stack: list[_HistoryEntry] = []
        self._redo_stack: list[_HistoryEntry] = []
        self._current = self._capture()
        animation = self._animation()
        if animation.frames:
            self.selected_ids = [animation.frames[0]]

    # ------------------------------------------------------------------ state

    def _animation(self) -> Animation:
        character = character_service.get_character(self.project, self.character_id)
        return character_service.get_animation(character, self.animation_id)

    def _require_directory(self) -> Path:
        if self.project.directory is None:
            raise ProjectStorageError("The project is not bound to a folder.")
        return self.project.directory

    def _capture(self) -> FrameEditorSnapshot:
        animation = self._animation()
        meta = {
            frame_id: _copymeta(animation.frame_meta[frame_id])
            for frame_id in animation.frames
            if frame_id in animation.frame_meta
        }
        offsets = {
            frame_id: animation.processing.alignment.frame_offsets[frame_id].model_copy(
                deep=True
            )
            for frame_id in animation.frames
            if frame_id in animation.processing.alignment.frame_offsets
        }
        return FrameEditorSnapshot(
            frames=tuple(animation.frames), frame_meta=meta, frame_offsets=offsets
        )

    def is_current(self) -> bool:
        try:
            return self._capture() == self._current
        except ProjectError:
            return False

    @property
    def undo_label(self) -> str | None:
        return self._undo_stack[-1].label if self._undo_stack else None

    @property
    def redo_label(self) -> str | None:
        return self._redo_stack[-1].label if self._redo_stack else None

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    def _apply_snapshot(self, snapshot: FrameEditorSnapshot) -> Animation:
        character = character_service.get_character(self.project, self.character_id)
        animation = character_service.get_animation(character, self.animation_id)
        payload: dict[str, Any] = animation.model_dump(mode="json")
        payload["frames"] = list(snapshot.frames)
        payload["frame_meta"] = {
            frame_id: snapshot.frame_meta[frame_id].model_dump(mode="json")
            for frame_id in snapshot.frames
            if frame_id in snapshot.frame_meta
        }
        payload["processing"]["alignment"]["frame_offsets"] = {
            frame_id: snapshot.frame_offsets[frame_id].model_dump(mode="json")
            for frame_id in snapshot.frames
            if frame_id in snapshot.frame_offsets
        }
        try:
            updated = Animation.model_validate(payload)
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc
        character.animations = [
            updated if existing.id == animation.id else existing
            for existing in character.animations
        ]
        character.updated_at = utcnow()
        known = set(updated.frames)
        self.selected_ids = [frame_id for frame_id in self.selected_ids if frame_id in known]
        self._current = FrameEditorSnapshot(
            frames=tuple(updated.frames),
            frame_meta={
                frame_id: _copymeta(updated.frame_meta[frame_id])
                for frame_id in updated.frames
                if frame_id in updated.frame_meta
            },
            frame_offsets={
                frame_id: updated.processing.alignment.frame_offsets[frame_id].model_copy(
                    deep=True
                )
                for frame_id in updated.frames
                if frame_id in updated.processing.alignment.frame_offsets
            },
        )
        return updated

    def _commit(
        self,
        label: str,
        frames: Sequence[str],
        meta: dict[str, FrameMeta],
        offsets: dict[str, FrameOffset],
    ) -> Animation:
        previous = self._capture()
        snapshot = FrameEditorSnapshot(
            frames=tuple(frames),
            frame_meta={
                frame_id: _copymeta(meta[frame_id])
                for frame_id in frames
                if frame_id in meta
            },
            frame_offsets={
                frame_id: offsets[frame_id].model_copy(deep=True)
                for frame_id in frames
                if frame_id in offsets
            },
        )
        updated = self._apply_snapshot(snapshot)
        self._undo_stack.append(_HistoryEntry(previous, label))
        while len(self._undo_stack) > self.max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        return updated

    def undo(self) -> str:
        if not self._undo_stack:
            raise ProjectValidationError("Nothing to undo.")
        entry = self._undo_stack.pop()
        current = self._capture()
        self._redo_stack.append(_HistoryEntry(current, entry.label))
        self._apply_snapshot(entry.snapshot)
        return entry.label

    def redo(self) -> str:
        if not self._redo_stack:
            raise ProjectValidationError("Nothing to redo.")
        entry = self._redo_stack.pop()
        current = self._capture()
        self._undo_stack.append(_HistoryEntry(current, entry.label))
        self._apply_snapshot(entry.snapshot)
        return entry.label

    # --------------------------------------------------------------- selection

    def _require_ids(self, ids: Sequence[str]) -> list[str]:
        animation = self._animation()
        wanted = set(ids)
        if not wanted:
            raise ProjectValidationError("Select at least one frame.")
        unknown = wanted - set(animation.frames)
        if unknown:
            raise ProjectValidationError("The selection contains frames that no longer exist.")
        return [frame_id for frame_id in animation.frames if frame_id in wanted]

    # ----------------------------------------------------------- source access

    def effective_frames(self) -> list[tuple[str, Path]]:
        """Current effective source path for every frame, in animation order."""
        try:
            bundle = processing_service.load_source_bundle(
                self.project, self.character_id, self.animation_id
            )
        except ProcessingError as exc:
            raise ProjectValidationError(str(exc)) from exc
        return [(frame.id, frame.path) for frame in bundle.frames]

    def _load_images(
        self, animation: Animation, ids: Sequence[str]
    ) -> dict[str, Image.Image]:
        del animation
        try:
            bundle = processing_service.load_source_bundle(
                self.project, self.character_id, self.animation_id
            )
        except ProcessingError as exc:
            raise ProjectValidationError(str(exc)) from exc
        paths = {frame.id: frame.path for frame in bundle.frames}
        images: dict[str, Image.Image] = {}
        for frame_id in ids:
            path = paths.get(frame_id)
            if path is None:
                raise ProjectValidationError(f"Frame not found in workspace: '{frame_id}'.")
            try:
                images[frame_id] = load_rgba(path)
            except ImageLoadError as exc:
                raise ProjectValidationError(str(exc)) from exc
        return images

    def _meta_map(self, animation: Animation) -> dict[str, FrameMeta]:
        return {
            frame_id: _copymeta(animation.frame_meta[frame_id])
            for frame_id in animation.frames
            if frame_id in animation.frame_meta
        }

    def _offset_map(self, animation: Animation) -> dict[str, FrameOffset]:
        return {
            frame_id: animation.processing.alignment.frame_offsets[frame_id].model_copy(
                deep=True
            )
            for frame_id in animation.frames
            if frame_id in animation.processing.alignment.frame_offsets
        }

    def _write_blob(self, image: Image.Image) -> str:
        data = image_to_png_bytes(image)
        digest = hashlib.sha256(data).hexdigest()
        filename = f"{digest}.png"
        relative = (
            f"{WORKING_DIR}/{self.character_id}/{self.animation_id}/edited/blobs/{filename}"
        )
        path = self._require_directory() / relative
        try:
            if not path.is_file() or path.stat().st_size != len(data):
                atomic_write_bytes(path, data)
        except OSError as exc:
            raise ProjectStorageError(f"Could not write edited frame blob: {exc}") from exc
        return relative

    def _transform_frames(
        self,
        label: str,
        ids: Sequence[str],
        transform: Callable[[Image.Image], Image.Image],
    ) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(ids)
        images = self._load_images(animation, ordered)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        transformed: dict[str, Image.Image] = {}
        for position, frame_id in enumerate(ordered, start=1):
            try:
                transformed[frame_id] = transform(images[frame_id]).convert("RGBA")
            except FrameOperationError as exc:
                raise ProjectValidationError(f"Frame #{position}: {exc}") from exc
        for frame_id in ordered:
            image = transformed[frame_id]
            relative = self._write_blob(image)
            meta = metas.get(frame_id, FrameMeta()).model_copy(deep=True)
            meta.edited_path = relative
            meta.width = image.width
            meta.height = image.height
            metas[frame_id] = meta
        return self._commit(label, animation.frames, metas, offsets)

    # --------------------------------------------------------------- operations

    def reorder_frame(self, frame_id: str, target_index: int) -> Animation:
        animation = self._animation()
        if frame_id not in animation.frames:
            raise ProjectValidationError(f"Frame not found: '{frame_id}'.")
        current_index = animation.frames.index(frame_id)
        target = max(0, min(len(animation.frames) - 1, target_index))
        if target == current_index:
            return animation
        frames = list(animation.frames)
        frames.pop(current_index)
        frames.insert(target, frame_id)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        return self._commit("Reorder frames", frames, metas, offsets)

    def move_frame(self, frame_id: str, delta: int) -> Animation:
        animation = self._animation()
        if frame_id not in animation.frames:
            raise ProjectValidationError(f"Frame not found: '{frame_id}'.")
        target = animation.frames.index(frame_id) + delta
        return self.reorder_frame(frame_id, target)

    def set_order(self, frame_ids: Sequence[str]) -> Animation:
        animation = self._animation()
        if len(frame_ids) != len(animation.frames) or set(frame_ids) != set(animation.frames):
            raise ProjectValidationError("New frame order must contain every current frame exactly once.")
        if list(frame_ids) == list(animation.frames):
            return animation
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        return self._commit("Reorder frames", list(frame_ids), metas, offsets)

    def delete_frames(self, frame_ids: Sequence[str]) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        removed = set(ordered)
        frames = [frame_id for frame_id in animation.frames if frame_id not in removed]
        metas = {
            frame_id: meta
            for frame_id, meta in self._meta_map(animation).items()
            if frame_id not in removed
        }
        offsets = {
            frame_id: offset
            for frame_id, offset in self._offset_map(animation).items()
            if frame_id not in removed
        }
        label = "Delete frame" if len(ordered) == 1 else f"Delete {len(ordered)} frames"
        return self._commit(label, frames, metas, offsets)

    def duplicate_frames(self, frame_ids: Sequence[str]) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        selected = set(ordered)
        images = self._load_images(animation, ordered)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        used_ids = set(animation.frames)
        new_order: list[str] = []
        new_ids: list[str] = []
        for frame_id in animation.frames:
            new_order.append(frame_id)
            if frame_id not in selected:
                continue
            duplicate_id = new_id()
            while duplicate_id in used_ids:
                duplicate_id = new_id()
            used_ids.add(duplicate_id)
            image = images[frame_id]
            relative = self._write_blob(image)
            base = metas.get(frame_id, FrameMeta())
            metas[duplicate_id] = FrameMeta(
                source_path=base.source_path,
                edited_path=relative,
                width=image.width,
                height=image.height,
                pivot_override=(
                    base.pivot_override.model_copy(deep=True)
                    if base.pivot_override is not None
                    else None
                ),
            )
            if frame_id in offsets:
                offsets[duplicate_id] = offsets[frame_id].model_copy(deep=True)
            new_order.append(duplicate_id)
            new_ids.append(duplicate_id)
        label = "Duplicate frame" if len(ordered) == 1 else f"Duplicate {len(ordered)} frames"
        updated = self._commit(label, new_order, metas, offsets)
        self.selected_ids = new_ids
        return updated

    def replace_frames(self, frame_ids: Sequence[str], source_path: str | Path) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        try:
            replacement = load_image_for_replacement(source_path).convert("RGBA")
        except ImageLoadError as exc:
            raise ProjectValidationError(str(exc)) from exc
        relative = self._write_blob(replacement)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        for frame_id in ordered:
            meta = metas.get(frame_id, FrameMeta()).model_copy(deep=True)
            meta.edited_path = relative
            meta.width = replacement.width
            meta.height = replacement.height
            metas[frame_id] = meta
        label = "Replace frame" if len(ordered) == 1 else f"Replace {len(ordered)} frames"
        return self._commit(label, animation.frames, metas, offsets)

    def rotate_frames(self, frame_ids: Sequence[str], angle_degrees: float) -> Animation:
        if not math.isfinite(angle_degrees):
            raise ProjectValidationError("Rotation angle must be a finite number.")
        normalized = angle_degrees % 360.0
        if abs(normalized) < 1e-9:
            raise ProjectValidationError("Rotation angle must not be 0°.")
        count = len(self._require_ids(frame_ids))
        label = "Rotate frame" if count == 1 else f"Rotate {count} frames"
        return self._transform_frames(
            label, frame_ids, lambda image: rotate_image(image, angle_degrees)
        )

    def flip_frames(self, frame_ids: Sequence[str], *, horizontal: bool) -> Animation:
        ordered = self._require_ids(frame_ids)
        label = (
            "Flip frame horizontally" if horizontal else "Flip frame vertically"
        ) if len(ordered) == 1 else (
            f"Flip {len(ordered)} frames {'horizontally' if horizontal else 'vertically'}"
        )
        transform = flip_horizontal if horizontal else flip_vertical
        return self._transform_frames(label, frame_ids, transform)

    def crop_frames(
        self,
        frame_ids: Sequence[str],
        left: int,
        top: int,
        right: int,
        bottom: int,
    ) -> Animation:
        ordered = self._require_ids(frame_ids)
        label = "Crop frame" if len(ordered) == 1 else f"Crop {len(ordered)} frames"
        return self._transform_frames(
            label,
            frame_ids,
            lambda image: crop_image(image, left, top, right, bottom),
        )

    def restore_original_frames(self, frame_ids: Sequence[str]) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        for position, frame_id in enumerate(ordered, start=1):
            meta = metas.get(frame_id, FrameMeta())
            if not meta.extracted_path:
                raise ProjectValidationError(
                    f"Frame #{position} has no original extracted image to restore."
                )
            source = self._require_directory() / meta.extracted_path
            if not source.is_file():
                raise ProjectValidationError(
                    f"Frame #{position} original extracted file is missing: {meta.extracted_path}."
                )
            try:
                image = load_rgba(source)
            except ImageLoadError as exc:
                raise ProjectValidationError(f"Frame #{position}: {exc}") from exc
            meta = meta.model_copy(deep=True)
            meta.edited_path = None
            meta.width = image.width
            meta.height = image.height
            metas[frame_id] = meta
        label = (
            "Restore original image"
            if len(ordered) == 1
            else f"Restore original images for {len(ordered)} frames"
        )
        return self._commit(label, animation.frames, metas, offsets)

    def set_frame_offsets(
        self, frame_ids: Sequence[str], x: int, y: int
    ) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        try:
            offset = FrameOffset(x=x, y=y)
        except ValidationError as exc:
            raise ProjectValidationError(format_validation_error(exc)) from exc
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        for frame_id in ordered:
            if offset.x == 0 and offset.y == 0:
                offsets.pop(frame_id, None)
            else:
                offsets[frame_id] = offset.model_copy(deep=True)
        label = "Set frame offset" if len(ordered) == 1 else f"Set offsets for {len(ordered)} frames"
        return self._commit(label, animation.frames, metas, offsets)

    def set_pivot_override(
        self, frame_ids: Sequence[str], pivot: PivotConfig | None
    ) -> Animation:
        animation = self._animation()
        ordered = self._require_ids(frame_ids)
        metas = self._meta_map(animation)
        offsets = self._offset_map(animation)
        for frame_id in ordered:
            meta = metas.get(frame_id, FrameMeta()).model_copy(deep=True)
            meta.pivot_override = (
                pivot.model_copy(deep=True) if pivot is not None else None
            )
            metas[frame_id] = meta
        label = (
            "Set frame pivot" if len(ordered) == 1 else f"Set pivot for {len(ordered)} frames"
        )
        return self._commit(label, animation.frames, metas, offsets)


__all__ = ["FrameEditorSession", "FrameEditorSnapshot"]
