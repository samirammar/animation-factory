# Performance and responsiveness

Measured on the development machine: Fedora Linux 44 (Workstation), x86_64,
Python 3.12.16, Flet 1.2.2, NumPy 2.5.5, OpenCV 5.1, Pillow 13.0. Timings are
representative single-run results from the scripts in `scripts/`.

## Large-sheet pipeline benchmark

Script: `scripts/benchmark_large_sheet.py`

```bash
uv run python scripts/benchmark_large_sheet.py --json
```

Default fixture: **4096×4096 RGBA PNG**, 10 columns × 11 rows = **110 frames**
(each 409×372 px), opaque white background, distinct colored figures per frame;
canvas 128×128; color-key background removal; grid sprite sheet output
(1280×1408 px).

| Phase | Time (s) |
| --- | ---: |
| Generate synthetic fixture sheet (outside pipeline) | 0.222 |
| Project setup | 0.002 |
| Stage import copy (4096² PNG) | 0.120 |
| Detect grid / plan extraction | 0.362 |
| Extract + write 110 PNG frames | 0.304 |
| Background removal + normalization + alignment | 2.116 |
| Load final frames | 0.043 |
| Build + save sprite sheet PNG/JSON | 0.078 |
| **Total measured pipeline** | **3.247** |

- Progress updates delivered: extraction 111, processing stages 664, sprite
  sheet 3; all sequences were monotonic and ended at 1.0.
- Peak process RSS reported by `ru_maxrss`: ~575 MB absolute for the benchmark
  process (includes the Python runtime, OpenCV/NumPy/Pillow libraries and the
  4096² source image).
- Output sheet: 1280×1408; fixture PNG 81,354 bytes; output sheet PNG 44,028
  bytes (synthetic flat-color images compress very well).

## Avoidable-copy optimization (before/after)

Script: `scripts/benchmark_copies.py`

```bash
uv run python scripts/benchmark_copies.py
```

The initial implementation made redundant full-frame copies during RGBA loading
(`open_image` copied decoded pixels, then `convert("RGBA")` copied again),
background passthrough (`convert("RGBA").copy()`), frame extraction, sprite
sheet composition, and unclipped alpha compositing (always cropping a frame
before compositing). The optimized paths reuse already-decoded RGBA images and
composite directly when the frame is fully inside the canvas.

| Microbenchmark | Legacy pattern (s) | Optimized (s) | Change |
| --- | ---: | ---: | ---: |
| Load 4096×4096 RGBA PNG | 0.2359 | 0.1232 | ~48% faster |
| Background mode `none`, 110 frames | 0.0115 | 0.0069 | ~40% faster |
| Paste 110 RGBA frames into a sheet | 0.0754 | 0.0668 | ~11% faster |
| Full-frame alpha composite, 110 frames | 0.0712 | 0.0614 | ~14% faster |

The largest practical win is large image loading, where avoiding one redundant
64 MB copy per 4096² RGBA frame cuts load time nearly in half and lowers peak
memory churn. Exact numbers vary slightly between runs.

## UI responsiveness

All long-running operations execute on worker threads through
`asyncio.to_thread`, report progress back through `page.run_task`, and accept
cancellation events:

- frame import analysis/extraction (`features/frame_import/dialog.py`)
- processing stage runs and batch runs (`features/processing/`)
- Animation Studio frame loading and Frame Editor thumbnail loading
- Quality Control checks
- Sprite Sheet Generator live preview and generation
- Godot export staging, validation, and headless Godot run

Cancellation is checked at frame boundaries, between pipeline stages, during
sheet build/export target processing, and before atomic publish. The UI never
blocks while frames, stage outputs, sheets, or exports are generated.

## Regression guardrails

- `tests/integration/test_full_pipeline.py` covers the complete headless
  workflow and cancellation/failure recovery.
- `tests/unit/test_processing_service.py` verifies failed/cancelled stage writes
  preserve previous outputs and manifests.
- `tests/unit/test_sprite_service.py` verifies failed sheet publication restores
  the previous PNG/JSON pair.
- `tests/unit/test_godot_export_service.py` verifies monotonic export progress,
  staging cleanup, and atomic replacement.
