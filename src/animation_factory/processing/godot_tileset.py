"""Godot 4 text resources for a set of building blocks.

``build_tileset_tres`` writes a TileSet with one atlas source and one physics
layer: block tiles are solid from their walkable surface down, platform tiles
are one-way. ``build_sample_scene`` writes a scene with a TileMapLayer that
paints :data:`tile_maker.SAMPLE_LEVEL`, so the set can be tried at once.

Pure text building: no Flet, no core imports.
"""

from __future__ import annotations

import base64
import struct
from collections.abc import Mapping

from .tile_maker import _SAMPLE_KEYS, SAMPLE_LEVEL, atlas_positions


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _points(values: list[float]) -> str:
    return "PackedVector2Array(" + ", ".join(f"{v:g}" for v in values) + ")"


def _require_res(path: str) -> None:
    if not path.startswith("res://"):
        raise ValueError(f"Godot paths must start with 'res://': {path}")


def build_tileset_tres(
    texture_path: str,
    tile_size: int,
    solid_tops: Mapping[str, int],
    solid_bottoms: Mapping[str, int],
) -> str:
    """A TileSet over the atlas PNG at ``texture_path`` (a ``res://`` path)."""
    _require_res(texture_path)
    half = tile_size / 2
    lines = [
        '[gd_resource type="TileSet" load_steps=3 format=3]',
        "",
        f'[ext_resource type="Texture2D" path={_quoted(texture_path)} id="1_atlas"]',
        "",
        '[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_blocks"]',
        'texture = ExtResource("1_atlas")',
        f"texture_region_size = Vector2i({tile_size}, {tile_size})",
    ]
    for (column, row), name in sorted(atlas_positions().items(), key=lambda item: (item[0][1], item[0][0])):
        key = f"{column}:{row}/0"
        lines.append(f"{key} = 0")
        top = min(solid_tops.get(name, 0), tile_size - 1)
        platform = name.startswith("platform")
        bottom = max(top + 1, min(solid_bottoms.get(name, tile_size), tile_size)) if platform else tile_size
        y0, y1 = top - half, bottom - half
        lines.append(f"{key}/physics_layer_0/polygon_0/points = {_points([-half, y0, half, y0, half, y1, -half, y1])}")
        if platform:
            lines.append(f"{key}/physics_layer_0/polygon_0/one_way = true")
    lines += [
        "",
        "[resource]",
        f"tile_size = Vector2i({tile_size}, {tile_size})",
        "physics_layer_0/collision_layer = 1",
        'sources/0 = SubResource("TileSetAtlasSource_blocks")',
        "",
    ]
    return "\n".join(lines)


def tile_map_data(level: tuple[str, ...] = SAMPLE_LEVEL) -> bytes:
    """TileMapLayer cell data: a format word, then x, y, source, atlas x, atlas y, alternative per cell."""
    where = {name: position for position, name in atlas_positions().items()}
    data = bytearray(struct.pack("<H", 0))
    for row, line in enumerate(level):
        for column, key in enumerate(line):
            name = _SAMPLE_KEYS.get(key)
            if name is None:
                continue
            atlas_x, atlas_y = where[name]
            data += struct.pack("<hhHHHH", column, row, 0, atlas_x, atlas_y, 0)
    return bytes(data)


def build_sample_scene(tileset_path: str, name: str = "SampleLevel") -> str:
    """A scene with one TileMapLayer painting the sample level from the TileSet."""
    _require_res(tileset_path)
    encoded = base64.b64encode(tile_map_data()).decode("ascii")
    node = "".join(part for part in name.title().split() if part.isalnum()) or "SampleLevel"
    return "\n".join(
        [
            '[gd_scene load_steps=2 format=3]',
            "",
            f'[ext_resource type="TileSet" path={_quoted(tileset_path)} id="1_tiles"]',
            "",
            f'[node name={_quoted(node)} type="Node2D"]',
            "",
            '[node name="Blocks" type="TileMapLayer" parent="."]',
            f'tile_map_data = PackedByteArray("{encoded}")',
            'tile_set = ExtResource("1_tiles")',
            "",
        ]
    )


__all__ = ["build_sample_scene", "build_tileset_tres", "tile_map_data"]
