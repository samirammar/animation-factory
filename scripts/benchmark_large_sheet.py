#!/usr/bin/env python3
"""Benchmark the large-sheet production pipeline.

Generates a synthetic multi-frame sprite sheet, imports it into a temporary
project, extracts every frame, runs background removal + normalization +
alignment, and builds a sprite sheet. Prints per-stage timings and peak RSS.

Example:
    uv run python scripts/benchmark_large_sheet.py
    uv run python scripts/benchmark_large_sheet.py --width 2048 --height 2048 \
        --columns 10 --rows 11 --canvas 128
"""

from __future__ import annotations

import argparse
import gc
import json
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw

# Allow running directly from a repo checkout without installation.
_SRC = Path(__file__).resolve().parents[1] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from animation_factory.core import (  # noqa: E402
    character_service,
    import_service,
    processing_service,
    sprite_service,
)
from animation_factory.core.config import SettingsStore  # noqa: E402
from animation_factory.core.models import (  # noqa: E402
    BackgroundRemovalConfig,
    BackgroundRemovalMode,
    SpriteSheetConfig,
    SpriteSheetLayout,
)
from animation_factory.core.project_manager import ProjectManager  # noqa: E402
from animation_factory.processing.frame_detector import FrameRegion  # noqa: E402


def _peak_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # Linux reports kilobytes; macOS reports bytes.
    divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
    return usage.ru_maxrss / divisor


def _make_fixture_sheet(
    path: Path,
    *,
    width: int,
    height: int,
    columns: int,
    rows: int,
) -> tuple[Image.Image, list[FrameRegion]]:
    if width < columns * 8 or height < rows * 8:
        raise ValueError("Sheet is too small for the requested grid.")
    cell_w = width // columns
    cell_h = height // rows
    sheet = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    palette = [
        (76, 141, 255, 255),
        (52, 211, 153, 255),
        (251, 191, 36, 255),
        (248, 113, 113, 255),
        (167, 139, 250, 255),
        (56, 189, 248, 255),
    ]
    regions: list[FrameRegion] = []
    index = 0
    for row in range(rows):
        for col in range(columns):
            left = col * cell_w
            top = row * cell_h
            regions.append(FrameRegion(left, top, cell_w, cell_h))
            # Opaque white cell background + one distinct opaque figure.
            inset_x = max(4, cell_w // 6)
            inset_top = max(4, cell_h // 5)
            inset_right = cell_w - max(4, cell_w // 6)
            inset_bottom = cell_h - max(4, cell_h // 10)
            color = palette[index % len(palette)]
            draw.rectangle(
                [left + inset_x, top + inset_top, left + inset_right, top + inset_bottom],
                fill=color,
                outline=(22, 28, 38, 255),
                width=max(1, min(cell_w, cell_h) // 90),
            )
            # Deterministic varied marks keep frames distinct for QC/hash checks.
            for mark in range(index % 4 + 1):
                mx = left + inset_x + 6 + mark * max(6, cell_w // 16)
                if mx + 4 < left + inset_right:
                    draw.rectangle(
                        [mx, top + inset_top + 6, mx + 4, top + inset_top + max(10, cell_h // 20)],
                        fill=(250, 250, 250, 255),
                    )
            index += 1
    sheet.save(path, format="PNG", compress_level=1)
    return sheet, regions


def run_benchmark(
    *,
    width: int = 4096,
    height: int = 4096,
    columns: int = 10,
    rows: int = 11,
    canvas: int = 128,
    keep: bool = False,
) -> dict[str, object]:
    work_root = Path(tempfile.mkdtemp(prefix="animation-factory-bench-"))
    timings: dict[str, float] = {}
    phases: list[dict[str, object]] = []
    progress_counts: dict[str, int] = {}

    def mark(name: str, start: float) -> None:
        elapsed = time.perf_counter() - start
        timings[name] = round(elapsed, 3)
        phases.append({"phase": name, "seconds": round(elapsed, 3), "peak_rss_mb": round(_peak_rss_mb(), 1)})

    try:
        sheet_path = work_root / "large_sheet.png"
        start = time.perf_counter()
        sheet_image, regions = _make_fixture_sheet(
            sheet_path, width=width, height=height, columns=columns, rows=rows
        )
        mark("generate_fixture_sheet", start)
        frame_count = len(regions)

        start = time.perf_counter()
        store = SettingsStore(data_dir=work_root / "app-config")
        store.settings.default_projects_root = work_root / "projects"
        manager = ProjectManager(store)
        project = manager.create_project(
            "Large Sheet Benchmark",
            parent_dir=work_root / "projects",
            frame_width=canvas,
            frame_height=canvas,
        )
        character = character_service.add_character(project, name="Benchmark Hero")
        animation = character_service.add_animation(
            project, character.id, name="Run", fps=12
        )
        mark("project_setup", start)

        start = time.perf_counter()
        staged = import_service.stage_import_files(project, [sheet_path])
        mark("stage_import_copy", start)

        start = time.perf_counter()
        plan = import_service.build_sheet_plan(staged, regions, trim_transparent=False)
        assert len(plan.frames) == frame_count
        mark("detect_plan_extraction", start)

        start = time.perf_counter()
        extract_progress: list[float] = []
        frame_ids = import_service.accept_extraction(
            manager,
            project,
            character.id,
            animation.id,
            plan,
            progress=extract_progress.append,
        )
        progress_counts["extraction"] = len(extract_progress)
        assert len(frame_ids) == frame_count
        mark("extraction_write_png", start)

        # Drop the source sheet and planned crops before processing so peak RSS
        # reflects the pipeline stage rather than retained benchmark fixtures.
        del sheet_image, plan, staged
        gc.collect()

        character_service.update_animation_processing(
            project,
            character.id,
            animation.id,
            background=BackgroundRemovalConfig(
                mode=BackgroundRemovalMode.COLOR, color="#FFFFFF", tolerance=0
            ),
        )
        manager.save_project(project)

        start = time.perf_counter()
        stage_progress: list[float] = []
        processing_service.run_all_stages(
            project,
            character.id,
            animation.id,
            progress=stage_progress.append,
        )
        progress_counts["processing_stages"] = len(stage_progress)
        assert stage_progress == sorted(stage_progress) and stage_progress[-1] == 1.0
        mark("background_normalize_align", start)

        start = time.perf_counter()
        final = processing_service.load_final_frames(project, character.id, animation.id)
        assert len(final.frames) == frame_count
        mark("load_final_frames", start)
        del final
        gc.collect()

        config = SpriteSheetConfig(
            layout=SpriteSheetLayout.GRID,
            max_columns=columns,
            spacing_x=0,
            spacing_y=0,
            margin_left=0,
            margin_top=0,
            margin_right=0,
            margin_bottom=0,
        )
        start = time.perf_counter()
        sheet_progress: list[float] = []
        saved = sprite_service.generate_sprite_sheet(
            project, character.id, animation.id, config=config, progress=sheet_progress.append
        )
        progress_counts["sprite_sheet"] = len(sheet_progress)
        assert sheet_progress == sorted(sheet_progress) and sheet_progress[-1] == 1.0
        mark("sprite_sheet_build_and_save", start)

        result: dict[str, object] = {
            "config": {
                "sheet": {"width": width, "height": height, "columns": columns, "rows": rows},
                "frames": frame_count,
                "canvas": canvas,
                "sheet_output": {
                    "width": saved.build.layout.width,
                    "height": saved.build.layout.height,
                },
            },
            "timings_seconds": timings,
            "total_measured_seconds": round(sum(timings.values()), 3),
            "peak_rss_mb": round(_peak_rss_mb(), 1),
            "phases": phases,
            "progress_updates": progress_counts,
            "fixture_png_bytes": sheet_path.stat().st_size,
            "sheet_png_bytes": saved.png_path.stat().st_size,
        }
        return result
    finally:
        if keep:
            print(f"Kept benchmark workspace: {work_root}", file=sys.stderr)
        else:
            shutil.rmtree(work_root, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=4096)
    parser.add_argument("--height", type=int, default=4096)
    parser.add_argument("--columns", type=int, default=10)
    parser.add_argument("--rows", type=int, default=11)
    parser.add_argument("--canvas", type=int, default=128)
    parser.add_argument("--keep", action="store_true", help="Keep temporary project for inspection")
    parser.add_argument("--json", action="store_true", help="Print only JSON result")
    args = parser.parse_args()
    result = run_benchmark(
        width=args.width,
        height=args.height,
        columns=args.columns,
        rows=args.rows,
        canvas=args.canvas,
        keep=args.keep,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("Animation Factory large-sheet benchmark")
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
