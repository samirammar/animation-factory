from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from animation_factory.core import (
    character_service,
    import_service,
    processing_service,
)
from animation_factory.core.constants import PROJECT_FILE_NAME, PROJECT_SCHEMA_VERSION
from animation_factory.core.frame_editor_service import FrameEditorSession
from animation_factory.core.models import (
    Animation,
    FrameMeta,
    NormalizationConfig,
    PivotConfig,
    PivotMode,
    Project,
    ScaleMode,
)
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectValidationError,
)
from animation_factory.processing.image_loader import load_rgba

RED = (210, 50, 50, 255)
GREEN = (40, 200, 100, 255)
BLUE = (40, 100, 220, 255)
YELLOW = (240, 200, 30, 255)


def _make_frame(path: Path, width: int, height: int, color: tuple[int, int, int, int]) -> Path:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([1, 1, width - 2, height - 2], fill=color)
    draw.point((2, 3), fill=GREEN)
    draw.point((width - 3, height - 2), fill=BLUE)
    image.save(path)
    return path


def _extracted_hashes(project: Project, character_id: str, animation_id: str) -> dict[str, str]:
    directory = processing_service.extracted_dir(project, character_id, animation_id)
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.glob("frame_*.png"))
    }


def _setup(
    manager: ProjectManager, tmp_path: Path
) -> tuple[Project, str, str, list[str], dict[str, str]]:
    project = manager.create_project(
        "Frame Editor Lab", parent_dir=tmp_path, frame_width=40, frame_height=40
    )
    character = character_service.add_character(project, name="Hero")
    animation = character_service.add_animation(project, character.id, name="Walk")
    sources = [
        _make_frame(tmp_path / "source_a.png", 24, 16, RED),
        _make_frame(tmp_path / "source_b.png", 20, 14, YELLOW),
    ]
    staged = import_service.stage_import_files(project, sources)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan
        )
    finally:
        import_service.discard_staged_import(project, staged)
    current = character_service.get_animation(
        character_service.get_character(project, character.id), animation.id
    )
    original_hashes = _extracted_hashes(project, character.id, animation.id)
    return project, character.id, animation.id, list(current.frames), original_hashes


def _anim(project: Project, char_id: str, anim_id: str) -> Animation:
    return character_service.get_animation(
        character_service.get_character(project, char_id), anim_id
    )


def _blob(project: Project, relative_path: str) -> Image.Image:
    return load_rgba(project.directory / relative_path)


def test_import_populates_frame_meta_and_effective_sources(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, _hashes = _setup(manager, tmp_path)
    animation = _anim(project, char_id, anim_id)
    assert set(animation.frame_meta) == set(frame_ids)
    meta = animation.frame_meta[frame_ids[0]]
    assert meta.extracted_path == (
        f"working/{char_id}/{anim_id}/extracted/frame_0000.png"
    )
    assert meta.source_path is not None and meta.source_path.startswith("sources/imports/")
    assert (meta.width, meta.height) == (24, 16)
    assert meta.edited_path is None and meta.pivot_override is None

    bundle = processing_service.load_source_bundle(project, char_id, anim_id)
    assert [frame.id for frame in bundle.frames] == frame_ids
    assert [frame.file for frame in bundle.frames] == ["frame_0000.png", "frame_0001.png"]
    assert bundle.frames[0].path.is_file()


def test_rotate_flip_crop_replace_and_undo_redo_preserve_sources(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, original_hashes = _setup(manager, tmp_path)
    first = frame_ids[0]
    session = FrameEditorSession(project, char_id, anim_id)
    assert session.selected_ids == [first]

    # Rotate counter-clockwise 90°: dimensions swap and pixel coordinates transpose.
    session.rotate_frames([first], 90)
    animation = _anim(project, char_id, anim_id)
    meta = animation.frame_meta[first]
    assert (meta.width, meta.height) == (16, 24)
    assert meta.edited_path is not None and meta.edited_path.startswith(
        f"working/{char_id}/{anim_id}/edited/blobs/"
    )
    rotated = _blob(project, meta.edited_path)
    assert rotated.size == (16, 24)
    assert rotated.getpixel((3, 24 - 1 - 2)) == GREEN
    assert _extracted_hashes(project, char_id, anim_id) == original_hashes
    assert session.undo_label == "Rotate frame"
    assert session.can_undo and not session.can_redo

    session.undo()
    restored = _anim(project, char_id, anim_id).frame_meta[first]
    assert restored.edited_path is None
    assert (restored.width, restored.height) == (24, 16)
    assert session.redo_label == "Rotate frame"

    session.redo()
    redone = _anim(project, char_id, anim_id).frame_meta[first]
    assert redone.edited_path == meta.edited_path
    assert _blob(project, redone.edited_path).size == (16, 24)
    assert not session.can_redo

    # Flip horizontal batch applies to both selected frames.
    second = frame_ids[1]
    session.flip_frames([first, second], horizontal=True)
    animation = _anim(project, char_id, anim_id)
    for frame_id in (first, second):
        frame_meta = animation.frame_meta[frame_id]
        assert frame_meta.edited_path is not None
        assert _blob(project, frame_meta.edited_path).size == (
            frame_meta.width,
            frame_meta.height,
        )

    # Crop returns exact sub-image and validates bounds (start from the fresh original).
    session.restore_original_frames([first])
    before_undo = session.undo_label
    with pytest.raises(ProjectValidationError, match="outside"):
        session.crop_frames([first], 0, 0, 999, 999)
    assert session.undo_label == before_undo  # failed op did not enter history
    session.crop_frames([first], 2, 2, 10, 12)
    cropped_meta = _anim(project, char_id, anim_id).frame_meta[first]
    assert (cropped_meta.width, cropped_meta.height) == (8, 10)
    cropped = _blob(project, cropped_meta.edited_path)
    assert cropped.getpixel((0, 1)) == GREEN  # original (2,3) pixel

    # Flip vertical on one frame.
    session.flip_frames([second], horizontal=False)
    flipped_meta = _anim(project, char_id, anim_id).frame_meta[second]
    assert (flipped_meta.width, flipped_meta.height) == (20, 14)

    # Replace both selected frames with one external image.
    replacement_path = _make_frame(tmp_path / "replacement.png", 7, 5, BLUE)
    session.replace_frames([first, second], replacement_path)
    animation = _anim(project, char_id, anim_id)
    replaced = animation.frame_meta[first]
    assert (replaced.width, replaced.height) == (7, 5)
    assert animation.frame_meta[second].edited_path == replaced.edited_path
    assert _blob(project, replaced.edited_path).size == (7, 5)

    # Invalid replacement path raises cleanly.
    with pytest.raises(ProjectValidationError):
        session.replace_frames([first], tmp_path / "missing.png")

    # Restore original image clears the edited pointer without touching source bytes.
    session.restore_original_frames([first])
    restored = _anim(project, char_id, anim_id).frame_meta[first]
    assert restored.edited_path is None
    assert (restored.width, restored.height) == (24, 16)
    bundle = processing_service.load_source_bundle(project, char_id, anim_id)
    assert bundle.frames[0].path == (
        project.directory
        / f"working/{char_id}/{anim_id}/extracted/frame_0000.png"
    )
    assert _extracted_hashes(project, char_id, anim_id) == original_hashes


def test_duplicate_reorder_delete_and_undo_redo_semantics(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, original_hashes = _setup(manager, tmp_path)
    first, second = frame_ids
    session = FrameEditorSession(project, char_id, anim_id)
    session.set_frame_offsets([first], 3, 4)

    # Batch duplicate inserts copies immediately after their originals.
    session.duplicate_frames([first, second])
    animation = _anim(project, char_id, anim_id)
    assert len(animation.frames) == 4
    assert animation.frames[0] == first
    assert animation.frames[2] == second
    new_first, new_second = animation.frames[1], animation.frames[3]
    assert new_first not in frame_ids and new_second not in frame_ids
    assert session.selected_ids == [new_first, new_second]
    for new_id, source_id in ((new_first, first), (new_second, second)):
        copied = animation.frame_meta[new_id]
        assert copied.edited_path is not None
        assert copied.extracted_path is None
        original_image = load_rgba(
            project.directory
            / f"working/{char_id}/{anim_id}/extracted"
            / ("frame_0000.png" if source_id == first else "frame_0001.png")
        )
        assert _blob(project, copied.edited_path).tobytes() == original_image.tobytes()
    duplicate_offset = animation.processing.alignment.frame_offsets[new_first]
    assert (duplicate_offset.x, duplicate_offset.y) == (3, 4)
    # Restoring a duplicated frame has no extracted original to fall back to.
    with pytest.raises(ProjectValidationError, match="no original extracted"):
        session.restore_original_frames([new_first])

    # Reorder moves by drag/drop target index and arrow-style delta.
    session.reorder_frame(first, 2)
    assert _anim(project, char_id, anim_id).frames[2] == first
    session.move_frame(first, -1)
    assert _anim(project, char_id, anim_id).frames[1] == first
    with pytest.raises(ProjectValidationError, match="exactly once"):
        session.set_order([first, second])
    duplicate_order = list(_anim(project, char_id, anim_id).frames)
    session.set_order([first, new_first, second, new_second])
    assert list(_anim(project, char_id, anim_id).frames) == [
        first,
        new_first,
        second,
        new_second,
    ]
    session.undo()
    assert list(_anim(project, char_id, anim_id).frames) == duplicate_order

    # Delete selected frames keeps files and can be undone.
    session.delete_frames([first, second])
    animation = _anim(project, char_id, anim_id)
    assert animation.frames == [new_first, new_second]
    assert first not in animation.frame_meta
    assert first not in animation.processing.alignment.frame_offsets
    assert _extracted_hashes(project, char_id, anim_id) == original_hashes
    session.undo()
    restored = _anim(project, char_id, anim_id)
    assert restored.frames == duplicate_order
    assert first in restored.frame_meta
    assert restored.processing.alignment.frame_offsets[first].x == 3
    session.redo()
    assert _anim(project, char_id, anim_id).frames == [new_first, new_second]

    # Deleting every frame is allowed and undoable.
    session.delete_frames([new_first, new_second])
    assert _anim(project, char_id, anim_id).frames == []
    session.undo()
    assert len(_anim(project, char_id, anim_id).frames) == 2


def test_offsets_pivot_override_and_bounded_history(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, _hashes = _setup(manager, tmp_path)
    first, second = frame_ids
    session = FrameEditorSession(project, char_id, anim_id, max_history=3)
    session.set_frame_offsets([first, second], 5, -2)
    animation = _anim(project, char_id, anim_id)
    assert (animation.processing.alignment.frame_offsets[first].x,
            animation.processing.alignment.frame_offsets[first].y) == (5, -2)
    assert (animation.processing.alignment.frame_offsets[second].x,
            animation.processing.alignment.frame_offsets[second].y) == (5, -2)
    session.set_frame_offsets([first], 0, 0)
    animation = _anim(project, char_id, anim_id)
    assert first not in animation.processing.alignment.frame_offsets
    assert second in animation.processing.alignment.frame_offsets

    custom = PivotConfig(mode=PivotMode.CUSTOM, x=0.25, y=0.8)
    session.set_pivot_override([first, second], custom)
    animation = _anim(project, char_id, anim_id)
    assert animation.frame_meta[first].pivot_override == custom
    assert animation.frame_meta[second].pivot_override == custom
    session.set_pivot_override([first], None)
    assert _anim(project, char_id, anim_id).frame_meta[first].pivot_override is None
    assert _anim(project, char_id, anim_id).frame_meta[second].pivot_override == custom

    # History is bounded to 3; a new operation clears redo.
    fresh = FrameEditorSession(project, char_id, anim_id, max_history=3)
    for _ in range(5):
        fresh.flip_frames([first], horizontal=True)
    assert fresh.can_undo
    assert fresh.undo() == "Flip frame horizontally"
    assert fresh.undo() == "Flip frame horizontally"
    assert fresh.undo() == "Flip frame horizontally"
    with pytest.raises(ProjectValidationError, match="Nothing to undo"):
        fresh.undo()
    assert fresh.can_redo
    fresh.flip_frames([first], horizontal=True)
    assert not fresh.can_redo


def test_persistence_reopen_and_duplicate_animation_copy_edits(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, original_hashes = _setup(manager, tmp_path)
    first, second = frame_ids
    session = FrameEditorSession(project, char_id, anim_id)
    session.rotate_frames([first], 90)
    session.set_frame_offsets([first], 4, -1)
    session.set_pivot_override([first], PivotConfig(mode=PivotMode.CENTER))
    session.reorder_frame(first, 1)
    manager.save_project(project)
    expected = _anim(project, char_id, anim_id)
    expected_meta = expected.frame_meta[first]
    expected_order = list(expected.frames)
    expected_blob = expected_meta.edited_path
    assert expected_blob is not None

    reopened = manager.open_project(project.directory)
    reopened_anim = _anim(reopened, char_id, anim_id)
    assert reopened.schema_version == PROJECT_SCHEMA_VERSION
    assert reopened_anim.frames == expected_order
    reopened_meta = reopened_anim.frame_meta[first]
    assert reopened_meta.edited_path == expected_blob
    assert (reopened_meta.width, reopened_meta.height) == (16, 24)
    assert reopened_meta.pivot_override == PivotConfig(mode=PivotMode.CENTER)
    offset = reopened_anim.processing.alignment.frame_offsets[first]
    assert (offset.x, offset.y) == (4, -1)
    bundle = processing_service.load_source_bundle(reopened, char_id, anim_id)
    assert bundle.frames[1].path == reopened.directory / expected_blob
    assert _extracted_hashes(reopened, char_id, anim_id) == original_hashes

    duplicate = character_service.duplicate_animation(reopened, char_id, anim_id)
    manager.save_project(reopened)
    assert len(duplicate.frames) == 2
    assert set(duplicate.frame_meta) == set(duplicate.frames)
    duplicated_source_pos = 1  # reorder put the edited frame second
    duplicated_id = duplicate.frames[duplicated_source_pos]
    duplicate_meta = duplicate.frame_meta[duplicated_id]
    assert duplicate_meta.edited_path is not None
    assert duplicate_meta.edited_path != expected_blob
    assert duplicate_meta.edited_path.startswith(
        f"working/{char_id}/{duplicate.id}/edited/blobs/"
    )
    assert (reopened.directory / duplicate_meta.edited_path).is_file()
    assert _blob(reopened, duplicate_meta.edited_path).tobytes() == _blob(
        reopened, expected_blob
    ).tobytes()
    assert duplicate_meta.pivot_override == PivotConfig(mode=PivotMode.CENTER)
    duplicate_offset = duplicate.processing.alignment.frame_offsets[duplicated_id]
    assert (duplicate_offset.x, duplicate_offset.y) == (4, -1)
    # Extracted outputs are copied for the duplicate, but derived processing stages are not.
    for stage in processing_service.STAGES:
        assert not processing_service.stage_dir(
            reopened, char_id, duplicate.id, stage
        ).exists()
    dup_bundle = processing_service.load_source_bundle(reopened, char_id, duplicate.id)
    assert dup_bundle.frames[duplicated_source_pos].path == (
        reopened.directory / duplicate_meta.edited_path
    )


def test_duplicate_animation_preserves_editor_duplicated_frames(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, original_hashes = _setup(manager, tmp_path)
    first = frame_ids[0]
    session = FrameEditorSession(project, char_id, anim_id)
    session.rotate_frames([first], 90)
    session.duplicate_frames([first])
    animation = _anim(project, char_id, anim_id)
    assert len(animation.frames) == 3
    manager.save_project(project)

    duplicate = character_service.duplicate_animation(project, char_id, anim_id)
    manager.save_project(project)
    assert len(duplicate.frames) == 3
    assert set(duplicate.frame_meta) == set(duplicate.frames)
    # Every frame (including the editor-only duplicate) resolves in the copy.
    bundle = processing_service.load_source_bundle(project, char_id, duplicate.id)
    assert [frame.id for frame in bundle.frames] == list(duplicate.frames)
    editor_only_id = duplicate.frames[1]
    editor_only_meta = duplicate.frame_meta[editor_only_id]
    assert editor_only_meta.edited_path is not None
    assert editor_only_meta.edited_path.startswith(
        f"working/{char_id}/{duplicate.id}/edited/blobs/"
    )
    assert (project.directory / editor_only_meta.edited_path).is_file()
    assert _extracted_hashes(project, char_id, anim_id) == original_hashes


def test_edits_drive_processing_staleness_and_studio_final_frames(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, char_id, anim_id, frame_ids, _original_hashes = _setup(manager, tmp_path)
    first = frame_ids[0]
    character_service.update_animation_processing(
        project,
        char_id,
        anim_id,
        normalization=NormalizationConfig(
            width=40, height=40, scale_mode=ScaleMode.FIT, allow_upscale=False
        ),
    )
    manager.save_project(project)
    session = FrameEditorSession(project, char_id, anim_id)
    session.rotate_frames([first], 90)
    manager.save_project(project)

    # Stale stages fall back to an in-memory preview reflecting the edited frame.
    stale_final = processing_service.load_final_frames(project, char_id, anim_id)
    assert stale_final.used_stage_outputs is False
    assert len(stale_final.frames) == 2
    assert all(frame.image.size == (40, 40) for frame in stale_final.frames)
    assert any(
        not status.fresh
        for status in processing_service.all_stage_statuses(project, char_id, anim_id)
    )

    processing_service.run_all_stages(project, char_id, anim_id)
    fresh_final = processing_service.load_final_frames(project, char_id, anim_id)
    assert fresh_final.used_stage_outputs is True
    assert all(frame.image.size == (40, 40) for frame in fresh_final.frames)
    assert not any(
        not status.fresh
        for status in processing_service.all_stage_statuses(project, char_id, anim_id)
    )

    # Another frame edit makes every dependent stage stale and changes preview source.
    session.flip_frames([first], horizontal=True)
    statuses = processing_service.all_stage_statuses(project, char_id, anim_id)
    assert not all(status.fresh for status in statuses)
    final_after = processing_service.load_final_frames(project, char_id, anim_id)
    assert final_after.used_stage_outputs is False
    # Running stages again produces fresh stage-based preview frames.
    processing_service.run_all_stages(project, char_id, anim_id)
    assert all(
        status.fresh
        for status in processing_service.all_stage_statuses(project, char_id, anim_id)
    )
    assert processing_service.load_final_frames(
        project, char_id, anim_id
    ).used_stage_outputs is True


def test_schema_v1_project_migrates_frames_to_v2(manager: ProjectManager, tmp_path: Path) -> None:
    project = manager.create_project("Legacy Frames", parent_dir=tmp_path)
    character = character_service.add_character(project, name="Hero")
    animation = character_service.add_animation(project, character.id, name="Walk")
    frame_id = animation.id + "f1"
    # Build extracted file + manifest manually to mimic a v1 project on disk.
    extracted = processing_service.extracted_dir(project, character.id, animation.id)
    extracted.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (12, 10), (10, 20, 30, 255)).save(extracted / "frame_0000.png")
    (extracted / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "character_id": character.id,
                "animation_id": animation.id,
                "frames": [
                    {
                        "id": frame_id,
                        "index": 0,
                        "file": "frame_0000.png",
                        "source_file": "sources/imports/abc/frame.png",
                        "width": 12,
                        "height": 10,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    animation.frames = [frame_id]
    animation.frame_meta = {}
    raw = project.model_dump(mode="json", exclude={"directory"})
    raw["schema_version"] = 1
    for character_dict in raw["characters"]:
        for animation_dict in character_dict["animations"]:
            animation_dict.pop("frame_meta", None)
    (project.directory / PROJECT_FILE_NAME).write_text(json.dumps(raw), encoding="utf-8")

    reopened = manager.open_project(project.directory)
    assert reopened.schema_version == PROJECT_SCHEMA_VERSION == 2
    migrated_anim = _anim(reopened, character.id, animation.id)
    assert migrated_anim.frames == [frame_id]
    meta = migrated_anim.frame_meta[frame_id]
    assert meta.extracted_path == (
        f"working/{character.id}/{animation.id}/extracted/frame_0000.png"
    )
    assert meta.source_path == "sources/imports/abc/frame.png"
    assert (meta.width, meta.height) == (12, 10)
    # Migration is persisted atomically on open.
    stored = json.loads((project.directory / PROJECT_FILE_NAME).read_text(encoding="utf-8"))
    assert stored["schema_version"] == 2
    stored_meta = stored["characters"][0]["animations"][0]["frame_meta"][frame_id]
    assert stored_meta["extracted_path"].endswith("frame_0000.png")

    # A v1 project whose frame files are absent still opens with default metadata.
    project2 = manager.create_project("Legacy No Files", parent_dir=tmp_path)
    character2 = character_service.add_character(project2, name="Hero")
    animation2 = character_service.add_animation(project2, character2.id, name="Idle")
    animation2.frames = ["missingframe"]
    raw2 = project2.model_dump(mode="json", exclude={"directory"})
    raw2["schema_version"] = 1
    for character_dict in raw2["characters"]:
        for animation_dict in character_dict["animations"]:
            animation_dict.pop("frame_meta", None)
    (project2.directory / PROJECT_FILE_NAME).write_text(json.dumps(raw2), encoding="utf-8")
    reopened2 = manager.open_project(project2.directory)
    meta2 = _anim(reopened2, character2.id, animation2.id).frame_meta["missingframe"]
    assert meta2.extracted_path is None and meta2.width is None
    assert reopened2.schema_version == 2


def test_frame_meta_model_validation() -> None:
    with pytest.raises(ValidationError):
        FrameMeta(extracted_path="../outside.png")
    with pytest.raises(ValidationError):
        FrameMeta(source_path="/absolute/path.png")
    with pytest.raises(ValidationError):
        FrameMeta(width=0)
    # frame_meta keys must belong to the ordered frame list.
    with pytest.raises(ValidationError, match="not in the animation"):
        Animation(name="Bad", frames=["a"], frame_meta={"b": FrameMeta()})
    animation = Animation(name="Good", frames=["a"], frame_meta={"a": FrameMeta()})
    assert animation.frame_meta["a"].width is None
