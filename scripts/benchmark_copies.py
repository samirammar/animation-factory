#!/usr/bin/env python3
"""A/B microbenchmark for avoiding redundant full-frame copies in processing.

Compares legacy copy-heavy patterns with the current optimized code paths:
- loading a 4096×4096 RGBA PNG through open_image/load_rgba,
- background removal mode "none" over 110 frames (copy vs convert+copy),
- pasting RGBA frames into a sprite sheet,
- alpha-compositing fully-visible frames without a redundant crop.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw

from animation_factory.processing.image_loader import load_rgba


def _best(fn, repeat: int = 3) -> float:
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - start)
    return round(best, 4)


def _old_load(path: Path) -> Image.Image:
    with Image.open(path) as loaded:
        loaded.load()
        copied = loaded.copy()
    return copied.convert("RGBA")


def run() -> dict[str, object]:
    root = Path(tempfile.mkdtemp(prefix="animation-factory-copy-bench-"))
    try:
        sheet_path = root / "sheet.png"
        big = Image.new("RGBA", (4096, 4096), (255, 255, 255, 255))
        ImageDraw.Draw(big).rectangle([100, 100, 1000, 1000], fill=(40, 80, 160, 255))
        big.save(sheet_path, compress_level=1)
        del big

        frames: list[Image.Image] = []
        for index in range(110):
            frame = Image.new("RGBA", (409, 372), (0, 0, 0, 0))
            ImageDraw.Draw(frame).rectangle(
                [100, 100, 260, 260],
                fill=((index * 7) % 255, 120, 200, 255),
            )
            frames.append(frame)

        def old_bg_none() -> None:
            for frame in frames:
                frame.convert("RGBA").copy()

        def new_bg_none() -> None:
            for frame in frames:
                frame.copy()

        def old_paste() -> Image.Image:
            sheet = Image.new("RGBA", (4090, 4092), (0, 0, 0, 0))
            for index, frame in enumerate(frames):
                rgba = frame.convert("RGBA")
                sheet.paste(rgba, ((index % 10) * 409, (index // 10) * 372))
            return sheet

        def new_paste() -> Image.Image:
            sheet = Image.new("RGBA", (4090, 4092), (0, 0, 0, 0))
            for index, frame in enumerate(frames):
                rgba = frame if frame.mode == "RGBA" else frame.convert("RGBA")
                sheet.paste(rgba, ((index % 10) * 409, (index // 10) * 372))
            return sheet

        def old_composite() -> None:
            for frame in frames:
                canvas = Image.new("RGBA", (409, 372), (0, 0, 0, 0))
                cropped = frame.crop((0, 0, 409, 372))
                canvas.alpha_composite(cropped, dest=(0, 0))

        def new_composite() -> None:
            for frame in frames:
                canvas = Image.new("RGBA", (409, 372), (0, 0, 0, 0))
                canvas.alpha_composite(frame, dest=(0, 0))

        return {
            "load_4096_rgba_png_seconds": {
                "legacy_copy_then_convert": _best(lambda: _old_load(sheet_path), 3),
                "optimized_load_rgba": _best(lambda: load_rgba(sheet_path), 3),
            },
            "background_none_110_frames_seconds": {
                "legacy_convert_plus_copy": _best(old_bg_none, 3),
                "optimized_copy": _best(new_bg_none, 3),
            },
            "sprite_paste_110_frames_seconds": {
                "legacy_convert_each_frame": _best(old_paste, 2),
                "optimized_reuse_rgba": _best(new_paste, 2),
            },
            "alpha_composite_110_frames_seconds": {
                "legacy_crop_then_composite": _best(old_composite, 3),
                "optimized_direct_composite": _best(new_composite, 3),
            },
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
