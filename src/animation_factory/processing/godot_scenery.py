"""Godot 4 scenes for background layers and props.

``build_background_scene`` writes a Node2D holding one Parallax2D per layer:
each scrolls at its own share of the camera's speed and repeats sideways for
ever. ``build_prop_scene`` writes a Sprite2D whose origin is at the middle of
the prop's bottom edge, so it stands where it is dropped.

Pure text building: no Flet, no core imports.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .godot_tileset import _quoted, _require_res

SCREEN_WIDTH = 1280


@dataclass(frozen=True)
class LayerSpec:
    name: str  # node name, such as "Far"
    texture: str  # res:// path
    width: int
    height: int
    scroll: float  # 0 stands still, 1 moves with the level
    top: int  # y of the layer's top edge, in level pixels


def node_name(text: str, fallback: str = "Prop") -> str:
    """``wall torch`` → ``WallTorch``."""
    words = "".join(c if c.isalnum() else " " for c in text).split()
    name = "".join(word[:1].upper() + word[1:] for word in words)
    if not name or not name[0].isalpha():
        name = fallback + name
    return name


def build_background_scene(layers: list[LayerSpec], *, screen_width: int = SCREEN_WIDTH) -> str:
    """A ``Background`` node with a repeating Parallax2D per layer, far ones first."""
    if not layers:
        raise ValueError("A background needs at least one layer.")
    lines = [f"[gd_scene load_steps={len(layers) + 1} format=3]", ""]
    for index, layer in enumerate(layers, start=1):
        _require_res(layer.texture)
        lines.append(f'[ext_resource type="Texture2D" path={_quoted(layer.texture)} id="{index}_layer"]')
    lines += ["", '[node name="Background" type="Node2D"]', "z_index = -10", ""]
    for index, layer in enumerate(layers, start=1):
        if layer.width <= 0 or layer.height <= 0:
            raise ValueError(f"Layer {layer.name} has no size.")
        # Enough copies to cover the screen while one scrolls out of view.
        copies = max(2, math.ceil(screen_width / layer.width) + 1)
        name = node_name(layer.name, "Layer")
        lines += [
            f'[node name={_quoted(name)} type="Parallax2D" parent="."]',
            f"scroll_scale = Vector2({layer.scroll:g}, 1)",
            f"repeat_size = Vector2({layer.width}, 0)",
            f"repeat_times = {copies}",
            "",
            f'[node name="Picture" type="Sprite2D" parent={_quoted(name)}]',
            f'texture = ExtResource("{index}_layer")',
            "centered = false",
            f"position = Vector2(0, {layer.top})",
            "",
        ]
    return "\n".join(lines)


def build_prop_scene(texture: str, name: str, width: int, height: int) -> str:
    """One prop as a Sprite2D standing on its origin."""
    _require_res(texture)
    if width <= 0 or height <= 0:
        raise ValueError(f"The prop {name} has no size.")
    return "\n".join(
        [
            "[gd_scene load_steps=2 format=3]",
            "",
            f'[ext_resource type="Texture2D" path={_quoted(texture)} id="1_prop"]',
            "",
            f'[node name={_quoted(node_name(name))} type="Sprite2D"]',
            'texture = ExtResource("1_prop")',
            "centered = false",
            f"offset = Vector2({-(width // 2)}, {-height})",
            "",
        ]
    )


__all__ = ["LayerSpec", "SCREEN_WIDTH", "build_background_scene", "build_prop_scene", "node_name"]
