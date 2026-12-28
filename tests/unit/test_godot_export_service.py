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
)
from animation_factory.core.models import (
    ExportFormat,
    GodotExportMethod,
    ProcessingJob,
    Project,
    SpriteSheetConfig,
    SpriteSheetLayout,
)
from animation_factory.core.project_manager import ProjectManager
from animation_factory.processing.errors import ExportError, ProcessingCancelled
from animation_factory.processing.godot_validation import (
    ExportValidationResult,
    GodotHeadlessResult,
    StructuralValidationResult,
    ValidationIssue,
    validate_export,
    validate_export_directory,
)
from animation_factory.features.godot_export.exporter import (
    ExportTarget,
    export_godot,
    planned_export_paths,
)


def _source(path: Path, color: tuple[int, int, int, int]) -> Path:
    image = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle([3, 4, 12, 13], fill=color)
    image.save(path)
    return path


def _add_frames(
    manager: ProjectManager,
    project: Project,
    tmp_path: Path,
    char_id: str,
    anim_id: str,
    colors: list[tuple[int, int, int, int]],
) -> None:
    paths = [
        _source(tmp_path / f"{char_id[:4]}-{anim_id[:4]}-{index}.png", color)
        for index, color in enumerate(colors)
    ]
    staged = import_service.stage_import_files(project, paths)
    try:
        plan = import_service.build_individual_plan(staged)
        import_service.accept_extraction(manager, project, char_id, anim_id, plan)
    finally:
        import_service.discard_staged_import(project, staged)


@pytest.fixture
def export_project(
    manager: ProjectManager, tmp_path: Path
) -> tuple[Project, dict[str, str], dict[str, str]]:
    project = manager.create_project(
        "Export Lab", parent_dir=tmp_path / "projects", frame_width=16, frame_height=16
    )
    hero = character_service.add_character(project, name="Desert Hero")
    walk = character_service.add_animation(project, hero.id, name="Walk", fps=8, loop=True)
    attack = character_service.add_animation(project, hero.id, name="Attack!", fps=12, loop=False)
    mage = character_service.add_character(project, name="Mage")
    cast = character_service.add_animation(project, mage.id, name="Cast", fps=6, loop=True)
    _add_frames(
        manager,
        project,
        tmp_path,
        hero.id,
        walk.id,
        [(220, 40, 40, 255), (40, 220, 40, 255)],
    )
    _add_frames(manager, project, tmp_path, hero.id, attack.id, [(40, 40, 220, 255)])
    _add_frames(manager, project, tmp_path, mage.id, cast.id, [(220, 220, 40, 255)])

    hero = character_service.get_character(project, hero.id)
    walk = character_service.get_animation(hero, walk.id)
    walk.sheet_config = SpriteSheetConfig(
        layout=SpriteSheetLayout.GRID,
        max_columns=2,
        spacing_x=1,
        margin_left=1,
        power_of_two=True,
    )
    attack = character_service.get_animation(hero, attack.id)
    attack.sheet_config = SpriteSheetConfig(layout=SpriteSheetLayout.HORIZONTAL)
    manager.save_project(project)
    characters = {"hero": hero.id, "mage": mage.id}
    animations = {"walk": walk.id, "attack": attack.id, "cast": cast.id}
    return project, characters, animations


def _all_targets(characters: dict[str, str], animations: dict[str, str]) -> list[ExportTarget]:
    return [
        ExportTarget(characters["hero"], animations["walk"]),
        ExportTarget(characters["hero"], animations["attack"]),
        ExportTarget(characters["mage"], animations["cast"]),
    ]


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_export_individual_frames_layout_resources_and_metadata(
    manager: ProjectManager, export_project, tmp_path: Path
) -> None:
    project, characters, animations = export_project
    targets = _all_targets(characters, animations)
    result = export_godot(
        project, targets, GodotExportMethod.INDIVIDUAL_FRAMES, validate_with_godot=False
    )
    root = project.directory / "exports" / "godot"
    assert result.target_dir == root
    assert result.animation_count == 3 and result.frame_count == 4
    assert result.validation.ok and result.validation.structural.ok

    expected_files = {
        "README.md",
        "metadata.json",
        "tools/setup_animations.gd",
        "characters/desert-hero/desert-hero_sprite_frames.tres",
        "characters/desert-hero/animations/walk/frame_0000.png",
        "characters/desert-hero/animations/walk/frame_0001.png",
        "characters/desert-hero/animations/attack/frame_0000.png",
        "characters/mage/mage_sprite_frames.tres",
        "characters/mage/animations/cast/frame_0000.png",
    }
    actual_files = {
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    }
    assert expected_files <= actual_files
    assert not any("spritesheets" in path for path in actual_files)
    assert set(result.files) == actual_files

    metadata = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["schema_version"] == 1
    assert metadata["method"] == "individual_frames"
    assert metadata["project"] == {"id": project.id, "name": "Export Lab"}
    assert [c["character_slug"] for c in metadata["characters"]] == ["desert-hero", "mage"]
    hero_meta = metadata["characters"][0]
    assert hero_meta["sprite_frames"] == "characters/desert-hero/desert-hero_sprite_frames.tres"
    walk_meta = hero_meta["animations"][0]
    assert walk_meta["animation_name"] == "Walk"
    assert walk_meta["fps"] == 8 and walk_meta["loop"] is True
    assert walk_meta["frame_width"] == 16 and walk_meta["frame_height"] == 16
    assert walk_meta["frame_count"] == 2
    assert walk_meta["methods"] == ["individual_frames"]
    assert walk_meta["sprite_sheet"] is None and walk_meta["sprite_metadata"] is None
    assert walk_meta["individual_frames"] == [
        "characters/desert-hero/animations/walk/frame_0000.png",
        "characters/desert-hero/animations/walk/frame_0001.png",
    ]
    assert walk_meta["frames"][0]["frame_id"] == metadata["characters"][0]["animations"][0]["frames"][0]["frame_id"]
    assert walk_meta["frames"][0]["w"] == 16 and walk_meta["frames"][1]["w"] == 16
    assert {"mode", "x", "y", "pixel_x", "pixel_y"} <= set(walk_meta["pivot"])
    attack_meta = hero_meta["animations"][1]
    assert attack_meta["loop"] is False and attack_meta["fps"] == 12

    # Frame PNGs match exported dimensions and preserve pixel data.
    with Image.open(root / walk_meta["individual_frames"][0]) as frame_png:
        assert frame_png.size == (16, 16)
        assert frame_png.mode == "RGBA"
        assert frame_png.getchannel("A").getbbox() is not None

    # .tres content: real Godot 4 structure with ext resources, names, speeds, loops.
    tres = (root / hero_meta["sprite_frames"]).read_text(encoding="utf-8")
    # Walk 2 frames + Attack 1 frame => 3 ext resources + 1 resource step = 4.
    assert tres.startswith('[gd_resource type="SpriteFrames" load_steps=4 format=3]')
    assert 'type="Texture2D"' in tres
    assert 'path="res://characters/desert-hero/animations/walk/frame_0000.png"' in tres
    assert '"name": &"Walk"' in tres and '"name": &"Attack!"' in tres
    assert '"speed": 8.0' in tres and '"speed": 12.0' in tres
    assert '"loop": true' in tres and '"loop": false' in tres
    assert "AtlasTexture" not in tres

    script = (root / "tools" / "setup_animations.gd").read_text(encoding="utf-8")
    assert script.startswith("@tool\nextends EditorScript")
    assert "AnimatedSprite2D" in script
    assert "res://characters/desert-hero/desert-hero_sprite_frames.tres" in script
    assert "res://characters/mage/mage_sprite_frames.tres" in script
    assert "EditorInterface.save_scene()" in script
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "individual PNG frames" in readme
    assert "Godot 4" in readme and "setup_animations.gd" in readme

    # Export history and project default method update.
    record = project.export_history[-1]
    assert record == result.record
    assert record.format is ExportFormat.PNG_FRAMES
    assert record.destination == "exports/godot"
    assert record.character_names == ["Desert Hero", "Mage"]
    assert record.animation_count == 3 and record.frame_count == 4
    assert project.godot_export_method is GodotExportMethod.INDIVIDUAL_FRAMES


def test_export_sprite_sheets_generates_atlas_resources_and_sheet_metadata(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    result = export_godot(
        project, _all_targets(characters, animations), GodotExportMethod.SPRITE_SHEETS
    )
    root = result.target_dir
    assert result.validation.ok
    assert not any(path.name.startswith("frame_") for path in root.rglob("*.png"))

    # Sheet PNGs and per-sheet JSON metadata exist for every animation.
    for slug, anim_slug in (("desert-hero", "walk"), ("desert-hero", "attack"), ("mage", "cast")):
        png = root / "characters" / slug / "spritesheets" / f"{anim_slug}.png"
        meta = root / "characters" / slug / "spritesheets" / f"{anim_slug}.json"
        assert png.is_file() and meta.is_file()
        sheet_meta = json.loads(meta.read_text(encoding="utf-8"))
        assert sheet_meta["sheet_file"] == f"characters/{slug}/spritesheets/{anim_slug}.png"
        assert sheet_meta["metadata_file"] == f"characters/{slug}/spritesheets/{anim_slug}.json"
        assert len(sheet_meta["frames"]) == sheet_meta["frame_count"]
        assert all({"x", "y", "w", "h"} <= set(frame) for frame in sheet_meta["frames"])
        with Image.open(png) as image:
            assert image.size == (sheet_meta["sheet_width"], sheet_meta["sheet_height"])

    metadata = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    hero_meta = metadata["characters"][0]
    walk_meta = hero_meta["animations"][0]
    assert walk_meta["methods"] == ["sprite_sheets"]
    assert walk_meta["individual_frames"] == []
    assert walk_meta["sprite_sheet"] == "characters/desert-hero/spritesheets/walk.png"
    assert walk_meta["sprite_metadata"] == "characters/desert-hero/spritesheets/walk.json"
    assert walk_meta["layout"]["type"] == "grid"
    assert walk_meta["layout"]["max_columns"] == 2
    assert walk_meta["layout"]["power_of_two_applied"] is True
    assert len(walk_meta["frames"]) == 2
    assert all(
        frame["x"] + frame["w"] <= walk_meta["sheet_width"]
        and frame["y"] + frame["h"] <= walk_meta["sheet_height"]
        for frame in walk_meta["frames"]
    )

    tres = (root / hero_meta["sprite_frames"]).read_text(encoding="utf-8")
    # 2 sheet textures as ExtResource, 3 frames (2 atlas + 1 atlas) as subresources, +1 resource = 6.
    assert tres.startswith('[gd_resource type="SpriteFrames" load_steps=6 format=3]')
    assert 'path="res://characters/desert-hero/spritesheets/walk.png"' in tres
    assert 'type="AtlasTexture"' in tres
    assert tres.count('[sub_resource type="AtlasTexture"') == 3
    assert 'atlas = ExtResource(' in tres
    assert "region = Rect2(" in tres
    walk_frames = walk_meta["frames"]
    assert f'region = Rect2({walk_frames[0]["x"]}, {walk_frames[0]["y"]}, 16, 16)' in tres
    assert '"speed": 8.0' in tres and '"loop": false' in tres

    records = project.export_history
    assert len(records) == 1
    assert records[-1].format is ExportFormat.SPRITE_SHEETS
    assert set(result.files) == {
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    }


def test_export_both_methods_writes_frames_sheets_and_uses_spritesheet_in_tres(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    result = export_godot(
        project, _all_targets(characters, animations), GodotExportMethod.BOTH
    )
    root = result.target_dir
    planned = planned_export_paths(
        project, _all_targets(characters, animations), GodotExportMethod.BOTH
    )
    assert set(planned) == set(result.files)
    assert (root / "characters/desert-hero/animations/walk/frame_0000.png").is_file()
    assert (root / "characters/desert-hero/animations/walk/frame_0001.png").is_file()
    assert (root / "characters/desert-hero/spritesheets/walk.png").is_file()
    assert (root / "characters/desert-hero/spritesheets/walk.json").is_file()
    metadata = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    walk_meta = metadata["characters"][0]["animations"][0]
    assert walk_meta["methods"] == ["individual_frames", "sprite_sheets"]
    assert len(walk_meta["individual_frames"]) == 2
    assert walk_meta["sprite_sheet"] is not None
    tres = (root / "characters/desert-hero/desert-hero_sprite_frames.tres").read_text(encoding="utf-8")
    assert "AtlasTexture" in tres
    assert 'path="res://characters/desert-hero/spritesheets/walk.png"' in tres
    assert "animations/walk/frame_0000.png" not in tres
    assert result.validation.structural.ok


def test_export_rejects_empty_selection_and_animations_without_frames(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    with pytest.raises(ExportError):
        export_godot(project, [], GodotExportMethod.BOTH)
    empty = character_service.add_animation(
        project, characters["hero"], name="Empty"
    )
    with pytest.raises(ExportError):
        export_godot(
            project,
            [ExportTarget(characters["hero"], empty.id)],
            GodotExportMethod.SPRITE_SHEETS,
        )
    assert not (project.directory / "exports" / "godot").exists()
    assert not project.export_history


def test_atomic_failure_cleanup_preserves_previous_export_and_history(
    manager: ProjectManager, export_project, monkeypatch, tmp_path: Path
) -> None:
    project, characters, animations = export_project
    targets = _all_targets(characters, animations)
    first = export_godot(project, targets, GodotExportMethod.BOTH)
    before = _tree_hashes(first.target_dir)
    history_before = len(project.export_history)
    exports_dir = project.directory / "exports"

    # Failure while writing staging files leaves the previous export byte-identical.
    original_write = godot_export_service._write_bytes
    writes = {"count": 0}

    def failing_write(path: Path, data: bytes) -> None:
        writes["count"] += 1
        if writes["count"] == 2:
            raise OSError("disk full (simulated)")
        original_write(path, data)

    monkeypatch.setattr(godot_export_service, "_write_bytes", failing_write)
    with pytest.raises(OSError, match="disk full"):
        export_godot(project, targets, GodotExportMethod.INDIVIDUAL_FRAMES)
    monkeypatch.setattr(godot_export_service, "_write_bytes", original_write)
    assert _tree_hashes(first.target_dir) == before
    assert len(project.export_history) == history_before
    assert sorted(p.name for p in exports_dir.iterdir()) == ["godot"]

    # Failure during validation also cleans up and preserves the old export.
    bad_validation = ExportValidationResult(
        structural=StructuralValidationResult(
            (ValidationIssue("error", "broken", "metadata.json", "simulated validation failure"),),
            (),
            0,
        ),
        godot=GodotHeadlessResult("skipped", "not requested"),
    )
    monkeypatch.setattr(godot_export_service, "validate_export", lambda *a, **k: bad_validation)
    with pytest.raises(ExportError, match="Export validation failed"):
        export_godot(project, targets, GodotExportMethod.SPRITE_SHEETS)
    assert _tree_hashes(first.target_dir) == before
    assert len(project.export_history) == history_before
    assert sorted(p.name for p in exports_dir.iterdir()) == ["godot"]


def test_reexport_is_idempotent_and_removes_stale_outputs(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    targets = [ExportTarget(characters["hero"], animations["walk"])]
    first = export_godot(project, targets, GodotExportMethod.BOTH)
    first_hashes = {
        key: value
        for key, value in _tree_hashes(first.target_dir).items()
        if key != "metadata.json"
    }
    stale = first.target_dir / "characters" / "desert-hero" / "stale.txt"
    stale.write_text("stale", encoding="utf-8")
    second = export_godot(project, targets, GodotExportMethod.BOTH)
    second_hashes = {
        key: value
        for key, value in _tree_hashes(second.target_dir).items()
        if key != "metadata.json"
    }
    assert not stale.exists()
    assert first_hashes == second_hashes
    assert set(second.files) == {
        path.relative_to(second.target_dir).as_posix()
        for path in second.target_dir.rglob("*")
        if path.is_file()
    }
    assert len(project.export_history) == 2
    assert all(record.destination == "exports/godot" for record in project.export_history)
    # Survives save/reopen with export history.
    manager.save_project(project)
    reopened = manager.open_project(project.directory)
    assert len(reopened.export_history) == 2
    assert reopened.godot_export_method is GodotExportMethod.BOTH


def test_cancel_during_export_cleans_staging(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    cancel = threading.Event()
    exports_dir = project.directory / "exports"

    def progress(value: float) -> None:
        if value >= 0.1:
            cancel.set()

    with pytest.raises(ProcessingCancelled):
        export_godot(
            project,
            _all_targets(characters, animations),
            GodotExportMethod.SPRITE_SHEETS,
            progress=progress,
            cancel_event=cancel,
        )
    assert not (exports_dir / "godot").exists()
    assert not project.export_history
    assert list(exports_dir.iterdir()) == []


def test_structural_validation_detects_resource_and_texture_errors(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    result = export_godot(
        project,
        _all_targets(characters, animations),
        GodotExportMethod.SPRITE_SHEETS,
    )
    root = result.target_dir
    assert validate_export_directory(root).ok
    tres_path = root / "characters" / "desert-hero" / "desert-hero_sprite_frames.tres"
    original_tres = tres_path.read_text(encoding="utf-8")
    tres_path.write_text(
        original_tres.replace("load_steps=6", "load_steps=99"), encoding="utf-8"
    )
    sheet = root / "characters" / "desert-hero" / "spritesheets" / "walk.png"
    sheet.unlink()
    report = validate_export_directory(root)
    assert not report.ok
    codes = {issue.code for issue in report.errors}
    assert "load_steps_mismatch" in codes
    assert "missing_texture" in codes


def test_export_progress_is_monotonic_and_finishes_at_one(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    values: list[float] = []
    export_godot(
        project,
        _all_targets(characters, animations),
        GodotExportMethod.BOTH,
        progress=values.append,
    )
    assert values
    assert values == sorted(values)
    assert values[-1] == 1.0
    assert all(0.0 <= value <= 1.0 for value in values)


def test_validation_detects_bad_atlas_rects_sheet_metadata_and_script_syntax(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    result = export_godot(
        project,
        _all_targets(characters, animations),
        GodotExportMethod.SPRITE_SHEETS,
    )
    root = result.target_dir
    tres_path = root / "characters" / "desert-hero" / "desert-hero_sprite_frames.tres"
    original_tres = tres_path.read_text(encoding="utf-8")
    assert "region = Rect2(1, 0, 16, 16)" in original_tres
    tres_path.write_text(
        original_tres.replace(
            "region = Rect2(1, 0, 16, 16)", "region = Rect2(8, 0, 16, 16)", 1
        ),
        encoding="utf-8",
    )
    # Walk sheet metadata: corrupt the second frame rectangle while keeping bounds valid.
    meta_path = root / "characters" / "desert-hero" / "spritesheets" / "walk.json"
    sheet_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    sheet_meta["frames"][1]["x"] = 0
    meta_path.write_text(json.dumps(sheet_meta), encoding="utf-8")
    # Script delimiter damaged while required markers remain.
    script_path = root / "tools" / "setup_animations.gd"
    script_path.write_text(script_path.read_text(encoding="utf-8") + "\n{", encoding="utf-8")
    report = validate_export_directory(root)
    codes = {issue.code for issue in report.errors}
    assert "atlas_regions" in codes
    assert "sheet_metadata_rects" in codes
    assert "editor_script_syntax" in codes
    assert not report.ok


def test_headless_validation_reports_skipped_when_godot_missing(tmp_path: Path) -> None:
    from animation_factory.processing.godot_validation import run_godot_headless_validation

    missing = run_godot_headless_validation(
        tmp_path, godot_binary="animation-factory-no-such-godot-binary"
    )
    assert missing.status == "skipped"
    assert "not found" in missing.message


@pytest.mark.skipif(
    shutil.which("godot") is None,
    reason="Godot 4 binary not found on PATH; real engine validation skipped",
)
def test_real_godot_headless_loads_generated_resources(
    manager: ProjectManager, export_project
) -> None:
    project, characters, animations = export_project
    result = export_godot(
        project,
        _all_targets(characters, animations),
        GodotExportMethod.BOTH,
        validate_with_godot=True,
        timeout=60,
    )
    assert result.validation.structural.ok
    assert result.validation.godot.status == "passed"
    assert result.validation.ok
    assert "VALIDATION_ERRORS=0" in result.validation.godot.output
