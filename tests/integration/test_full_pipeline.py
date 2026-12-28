"""End-to-end headless pipeline tests (M7-1).

These tests exercise the real services without Flet or network access:
sheet import -> frame extraction -> background/normalization/alignment ->
quality review + approval -> sprite sheet generation -> Godot export ->
reopen and verify every artifact. A second test covers cancellation and
recovery mid-pipeline.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from animation_factory.core import (
    character_service,
    godot_export_service,
    import_service,
    processing_service,
    quality_service,
    sprite_service,
)
from animation_factory.core.godot_export_service import ExportTarget
from animation_factory.core.models import (
    BackgroundRemovalConfig,
    BackgroundRemovalMode,
    FrameMeta,
    GodotExportMethod,
    JobStatus,
    PivotConfig,
    PivotMode,
    ProcessingJob,
    Project,
    SpriteSheetConfig,
    SpriteSheetLayout,
)
from animation_factory.core.project_manager import ProjectManager
from animation_factory.core.quality_service import QualityState
from animation_factory.processing.errors import (
    ExportError,
    ProcessingCancelled,
)
from animation_factory.processing.frame_detector import GridSpec, detect_grid

CELL = 60
COLUMNS = 3
ROWS = 2
MARGIN = 2
SPACING = 2
SHEET_W = MARGIN * 2 + COLUMNS * CELL + (COLUMNS - 1) * SPACING
SHEET_H = MARGIN * 2 + ROWS * CELL + (ROWS - 1) * SPACING


def _manual_regions():
    grid = GridSpec(
        columns=COLUMNS,
        rows=ROWS,
        cell_width=CELL,
        cell_height=CELL,
        spacing_x=SPACING,
        spacing_y=SPACING,
        margin_left=MARGIN,
        margin_top=MARGIN,
        margin_right=MARGIN,
        margin_bottom=MARGIN,
    )
    return grid.regions(SHEET_W, SHEET_H)


def _draw_fixture_cell(
    draw: ImageDraw.ImageDraw,
    left: int,
    top: int,
    index: int,
) -> None:
    palette = [
        (76, 141, 255, 255),
        (52, 211, 153, 255),
        (251, 191, 36, 255),
        (248, 113, 113, 255),
        (167, 139, 250, 255),
        (56, 189, 248, 255),
    ]
    fill = palette[index % len(palette)]
    # Same opaque 24x24 bounding box in every cell => stable scale/position.
    x0, y0 = left + 18, top + 22
    draw.rectangle([x0, y0, x0 + 23, y0 + 23], fill=fill, outline=(20, 24, 32, 255), width=2)
    # Vary interior marks so frames are distinct but same bbox/size.
    for step in range(index % 3 + 1):
        bx = x0 + 4 + step * 6
        draw.rectangle([bx, y0 + 4, bx + 3, y0 + 7], fill=(20, 24, 32, 255))
    draw.rectangle(
        [x0 + 7 + (index % 2), y0 + 12, x0 + 16, y0 + 19],
        fill=(250, 250, 250, 255),
    )


def _make_animation_sheet(path: Path) -> Path:
    image = Image.new("RGBA", (SHEET_W, SHEET_H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(image)
    index = 0
    for row in range(ROWS):
        for col in range(COLUMNS):
            left = MARGIN + col * (CELL + SPACING)
            top = MARGIN + row * (CELL + SPACING)
            _draw_fixture_cell(draw, left, top, index)
            index += 1
    image.save(path)
    return path


def _make_individual_frames(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index in range(2):
        image = Image.new("RGBA", (CELL, CELL), (255, 255, 255, 255))
        draw = ImageDraw.Draw(image)
        # Reuse the cell fixture with zero cell origin (same relative geometry).
        _draw_fixture_cell(draw, 0, 0, index + 3)
        path = folder / f"cast_{index + 1}.png"
        image.save(path)
        paths.append(path)
    return paths


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_monotonic(values: list[float]) -> None:
    assert values
    assert all(0.0 <= value <= 1.0 for value in values)
    assert values == sorted(values)


def test_full_pipeline_from_sheet_to_godot_export_and_reopen(
    manager: ProjectManager, tmp_path: Path
) -> None:
    project = manager.create_project(
        "Release Gate",
        parent_dir=tmp_path / "projects",
        frame_width=48,
        frame_height=48,
        default_fps=10,
    )
    character = character_service.add_character(
        project,
        name="Desert Hero",
        description="Integration fixture",
        pivot=PivotConfig(mode=PivotMode.BOTTOM_CENTER),
    )
    walk = character_service.add_animation(
        project, character.id, name="Walk", fps=10, loop=True
    )
    cast = character_service.add_animation(
        project, character.id, name="Cast", fps=8, loop=False
    )

    # 1. Import a synthetic 3x2 sprite sheet, detect the grid, and manually
    #    apply the exact grid geometry before extraction.
    sheet_source = _make_animation_sheet(tmp_path / "hero_sheet.png")
    sheet_source_hash = _sha256(sheet_source)
    with Image.open(sheet_source) as loaded:
        detected = detect_grid(loaded)
    assert (detected.columns, detected.rows) == (COLUMNS, ROWS)
    assert detected.cell_width >= CELL and detected.cell_height >= CELL

    staged = import_service.stage_import_files(project, [sheet_source])
    plan = import_service.build_sheet_plan(
        staged, _manual_regions(), trim_transparent=False
    )
    assert plan.source_mode == "sprite_sheet"
    assert len(plan.frames) == 6
    assert all(frame.width == CELL and frame.height == CELL for frame in plan.frames)
    extraction_progress: list[float] = []
    walk_ids = import_service.accept_extraction(
        manager,
        project,
        character.id,
        walk.id,
        plan,
        progress=extraction_progress.append,
    )
    _assert_monotonic(extraction_progress)
    assert extraction_progress[-1] == 1.0
    assert len(walk_ids) == 6

    # 2. Import a second animation from individual images.
    cast_sources = _make_individual_frames(tmp_path / "cast_sources")
    staged_cast = import_service.stage_import_files(project, cast_sources)
    cast_plan = import_service.build_individual_plan(staged_cast)
    cast_ids = import_service.accept_extraction(
        manager, project, character.id, cast.id, cast_plan
    )
    assert len(cast_ids) == 2
    import_service.discard_staged_import(project, staged_cast)

    # Source artwork and extracted frames remain untouched provenance.
    assert _sha256(sheet_source) == sheet_source_hash
    assert all(source.staged_path.is_file() for source in staged.sources)
    extracted_walk = import_service.extracted_dir(project, character.id, walk.id)
    assert sorted(p.name for p in extracted_walk.glob("frame_*.png")) == [
        f"frame_{index:04d}.png" for index in range(6)
    ]
    manifest = json.loads(
        import_service.manifest_path(project, character.id, walk.id).read_text(
            encoding="utf-8"
        )
    )
    assert [entry["id"] for entry in manifest["frames"]] == walk_ids
    assert all(entry["source_mode"] == "sprite_sheet" for entry in manifest["frames"])

    # 3. Configure and run the complete processing pipeline for both animations.
    for animation_id in (walk.id, cast.id):
        character_service.update_animation_processing(
            project,
            character.id,
            animation_id,
            background=BackgroundRemovalConfig(
                mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=0
            ),
            normalization=character_service.default_processing_config(
                project, character
            ).normalization,
            alignment=character_service.default_processing_config(
                project, character
            ).alignment,
        )
    manager.save_project(project)
    for animation_id in (walk.id, cast.id):
        progress: list[float] = []
        processing_service.run_all_stages(
            project, character.id, animation_id, progress=progress.append
        )
        _assert_monotonic(progress)
        assert progress[-1] == 1.0
        statuses = processing_service.all_stage_statuses(
            project, character.id, animation_id
        )
        assert all(status.fresh for status in statuses)

    # Apply a manual frame correction (reorder) then restore to prove edits stick.
    walk_anim = character_service.get_animation(
        character_service.get_character(project, character.id), walk.id
    )
    walk_anim.frames = [*walk_anim.frames[1:], walk_anim.frames[0]]
    # Keep frame_meta in sync order via full validation roundtrip.
    walk_anim = character_service.update_animation(
        project, character.id, walk.id, fps=11
    )
    assert walk_anim.fps == 11
    assert walk_anim.frames[0] == walk_ids[1]
    processing_service.run_all_stages(project, character.id, walk.id)

    # Final frames should be transparent-background, aligned 48x48 canvases.
    preview = processing_service.load_final_frames(project, character.id, walk.id)
    assert len(preview.frames) == 6
    assert (preview.width, preview.height) == (48, 48)
    assert preview.used_stage_outputs is True
    assert preview.frames[0].image.getpixel((0, 0))[3] == 0
    assert preview.frames[0].image.getchannel("A").getbbox() is not None

    # 4. Quality checks, reports, and manual approval.
    for animation_id in (walk.id, cast.id):
        report = quality_service.analyze_animation(
            project, character.id, animation_id
        )
        assert report.error_count == 0
        quality_service.save_report(project, character.id, animation_id, report)
        quality_service.set_approval(
            project,
            character.id,
            animation_id,
            approved=True,
            note="Integration fixture reviewed",
        )
        assert (
            quality_service.animation_quality_state(
                project, character.id, animation_id
            )
            is QualityState.APPROVED
        )

    # 5. Generate per-animation sprite sheets and metadata.
    sheet_config = SpriteSheetConfig(
        layout=SpriteSheetLayout.GRID,
        max_columns=3,
        spacing_x=1,
        spacing_y=1,
        margin_left=1,
        margin_top=1,
        margin_right=1,
        margin_bottom=1,
        power_of_two=True,
    )
    saved_walk = sprite_service.generate_sprite_sheet(
        project, character.id, walk.id, config=sheet_config
    )
    saved_cast = sprite_service.generate_sprite_sheet(
        project, character.id, cast.id
    )
    for saved in (saved_walk, saved_cast):
        assert saved.png_path.is_file() and saved.metadata_path.is_file()
        metadata = json.loads(saved.metadata_path.read_text(encoding="utf-8"))
        assert metadata["character_id"] == character.id
        assert len(metadata["frames"]) == metadata["frame_count"]
        assert metadata["layout"]["type"] in ("grid", "horizontal")
        with Image.open(saved.png_path) as image:
            assert image.size == (metadata["sheet_width"], metadata["sheet_height"])
            for frame_entry in metadata["frames"]:
                assert frame_entry["x"] + frame_entry["w"] <= image.width
                assert frame_entry["y"] + frame_entry["h"] <= image.height
    assert saved_walk.build.layout.power_of_two_applied is True
    manager.save_project(project)

    # 6. Export both animations to Godot 4 (both methods) and validate.
    export_progress: list[float] = []
    result = godot_export_service.export_godot(
        project,
        [
            ExportTarget(character.id, walk.id),
            ExportTarget(character.id, cast.id),
        ],
        GodotExportMethod.BOTH,
        validate_with_godot=shutil.which("godot") is not None,
        progress=export_progress.append,
    )
    _assert_monotonic(export_progress)
    assert export_progress[-1] == 1.0
    assert result.validation.structural.ok
    if shutil.which("godot") is not None:
        assert result.validation.godot.status == "passed"
        assert "VALIDATION_ERRORS=0" in result.validation.godot.output
    else:
        assert result.validation.godot.status == "skipped"
    exports_root = result.target_dir
    assert exports_root == project.directory / "exports" / "godot"
    assert (exports_root / "metadata.json").is_file()
    assert (exports_root / "README.md").is_file()
    assert (exports_root / "tools" / "setup_animations.gd").is_file()
    export_metadata = json.loads(
        (exports_root / "metadata.json").read_text(encoding="utf-8")
    )
    assert export_metadata["method"] == "both"
    assert export_metadata["animation_count"] == 2
    assert export_metadata["frame_count"] == 8
    hero_export = export_metadata["characters"][0]
    assert hero_export["character_slug"] == "desert-hero"
    tres_path = exports_root / hero_export["sprite_frames"]
    tres_text = tres_path.read_text(encoding="utf-8")
    assert 'type="SpriteFrames"' in tres_text
    assert 'name": &"Walk"' in tres_text and 'name": &"Cast"' in tres_text
    assert "AtlasTexture" in tres_text
    assert "Res://" not in tres_text
    for character_meta in export_metadata["characters"]:
        for animation_meta in character_meta["animations"]:
            assert (exports_root / animation_meta["sprite_sheet"]).is_file()
            assert (exports_root / animation_meta["sprite_metadata"]).is_file()
            for frame_path in animation_meta["individual_frames"]:
                assert (exports_root / frame_path).is_file()
    assert len(project.export_history) == 1
    assert project.export_history[-1].destination == "exports/godot"
    manager.save_project(project)

    # 7. Reopen the project and verify every persisted artifact and metadata link.
    reopened = manager.open_project(project.directory)
    assert reopened.name == "Release Gate"
    assert len(reopened.characters) == 1 and len(reopened.characters[0].animations) == 2
    reopened_hero = reopened.characters[0]
    reopened_lookup = {anim.id: anim for anim in reopened_hero.animations}
    reopened_walk = reopened_lookup[walk.id]
    reopened_cast = reopened_lookup[cast.id]
    assert reopened_walk.frames == walk_anim.frames
    assert reopened_walk.fps == 11
    assert reopened_walk.sheet_config.layout is SpriteSheetLayout.GRID
    assert reopened_walk.quality_report is not None and reopened_walk.quality_report.approved
    assert reopened_cast.quality_report is not None and reopened_cast.quality_report.approved
    assert reopened_walk.processing.background.mode is BackgroundRemovalMode.COLOR
    assert reopened_lookup[walk.id].frame_meta and all(
        isinstance(meta, FrameMeta) and meta.extracted_path
        for meta in reopened_walk.frame_meta.values()
    )
    assert len(reopened.export_history) == 1
    assert reopened.export_history[0].format.value == "sprite_sheets"
    assert reopened.export_history[0].animation_count == 2
    assert reopened.export_history[0].frame_count == 8

    # Every file mentioned by export metadata and sheet metadata exists and parses.
    assert (
        json.loads((exports_root / "metadata.json").read_text(encoding="utf-8"))
        == export_metadata
    )
    for animation_meta in hero_export["animations"]:
        sheet_meta = json.loads(
            (exports_root / animation_meta["sprite_metadata"]).read_text(
                encoding="utf-8"
            )
        )
        assert len(sheet_meta["frames"]) == animation_meta["frame_count"]
        assert (exports_root / sheet_meta["sheet_file"]).is_file()
    for animation in reopened_hero.animations:
        assert animation.quality_report is not None
        assert animation.quality_report.fingerprint == quality_service.animation_fingerprint(
            reopened, reopened_hero.id, animation.id
        )
    assert _sha256(sheet_source) == sheet_source_hash


def test_cancel_and_failure_recovery_mid_pipeline(
    manager: ProjectManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = manager.create_project(
        "Recovery Lab",
        parent_dir=tmp_path / "projects",
        frame_width=48,
        frame_height=48,
    )
    character = character_service.add_character(project, name="Hero")
    animation = character_service.add_animation(project, character.id, name="Walk")
    sheet_source = _make_animation_sheet(tmp_path / "recovery_sheet.png")
    sheet_hash = _sha256(sheet_source)

    # Cancel extraction after the first frame is written: no partial manifest or
    # extracted output may remain, and retry must work cleanly.
    staged = import_service.stage_import_files(project, [sheet_source])
    plan = import_service.build_sheet_plan(
        staged, _manual_regions(), trim_transparent=False
    )
    cancel = threading.Event()
    seen: list[float] = []

    def cancel_extraction(value: float) -> None:
        seen.append(value)
        if value > 0:
            cancel.set()

    with pytest.raises(ProcessingCancelled):
        import_service.accept_extraction(
            manager,
            project,
            character.id,
            animation.id,
            plan,
            progress=cancel_extraction,
            cancel_event=cancel,
        )
    assert seen
    extracted = import_service.extracted_dir(project, character.id, animation.id)
    assert not import_service.manifest_path(project, character.id, animation.id).exists()
    assert not list(extracted.glob("frame_*.png"))
    animation = character_service.get_animation(
        character_service.get_character(project, character.id), animation.id
    )
    assert animation.frames == []
    assert _sha256(sheet_source) == sheet_hash

    # Retry extraction succeeds and persists metadata.
    frame_ids = import_service.accept_extraction(
        manager, project, character.id, animation.id, plan
    )
    assert len(frame_ids) == 6
    assert import_service.manifest_path(project, character.id, animation.id).is_file()

    character_service.update_animation_processing(
        project,
        character.id,
        animation.id,
        background=BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=0
        ),
        normalization=character_service.default_processing_config(
            project, character
        ).normalization,
        alignment=character_service.default_processing_config(project, character).alignment,
    )
    manager.save_project(project)
    processing_service.run_stage(
        project, character.id, animation.id, processing_service.STAGES[0]
    )
    background_dir = processing_service.stage_dir(
        project, character.id, animation.id, processing_service.STAGES[0]
    )
    previous_manifest = (background_dir / "manifest.json").read_bytes()
    previous_hashes = {
        child.name: _sha256(child)
        for child in sorted(background_dir.glob("frame_*.png"))
    }

    # Change settings, then cancel mid-run: previous stage outputs stay intact.
    character_service.update_animation_processing(
        project,
        character.id,
        animation.id,
        background=BackgroundRemovalConfig(
            mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=15
        ),
    )
    cancel_processing = threading.Event()

    def cancel_processing_progress(value: float) -> None:
        if value >= 0.2:
            cancel_processing.set()

    with pytest.raises(ProcessingCancelled):
        processing_service.run_all_stages(
            project,
            character.id,
            animation.id,
            progress=cancel_processing_progress,
            cancel_event=cancel_processing,
        )
    assert (background_dir / "manifest.json").read_bytes() == previous_manifest
    assert {
        child.name: _sha256(child)
        for child in sorted(background_dir.glob("frame_*.png"))
    } == previous_hashes
    assert not [
        child for child in background_dir.parent.iterdir() if child.name.startswith(".")
    ]

    # Retry completes all stages and persists a running job as interrupted on reopen.
    processing_service.run_all_stages(project, character.id, animation.id)
    statuses = processing_service.all_stage_statuses(
        project, character.id, animation.id
    )
    assert all(status.fresh for status in statuses)
    job = ProcessingJob(
        label="Simulated interrupted export",
        stage="godot_export_both",
        status=JobStatus.RUNNING,
        progress=0.4,
    )
    processing_service.register_job(project, job)
    manager.save_project(project)

    reopened = manager.open_project(project.directory)
    interrupted = next(
        item for item in reopened.processing_jobs if item.id == job.id
    )
    assert interrupted.status is JobStatus.INTERRUPTED
    assert "interrupted" in (interrupted.error or "").lower()
    reopened_anim = reopened.characters[0].animations[0]
    assert reopened_anim.frames == frame_ids

    # A clean reopen after recovery leaves the recovered jobs intact and usable.
    assert _sha256(sheet_source) == sheet_hash
    # Exporting with an invalid target fails cleanly without leaving temp folders.
    with pytest.raises(ExportError):
        godot_export_service.export_godot(
            reopened,
            [],
            GodotExportMethod.BOTH,
        )
    exports_dir = reopened.directory / "exports"
    assert not (exports_dir / "godot").exists()
    assert not [child for child in exports_dir.iterdir() if child.name.startswith(".")]
