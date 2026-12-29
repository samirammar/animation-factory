"""Generate Komaya's brand mark (SVG + PNGs) from one geometry.

The mark is a manga page: washi paper, two inked panels (koma) split by a
slanted gutter. The upper panel is filled with the animator's red pencil
(shu); the lower one carries a graded screentone (amiten) in sumi ink.

Run from the repository root:

    uv run python scripts/make_brand_assets.py
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SIZE = 1024

PAPER = "#F0E9DE"
INK = "#100E12"
SHU = "#FF5B36"

TILE_RADIUS = 224
INSET = 136
STROKE = 44
# Panel polygons on the 1024 canvas. The gutter runs parallel between the
# lower edge of panel A and the upper edge of panel B.
PANEL_A = [(INSET, INSET), (SIZE - INSET, INSET), (SIZE - INSET, 250), (INSET, 690)]
PANEL_B = [(SIZE - INSET, 334), (SIZE - INSET, SIZE - INSET), (INSET, SIZE - INSET), (INSET, 774)]
DOT_PITCH = 64


def _dots() -> list[tuple[float, float, float]]:
    """Screentone dots on a 45° grid, growing toward the lower-left corner."""
    dots: list[tuple[float, float, float]] = []
    half = DOT_PITCH / 2
    for row in range(-2, SIZE // int(half) + 3):
        for col in range(-2, SIZE // DOT_PITCH + 3):
            x = col * DOT_PITCH + (half if row % 2 else 0)
            y = row * half
            # 0 at the upper-right of panel B, 1 at its lower-left corner.
            t = ((SIZE - INSET - x) + (y - 334)) / ((SIZE - 2 * INSET) + (SIZE - INSET - 334))
            t = min(1.0, max(0.0, t))
            radius = 5 + 19 * t
            dots.append((x, y, radius))
    return dots


def _point_in_polygon(x: float, y: float, polygon: list[tuple[int, int]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i, (xi, yi) in enumerate(polygon):
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def render_png(size: int) -> Image.Image:
    scale = 4  # supersample, then downsample for clean edges
    canvas = SIZE * scale
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def s(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(x * scale, y * scale) for x, y in points]

    draw.rounded_rectangle((0, 0, canvas - 1, canvas - 1), TILE_RADIUS * scale, fill=PAPER)
    draw.polygon(s(PANEL_A), fill=SHU)

    tone = Image.new("L", (canvas, canvas), 0)
    tone_draw = ImageDraw.Draw(tone)
    for x, y, r in _dots():
        tone_draw.ellipse(((x - r) * scale, (y - r) * scale, (x + r) * scale, (y + r) * scale), fill=255)
    clip = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(clip).polygon(s(PANEL_B), fill=255)
    tone = Image.composite(tone, Image.new("L", (canvas, canvas), 0), clip)
    image.paste(Image.new("RGBA", (canvas, canvas), INK), mask=tone)

    half = STROKE * scale / 2
    for panel in (PANEL_A, PANEL_B):
        scaled = s(panel)
        for start, end in zip(scaled, scaled[1:] + scaled[:1]):
            draw.line((start, end), fill=INK, width=STROKE * scale)
        for x, y in scaled:  # round joins, matching stroke-linejoin="round"
            draw.ellipse((x - half, y - half, x + half, y + half), fill=INK)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def render_svg() -> str:
    def pts(points: list[tuple[int, int]]) -> str:
        return " ".join(f"{x},{y}" for x, y in points)

    circles = "\n".join(
        f'      <circle cx="{x:g}" cy="{y:g}" r="{r:.1f}"/>'
        for x, y, r in _dots()
        if _point_in_polygon(x, y, PANEL_B) or any(
            _point_in_polygon(x + r * math.cos(a), y + r * math.sin(a), PANEL_B)
            for a in (0, math.pi / 2, math.pi, 3 * math.pi / 2)
        )
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}" role="img" aria-label="Komaya">
  <defs>
    <clipPath id="panel-b"><polygon points="{pts(PANEL_B)}"/></clipPath>
  </defs>
  <rect width="{SIZE}" height="{SIZE}" rx="{TILE_RADIUS}" fill="{PAPER}"/>
  <polygon points="{pts(PANEL_A)}" fill="{SHU}"/>
  <g clip-path="url(#panel-b)" fill="{INK}">
{circles}
  </g>
  <g fill="none" stroke="{INK}" stroke-width="{STROKE}" stroke-linejoin="round">
    <polygon points="{pts(PANEL_A)}"/>
    <polygon points="{pts(PANEL_B)}"/>
  </g>
</svg>
"""


def main() -> None:
    assets = ROOT / "src" / "animation_factory" / "assets"
    icons = ROOT / "packaging" / "icons"
    assets.mkdir(parents=True, exist_ok=True)
    big = render_png(1024)
    big.save(assets / "icon.png", optimize=True)
    big.resize((192, 192), Image.Resampling.LANCZOS).save(assets / "favicon.png", optimize=True)
    big.resize((256, 256), Image.Resampling.LANCZOS).save(icons / "animation-factory.png", optimize=True)
    big.resize((64, 64), Image.Resampling.LANCZOS).save(assets / "mark-64.png", optimize=True)
    (icons / "animation-factory.svg").write_text(render_svg(), encoding="utf-8")
    print("Wrote", assets, "and", icons)


if __name__ == "__main__":
    main()
