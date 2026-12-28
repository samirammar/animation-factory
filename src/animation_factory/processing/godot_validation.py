"""Structural and optional headless-Godot validation for Godot exports."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

_HEADER_RE = re.compile(
    r'^\[gd_resource type="SpriteFrames" load_steps=(\d+) format=3\]$'
)
_EXT_RE = re.compile(
    r'^\[ext_resource type="([^"]+)" path="([^"]+)" id="([^"]+)"\]$'
)
_SUB_ID_RE = re.compile(r'^\[sub_resource type="([^"]+)" id="([^"]+)"\]$')
_EXT_REF_RE = re.compile(r'ExtResource\("([^"]+)"\)')
_SUB_REF_RE = re.compile(r'SubResource\("([^"]+)"\)')
_ATLAS_RE = re.compile(r'^atlas = ExtResource\("([^"]+)"\)$')
_REGION_RE = re.compile(r"^region = Rect2\((\d+), (\d+), (\d+), (\d+)\)$")
_ANIM_NAME_RE = re.compile(r'"name":\s*&("(?:[^"\\]|\\.)*")')
_ANIM_LOOP_RE = re.compile(r'"loop":\s*(true|false)')
_ANIM_SPEED_RE = re.compile(r'"speed":\s*([0-9]+(?:\.[0-9]+)?)')
_TEXTURE_REF_RE = re.compile(r'"texture":\s*(?:ExtResource|SubResource)\("([^"]+)"\)')


@dataclass(frozen=True)
class ValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class StructuralValidationResult:
    issues: tuple[ValidationIssue, ...]
    checked_resources: tuple[str, ...]
    checked_textures: int

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass(frozen=True)
class GodotHeadlessResult:
    status: str  # "passed" | "failed" | "skipped"
    message: str
    output: str = ""


@dataclass(frozen=True)
class ExportValidationResult:
    structural: StructuralValidationResult
    godot: GodotHeadlessResult

    @property
    def ok(self) -> bool:
        return self.structural.ok and self.godot.status in ("passed", "skipped")

    @property
    def summary(self) -> str:
        structural_text = (
            f"Structural validation passed ({self.structural.checked_textures} textures, "
            f"{len(self.structural.checked_resources)} resources)."
            if self.structural.ok
            else f"Structural validation failed ({len(self.structural.errors)} error(s))."
        )
        godot_text = {
            "passed": "Godot headless validation passed.",
            "failed": "Godot headless validation failed.",
            "skipped": "Godot headless validation skipped.",
        }.get(self.godot.status, f"Godot validation: {self.godot.status}.")
        return f"{structural_text} {godot_text}"


def _error(code: str, path: str, message: str) -> ValidationIssue:
    return ValidationIssue("error", code, path, message)


def _warning(code: str, path: str, message: str) -> ValidationIssue:
    return ValidationIssue("warning", code, path, message)


def _image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as image:
            image.load()
            return image.size
    except (OSError, ValueError):
        return None


def _balanced_delimiters(text: str) -> bool:
    """Basic GDScript delimiter balance check (ignores comments and strings)."""
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    quote: str | None = None
    escape = False
    for line in text.splitlines():
        for char in line:
            if quote is not None:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == quote:
                    quote = None
                continue
            if char == "#":
                break
            if char in ('"', "'"):
                quote = char
                continue
            if char in "([{":
                stack.append(char)
            elif char in ")]}":
                if not stack or stack.pop() != pairs[char]:
                    return False
    return quote is None and not stack


def _validate_tres(
    root: Path,
    relative_path: str,
    expected: dict[str, tuple[int, float, bool]],
    expected_regions: list[tuple[int, int, int, int]] | None = None,
) -> tuple[list[ValidationIssue], int]:
    path = root / relative_path
    issues: list[ValidationIssue] = []
    if not path.is_file():
        return [_error("missing_tres", relative_path, "SpriteFrames resource is missing.")], 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [
            _error("unreadable_tres", relative_path, f"Could not read resource: {exc}")
        ], 0
    lines = text.splitlines()
    if not lines or not _HEADER_RE.match(lines[0]):
        issues.append(
            _error(
                "tres_header",
                relative_path,
                'Missing/invalid header: expected [gd_resource type="SpriteFrames" '
                'load_steps=N format=3].',
            )
        )
        return issues, 0
    declared_steps = int(_HEADER_RE.match(lines[0]).group(1))  # type: ignore[union-attr]

    ext_dims: dict[str, tuple[int, int]] = {}
    ext_ids: set[str] = set()
    sub_atlas: dict[str, tuple[str, tuple[int, int, int, int]]] = {}
    sub_ids: set[str] = set()
    current_sub: str | None = None
    current_sub_data: dict[str, Any] = {}
    ext_count = 0
    sub_count = 0
    checked_textures = 0
    in_resource = False

    def finish_sub() -> None:
        nonlocal current_sub, current_sub_data
        if current_sub is None:
            return
        atlas_id = current_sub_data.get("atlas")
        region = current_sub_data.get("region")
        if atlas_id is None or region is None:
            issues.append(
                _error(
                    "atlas_incomplete",
                    relative_path,
                    f"AtlasTexture '{current_sub}' is missing atlas or region.",
                )
            )
        else:
            sub_atlas[current_sub] = (atlas_id, region)
        current_sub = None
        current_sub_data = {}

    for line_number, line in enumerate(lines[1:], start=2):
        stripped = line.strip()
        if not stripped:
            finish_sub()
            continue
        if stripped.startswith("[ext_resource"):
            finish_sub()
            match = _EXT_RE.match(stripped)
            if not match:
                issues.append(
                    _error(
                        "ext_resource_syntax",
                        relative_path,
                        f"Line {line_number}: malformed ext_resource declaration.",
                    )
                )
                continue
            resource_type, res_path, ext_id = match.groups()
            if resource_type != "Texture2D":
                issues.append(
                    _error(
                        "ext_resource_type",
                        relative_path,
                        f"Unsupported ext_resource type '{resource_type}' (expected Texture2D).",
                    )
                )
            if ext_id in ext_ids:
                issues.append(
                    _error(
                        "duplicate_ext_id",
                        relative_path,
                        f"Duplicate ext_resource id '{ext_id}'.",
                    )
                )
            ext_ids.add(ext_id)
            ext_count += 1
            if not res_path.startswith("res://"):
                issues.append(
                    _error(
                        "texture_path_res",
                        relative_path,
                        f"Texture path must start with res://: {res_path}",
                    )
                )
                continue
            relative_texture = res_path[len("res://") :]
            if ".." in Path(relative_texture).parts:
                issues.append(
                    _error(
                        "texture_path_escape",
                        relative_path,
                        f"Texture path escapes the project: {res_path}",
                    )
                )
                continue
            texture_file = root / relative_texture
            size = _image_size(texture_file)
            if size is None:
                issues.append(
                    _error(
                        "missing_texture",
                        relative_path,
                        f"Texture does not exist or is unreadable: {relative_texture}",
                    )
                )
            else:
                ext_dims[ext_id] = size
                checked_textures += 1
        elif stripped.startswith("[sub_resource"):
            finish_sub()
            match = _SUB_ID_RE.match(stripped)
            if not match:
                issues.append(
                    _error(
                        "sub_resource_syntax",
                        relative_path,
                        f"Line {line_number}: malformed sub_resource declaration.",
                    )
                )
                continue
            sub_type, sub_id = match.groups()
            if sub_type != "AtlasTexture":
                issues.append(
                    _error(
                        "sub_resource_type",
                        relative_path,
                        f"Unexpected sub_resource type '{sub_type}'.",
                    )
                )
            if sub_id in sub_ids or sub_id in ext_ids:
                issues.append(
                    _error(
                        "duplicate_sub_id",
                        relative_path,
                        f"Duplicate resource id '{sub_id}'.",
                    )
                )
            sub_ids.add(sub_id)
            sub_count += 1
            current_sub = sub_id
            current_sub_data = {}
        elif stripped == "[resource]":
            finish_sub()
            in_resource = True
        elif current_sub is not None and not in_resource:
            match = _ATLAS_RE.match(stripped)
            if match:
                current_sub_data["atlas"] = match.group(1)
                continue
            region_match = _REGION_RE.match(stripped)
            if region_match:
                x, y, w, h = (int(value) for value in region_match.groups())
                current_sub_data["region"] = (x, y, w, h)
                continue
    finish_sub()

    if not in_resource:
        issues.append(
            _error("missing_resource_section", relative_path, "Missing [resource] section.")
        )
    actual_steps = ext_count + sub_count + 1
    if declared_steps != actual_steps:
        issues.append(
            _error(
                "load_steps_mismatch",
                relative_path,
                f"Header load_steps={declared_steps} but file contains "
                f"{actual_steps} steps (ext {ext_count} + sub {sub_count} + resource).",
            )
        )

    for sub_id, (atlas_ext_id, (x, y, w, h)) in sub_atlas.items():
        if atlas_ext_id not in ext_ids:
            issues.append(
                _error(
                    "atlas_reference",
                    relative_path,
                    f"AtlasTexture '{sub_id}' references unknown ExtResource '{atlas_ext_id}'.",
                )
            )
            continue
        dims = ext_dims.get(atlas_ext_id)
        if dims is None:
            continue
        sheet_w, sheet_h = dims
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > sheet_w or y + h > sheet_h:
            issues.append(
                _error(
                    "atlas_region",
                    relative_path,
                    f"AtlasTexture '{sub_id}' region ({x}, {y}, {w}, {h}) exceeds "
                    f"atlas {sheet_w}×{sheet_h}px.",
                )
            )

    actual_regions = sorted(region for _atlas_id, region in sub_atlas.values())
    wanted_regions = sorted(expected_regions or [])
    if actual_regions != wanted_regions:
        issues.append(
            _error(
                "atlas_regions",
                relative_path,
                "AtlasTexture regions do not match metadata frame rectangles.",
            )
        )

    for ref in _EXT_REF_RE.findall(text):
        if ref not in ext_ids:
            issues.append(
                _error(
                    "ext_reference",
                    relative_path,
                    f"Reference to unknown ExtResource '{ref}'.",
                )
            )
    for ref in _SUB_REF_RE.findall(text):
        if ref not in sub_ids:
            issues.append(
                _error(
                    "sub_reference",
                    relative_path,
                    f"Reference to unknown SubResource '{ref}'.",
                )
            )

    if in_resource:
        resource_text = text.split("[resource]", 1)[1]
        names: list[str] = []
        for quoted in _ANIM_NAME_RE.findall(resource_text):
            try:
                names.append(json.loads(quoted))
            except ValueError:
                issues.append(
                    _error(
                        "animation_name_syntax",
                        relative_path,
                        f"Malformed animation name literal: {quoted}",
                    )
                )
        expected_names = list(expected)
        if names != expected_names:
            issues.append(
                _error(
                    "animation_names",
                    relative_path,
                    f"Resource animations {names} do not match expected {expected_names}.",
                )
            )
        texture_refs = _TEXTURE_REF_RE.findall(resource_text)
        expected_frame_total = sum(item[0] for item in expected.values())
        if len(texture_refs) != expected_frame_total:
            issues.append(
                _error(
                    "frame_count",
                    relative_path,
                    f"Resource has {len(texture_refs)} frame texture references, "
                    f"expected {expected_frame_total}.",
                )
            )
        for ref in texture_refs:
            if ref not in ext_ids and ref not in sub_ids:
                issues.append(
                    _error(
                        "texture_reference",
                        relative_path,
                        f"Animation frame references unknown texture id '{ref}'.",
                    )
                )
        loops = _ANIM_LOOP_RE.findall(resource_text)
        speeds = _ANIM_SPEED_RE.findall(resource_text)
        if len(loops) != len(expected_names) or len(speeds) != len(expected_names):
            issues.append(
                _error(
                    "animation_properties",
                    relative_path,
                    "Each animation must define loop and speed.",
                )
            )
        else:
            for animation_name, (frame_count, fps, loop) in expected.items():
                index = expected_names.index(animation_name) if animation_name in expected_names else -1
                if index >= 0:
                    if (loops[index] == "true") != loop:
                        issues.append(
                            _error(
                                "animation_loop",
                                relative_path,
                                f"Animation '{animation_name}' loop flag does not match metadata.",
                            )
                        )
                    if abs(float(speeds[index]) - float(fps)) > 1e-6:
                        issues.append(
                            _error(
                                "animation_speed",
                                relative_path,
                                f"Animation '{animation_name}' speed {speeds[index]} "
                                f"does not match FPS {fps}.",
                            )
                        )
    return issues, checked_textures


def _rects_overlap(first: tuple[int, int, int, int], second: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    return not (
        ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay
    )


def validate_export_directory(root: str | Path) -> StructuralValidationResult:
    """Structurally validate an exported Godot asset directory."""
    export_root = Path(root)
    issues: list[ValidationIssue] = []
    checked_resources: list[str] = []
    checked_textures = 0
    metadata_path = export_root / "metadata.json"
    if not export_root.is_dir():
        return StructuralValidationResult(
            (_error("missing_root", str(export_root), "Export folder does not exist."),),
            (),
            0,
        )
    if not metadata_path.is_file():
        return StructuralValidationResult(
            (_error("missing_metadata", "metadata.json", "Export metadata.json is missing."),),
            (),
            0,
        )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return StructuralValidationResult(
            (_error("invalid_metadata", "metadata.json", f"Invalid JSON: {exc}"),),
            (),
            0,
        )
    if not isinstance(metadata, dict) or not isinstance(metadata.get("characters"), list):
        return StructuralValidationResult(
            (
                _error(
                    "metadata_schema",
                    "metadata.json",
                    "metadata.json must contain a characters array.",
                ),
            ),
            (),
            0,
        )
    if metadata.get("schema_version") != 1:
        issues.append(
            _error(
                "metadata_version",
                "metadata.json",
                f"Unsupported metadata schema_version: {metadata.get('schema_version')}",
            )
        )
    if not metadata["characters"]:
        issues.append(
            _error(
                "metadata_characters",
                "metadata.json",
                "metadata.json must list at least one exported character.",
            )
        )
    method = metadata.get("method")
    if method not in ("individual_frames", "sprite_sheets", "both"):
        issues.append(
            _error("metadata_method", "metadata.json", f"Invalid export method: {method}")
        )

    script_path = export_root / "tools" / "setup_animations.gd"
    if not script_path.is_file():
        issues.append(
            _error(
                "missing_editor_script",
                "tools/setup_animations.gd",
                "EditorScript helper is missing.",
            )
        )
    else:
        script_text = script_path.read_text(encoding="utf-8", errors="replace")
        for marker in ("@tool", "extends EditorScript", "func _run", "AnimatedSprite2D"):
            if marker not in script_text:
                issues.append(
                    _error(
                        "editor_script_content",
                        "tools/setup_animations.gd",
                        f"EditorScript is missing required marker: {marker}",
                    )
                )
        if not _balanced_delimiters(script_text):
            issues.append(
                _error(
                    "editor_script_syntax",
                    "tools/setup_animations.gd",
                    "EditorScript has unbalanced brackets or quotes.",
                )
            )

    if not (export_root / "README.md").is_file():
        issues.append(
            _warning("missing_readme", "README.md", "Export README.md is missing.")
        )

    seen_slugs: set[str] = set()
    for character in metadata["characters"]:
        if not isinstance(character, dict):
            issues.append(
                _error("character_schema", "metadata.json", "Character entry must be an object.")
            )
            continue
        char_slug = str(character.get("character_slug", ""))
        if not char_slug or char_slug in seen_slugs:
            issues.append(
                _error(
                    "character_slug",
                    "metadata.json",
                    f"Missing/duplicate character slug: '{char_slug}'.",
                )
            )
        seen_slugs.add(char_slug)
        char_animations = character.get("animations")
        if not isinstance(char_animations, list) or not char_animations:
            issues.append(
                _error(
                    "character_animations",
                    "metadata.json",
                    f"Character '{character.get('character_name')}' has no exported animations.",
                )
            )
            continue
        expected: dict[str, tuple[int, float, bool]] = {}
        expected_regions: list[tuple[int, int, int, int]] = []
        seen_anim_slugs: set[str] = set()
        for animation in char_animations:
            if not isinstance(animation, dict):
                issues.append(
                    _error("animation_schema", "metadata.json", "Animation entry must be an object.")
                )
                continue
            name = animation.get("animation_name")
            anim_slug = str(animation.get("animation_slug", ""))
            if not isinstance(name, str) or not name:
                issues.append(
                    _error("animation_name", "metadata.json", "Animation name is missing.")
                )
                continue
            if not anim_slug or anim_slug in seen_anim_slugs:
                issues.append(
                    _error(
                        "animation_slug",
                        "metadata.json",
                        f"Missing/duplicate animation slug '{anim_slug}' for '{name}'.",
                    )
                )
            seen_anim_slugs.add(anim_slug)
            frames = animation.get("frames")
            frame_count = animation.get("frame_count")
            if not isinstance(frames, list) or len(frames) != frame_count:
                issues.append(
                    _error(
                        "animation_frames",
                        "metadata.json",
                        f"Animation '{name}' frame_count does not match frames list.",
                    )
                )
                frames = frames if isinstance(frames, list) else []
            try:
                fps = float(animation.get("fps", 0))
                loop = bool(animation.get("loop", False))
            except (TypeError, ValueError):
                fps, loop = 0.0, False
            if fps <= 0:
                issues.append(
                    _error("animation_fps", "metadata.json", f"Animation '{name}' has invalid FPS.")
                )
            expected[name] = (len(frames), fps, loop)

            frame_width = animation.get("frame_width")
            frame_height = animation.get("frame_height")
            if not (
                isinstance(frame_width, int)
                and isinstance(frame_height, int)
                and frame_width > 0
                and frame_height > 0
            ):
                issues.append(
                    _error(
                        "animation_dimensions",
                        "metadata.json",
                        f"Animation '{name}' has invalid frame dimensions.",
                    )
                )

            individual_frames = animation.get("individual_frames") or []
            animation_methods = animation.get("methods") or []
            if isinstance(individual_frames, list):
                if (individual_frames or "individual_frames" in animation_methods) and len(
                    individual_frames
                ) != len(frames):
                    issues.append(
                        _error(
                            "individual_frames_count",
                            "metadata.json",
                            f"Animation '{name}' individual_frames count mismatch.",
                        )
                    )
                for relative in individual_frames:
                    frame_file = export_root / str(relative)
                    size = _image_size(frame_file)
                    if size is None:
                        issues.append(
                            _error(
                                "missing_frame_png",
                                str(relative),
                                f"Individual frame missing or unreadable for '{name}'.",
                            )
                        )
                    elif isinstance(frame_width, int) and isinstance(frame_height, int) and size != (
                        frame_width,
                        frame_height,
                    ):
                        issues.append(
                            _error(
                                "frame_dimensions",
                                str(relative),
                                f"Individual frame size {size} does not match metadata "
                                f"{(frame_width, frame_height)}.",
                            )
                        )
                    else:
                        checked_textures += 1
            else:
                issues.append(
                    _error(
                        "individual_frames_schema",
                        "metadata.json",
                        f"Animation '{name}' individual_frames must be a list.",
                    )
                )

            sheet_rel = animation.get("sprite_sheet")
            if sheet_rel is not None:
                sheet_file = export_root / str(sheet_rel)
                sheet_size = _image_size(sheet_file)
                if sheet_size is None:
                    issues.append(
                        _error(
                            "missing_sprite_sheet",
                            str(sheet_rel),
                            f"Sprite sheet missing or unreadable for '{name}'.",
                        )
                    )
                else:
                    checked_textures += 1
                    expected_size = (
                        animation.get("sheet_width"),
                        animation.get("sheet_height"),
                    )
                    if (
                        isinstance(expected_size[0], int)
                        and isinstance(expected_size[1], int)
                        and sheet_size != expected_size
                    ):
                        issues.append(
                            _error(
                                "sheet_dimensions",
                                str(sheet_rel),
                                f"Sprite sheet size {sheet_size} does not match metadata "
                                f"{expected_size}.",
                            )
                        )
                    rects: list[tuple[int, int, int, int]] = []
                    for frame in frames:
                        if not isinstance(frame, dict):
                            continue
                        values = [frame.get(key) for key in ("x", "y", "w", "h")]
                        if not all(
                            isinstance(value, int) and not isinstance(value, bool)
                            for value in values
                        ):
                            issues.append(
                                _error(
                                    "frame_rect",
                                    str(sheet_rel),
                                    f"Animation '{name}' frame is missing integer x/y/w/h.",
                                )
                            )
                            continue
                        x, y, w, h = (int(value) for value in values)
                        if (
                            x < 0
                            or y < 0
                            or w <= 0
                            or h <= 0
                            or x + w > sheet_size[0]
                            or y + h > sheet_size[1]
                        ):
                            issues.append(
                                _error(
                                    "frame_rect_bounds",
                                    str(sheet_rel),
                                    f"Animation '{name}' frame rect {(x, y, w, h)} "
                                    f"lies outside sheet {sheet_size}.",
                                )
                            )
                        rects.append((x, y, w, h))
                        expected_regions.append((x, y, w, h))
                    for i in range(len(rects)):
                        for j in range(i + 1, len(rects)):
                            if _rects_overlap(rects[i], rects[j]):
                                issues.append(
                                    _error(
                                        "frame_overlap",
                                        str(sheet_rel),
                                        f"Animation '{name}' frames {i} and {j} overlap.",
                                    )
                                )
            elif method in ("sprite_sheets", "both") and "sprite_sheets" in (
                animation.get("methods") or []
            ):
                issues.append(
                    _error(
                        "missing_sheet_path",
                        "metadata.json",
                        f"Animation '{name}' is marked as sheet-exported but has no sprite_sheet path.",
                    )
                )
            sheet_meta_rel = animation.get("sprite_metadata")
            if sheet_meta_rel is not None:
                sheet_meta_file = export_root / str(sheet_meta_rel)
                if not sheet_meta_file.is_file():
                    issues.append(
                        _error(
                            "missing_sheet_metadata",
                            str(sheet_meta_rel),
                            f"Per-sheet metadata missing for '{name}'.",
                        )
                    )
                else:
                    try:
                        sheet_meta = json.loads(sheet_meta_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as exc:
                        issues.append(
                            _error(
                                "invalid_sheet_metadata",
                                str(sheet_meta_rel),
                                f"Per-sheet metadata is invalid JSON: {exc}",
                            )
                        )
                    else:
                        if isinstance(sheet_meta, dict) and isinstance(sheet_meta.get("frames"), list):
                            if len(sheet_meta["frames"]) != len(frames):
                                issues.append(
                                    _error(
                                        "sheet_metadata_frames",
                                        str(sheet_meta_rel),
                                        "Per-sheet metadata frame count does not match export metadata.",
                                    )
                                )
                            else:
                                for exported_frame, sheet_frame in zip(frames, sheet_meta["frames"]):
                                    if not (
                                        isinstance(exported_frame, dict)
                                        and isinstance(sheet_frame, dict)
                                        and all(
                                            exported_frame.get(key) == sheet_frame.get(key)
                                            for key in ("frame_id", "x", "y", "w", "h")
                                        )
                                    ):
                                        issues.append(
                                            _error(
                                                "sheet_metadata_rects",
                                                str(sheet_meta_rel),
                                                "Per-sheet metadata frame rectangles do not match export metadata.",
                                            )
                                        )
                                        break
                            if sheet_meta.get("sheet_width") != animation.get("sheet_width") or sheet_meta.get("sheet_height") != animation.get("sheet_height"):
                                issues.append(
                                    _error(
                                        "sheet_metadata_dimensions",
                                        str(sheet_meta_rel),
                                        "Per-sheet metadata sheet dimensions do not match export metadata.",
                                    )
                                )

        sprite_frames_rel = character.get("sprite_frames")
        if not isinstance(sprite_frames_rel, str) or not sprite_frames_rel:
            issues.append(
                _error(
                    "sprite_frames_path",
                    "metadata.json",
                    f"Character '{character.get('character_name')}' has no sprite_frames path.",
                )
            )
        else:
            tres_issues, tres_textures = _validate_tres(
                export_root, sprite_frames_rel, expected, expected_regions
            )
            issues.extend(tres_issues)
            checked_textures += tres_textures
            checked_resources.append(sprite_frames_rel)

    return StructuralValidationResult(
        issues=tuple(issues),
        checked_resources=tuple(checked_resources),
        checked_textures=checked_textures,
    )


def _truncate_output(text: str, limit: int = 4000) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit // 2] + "\n...\n" + text[-(limit // 2) :]


def run_godot_headless_validation(
    root: str | Path,
    *,
    timeout: int = 60,
    godot_binary: str = "godot",
) -> GodotHeadlessResult:
    """Load generated resources in real Godot 4 headless; copies export to a temp project."""
    export_root = Path(root)
    binary = shutil.which(godot_binary)
    if binary is None:
        return GodotHeadlessResult(
            status="skipped",
            message=f"Godot 4 binary '{godot_binary}' was not found on PATH.",
        )
    structural = validate_export_directory(export_root)
    if not structural.ok:
        return GodotHeadlessResult(
            status="failed",
            message="Skipped Godot load because structural validation has errors.",
        )
    try:
        metadata = json.loads((export_root / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return GodotHeadlessResult("failed", f"Could not read metadata.json: {exc}")

    resources = [
        f"res://{character['sprite_frames']}"
        for character in metadata.get("characters", [])
        if isinstance(character, dict) and isinstance(character.get("sprite_frames"), str)
    ]
    if not resources:
        return GodotHeadlessResult("failed", "No SpriteFrames resources to validate.")

    outputs: list[str] = []
    with tempfile.TemporaryDirectory(prefix="animation-factory-godot-") as temp_name:
        temp_root = Path(temp_name)
        try:
            shutil.copytree(export_root, temp_root, dirs_exist_ok=True)
            (temp_root / "project.godot").write_text(
                '[application]\nconfig/name="Animation Factory Validation"\n'
                'config/features=PackedStringArray("4.0")\n',
                encoding="utf-8",
            )
            checker_path = temp_root / "_animation_factory_validate.gd"
            resources_gd = json.dumps(resources, ensure_ascii=False)
            checker_path.write_text(
                "extends SceneTree\n\n"
                f"const RESOURCES := {resources_gd}\n\n"
                "func _init() -> void:\n"
                "\tvar errors := 0\n"
                "\tfor resource_path in RESOURCES:\n"
                "\t\tvar resource: Resource = load(resource_path)\n"
                "\t\tif resource == null:\n"
                '\t\t\tpush_error("Could not load: " + resource_path)\n'
                "\t\t\terrors += 1\n"
                "\t\t\tcontinue\n"
                '\t\tif not (resource is SpriteFrames):\n'
                '\t\t\tpush_error("Not a SpriteFrames resource: " + resource_path)\n'
                "\t\t\terrors += 1\n"
                "\t\t\tcontinue\n"
                "\t\tvar frames := resource as SpriteFrames\n"
                "\t\tvar animation_names := frames.get_animation_names()\n"
                "\t\tif animation_names.is_empty():\n"
                '\t\t\tpush_error("No animations in " + resource_path)\n'
                "\t\t\terrors += 1\n"
                "\t\tfor animation_name in animation_names:\n"
                "\t\t\tvar frame_count := frames.get_frame_count(animation_name)\n"
                "\t\t\tif frame_count <= 0:\n"
                '\t\t\t\tpush_error("Empty animation: " + resource_path)\n'
                "\t\t\t\terrors += 1\n"
                "\t\t\tfor index in range(frame_count):\n"
                "\t\t\t\tvar texture := frames.get_frame_texture(animation_name, index)\n"
                "\t\t\t\tif texture == null:\n"
                '\t\t\t\t\tpush_error("Missing texture: " + resource_path)\n'
                "\t\t\t\t\terrors += 1\n"
                "\t\t\t\telif texture.get_width() <= 0:\n"
                '\t\t\t\t\tpush_error("Unreadable texture: " + resource_path)\n'
                "\t\t\t\t\terrors += 1\n"
                '\tprint("VALIDATION_ERRORS=", errors)\n'
                "\tif errors == 0:\n"
                "\t\tquit(0)\n"
                "\telse:\n"
                "\t\tquit(1)\n",
                encoding="utf-8",
            )

            def run_command(arguments: list[str]) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    arguments,
                    cwd=temp_root,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )

            try:
                imported = run_command(
                    [binary, "--headless", "--path", str(temp_root), "--import"]
                )
                outputs.append(imported.stdout + imported.stderr)
                checked = run_command(
                    [
                        binary,
                        "--headless",
                        "--path",
                        str(temp_root),
                        "--check-only",
                        "--script",
                        "res://tools/setup_animations.gd",
                    ]
                )
                outputs.append(checked.stdout + checked.stderr)
                if checked.returncode != 0:
                    return GodotHeadlessResult(
                        "failed",
                        "Godot could not parse tools/setup_animations.gd.",
                        _truncate_output("\n".join(outputs)),
                    )
                validated = run_command(
                    [
                        binary,
                        "--headless",
                        "--path",
                        str(temp_root),
                        "--script",
                        "_animation_factory_validate.gd",
                    ]
                )
                combined = validated.stdout + validated.stderr
                outputs.append(combined)
                if validated.returncode != 0 or "VALIDATION_ERRORS=0" not in combined:
                    return GodotHeadlessResult(
                        "failed",
                        "Godot failed to load one or more generated resources.",
                        _truncate_output("\n".join(outputs)),
                    )
                return GodotHeadlessResult(
                    "passed",
                    f"Godot loaded {len(resources)} SpriteFrames resource(s) with all frames.",
                    _truncate_output("\n".join(outputs)),
                )
            except subprocess.TimeoutExpired:
                return GodotHeadlessResult(
                    "failed",
                    f"Godot validation timed out after {timeout}s.",
                    _truncate_output("\n".join(outputs)),
                )
            except OSError as exc:
                return GodotHeadlessResult(
                    "failed", f"Could not launch Godot: {exc}", _truncate_output("\n".join(outputs))
                )
        except OSError as exc:
            return GodotHeadlessResult(
                "failed", f"Could not prepare temporary Godot project: {exc}"
            )


def validate_export(
    root: str | Path, *, run_godot: bool = False, timeout: int = 60
) -> ExportValidationResult:
    structural = validate_export_directory(root)
    if run_godot:
        godot = run_godot_headless_validation(root, timeout=timeout)
    else:
        godot = GodotHeadlessResult("skipped", "Godot headless validation was not requested.")
    return ExportValidationResult(structural=structural, godot=godot)


__all__ = [
    "ExportValidationResult",
    "GodotHeadlessResult",
    "StructuralValidationResult",
    "ValidationIssue",
    "run_godot_headless_validation",
    "validate_export",
    "validate_export_directory",
]
