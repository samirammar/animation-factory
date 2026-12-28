from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import character_service, import_service
from animation_factory.core.models import Project
from animation_factory.core.project_manager import (
    ProjectManager,
    ProjectStorageError,
    ProjectValidationError,
)
from animation_factory.processing.errors import ProcessingCancelled
from animation_factory.processing.frame_detector import (
    FrameRegion,
    detect_grid,
)
from animation_factory.processing.frame_extractor import ExtractionPlan


def _solid_png(path: Path, color: tuple[int, int, int, int], size=(8, 8)) -> Path:
    Image.new("RGBA", size, color).save(path)
    return path


def _library(manager: ProjectManager) -> tuple[Project, object, object]:
    project = manager.create_project("Import Library")
    character = character_service.add_character(project, name="Ahmose")
    animation = character_service.add_animation(project, character.id, name="Idle")
    return project, character, animation


def _manifest(project: Project, character_id: str, animation_id: str) -> dict:
    path = import_service.manifest_path(project, character_id, animation_id)
    return json.loads(path.read_text(encoding="utf-8"))


def test_stage_import_files_copies_without_touching_originals(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, _character, _animation = _library(manager)
    source_a = _solid_png(tmp_path / "hero.png", (255, 0, 0, 255), (8, 6))
    source_b = _solid_png(tmp_path / "walk.png", (0, 255, 0, 255), (6, 6))
    bytes_a = source_a.read_bytes()
    bytes_b = source_b.read_bytes()

    staged = import_service.stage_import_files(project, [source_a, source_b])

    assert len(staged.sources) == 2
    assert staged.directory.is_dir()
    assert staged.sources[0].relative_path.startswith("sources/imports/")
    assert staged.sources[0].staged_path.read_bytes() == bytes_a
    assert staged.sources[1].staged_path.read_bytes() == bytes_b
    assert staged.sources[0].info.width == 8
    assert staged.sources[0].info.height == 6
    assert source_a.read_bytes() == bytes_a
    assert source_b.read_bytes() == bytes_b

    import_service.discard_staged_import(project, staged)
    assert not staged.directory.exists()
    assert source_a.is_file() and source_b.is_file()


def test_stage_import_files_rejects_invalid_input_without_leftovers(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, _character, _animation = _library(manager)
    good = _solid_png(tmp_path / "good.png", (255, 0, 0, 255))
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image")

    with pytest.raises(ProjectValidationError, match="Could not read image"):
        import_service.stage_import_files(project, [good, corrupt])

    imports_dir = project.directory / "sources" / "imports"
    assert not imports_dir.exists() or list(imports_dir.iterdir()) == []
    with pytest.raises(ProjectValidationError, match="at least one"):
        import_service.stage_import_files(project, [])


def test_build_individual_and_sheet_plans(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, _character, _animation = _library(manager)
    first = _solid_png(tmp_path / "frame_2.png", (255, 0, 0, 255), (4, 4))
    second = _solid_png(tmp_path / "frame_10.png", (0, 0, 255, 128), (5, 3))
    staged = import_service.stage_import_files(project, [first, second])

    plan = import_service.build_individual_plan(staged)
    assert plan.source_mode == "individual_frames"
    assert [frame.source_file for frame in plan.frames] == [
        source.relative_path for source in staged.sources
    ]
    assert [(frame.width, frame.height) for frame in plan.frames] == [(4, 4), (5, 3)]
    assert plan.frames[1].image.getpixel((0, 0)) == (0, 0, 255, 128)

    sheet_path = tmp_path / "sheet.png"
    sheet = Image.new("RGBA", (32, 16), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([2, 2, 7, 7], fill=(255, 0, 0, 255))
    draw.rectangle([18, 3, 23, 8], fill=(0, 255, 0, 255))
    sheet.save(sheet_path)
    sheet_staged = import_service.stage_import_files(project, [sheet_path])
    regions = [FrameRegion(0, 0, 16, 16), FrameRegion(16, 0, 16, 16)]

    sheet_plan = import_service.build_sheet_plan(
        sheet_staged, regions, trim_transparent=True
    )
    assert sheet_plan.source_mode == "sprite_sheet"
    assert sheet_plan.source_files == [sheet_staged.sources[0].relative_path]
    assert [(frame.width, frame.height) for frame in sheet_plan.frames] == [(6, 6), (6, 6)]
    assert all(frame.trimmed for frame in sheet_plan.frames)
    assert sheet_plan.frames[0].image.getpixel((0, 0)) == (255, 0, 0, 255)
    assert sheet_plan.frames[1].image.getpixel((0, 0)) == (0, 255, 0, 255)


def test_accept_extraction_writes_files_manifest_and_persists(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, animation = _library(manager)
    first = _solid_png(tmp_path / "a.png", (255, 0, 0, 255), (4, 4))
    second = _solid_png(tmp_path / "b.png", (0, 0, 255, 255), (4, 4))
    staged = import_service.stage_import_files(project, [first, second])
    plan = import_service.build_individual_plan(staged)
    progress: list[float] = []

    ids = import_service.accept_extraction(
        manager,
        project,
        character.id,
        animation.id,
        plan,
        progress=progress.append,
    )

    assert len(ids) == 2 and len(set(ids)) == 2
    assert animation.frames == ids
    assert progress[-1] == pytest.approx(1.0)
    assert all(0.0 <= value <= 1.0 for value in progress)

    extracted = import_service.extracted_dir(project, character.id, animation.id)
    assert (extracted / "frame_0000.png").is_file()
    assert (extracted / "frame_0001.png").is_file()
    with Image.open(extracted / "frame_0000.png") as saved:
        assert saved.convert("RGBA").tobytes() == plan.frames[0].image.tobytes()
    with Image.open(extracted / "frame_0001.png") as saved:
        assert saved.convert("RGBA").tobytes() == plan.frames[1].image.tobytes()

    manifest = _manifest(project, character.id, animation.id)
    assert manifest["schema_version"] == 1
    assert manifest["character_id"] == character.id
    assert manifest["animation_id"] == animation.id
    assert [entry["id"] for entry in manifest["frames"]] == ids
    assert [entry["file"] for entry in manifest["frames"]] == [
        "frame_0000.png",
        "frame_0001.png",
    ]
    assert [entry["source_file"] for entry in manifest["frames"]] == [
        source.relative_path for source in staged.sources
    ]
    # Staged originals stay as provenance for accepted frames.
    assert all(source.staged_path.is_file() for source in staged.sources)

    reopened = manager.open_project(project.directory)
    reopened_anim = reopened.characters[0].animations[0]
    assert reopened_anim.frames == ids


def test_accept_extraction_appends_frames_across_imports(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, animation = _library(manager)
    first = _solid_png(tmp_path / "a.png", (255, 0, 0, 255))
    staged_first = import_service.stage_import_files(project, [first])
    plan_first = import_service.build_individual_plan(staged_first)
    ids_first = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan_first
    )

    second = _solid_png(tmp_path / "b.png", (0, 255, 0, 255))
    staged_second = import_service.stage_import_files(project, [second])
    plan_second = import_service.build_individual_plan(staged_second)
    ids_second = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan_second
    )

    assert animation.frames == [*ids_first, *ids_second]
    extracted = import_service.extracted_dir(project, character.id, animation.id)
    assert sorted(path.name for path in extracted.glob("*.png")) == [
        "frame_0000.png",
        "frame_0001.png",
    ]
    manifest = _manifest(project, character.id, animation.id)
    assert [entry["id"] for entry in manifest["frames"]] == [*ids_first, *ids_second]
    assert [entry["index"] for entry in manifest["frames"]] == [0, 1]
    assert [entry["source_file"] for entry in manifest["frames"]] == [
        staged_first.sources[0].relative_path,
        staged_second.sources[0].relative_path,
    ]


def test_accept_extraction_rolls_back_when_project_save_fails(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, character, animation = _library(manager)
    first = _solid_png(tmp_path / "a.png", (255, 0, 0, 255))
    staged = import_service.stage_import_files(project, [first])
    plan = import_service.build_individual_plan(staged)
    first_ids = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan
    )

    extracted = import_service.extracted_dir(project, character.id, animation.id)
    manifest_path = import_service.manifest_path(project, character.id, animation.id)
    manifest_before = manifest_path.read_bytes()
    files_before = sorted(path.name for path in extracted.glob("*.png"))

    second = _solid_png(tmp_path / "b.png", (0, 255, 0, 255))
    staged_second = import_service.stage_import_files(project, [second])
    plan_second = import_service.build_individual_plan(staged_second)

    def failing_save(_project: Project) -> None:
        raise ProjectStorageError("disk is read-only")

    monkeypatch.setattr(manager, "save_project", failing_save)
    with pytest.raises(ProjectStorageError, match="read-only"):
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan_second
        )

    assert animation.frames == first_ids
    assert sorted(path.name for path in extracted.glob("*.png")) == files_before
    assert manifest_path.read_bytes() == manifest_before


def test_accept_extraction_rolls_back_first_import_on_save_failure(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, character, animation = _library(manager)
    staged = import_service.stage_import_files(
        project, [_solid_png(tmp_path / "a.png", (255, 0, 0, 255))]
    )
    plan = import_service.build_individual_plan(staged)

    def failing_save(_project: Project) -> None:
        raise ProjectStorageError("disk is read-only")

    monkeypatch.setattr(manager, "save_project", failing_save)
    with pytest.raises(ProjectStorageError):
        import_service.accept_extraction(
            manager, project, character.id, animation.id, plan
        )

    assert animation.frames == []
    extracted = import_service.extracted_dir(project, character.id, animation.id)
    assert not extracted.exists()


def test_accept_extraction_cancellation_cleans_up(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, animation = _library(manager)
    paths = [
        _solid_png(tmp_path / f"f{i}.png", (i * 40, 10, 10, 255))
        for i in range(3)
    ]
    staged = import_service.stage_import_files(project, paths)
    plan = import_service.build_individual_plan(staged)
    cancel = threading.Event()

    def cancel_after_first(value: float) -> None:
        if value >= 0.3:
            cancel.set()

    with pytest.raises(ProcessingCancelled):
        import_service.accept_extraction(
            manager,
            project,
            character.id,
            animation.id,
            plan,
            progress=cancel_after_first,
            cancel_event=cancel,
        )

    assert animation.frames == []
    extracted = import_service.extracted_dir(project, character.id, animation.id)
    assert not extracted.exists()
    assert import_service.manifest_path(project, character.id, animation.id).exists() is False


def test_sheet_detection_to_accept_end_to_end(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, animation = _library(manager)
    sheet_path = tmp_path / "sheet.png"
    sheet = Image.new("RGBA", (64, 32), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([4, 4, 27, 27], fill=(200, 40, 40, 255))
    draw.rectangle([36, 4, 59, 27], fill=(40, 120, 200, 255))
    sheet.save(sheet_path)

    staged = import_service.stage_import_files(project, [sheet_path])
    sheet_image = Image.open(staged.sources[0].staged_path).convert("RGBA")
    spec = detect_grid(sheet_image)
    assert (spec.columns, spec.rows) == (2, 1)
    regions = spec.regions(sheet_image.width, sheet_image.height)
    assert len(regions) == 2

    plan = import_service.build_sheet_plan(staged, regions, trim_transparent=True)
    ids = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan
    )
    assert len(ids) == 2
    extracted = import_service.extracted_dir(project, character.id, animation.id)
    with Image.open(extracted / "frame_0000.png") as first_frame:
        assert first_frame.size == (24, 24)
        assert first_frame.convert("RGBA").getpixel((0, 0)) == (200, 40, 40, 255)
    with Image.open(extracted / "frame_0001.png") as second_frame:
        assert second_frame.size == (24, 24)
        assert second_frame.convert("RGBA").getpixel((0, 0)) == (40, 120, 200, 255)


def test_duplicate_animation_copies_frames_and_manifest(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, animation = _library(manager)
    first = _solid_png(tmp_path / "a.png", (255, 0, 0, 255), (4, 4))
    second = _solid_png(tmp_path / "b.png", (0, 255, 0, 255), (4, 4))
    staged = import_service.stage_import_files(project, [first, second])
    plan = import_service.build_individual_plan(staged)
    ids = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan
    )

    duplicate = character_service.duplicate_animation(
        project, character.id, animation.id
    )

    assert duplicate.name == "Idle Copy"
    assert len(duplicate.frames) == len(ids) == 2
    assert set(duplicate.frames).isdisjoint(ids)
    assert project.characters[0].animations[0].frames == ids

    duplicate_dir = import_service.extracted_dir(project, character.id, duplicate.id)
    source_dir = import_service.extracted_dir(project, character.id, animation.id)
    for old_id, new_id, filename in zip(ids, duplicate.frames, ("frame_0000.png", "frame_0001.png")):
        assert (duplicate_dir / filename).read_bytes() == (source_dir / filename).read_bytes()
        assert new_id != old_id

    duplicate_manifest = _manifest(project, character.id, duplicate.id)
    assert duplicate_manifest["animation_id"] == duplicate.id
    assert [entry["id"] for entry in duplicate_manifest["frames"]] == duplicate.frames

    manager.save_project(project)
    reopened = manager.open_project(project.directory)
    assert reopened.characters[0].animations[1].frames == duplicate.frames


def test_accept_extraction_requires_existing_animation(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project, character, _animation = _library(manager)
    staged = import_service.stage_import_files(
        project, [_solid_png(tmp_path / "a.png", (255, 0, 0, 255))]
    )
    plan: ExtractionPlan = import_service.build_individual_plan(staged)
    with pytest.raises(ProjectValidationError, match="Animation not found"):
        import_service.accept_extraction(
            manager, project, character.id, "missing-animation", plan
        )
