"""A small playable Godot 4 platformer, as text.

``level_rows`` lays out a level from building blocks: ground pieces with
pits between them, floating platforms, a start and an end. The scripts are
fixed text: ``hero.gd`` (run, jump, coyote time, a jump buffer, and which
animation plays) and ``level.gd`` (keys, camera, pits, the goal). The scene
builders put a hero, blocks, an optional background and props together.

Speeds and jump height scale with the block size, so the same level plays
the same with 16 px or 64 px blocks.

Pure text building: no Flet, no core imports.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from .godot_tileset import _quoted, _require_res, tile_map_data

VIEW_WIDTH = 1280
VIEW_HEIGHT = 720

# A level in blocks. Ground pieces: (first column, last column, top row);
# each runs down to the bottom. Platforms: (first column, last column, row).
# Made for a jump about 3.9 blocks high and about 7 blocks long at full run.
SKY_ROWS = 5
LEVEL_ROWS = 18
MAX_GAP = 4  # empty columns the hero can always clear on flat ground
MAX_RISE = 2  # rows a jump can climb onto with room to spare


@dataclass(frozen=True)
class LevelPlan:
    ground: tuple[tuple[int, int, int], ...]
    platforms: tuple[tuple[int, int, int], ...]
    spawn_column: int
    goal_column: int

    @property
    def width(self) -> int:
        return max(max(g[1] for g in self.ground), max((p[1] for p in self.platforms), default=0)) + 1

    def ground_top(self, column: int) -> int | None:
        return next((top for first, last, top in self.ground if first <= column <= last), None)

    def prop_columns(self, every: int = 8) -> tuple[int, ...]:
        """Ground columns for props: spread out, off the edges, away from the start and the end."""
        columns = []
        for first, last, _top in self.ground:
            column = first + 2
            while column <= last - 2:
                if abs(column - self.spawn_column) > 2 and abs(column - self.goal_column) > 3:
                    covered = any(p[0] - 1 <= column <= p[1] + 1 for p in self.platforms)
                    if not covered:
                        columns.append(column)
                column += every
        return tuple(columns)


# The first level is laid out by hand.
FIRST_LEVEL = LevelPlan(
    ground=((0, 24, 14), (29, 40, 14), (41, 55, 12), (71, 95, 13)),
    platforms=((8, 11, 11), (58, 61, 11), (64, 67, 10), (77, 80, 10)),
    spawn_column=3,
    goal_column=91,
)
# Kept for older callers.
GROUND, PLATFORMS = FIRST_LEVEL.ground, FIRST_LEVEL.platforms
SPAWN_COLUMN, GOAL_COLUMN = FIRST_LEVEL.spawn_column, FIRST_LEVEL.goal_column


def make_level_plan(seed: int, *, length: int = 110) -> LevelPlan:
    """A new level shape from ``seed``: the same seed always gives the same level.

    Every gap and step stays within what the hero can always jump: gaps of up
    to 4 blocks on the flat, 3 when climbing, climbs of up to 2 rows, drops of
    up to 3. Wide pits have a stepping platform in the middle.
    """
    if seed <= 0:
        return FIRST_LEVEL
    import random

    rng = random.Random(seed)
    ground: list[tuple[int, int, int]] = []
    platforms: list[tuple[int, int, int]] = []
    top = 14
    column = 0
    first = rng.randint(12, 16)
    ground.append((0, first - 1, top))
    column = first
    while column < length - 18:
        kind = rng.random()
        if kind < 0.2:
            # A wide pit: 2 empty, a 4-block stepping platform level with the ground, 2 empty.
            # A full jump from the edge lands on the platform; so does a short hop.
            platforms.append((column + 2, column + 5, top))
            column += 8
        elif kind < 0.75:
            rise = rng.choice((-3, -2, -1, 0, 0, 1, 2))
            new_top = min(15, max(10, top - rise))
            climbing = new_top < top
            column += rng.randint(2, 3 if climbing else MAX_GAP)
            top = new_top
        else:
            # A step with no gap.
            new_top = min(15, max(10, top + rng.choice((-2, -1, 1, 2))))
            top = new_top
        # Long enough that a jump from higher ground still lands on it.
        size = rng.randint(9, 16)
        ground.append((column, column + size - 1, top))
        if size >= 14 and rng.random() < 0.6:
            # A bonus platform over the ground. A jump off its end carries about 8 blocks,
            # so it ends at least 8 blocks before the edge and never sends the hero into a pit.
            left = column + rng.randint(2, size - 12)
            platforms.append((left, left + 3, top - 3))
        column += size
    end = rng.randint(1, 3)
    column += end
    ground.append((column, column + 15, top))
    return LevelPlan(
        ground=tuple(ground),
        platforms=tuple(platforms),
        spawn_column=3,
        goal_column=column + 11,
    )


@dataclass(frozen=True)
class Layout:
    rows: tuple[str, ...]  # one character per block, as tile_maker's sample keys
    tile: int
    spawn: tuple[int, int]  # pixels, the hero's feet
    goal: tuple[int, int]  # pixels, the middle of the goal marker
    props: tuple[tuple[int, int], ...]  # pixels, where each prop stands

    @property
    def width(self) -> int:
        return len(self.rows[0]) * self.tile

    @property
    def height(self) -> int:
        return len(self.rows) * self.tile


def level_rows(tile: int, plan: LevelPlan = FIRST_LEVEL) -> Layout:
    """The level at ``tile`` px per block, with sky rows on top so it fills the screen."""
    if tile <= 0:
        raise ValueError("The block size must be positive.")
    extra = max(SKY_ROWS, -(-VIEW_HEIGHT // tile) - LEVEL_ROWS)
    rows = LEVEL_ROWS + extra
    width = plan.width
    grid = [["."] * width for _ in range(rows)]
    for first, last, top in plan.ground:
        top += extra
        for row in range(top, rows):
            side_keys = "789" if row == top else "123" if row == rows - 1 else "456"
            for column in range(first, last + 1):
                side = 0 if column == first else 2 if column == last else 1
                grid[row][column] = side_keys[side]
    for first, last, row in plan.platforms:
        for column in range(first, last + 1):
            grid[row + extra][column] = "<" if column == first else ">" if column == last else "="
    spawn_top = plan.ground_top(plan.spawn_column)
    goal_top = plan.ground_top(plan.goal_column)
    if spawn_top is None or goal_top is None:
        raise ValueError("The start and the end must stand on ground.")
    props = tuple(
        (column * tile + tile // 2, (top + extra) * tile)
        for column in plan.prop_columns()
        if (top := plan.ground_top(column)) is not None
    )
    return Layout(
        rows=tuple("".join(line) for line in grid),
        tile=tile,
        spawn=(plan.spawn_column * tile + tile // 2, (spawn_top + extra) * tile),
        goal=(plan.goal_column * tile + tile // 2, (goal_top + extra) * tile - 2 * tile),
        props=props,
    )


# ------------------------------------------------------------------ scripts

HERO_SCRIPT = '''extends CharacterBody2D
## The hero: run, jump, and the animations that go with them.
##
## Plays idle, run, jump, peak, fall and land when the character has them,
## and run_start / run_stop if they exist. Speeds are in blocks, so they fit
## any block size.

signal state_changed(text: String)

@export var block := 32.0          # px per block; the level sets it

var RUN_SPEED := 8.4               # blocks a second
var ACCELERATION := 50.0
var FRICTION := 62.0
const AIR_CONTROL := 0.6           # share of ground control while in the air
var GRAVITY := 53.0
var JUMP_VELOCITY := -20.3         # about 3.9 blocks high at full press
const JUMP_CUT := 0.45             # letting go early makes a lower jump
var MAX_FALL := 30.0
const COYOTE_TIME := 0.1           # can still jump just after running off an edge
const JUMP_BUFFER := 0.12          # a jump pressed just before landing still counts
var STOP_SPEED := 4.4
var PEAK_SPEED := 3.4

@onready var sprite: AnimatedSprite2D = $Sprite

var facing := 1
var _since_floor := 0.0
var _jump_pressed_ago := 1.0
var _last_state := ""
var _airborne := false


func _ready() -> void:
	for name in ["RUN_SPEED", "ACCELERATION", "FRICTION", "GRAVITY", "JUMP_VELOCITY", "MAX_FALL", "STOP_SPEED", "PEAK_SPEED"]:
		set(name, get(name) * block)
	sprite.animation_finished.connect(_on_animation_finished)
	_play("idle")


func _physics_process(delta: float) -> void:
	var direction := Input.get_axis("move_left", "move_right")
	var on_floor := is_on_floor()
	_since_floor = 0.0 if on_floor else _since_floor + delta
	_jump_pressed_ago = 0.0 if Input.is_action_just_pressed("jump") else _jump_pressed_ago + delta
	if not on_floor:
		velocity.y = minf(velocity.y + GRAVITY * delta, MAX_FALL)
	if _jump_pressed_ago <= JUMP_BUFFER and _since_floor <= COYOTE_TIME:
		velocity.y = JUMP_VELOCITY
		_jump_pressed_ago = 1.0
		_since_floor = 1.0
	if Input.is_action_just_released("jump") and velocity.y < 0.0:
		velocity.y *= JUMP_CUT
	var control := 1.0 if on_floor else AIR_CONTROL
	if direction != 0.0:
		velocity.x = move_toward(velocity.x, direction * RUN_SPEED, ACCELERATION * control * delta)
		facing = 1 if direction > 0.0 else -1
	else:
		velocity.x = move_toward(velocity.x, 0.0, FRICTION * control * delta)
	move_and_slide()
	_animate(direction)


func _has(animation: StringName) -> bool:
	return sprite.sprite_frames.has_animation(animation)


func _animate(direction: float) -> void:
	sprite.flip_h = facing < 0
	var current := sprite.animation
	if not is_on_floor():
		_airborne = true
		if velocity.y < -PEAK_SPEED:
			_play("jump")
		elif velocity.y < PEAK_SPEED:
			_play("peak")
		else:
			_play("fall")
	elif _airborne:
		_airborne = false
		_play("run" if direction != 0.0 else "land")
	elif direction != 0.0:
		if current == "run" or (current == "run_start" and sprite.is_playing()):
			pass
		else:
			_play("run_start")
	else:
		if current in ["run", "run_start"] and absf(velocity.x) > STOP_SPEED:
			_play("run_stop")
		elif current in ["run_stop", "land"] and sprite.is_playing():
			pass
		else:
			_play("idle")
	if sprite.animation != _last_state:
		_last_state = sprite.animation
		state_changed.emit(_last_state)


func _play(animation: StringName) -> void:
	# Fall back to a move the character has: run_start → run, peak → jump, land → idle...
	var fallbacks := {"run_start": "run", "run_stop": "idle", "peak": "jump", "fall": "jump", "land": "idle", "jump": "idle", "run": "idle"}
	while not _has(animation) and fallbacks.has(String(animation)):
		animation = fallbacks[String(animation)]
	if _has(animation) and sprite.animation != animation:
		sprite.play(animation)


func _on_animation_finished() -> void:
	if sprite.animation == "run_start":
		_play("run")
	elif sprite.animation in ["run_stop", "land"]:
		_play("idle")
'''

LEVEL_SCRIPT = '''extends Node2D
## A level: keys, camera limits, falling into a pit, and the goal.
## Reaching the goal goes on to next_level; Esc goes back to the menu.

@export var level_width := 3072
@export var level_height := 736
@export_file("*.tscn") var next_level := ""
@export var level_name := ""

@onready var hero: CharacterBody2D = $Hero
@onready var camera: Camera2D = $Hero/Camera
@onready var message: Label = $Hud/Message

var _spawn := Vector2.ZERO
var _finished := false


func _enter_tree() -> void:
	_add_keys("move_left", [KEY_LEFT, KEY_A])
	_add_keys("move_right", [KEY_RIGHT, KEY_D])
	_add_keys("jump", [KEY_SPACE, KEY_W, KEY_UP])
	_add_keys("restart", [KEY_R])
	_add_keys("menu", [KEY_ESCAPE])


func _ready() -> void:
	_spawn = hero.global_position
	camera.limit_left = 0
	camera.limit_top = 0
	camera.limit_right = level_width
	camera.limit_bottom = level_height
	$Goal.body_entered.connect(_on_goal)
	message.text = level_name


func _physics_process(_delta: float) -> void:
	if Input.is_action_just_pressed("menu") and ResourceLoader.exists("res://menu.tscn"):
		get_tree().change_scene_to_file("res://menu.tscn")
	elif Input.is_action_just_pressed("restart"):
		_restart()
	elif hero.global_position.y > level_height + 160:
		_restart()   # fell into a pit


func _restart() -> void:
	hero.global_position = _spawn
	hero.velocity = Vector2.ZERO
	camera.reset_smoothing()
	_finished = false
	message.text = ""


func _on_goal(body: Node) -> void:
	if body != hero or _finished:
		return
	_finished = true
	if next_level != "":
		message.text = "Level complete!"
		await get_tree().create_timer(1.5).timeout
		if is_inside_tree():
			get_tree().change_scene_to_file(next_level)
	else:
		message.text = "You finished the game! Press R to play again, Esc for the menu."


func _add_keys(action: StringName, keys: Array) -> void:
	if not InputMap.has_action(action):
		InputMap.add_action(action)
	for key in keys:
		var event := InputEventKey.new()
		event.physical_keycode = key
		InputMap.action_add_event(action, event)
'''

MENU_SCRIPT = '''extends Control
## The menu: the game's title and one button per level.

@export var levels: PackedStringArray = []
@export var names: PackedStringArray = []

@onready var list: VBoxContainer = $Center/Box/Levels


func _ready() -> void:
	for index in levels.size():
		var button := Button.new()
		button.text = "%d.  %s" % [index + 1, names[index] if index < names.size() else "Level"]
		button.custom_minimum_size = Vector2(360, 52)
		button.add_theme_font_size_override("font_size", 22)
		button.pressed.connect(_play.bind(levels[index]))
		list.add_child(button)
	if list.get_child_count() > 0:
		list.get_child(0).grab_focus()


func _play(path: String) -> void:
	get_tree().change_scene_to_file(path)
'''


# ------------------------------------------------------------------- scenes


def project_file(title: str, main_scene: str = "res://level.tscn") -> str:
    return "\n".join(
        [
            "config_version=5",
            "",
            "[application]",
            "",
            f"config/name={_quoted(title)}",
            f"run/main_scene={_quoted(main_scene)}",
            'config/features=PackedStringArray("4.4")',
            "",
            "[display]",
            "",
            f"window/size/viewport_width={VIEW_WIDTH}",
            f"window/size/viewport_height={VIEW_HEIGHT}",
            'window/stretch/mode="canvas_items"',
            "",
            "[physics]",
            "",
            "common/physics_ticks_per_second=120",
            "",
            "[rendering]",
            "",
            "environment/defaults/default_clear_color=Color(0.16, 0.13, 0.3, 1)",
            "",
        ]
    )


@dataclass(frozen=True)
class HeroShape:
    frame_height: int  # px, the height of one frame
    feet_row: int  # px from the frame's top to the hero's feet
    body_width: int
    body_height: int


def hero_scene(frames_path: str, shape: HeroShape) -> str:
    """The hero: body, collision box with the feet at the origin, sprite and camera."""
    _require_res(frames_path)
    sprite_y = shape.frame_height / 2 - shape.feet_row
    return "\n".join(
        [
            "[gd_scene load_steps=4 format=3]",
            "",
            '[ext_resource type="Script" path="res://scripts/hero.gd" id="1_hero"]',
            f'[ext_resource type="SpriteFrames" path={_quoted(frames_path)} id="2_frames"]',
            "",
            '[sub_resource type="RectangleShape2D" id="RectangleShape2D_body"]',
            f"size = Vector2({shape.body_width}, {shape.body_height})",
            "",
            '[node name="Hero" type="CharacterBody2D"]',
            "floor_snap_length = 8.0",
            'script = ExtResource("1_hero")',
            "",
            '[node name="Sprite" type="AnimatedSprite2D" parent="."]',
            f"position = Vector2(0, {sprite_y:g})",
            'sprite_frames = ExtResource("2_frames")',
            'animation = &"idle"',
            "",
            '[node name="Shape" type="CollisionShape2D" parent="."]',
            f"position = Vector2(0, {-shape.body_height / 2:g})",
            'shape = SubResource("RectangleShape2D_body")',
            "",
            '[node name="Camera" type="Camera2D" parent="."]',
            f"position = Vector2(0, {-round(shape.body_height * 0.85)})",
            "position_smoothing_enabled = true",
            "position_smoothing_speed = 6.0",
            "",
        ]
    )


@dataclass(frozen=True)
class PlacedProp:
    scene: str  # res:// path of the prop's scene
    x: int
    y: int


def level_scene(
    layout: Layout,
    tileset_path: str,
    *,
    title: str,
    background_path: str | None = None,
    props: tuple[PlacedProp, ...] = (),
    next_level: str = "",
    level_name: str = "",
) -> str:
    """The level: background, blocks, props, goal, hero and the help text."""
    _require_res(tileset_path)
    resources = [
        '[ext_resource type="Script" path="res://scripts/level.gd" id="1_level"]',
        f'[ext_resource type="TileSet" path={_quoted(tileset_path)} id="2_tiles"]',
        '[ext_resource type="PackedScene" path="res://hero.tscn" id="3_hero"]',
    ]
    if background_path:
        _require_res(background_path)
        resources.append(f'[ext_resource type="PackedScene" path={_quoted(background_path)} id="4_background"]')
    scenes = sorted({prop.scene for prop in props})
    for index, scene in enumerate(scenes, start=1):
        _require_res(scene)
        resources.append(f'[ext_resource type="PackedScene" path={_quoted(scene)} id="p{index}_prop"]')
    ids = {scene: f"p{index}_prop" for index, scene in enumerate(scenes, start=1)}
    data = base64.b64encode(tile_map_data(layout.rows)).decode("ascii")
    goal_half = layout.tile * 2
    lines = [
        f"[gd_scene load_steps={len(resources) + 4} format=3]",
        "",
        *resources,
        "",
        '[sub_resource type="Gradient" id="Gradient_sky"]',
        "colors = PackedColorArray(0.16, 0.13, 0.3, 1, 0.93, 0.6, 0.38, 1)",
        "",
        '[sub_resource type="GradientTexture2D" id="GradientTexture2D_sky"]',
        'gradient = SubResource("Gradient_sky")',
        "fill_from = Vector2(0, 0)",
        "fill_to = Vector2(0, 1)",
        "",
        '[sub_resource type="RectangleShape2D" id="RectangleShape2D_goal"]',
        f"size = Vector2({layout.tile * 1.5:g}, {goal_half * 2})",
        "",
        '[sub_resource type="LabelSettings" id="LabelSettings_hud"]',
        "font_size = 20",
        "outline_size = 6",
        "outline_color = Color(0, 0, 0, 0.8)",
        "",
        '[node name="Level" type="Node2D"]',
        'script = ExtResource("1_level")',
        f"level_width = {layout.width}",
        f"level_height = {layout.height}",
        f"next_level = {_quoted(next_level)}",
        f"level_name = {_quoted(level_name)}",
        "",
        '[node name="Sky" type="CanvasLayer" parent="."]',
        "layer = -10",
        "",
        '[node name="Gradient" type="TextureRect" parent="Sky"]',
        "anchors_preset = 15",
        "anchor_right = 1.0",
        "anchor_bottom = 1.0",
        'texture = SubResource("GradientTexture2D_sky")',
        "expand_mode = 1",
        "",
    ]
    if background_path:
        lines += [
            '[node name="Background" parent="." instance=ExtResource("4_background")]',
            f"position = Vector2(0, {layout.height - VIEW_HEIGHT})",
            "",
        ]
    lines += [
        '[node name="Blocks" type="TileMapLayer" parent="."]',
        f'tile_map_data = PackedByteArray("{data}")',
        'tile_set = ExtResource("2_tiles")',
        "",
        '[node name="Props" type="Node2D" parent="."]',
        "",
    ]
    for number, prop in enumerate(props, start=1):
        lines += [
            f'[node name="Prop{number}" parent="Props" instance=ExtResource("{ids[prop.scene]}")]',
            f"position = Vector2({prop.x}, {prop.y})",
            "",
        ]
    lines += [
        '[node name="Goal" type="Area2D" parent="."]',
        f"position = Vector2({layout.goal[0]}, {layout.goal[1]})",
        "",
        '[node name="Shape" type="CollisionShape2D" parent="Goal"]',
        'shape = SubResource("RectangleShape2D_goal")',
        "",
        '[node name="Marker" type="ColorRect" parent="Goal"]',
        f"offset_left = {-layout.tile / 4:g}",
        f"offset_top = {-goal_half}",
        f"offset_right = {layout.tile / 4:g}",
        f"offset_bottom = {goal_half}",
        "color = Color(0.95, 0.78, 0.25, 0.85)",
        "",
        '[node name="Hero" parent="." instance=ExtResource("3_hero")]',
        f"position = Vector2({layout.spawn[0]}, {layout.spawn[1]})",
        f"block = {layout.tile}.0",
        "",
        '[node name="Hud" type="CanvasLayer" parent="."]',
        "",
        '[node name="Help" type="Label" parent="Hud"]',
        "offset_left = 24.0",
        "offset_top = 18.0",
        "offset_right = 1200.0",
        "offset_bottom = 50.0",
        f'text = {_quoted(title + "     Arrows or A/D: run     Space: jump     R: start again     Esc: menu")}',
        'label_settings = SubResource("LabelSettings_hud")',
        "",
        '[node name="Message" type="Label" parent="Hud"]',
        "offset_left = 24.0",
        "offset_top = 52.0",
        "offset_right = 1200.0",
        "offset_bottom = 90.0",
        'label_settings = SubResource("LabelSettings_hud")',
        "",
    ]
    return "\n".join(lines)


def menu_scene(title: str, levels: list[tuple[str, str]]) -> str:
    """The first screen: the title and a button per level, as (name, res:// path)."""
    for _name, path in levels:
        _require_res(path)
    paths = ", ".join(_quoted(path) for _name, path in levels)
    names = ", ".join(_quoted(name) for name, _path in levels)
    return "\n".join(
        [
            "[gd_scene load_steps=4 format=3]",
            "",
            '[ext_resource type="Script" path="res://scripts/menu.gd" id="1_menu"]',
            "",
            '[sub_resource type="Gradient" id="Gradient_sky"]',
            "colors = PackedColorArray(0.16, 0.13, 0.3, 1, 0.93, 0.6, 0.38, 1)",
            "",
            '[sub_resource type="GradientTexture2D" id="GradientTexture2D_sky"]',
            'gradient = SubResource("Gradient_sky")',
            "fill_from = Vector2(0, 0)",
            "fill_to = Vector2(0, 1)",
            "",
            '[node name="Menu" type="Control"]',
            "layout_mode = 3",
            "anchors_preset = 15",
            "anchor_right = 1.0",
            "anchor_bottom = 1.0",
            'script = ExtResource("1_menu")',
            f"levels = PackedStringArray({paths})",
            f"names = PackedStringArray({names})",
            "",
            '[node name="Sky" type="TextureRect" parent="."]',
            "layout_mode = 1",
            "anchors_preset = 15",
            "anchor_right = 1.0",
            "anchor_bottom = 1.0",
            'texture = SubResource("GradientTexture2D_sky")',
            "expand_mode = 1",
            "",
            '[node name="Center" type="CenterContainer" parent="."]',
            "layout_mode = 1",
            "anchors_preset = 15",
            "anchor_right = 1.0",
            "anchor_bottom = 1.0",
            "",
            '[node name="Box" type="VBoxContainer" parent="Center"]',
            "layout_mode = 2",
            "theme_override_constants/separation = 24",
            "",
            '[node name="Title" type="Label" parent="Center/Box"]',
            "layout_mode = 2",
            f"text = {_quoted(title)}",
            "horizontal_alignment = 1",
            "theme_override_font_sizes/font_size = 48",
            "",
            '[node name="Levels" type="VBoxContainer" parent="Center/Box"]',
            "layout_mode = 2",
            "theme_override_constants/separation = 10",
            "",
        ]
    )


__all__ = [
    "HERO_SCRIPT",
    "HeroShape",
    "FIRST_LEVEL",
    "LEVEL_SCRIPT",
    "LevelPlan",
    "MENU_SCRIPT",
    "Layout",
    "PlacedProp",
    "VIEW_HEIGHT",
    "VIEW_WIDTH",
    "hero_scene",
    "level_rows",
    "level_scene",
    "make_level_plan",
    "menu_scene",
    "project_file",
]
