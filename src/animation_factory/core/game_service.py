"""Make a game: from a plan to a Godot project you can play.

:func:`make_game` runs the whole chain with the tools the other screens
use, and skips any part that is already made, so pressing Make again after
a problem carries on where it stopped:

1. Hero — the character, drawn from the plan's look (or the user's picture).
2. Moves — Idle, Run and Jump, each one sprite sheet cut into frames.
3. World — the building blocks, two background layers and props.
4. Game — :func:`write_game` puts it all in a Godot project, and
   :func:`build_game` packs that into a game that opens with a double-click.

Everything goes to ``exports/game/<title>/`` in the project: the game itself
(``<Title>.app`` on a Mac) and ``Project files/``, the project to open in the
engine and change. The engine is used only through :mod:`.godot_engine`.

No Flet imports.
"""

from __future__ import annotations

import shutil
import statistics
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from ..processing import godot_game, sound
from ..processing.godot_resources import GodotAnimationSpec, GodotFrameSpec, build_sprite_frames_tres
from ..utils.files import atomic_write_json, atomic_write_text, slugify
from . import audio_generation, character_art_service, character_service, godot_engine, map_service, pipeline_service, processing_service
from .constants import EXPORTS_DIR
from .game_plan import GamePlan, GameSpec, LevelSpec, plan_level, spec_from_plan
from .generation_service import GenerationBlocked, GenerationError, ImageGenerator
from .models import Character, Project
from .pipeline_service import ClipRecipe, SheetRecipe
from .project_manager import ProjectManager, ProjectValidationError

GAME_DIR = "game"
GAME_FILE = "game.json"
PROJECT_DIR = "Project files"
AI_AUDIO_DIR = "AI audio"  # sounds the AI made: kept, so each is paid for once
ENGINE = godot_engine  # the engine games are written for
Log = Callable[[str], None]

_SAME_LOOK = (
    "In every pose the character looks exactly as in the attached image: the same face, clothes and colours, "
    "and the same things held in the same hands."
)


@dataclass(frozen=True)
class Move:
    name: str
    frames: int
    fps: int
    loop: bool
    motion: str


MOVES: tuple[Move, ...] = (
    Move("Idle", 4, 6, True, "standing idle facing right, breathing slowly with small natural shifts of weight, one pose per frame"),
    Move(
        "Run", 8, 14, True,
        "running at full speed to the right, one full run cycle: knees driving up, arms pumping, long strides, "
        "one pose per frame",
    ),
    Move(
        "Jump", 8, 12, False,
        "jumping up and landing, facing right, one pose per frame in this order: 1 crouching low to jump, "
        "2 pushing off the ground with the legs straightening and arms swinging up, 3 rising in the air with "
        "the knees pulled up, 4 at the top of the jump, body tucked, 5 starting to fall with the legs reaching "
        "down, 6 falling with both legs down ready to land, 7 landing in a deep crouch, 8 standing up again",
    ),
)
# The 8 jump poses split into the four animations the hero script plays.
JUMP_PARTS = (("jump", (2, 3), 12.0, False), ("peak", (4,), 1.0, True), ("fall", (5, 6), 10.0, False), ("land", (7, 8), 14.0, False))
STEPS = (("hero", "Hero"), ("idle", "Idle"), ("run", "Run"), ("jump", "Jump"), ("world", "World"), ("feel", "Feeling"), ("game", "Game"))


class GameCancelled(Exception):
    """The user stopped the run."""


@dataclass
class GameResult:
    folder: Path
    title: str
    animations: dict[str, int]  # game animation → frame count
    notes: list[str] = field(default_factory=list)
    preview: Path | None = None  # a picture of the first level, if the map made one
    levels: list = field(default_factory=list)  # LevelResult per level, in order
    playable: Path | None = None  # the game that opens with a double-click, once built

    @property
    def project_file(self) -> Path:
        return self.folder / "project.godot"


# ---------------------------------------------------------------- frames


def _ink(image: Image.Image) -> tuple[int, int, int, int] | None:
    return image.getchannel("A").point(lambda a: 255 if a > 127 else 0).getbbox()


def _height(image: Image.Image) -> int:
    box = _ink(image)
    return 0 if box is None else box[3] - box[1]


def _find_animation(character: Character, name: str):
    return next((a for a in character.animations if a.name.casefold() == name.casefold() and a.frames), None)


def _frames(project: Project, character: Character, name: str) -> list[Image.Image]:
    animation = _find_animation(character, name)
    if animation is None:
        return []
    final = processing_service.load_final_frames(project, character.id, animation.id)
    return [frame.image.convert("RGBA") for frame in final.frames]


def _place(image: Image.Image, scale: float, canvas: tuple[int, int], feet_row: int) -> Image.Image:
    """Scale the pose and stand its feet on ``feet_row``, keeping it centred."""
    if abs(scale - 1.0) > 0.005:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)
    box = _ink(image)
    out = Image.new("RGBA", canvas, (0, 0, 0, 0))
    bottom = box[3] if box else image.height
    x, y = (canvas[0] - image.width) // 2, feet_row - bottom
    # alpha_composite needs the source inside the canvas: crop what sticks out.
    left, top = max(0, -x), max(0, -y)
    right, lower = min(image.width, canvas[0] - x), min(image.height, canvas[1] - y)
    if right > left and lower > top:
        out.alpha_composite(image.crop((left, top, right, lower)), (x + left, y + top))
    return out


@dataclass
class HeroFrames:
    animations: dict[str, tuple[list[Image.Image], float, bool]]  # name → frames, fps, loop
    shape: godot_game.HeroShape


def hero_frames(project: Project, character: Character) -> HeroFrames:
    """The hero's moves as game animations, all the same size with the feet on one row."""
    found = {move.name: _frames(project, character, move.name) for move in MOVES}
    standing = found["Idle"] or found["Run"]
    if not standing:
        raise ProjectValidationError(f"{character.name} needs an Idle or a Run clip with frames first.")
    canvas = standing[0].size
    reference = statistics.median(_height(f) for f in standing) or canvas[1]
    feet_row = max((_ink(f) or (0, 0, 0, canvas[1] - 2))[3] for f in standing)
    feet_row = min(feet_row, canvas[1] - 1)
    animations: dict[str, tuple[list[Image.Image], float, bool]] = {}

    def add(name: str, images: list[Image.Image], scale: float, fps: float, loop: bool) -> None:
        animations[name] = ([_place(image, scale, canvas, feet_row) for image in images], fps, loop)

    def clip_fps(move: Move) -> float:
        animation = _find_animation(character, move.name)
        return float(animation.fps) if animation is not None else float(move.fps)

    by_name = {move.name: move for move in MOVES}
    if found["Idle"]:
        add("idle", found["Idle"], 1.0, clip_fps(by_name["Idle"]), True)
    if found["Run"]:
        run_height = statistics.median(_height(f) for f in found["Run"]) or reference
        scale = reference / run_height
        add("run", found["Run"], scale if abs(scale - 1.0) > 0.08 else 1.0, clip_fps(by_name["Run"]), True)
    if not found["Idle"]:
        add("idle", found["Run"][:1], 1.0, 1.0, True)
    jump = found["Jump"]
    if len(jump) == 8:
        scale = reference / (_height(jump[7]) or reference)  # the last pose stands, like idle
        for name, poses, fps, loop in JUMP_PARTS:
            add(name, [jump[number - 1] for number in poses], scale, fps, loop)
    elif jump:
        add("jump", jump, 1.0, clip_fps(by_name["Jump"]), False)
    shape = godot_game.HeroShape(
        frame_height=canvas[1],
        feet_row=feet_row,
        body_width=max(8, round(reference * 0.26)),
        body_height=max(16, round(reference * 0.89)),
    )
    return HeroFrames(animations, shape)


# ------------------------------------------------------------------ write


def game_folder(project: Project, title: str) -> Path:
    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    return Path(project.directory) / EXPORTS_DIR / GAME_DIR / slugify(title, fallback="game")


def project_folder(project: Project, title: str) -> Path:
    """The engine project inside the game's folder: open it in the engine to change the game."""
    return game_folder(project, title) / PROJECT_DIR


def playable(project: Project, game: GameSpec) -> Path | None:
    """The game that opens with a double-click, if it has been built."""
    path = ENGINE.playable_path(game_folder(project, game.title), game.title)
    return path if path.exists() else None


def game_file(project: Project) -> Path:
    if project.directory is None:
        raise ProjectValidationError("The project is not bound to a folder.")
    return Path(project.directory) / GAME_FILE


def load_game(project: Project) -> GameSpec | None:
    """The project's game, or None when it has none (or the file can't be read)."""
    path = game_file(project)
    if not path.is_file():
        return None
    try:
        return GameSpec.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_game(project: Project, game: GameSpec) -> Path:
    path = game_file(project)
    atomic_write_json(path, game.model_dump(mode="json"))
    return path


def _save(path: Path, image: Image.Image) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    image.save(tmp, format="PNG")
    tmp.replace(path)


README = """{title}

Made with Komaya.

How to play
Double-click {title} in the folder above this one. Or open this folder in
Godot 4 (free, godotengine.org): press Import, pick project.godot, then Play.

Pick a level in the menu. Arrows or A/D run, Space jumps (hold it for a higher
jump), R starts the level again, M turns sound off, Esc goes back to the menu. Reach the gold bar
at the far right to go on to the next level.

What is inside
- menu.tscn: the first screen, with a button per level.
- levels/: one scene per level. Drag blocks, props and the hero around in Godot to change them.
- hero.tscn and scripts/hero.gd: the hero. Speeds and jump height are at the top of the script.
- scripts/feel.gd and sounds/: sounds, music and small effects. M turns sound off in the game.
- characters/hero: the hero's frames.
- tilesets: each level's building blocks, background layers and props.
"""


@dataclass
class LevelResult:
    name: str
    scene: Path
    preview: Path | None


def _write_feel(folder: Path, game: GameSpec, say: Log) -> None:
    """Sounds, music and the effects' pictures, as the game's Feeling settings say."""
    feel = game.feel
    sounds_on = feel.sounds and feel.sound_volume > 0
    music_on = feel.music and feel.music_volume > 0
    voice_on = feel.voice and feel.sound_volume > 0 and _has_ai(folder.parent / AI_AUDIO_DIR, AI_SOUNDS["voice"])
    say("Feeling: adding sounds, music and effects…")
    atomic_write_text(
        folder / "scripts" / "feel.gd",
        godot_game.feel_script(
            sounds=sounds_on,
            music=music_on,
            effects=feel.effects,
            dust=feel.dust,
            shake=feel.shake,
            flames=feel.flames,
            sound_db=sound_volume_db(feel.sound_volume),
            music_db=music_volume_db(feel.music_volume),
            shake_px=shake_pixels(feel.shake_strength),
            voice=voice_on,
        ),
    )
    sounds = folder / "sounds"
    ai = folder.parent / AI_AUDIO_DIR
    if sounds_on:
        if feel.sound_source == "ai" and _has_ai(ai, AI_SOUNDS["sounds"]):
            sounds.mkdir(parents=True, exist_ok=True)
            for name in AI_SOUNDS["sounds"]:
                shutil.copyfile(ai / f"{name}.wav", sounds / f"{name}.wav")
        else:
            if feel.sound_source == "ai":
                say("Feeling: the AI sounds are not made yet, so Komaya's own are used.")
            made = sound.game_sounds()
            for number, data in enumerate(made.steps, start=1):
                _write_bytes(sounds / f"step_{number}.wav", data)
            _write_bytes(sounds / "jump.wav", made.jump)
            _write_bytes(sounds / "land.wav", made.land)
    if music_on:
        if feel.music_source == "ai" and _has_ai(ai, AI_SOUNDS["music"]):
            sounds.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ai / "music.wav", sounds / "music.wav")
        else:
            if feel.music_source == "ai":
                say("Feeling: the AI music is not made yet, so Komaya's own tune is used.")
            _write_bytes(sounds / "music.wav", sound.to_wav(_tune(game)))
    if voice_on:
        sounds.mkdir(parents=True, exist_ok=True)
        for name in AI_SOUNDS["voice"]:
            shutil.copyfile(ai / f"{name}.wav", sounds / f"{name}.wav")
    if feel.effects:
        _save(folder / "effects" / "dust.png", godot_game.soft_dot())
    say("Feeling: done.")


# How the Feeling screen's 0-100 settings become numbers in the game.
def sound_volume_db(level: int) -> float:
    """Added to every short sound: 80 (the default) keeps them as made."""
    return (level - 80) * 0.25


def music_volume_db(level: int) -> float:
    """The music's loudness: 50 (the default) is -10 dB, 100 is full."""
    return -20.0 + level * 0.2


def shake_pixels(strength: int) -> float:
    """How far the camera moves at the hardest landing: 50 (the default) is 7 px."""
    return round(strength * 0.14, 1)


def music_mood(game: GameSpec) -> str:
    """The chosen music style, or the first level's place when none is chosen."""
    if game.feel.music_style != "place":
        return game.feel.music_style
    return place_mood(game)


def place_mood(game: GameSpec) -> str:
    """The mood the first level's place asks for."""
    first = game.levels[0]
    return sound.mood_for(f"{first.place_label} {first.place}")


def _tune_seed(game: GameSpec) -> int:
    return sum(ord(c) for c in game.title) * 7 + game.feel.tune


def _tune(game: GameSpec):
    return sound.tune(music_mood(game), _tune_seed(game), speed=game.feel.music_speed / 100)


LISTEN = ("step", "jump", "land", "music", "voice_jump", "voice_land", "voice_win")
_LISTEN_BASE_DB = {"step": -8.0, "jump": -4.0, "land": 0.0, "voice_jump": -2.0, "voice_land": -2.0, "voice_win": -2.0}


def listen(game: GameSpec, what: str, ai_folder: Path | None = None) -> bytes:
    """One of the game's sounds, or its tune, as WAV bytes at the volume it plays at in the game.

    The AI's version is used when the game is set to use it and ``ai_folder`` has it.
    """
    if what not in LISTEN:
        raise ValueError(f"No sound called {what}.")
    feel = game.feel
    file = {"step": "step_1"}.get(what, what)
    wants_ai = (
        what.startswith("voice_")
        or (what == "music" and feel.music_source == "ai")
        or (what in ("step", "jump", "land") and feel.sound_source == "ai")
    )
    samples = None
    if wants_ai and ai_folder is not None and (ai_folder / f"{file}.wav").is_file():
        samples = sound.from_wav((ai_folder / f"{file}.wav").read_bytes())
    elif what.startswith("voice_"):
        raise ValueError("The hero's voice is not made yet. Press Make with AI first.")
    if what == "music":
        samples = _tune(game) if samples is None else samples
        db = music_volume_db(feel.music_volume)
    else:
        if samples is None:
            samples = {"step": sound.step, "jump": sound.jump, "land": sound.land}[what]()
        db = _LISTEN_BASE_DB[what] + sound_volume_db(feel.sound_volume)
    return sound.to_wav(samples * 10 ** (db / 20))


# ----------------------------------------------------------- AI audio

# What the AI makes for each part, by file name.
AI_SOUNDS: dict[str, tuple[str, ...]] = {
    "sounds": ("step_1", "step_2", "jump", "land"),
    "voice": ("voice_jump", "voice_land", "voice_win"),
    "music": ("music",),
}
AI_PARTS = tuple(AI_SOUNDS)
_STYLE_PROMPTS = {
    "ancient": "an old Egyptian feel: oud, ney flute and frame drums, in the hijaz scale",
    "dark": "a dark, tense feel: low strings, a slow pulse and soft drums",
    "bright": "a bright, happy feel: plucked strings, light percussion and a cheerful melody",
    "calm": "a calm, gentle feel: soft pads, harp and a slow melody",
}


def ai_audio_folder(project: Project, title: str) -> Path:
    return game_folder(project, title) / AI_AUDIO_DIR


def _has_ai(folder: Path, names: tuple[str, ...]) -> bool:
    return all((folder / f"{name}.wav").is_file() for name in names)


def ai_made(project: Project, game: GameSpec) -> set[str]:
    """Which parts (sounds, voice, music) the AI has made for this game."""
    folder = ai_audio_folder(project, game.title)
    return {part for part, names in AI_SOUNDS.items() if _has_ai(folder, names)}


def ai_prompts(game: GameSpec) -> dict[str, tuple[str, float]]:
    """What to ask the AI for each sound: words, and how many seconds."""
    place = game.levels[0].place.strip().rstrip(".")
    look = game.hero_look.strip().rstrip(".")
    if len(look) > 160:
        look = look[:160].rsplit(" ", 1)[0]
    hero = f"{game.hero_name}, {look}"
    plain = "Only this one sound, close and dry, no music, no talking."
    return {
        "step_1": (f"One soft footstep on the ground of {place}, a small game hero running. {plain}", 0.5),
        "step_2": (f"One light footstep on the ground of {place}, the other foot of a small game hero running. {plain}", 0.5),
        "jump": (f"A quick, light whoosh as a game hero jumps up into the air. {plain}", 0.6),
        "land": (f"A soft thud as a game hero lands on the ground of {place} after a jump. {plain}", 0.7),
        "voice_jump": (f"A short breathy effort sound, like 'hup', from {hero}, as they jump. One voice, no words, no music.", 0.6),
        "voice_land": (f"A short 'oof' from {hero}, after landing hard from a big fall. One voice, no words, no music.", 0.6),
        "voice_win": (f"A short happy cheer, like 'yes!', from {hero}, after reaching the goal. One voice, no music.", 1.2),
    }


def ai_music_prompt(game: GameSpec) -> str:
    mood = music_mood(game)
    bpm = round(sound.tempo(mood) * game.feel.music_speed / 100)
    return (
        f"Instrumental background music for a 2D platform video game set in {game.levels[0].place.strip().rstrip('.')}, "
        f"with {_STYLE_PROMPTS.get(mood, _STYLE_PROMPTS['calm'])}. About {bpm} beats per minute. "
        "Steady and not too busy, so it can play for a long time and loop; no vocals."
    )


def make_ai_audio(
    manager: ProjectManager,
    project: Project,
    request: dict,
    generator: ImageGenerator | None = None,
    *,
    attempts: int = 3,
    log: Log | None = None,
    cancel_event: threading.Event | None = None,
    client: audio_generation.AudioClient | None = None,
) -> GameResult | None:
    """Ask the AI for the chosen parts, keep them, switch the game to them and put it together again.

    ``request`` is ``{"parts": [...], "changes": {...}}``: which of sounds, voice
    and music to make, and any other Feeling changes waiting to go in.
    """
    say = log or (lambda _message: None)
    game = load_game(project)
    if game is None:
        raise ProjectValidationError("Make the game first.")
    parts = [part for part in request.get("parts", ()) if part in AI_SOUNDS]
    if not parts:
        raise ValueError("Choose what the AI should make.")
    changes = dict(request.get("changes", {}))
    game.feel = game.feel.model_copy(update=changes)
    client = client or audio_generation.make_client()
    folder = ai_audio_folder(project, game.title)
    folder.mkdir(parents=True, exist_ok=True)
    prompts = ai_prompts(game)
    words = {
        "step_1": "footsteps", "step_2": "footsteps", "jump": "a jump", "land": "a landing",
        "voice_jump": f"{game.hero_name}'s jump voice", "voice_land": f"{game.hero_name}'s 'oof'",
        "voice_win": f"{game.hero_name}'s cheer", "music": "the music (this takes up to a minute)",
    }
    for part in parts:
        for name in AI_SOUNDS[part]:
            if cancel_event is not None and cancel_event.is_set():
                raise GameCancelled("Stopped. The sounds made so far are kept.")
            say(f"Feeling: asking the AI for {words[name]}…")
            if name == "music":
                samples = audio_generation.make_music(client, ai_music_prompt(game), 60, seed=_tune_seed(game))
            else:
                text, seconds = prompts[name]
                samples = audio_generation.make_sound(client, text, seconds)
            _write_bytes(folder / f"{name}.wav", sound.to_wav(samples))
        changes.update({"sounds": {"sound_source": "ai", "sounds": True}, "voice": {"voice": True}, "music": {"music_source": "ai", "music": True}}[part])
    return update_feel(manager, project, changes, log=say)


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _dust_color(tileset: Path) -> tuple[int, int, int] | None:
    """The ground's own colour, lightened: dust looks like it came off the blocks."""
    try:
        with Image.open(tileset) as image:
            small = image.convert("RGBA").resize((32, 32))
    except OSError:
        return None
    pixels = [p for p in small.getdata() if p[3] > 200]
    if not pixels:
        return None
    mean = [sum(p[i] for p in pixels) / len(pixels) for i in range(3)]
    return tuple(round(c + (255 - c) * 0.3) for c in mean)


def write_game(
    project: Project,
    character: Character,
    game: GameSpec,
    *,
    log: Log | None = None,
) -> GameResult:
    """Write a Godot project with the hero, every level and a menu. Komaya's own folders in it are rebuilt."""
    say = log or (lambda _message: None)
    folder = project_folder(project, game.title)
    recipes = [map_recipe_for(level, game.style, project, character) for level in game.levels]
    for level, recipe in zip(game.levels, recipes):
        if not (map_service.export_folder(project, recipe) / f"{recipe.slug}.tres").is_file():
            raise ProjectValidationError(f"The level {level.name} has not been made yet.")
    frames = hero_frames(project, character)  # before anything is removed: no frames, no changes
    folder.mkdir(parents=True, exist_ok=True)
    for owned in (folder / "characters" / "hero", folder / "tilesets", folder / "levels", folder / "sounds", folder / "effects"):
        if owned.exists():
            shutil.rmtree(owned)
    old_single = folder / "level.tscn"  # games written before there were levels
    if old_single.is_file():
        old_single.unlink()
    _write_feel(folder, game, say)
    say("Game: fitting the hero's frames…")
    specs = []
    for name, (images, fps, loop) in frames.animations.items():
        paths = []
        for number, image in enumerate(images, start=1):
            relative = f"characters/hero/{name}/{name}_{number:02d}.png"
            _save(folder / relative, image)
            paths.append(GodotFrameSpec(f"res://{relative}"))
        specs.append(GodotAnimationSpec(name, fps, loop, tuple(paths)))
    atomic_write_text(folder / "characters" / "hero" / "hero_frames.tres", build_sprite_frames_tres(specs))
    atomic_write_text(folder / "scripts" / "hero.gd", godot_game.HERO_SCRIPT)
    atomic_write_text(folder / "scripts" / "level.gd", godot_game.LEVEL_SCRIPT)
    atomic_write_text(folder / "hero.tscn", godot_game.hero_scene("res://characters/hero/hero_frames.tres", frames.shape))

    levels: list[LevelResult] = []
    scenes = [f"res://levels/level_{number:02d}.tscn" for number in range(1, len(game.levels) + 1)]
    maps: list[str] = []
    for index, (level, recipe) in enumerate(zip(game.levels, recipes)):
        say(f"Game: writing level {index + 1}, {level.name}…")
        shutil.copytree(map_service.export_folder(project, recipe), folder / "tilesets" / recipe.slug, dirs_exist_ok=True)
        layout = godot_game.level_rows(recipe.tile_size, godot_game.make_level_plan(level.seed))
        res = f"res://tilesets/{recipe.slug}"
        props_folder = folder / "tilesets" / recipe.slug / "props"
        prop_scenes = sorted(p.name for p in props_folder.glob("*.tscn")) if props_folder.is_dir() else []
        placed = tuple(
            godot_game.PlacedProp(f"{res}/props/{prop_scenes[i % len(prop_scenes)]}", x, y)
            for i, (x, y) in enumerate(layout.props)
        ) if prop_scenes else ()
        background = folder / "tilesets" / recipe.slug / "background" / "background.tscn"
        scene = folder / scenes[index].removeprefix("res://")
        atomic_write_text(
            scene,
            godot_game.level_scene(
                layout,
                f"{res}/{recipe.slug}.tres",
                title=game.title,
                background_path=f"{res}/background/background.tscn" if background.is_file() else None,
                props=placed,
                next_level=scenes[index + 1] if index + 1 < len(scenes) else "",
                level_name=f"Level {index + 1}: {level.name}",
                dust_color=_dust_color(map_service.export_folder(project, recipe) / f"{recipe.slug}.png"),
            ),
        )
        maps.append(f"Level {index + 1}: {level.name}\n" + "\n".join(layout.rows))
        preview = map_service.work_folder(project, recipe) / map_service.PREVIEW_NAME
        levels.append(LevelResult(level.name, scene, preview if preview.is_file() else None))
    menu = [(l.name, s) for l, s in zip(game.levels, scenes)]
    atomic_write_text(folder / "scripts" / "menu.gd", godot_game.menu_script(menu))
    atomic_write_text(folder / "menu.tscn", godot_game.menu_scene(game.title, menu))
    atomic_write_text(folder / "project.godot", godot_game.project_file(game.title, "res://menu.tscn"))
    atomic_write_text(folder / "README.txt", README.format(title=game.title))
    atomic_write_text(folder / "level_map.txt", "\n\n".join(maps) + "\n")
    notes = []
    missing = [name for name in ("run", "jump") if name not in frames.animations]
    if missing:
        notes.append("The hero has no " + " or ".join(missing) + " frames yet, so the game uses what there is.")
    say(f"Game: saved {game.title} with {len(levels)} level{'s' if len(levels) != 1 else ''}.")
    return GameResult(
        folder=folder,
        title=game.title,
        animations={name: len(images) for name, (images, _fps, _loop) in frames.animations.items()},
        notes=notes,
        preview=levels[0].preview,
        levels=levels,
    )


# -------------------------------------------------------------------- run


def map_recipe_for(level: LevelSpec, style: str, project: Project, character: Character | None) -> map_service.MapRecipe:
    tile = min((16, 32, 48, 64), key=lambda size: abs(size - max(16, project.frame_height // 4)))
    return map_service.MapRecipe(
        name=level.name,
        place=level.place,
        style_prompt=style,
        tile_size=tile,
        style_references=list(character.reference_images[:1]) if character else [],
        far_scenery=level.far,
        middle_scenery=level.middle,
        props=level.props,
        prop_height=4 if tile <= 32 else 3,
    )


def clip_recipe_for(game: GameSpec, project: Project, character: Character, move: Move) -> ClipRecipe:
    return ClipRecipe(
        character=character.name,
        animation=move.name,
        fps=move.fps,
        loop=move.loop,
        frame_width=project.frame_width,
        frame_height=project.frame_height,
        style_prompt=game.style,
        references=list(character.reference_images[:1]),
        sheet=SheetRecipe(motion=f"{move.motion}. {_SAME_LOOK}", frame_count=move.frames),
    )


def _hero(
    project: Project, game: GameSpec, generator: ImageGenerator | None, attempts: int, say: Log
) -> Character:
    character = next((c for c in project.characters if c.name.casefold() == game.hero_name.casefold()), None)
    if character is None:
        character = character_service.add_character(
            project, name=game.hero_name, description=game.hero_look, art_style=game.style
        )
        say(f"Hero: added {character.name}.")
    if character.reference_images:
        say(f"Hero: using {character.name}'s picture.")
        return character
    if game.hero_picture:
        say("Hero: using your picture.")
        character_service.import_reference_images(project, character.id, [game.hero_picture])
        return character_service.get_character(project, character.id)
    if generator is None:
        raise GenerationError("The hero has no picture yet, and drawing is off.")
    say(f"Hero: drawing {character.name}…")
    art = character_art_service.generate_character_art(
        project, character.id, game.hero_look, generator, style=game.style, attempts=attempts
    )
    character_art_service.use_character_art(project, character.id, art)
    say(f"Hero: {character.name} is drawn.")
    return character_service.get_character(project, character.id)


def _twice(label: str, say: Log, work: Callable[[], object]):
    """Run one step; when the drawing site has a passing problem, try once more."""
    try:
        return work()
    except GenerationBlocked:
        raise
    except GenerationError as exc:
        say(f"{label}: the drawing failed ({exc}). Trying once more…")
        return work()


def level_made(project: Project, game: GameSpec, level: LevelSpec) -> bool:
    folder = map_service.export_folder(project, map_recipe_for(level, game.style, project, None))
    return (folder / f"{slugify(level.name, fallback='map')}.tres").is_file() and (folder / "props").is_dir()


def make_game(
    manager: ProjectManager,
    project: Project,
    plan: GamePlan | GameSpec,
    generator: ImageGenerator | None,
    *,
    attempts: int = 3,
    log: Log | None = None,
    cancel_event: threading.Event | None = None,
) -> GameResult:
    """Make everything the game needs that is not made yet, then write it.

    A plan (from Make a game) becomes the project's ``game.json`` first, so a
    stopped run carries on with the same game; a saved game is used as it is.
    """
    say = log or (lambda _message: None)
    game = spec_from_plan(plan) if isinstance(plan, GamePlan) else plan
    saved = load_game(project)
    if isinstance(plan, GamePlan) and saved is not None and saved.hero_name.casefold() == game.hero_name.casefold():
        game = saved  # the same game again: keep its levels
    save_game(project, game)

    def check() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise GameCancelled("Stopped. Everything made so far is kept; press the button again to carry on.")

    check()
    character = _twice("Hero", say, lambda: _hero(project, game, generator, attempts, say))
    manager.save_project(project)
    base = Path(project.directory)
    for move in MOVES:
        check()
        label = move.name
        if _find_animation(character, move.name) is not None:
            say(f"{label}: already made.")
            continue
        say(f"{label}: drawing {move.frames} poses…")
        recipe = clip_recipe_for(game, project, character, move)

        def draw(recipe=recipe, label=label):
            return pipeline_service.run_pipeline(
                manager, project, recipe, base, generator,
                attempts=attempts, export=False, log=lambda message: say(f"{label}: {message}"),
                cancel_event=cancel_event,
            )

        try:
            _twice(label, say, draw)
        except pipeline_service.PipelineCancelled as exc:
            raise GameCancelled(str(exc)) from exc
        manager.save_project(project)
        character = character_service.get_character(project, character.id)
        say(f"{label}: done.")
    for number, level in enumerate(game.levels, start=1):
        check()
        if level_made(project, game, level):
            say(f"World: level {number}, {level.name}, already made.")
            continue
        recipe = map_recipe_for(level, game.style, project, character)
        say(f"World: drawing level {number}, {level.name}: blocks, background and props…")
        try:
            map_service.save_recipe(project, recipe)
            result = _twice("World", say, lambda recipe=recipe: map_service.run_map(
                project, recipe, generator, attempts=attempts, fresh=False,
                log=lambda message: say(f"World: {message}"), cancel_event=cancel_event,
            ))
        except map_service.MapCancelled as exc:
            raise GameCancelled(str(exc)) from exc
        for problem in result.problems:
            say(f"World: {problem}")
    say("World: done.")
    check()
    result = write_game(project, character, game, log=say)
    manager.save_project(project)
    check()
    try:
        if build_game(project, result, log=say) is not None:
            say("Game: ready to play.")
    except ENGINE.BuildError as exc:
        result.notes.append(f"The game could not be packed to play with a double-click: {exc}")
        say(f"Game: {exc}")
    return result


def update_feel(
    manager: ProjectManager,
    project: Project,
    changes: dict,
    generator: ImageGenerator | None = None,
    *,
    attempts: int = 3,
    log: Log | None = None,
    cancel_event: threading.Event | None = None,
) -> GameResult | None:
    """Change the game's Feeling (sounds, music, effects, tune) and write the game again.

    Nothing is drawn, so it takes seconds. When the game is not finished yet the
    change is only saved; the next Make or Finish uses it.
    """
    say = log or (lambda _message: None)
    game = load_game(project)
    if game is None:
        raise ProjectValidationError("Make the game first.")
    game.feel = game.feel.model_copy(update=changes)
    save_game(project, game)
    character = next((c for c in project.characters if c.name.casefold() == game.hero_name.casefold()), None)
    if character is None or not all(level_made(project, game, level) for level in game.levels):
        say("Feeling: saved. It is used when the game is finished.")
        return None
    result = write_game(project, character, game, log=say)
    try:
        if build_game(project, result, log=say) is not None:
            say("Game: ready to play.")
    except ENGINE.BuildError as exc:
        result.notes.append(f"The game could not be packed to play with a double-click: {exc}")
        say(f"Game: {exc}")
    return result


def add_level(
    manager: ProjectManager,
    project: Project,
    idea: str,
    generator: ImageGenerator | None,
    *,
    attempts: int = 3,
    log: Log | None = None,
    cancel_event: threading.Event | None = None,
) -> GameResult:
    """Add a level from one sentence to the project's game, make it, and write the game again."""
    game = load_game(project)
    if game is None:
        raise ProjectValidationError("Make the game first, then add levels to it.")
    level = plan_level(idea, game)
    game.levels.append(level)
    save_game(project, game)  # saved first, so a stopped run carries on with this level
    (log or (lambda _m: None))(f"World: adding level {len(game.levels)}, {level.name}.")
    return make_game(manager, project, game, generator, attempts=attempts, log=log, cancel_event=cancel_event)


# ------------------------------------------------------------------- play


def engine_installed() -> bool:
    return ENGINE.find() is not None


def build_game(project: Project, result: GameResult, *, log: Log | None = None) -> Path | None:
    """Pack the written project into the game that opens with a double-click (None without the engine)."""
    result.playable = ENGINE.build_playable(result.folder, result.folder.parent, result.title, log=log)
    return result.playable


def play_game(project: Project, game: GameSpec) -> bool:
    """Start the game: the double-click one if it is built, else from the project. False without either."""
    built = playable(project, game)
    if built is None and ENGINE.find() is not None:
        # Made before games were packed, or the pack was removed: pack it now.
        built = ENGINE.build_playable(project_folder(project, game.title), game_folder(project, game.title), game.title)
    if built is not None:
        return ENGINE.play(built)
    return False


def edit_game(project: Project, game: GameSpec) -> bool:
    """Open the game's project in the engine, to change it. False when the engine is not installed."""
    return ENGINE.open_project(project_folder(project, game.title))


__all__ = [
    "GAME_DIR",
    "GAME_FILE",
    "add_level",
    "load_game",
    "save_game",
    "level_made",
    "GameCancelled",
    "GameResult",
    "MOVES",
    "STEPS",
    "clip_recipe_for",
    "build_game",
    "edit_game",
    "engine_installed",
    "game_folder",
    "hero_frames",
    "make_game",
    "map_recipe_for",
    "play_game",
    "update_feel",
    "listen",
    "make_ai_audio",
    "ai_made",
    "ai_audio_folder",
    "AI_PARTS",
    "place_mood",
    "sound_volume_db",
    "music_volume_db",
    "shake_pixels",
    "music_mood",
    "playable",
    "project_folder",
    "write_game",
]
