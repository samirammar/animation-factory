"""Pure generators for Godot 4 SpriteFrames resources and helper scripts.

The emitted ``.tres`` follows Godot 4's real ``SpriteFrames`` text resource
format (``format=3``): ``ext_resource`` Texture2D references, optional
``AtlasTexture`` sub-resources with ``Rect2`` regions, and an ``animations``
array of frame/loop/name/speed dictionaries. Output is deterministic and free
of invented import formats.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from .errors import ExportError


@dataclass(frozen=True)
class GodotFrameSpec:
    texture_path: str  # res:// path to PNG (sheet when region is set)
    region: tuple[int, int, int, int] | None = None  # x, y, w, h -> AtlasTexture
    duration: float = 1.0


@dataclass(frozen=True)
class GodotAnimationSpec:
    name: str
    fps: float
    loop: bool
    frames: tuple[GodotFrameSpec, ...]


@dataclass(frozen=True)
class EditorScriptResource:
    character_name: str
    sprite_frames_res_path: str
    default_animation: str


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def build_sprite_frames_tres(animations: Sequence[GodotAnimationSpec]) -> str:
    """Generate a Godot 4 ``SpriteFrames`` ``.tres`` text resource."""
    if not animations:
        raise ExportError("At least one animation is required for a SpriteFrames resource.")

    ext_ids: dict[str, str] = {}
    subresources: list[tuple[str, str, tuple[int, int, int, int]]] = []
    animation_texts: list[str] = []

    for animation in animations:
        if not animation.name.strip():
            raise ExportError("Animation names cannot be blank in SpriteFrames.")
        if not animation.frames:
            raise ExportError(
                f"Animation '{animation.name}' has no frames for SpriteFrames."
            )
        if animation.fps <= 0:
            raise ExportError(
                f"Animation '{animation.name}' must have a positive FPS."
            )
        frame_blocks: list[str] = []
        for frame in animation.frames:
            if not frame.texture_path.startswith("res://"):
                raise ExportError(
                    f"Texture path must start with 'res://': {frame.texture_path}"
                )
            if frame.texture_path not in ext_ids:
                ext_ids[frame.texture_path] = f"{len(ext_ids) + 1}_texture"
            ext_id = ext_ids[frame.texture_path]
            if frame.region is None:
                texture_ref = f"ExtResource({_quoted(ext_id)})"
            else:
                x, y, w, h = frame.region
                if w <= 0 or h <= 0 or x < 0 or y < 0:
                    raise ExportError(
                        f"Invalid AtlasTexture region for '{animation.name}': {frame.region}"
                    )
                sub_id = f"AtlasTexture_{len(subresources) + 1:04d}"
                subresources.append((sub_id, ext_id, (x, y, w, h)))
                texture_ref = f"SubResource({_quoted(sub_id)})"
            duration = float(frame.duration)
            if duration <= 0:
                raise ExportError("Frame duration must be positive.")
            frame_blocks.append(
                "{\n"
                f'"duration": {duration:.1f},\n'
                f'"texture": {texture_ref}\n'
                "}"
            )
        animation_texts.append(
            "{\n"
            '"frames": ['
            + ", ".join(frame_blocks)
            + "],\n"
            f'"loop": {"true" if animation.loop else "false"},\n'
            f'"name": &{_quoted(animation.name)},\n'
            f'"speed": {float(animation.fps):.1f}\n'
            "}"
        )

    load_steps = len(ext_ids) + len(subresources) + 1
    lines: list[str] = [
        f'[gd_resource type="SpriteFrames" load_steps={load_steps} format=3]',
        "",
    ]
    for path, ext_id in ext_ids.items():
        lines.append(
            f'[ext_resource type="Texture2D" path={_quoted(path)} id={_quoted(ext_id)}]'
        )
    if ext_ids:
        lines.append("")
    for sub_id, ext_id, (x, y, w, h) in subresources:
        lines.append(f'[sub_resource type="AtlasTexture" id="{sub_id}"]')
        lines.append(f"atlas = ExtResource({_quoted(ext_id)})")
        lines.append(f"region = Rect2({x}, {y}, {w}, {h})")
        lines.append("")
    lines.append("[resource]")
    lines.append("animations = [" + ", ".join(animation_texts) + "]")
    lines.append("")
    return "\n".join(lines)


def build_editor_script(resources: Sequence[EditorScriptResource]) -> str:
    """Generate a Godot 4 ``@tool extends EditorScript`` scene helper."""
    if not resources:
        raise ExportError("At least one character resource is required for the EditorScript.")
    entry_lines: list[str] = []
    for resource in resources:
        entry_lines.extend(
            [
                f"    {_quoted(resource.character_name)}: {{",
                f'        "sprite_frames": {_quoted(resource.sprite_frames_res_path)},',
                f'        "default_animation": {_quoted(resource.default_animation)},',
                "    },",
            ]
        )
    entries = "\n".join(entry_lines)
    return f"""@tool
extends EditorScript

## Generated by Animation Factory.
## Open the target scene, then run this script from the Script editor.
## It adds an AnimatedSprite2D for each exported character and saves the scene.

const CHARACTER_RESOURCES := {{
{entries}
}}

func _run() -> void:
    var scene_root := get_scene()
    if scene_root == null:
        push_error("Open a scene with a root node before running this EditorScript.")
        return
    for character_name in CHARACTER_RESOURCES:
        var entry: Dictionary = CHARACTER_RESOURCES[character_name]
        var sprite_frames_path: String = str(entry["sprite_frames"])
        var frames: SpriteFrames = load(sprite_frames_path) as SpriteFrames
        if frames == null:
            push_error("Could not load SpriteFrames: " + sprite_frames_path)
            continue
        var sprite := AnimatedSprite2D.new()
        sprite.name = _unique_child_name(scene_root, _node_name(str(character_name)))
        sprite.sprite_frames = frames
        var animation_names := frames.get_animation_names()
        var preferred := str(entry.get("default_animation", ""))
        if preferred != "" and animation_names.has(preferred):
            sprite.animation = preferred
        elif animation_names.size() > 0:
            sprite.animation = animation_names[0]
        scene_root.add_child(sprite)
        sprite.owner = scene_root
    var save_error: int = EditorInterface.save_scene()
    if save_error != OK:
        push_error("Could not save the scene after adding AnimatedSprite2D nodes: " + str(save_error))
    else:
        print("Animation Factory: added AnimatedSprite2D nodes and saved the scene.")

func _node_name(character_name: String) -> String:
    var cleaned := character_name.to_pascal_case()
    if cleaned.is_empty():
        cleaned = "Character"
    return cleaned + "Sprite"

func _unique_child_name(parent: Node, base_name: String) -> String:
    if not parent.has_node(base_name):
        return base_name
    var index := 2
    while parent.has_node(base_name + str(index)):
        index += 1
    return base_name + str(index)
"""


def build_export_readme(
    project_name: str,
    *,
    method_label: str,
    character_names: Sequence[str],
    sprite_frames_resources: Sequence[str],
) -> str:
    names = "\n".join(f"- {name}" for name in character_names) or "- (none)"
    resources = "\n".join(f"- `{path}`" for path in sprite_frames_resources) or "- (none)"
    return f"""# Godot 4 Export — {project_name}

Generated by Animation Factory ({method_label}).

## Contents

- `characters/<character_slug>/` — exported PNGs (individual frames and/or
  sprite sheets plus per-sheet metadata JSON).
- `characters/<character_slug>/<character_slug>_sprite_frames.tres` — Godot 4
  `SpriteFrames` resources containing every exported animation.
- `tools/setup_animations.gd` — `@tool extends EditorScript` helper that adds an
  `AnimatedSprite2D` per exported character and saves the edited scene.
- `metadata.json` — full project/character/animation/frame metadata for this
  export.

## Importing into Godot 4

1. Copy the contents of this folder (`characters/`, `tools/`, `metadata.json`)
   into your Godot 4 project root (the same folder as `project.godot`). The
   resource paths in the `.tres` files use `res://characters/...`.
2. Open the Godot project once so the editor imports the PNG textures.
3. Open your target scene, then open `tools/setup_animations.gd` in the Script
   editor and run it (`File > Run` in the Script editor). It adds an
   `AnimatedSprite2D` for each character, assigns the generated `SpriteFrames`,
   selects the default animation, and saves the scene.
4. Play the animations directly in `AnimatedSprite2D`; all animation names,
   FPS (`speed`), loop flags, and frame order are already configured.

No `.import` files are fabricated: PNG import is handled by Godot itself.

## Characters

{names}

## SpriteFrames resources

{resources}
"""


__all__ = [
    "EditorScriptResource",
    "GodotAnimationSpec",
    "GodotFrameSpec",
    "build_editor_script",
    "build_export_readme",
    "build_sprite_frames_tres",
]
