"""Make a game: turn one sentence into a plan anyone can read and change.

``plan_game("An Egyptian warrior with a sword runs through an old temple")``
picks the hero (who they are and what they look like), the place (one of
the ready places when the sentence names one, otherwise the sentence's own
words) and the moves every platformer hero needs. Nothing is drawn here;
:mod:`game_service` makes what the plan says.

No Flet imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class Place:
    label: str
    words: tuple[str, ...]  # words in an idea that point to this place
    place: str  # what the ground blocks look like
    far: str  # far background layer
    middle: str  # middle background layer
    props: str  # props, separated by commas


PLACES: tuple[Place, ...] = (
    Place(
        "Temple",
        ("temple", "temples", "egypt", "egyptian", "pharaoh", "shrine", "ruins"),
        "an ancient Egyptian temple: big sandstone blocks with carved lines and a gold trim on top",
        "golden sand dunes and distant pyramids under a warm evening sky",
        "broken sandstone temple columns, an obelisk and palm trees",
        "wall torch, pharaoh statue, clay vase, potted palm, carved hieroglyph stone",
    ),
    Place(
        "Desert",
        ("desert", "dunes", "dune", "sand", "sahara", "oasis"),
        "open desert: packed golden sand with small pebbles, a soft sandy top edge",
        "endless pale dunes and a hazy sky with a bright sun",
        "tall rock arches, dry thorny bushes and a half-buried giant stone head",
        "dry thorny bush, ox skull, wooden signpost, clay water jar, small rock pile",
    ),
    Place(
        "Tomb",
        ("tomb", "tombs", "pyramid", "pyramids", "crypt", "catacomb", "catacombs", "mummy"),
        "a dark royal tomb: worn grey limestone bricks with faded blue and red painted bands",
        "a deep dark tomb hall with faint painted walls fading into shadow",
        "stone pillars painted with gods, with cobwebs between them",
        "wall torch, stone coffin, canopic jar, golden chest, jackal statue",
    ),
    Place(
        "Palace",
        ("palace", "throne", "royal", "court"),
        "a pharaoh's palace: polished white stone with lapis blue tiles along the top",
        "palace towers and gardens under a clear blue sky",
        "white columns with lapis blue tops and hanging red banners",
        "golden throne, tall feather fan, lotus flower pot, fire bowl on a stand, sphinx statue",
    ),
    Place(
        "Riverbank",
        ("river", "nile", "riverbank", "swamp", "marsh", "reeds"),
        "the bank of the Nile: dark wet mud with reeds' roots, a green grassy top edge",
        "the wide Nile with small sailing boats and green fields far away",
        "tall papyrus reeds and palm trees",
        "papyrus clump, small reed boat, clay water jar, ibis statue, wooden mooring post",
    ),
    Place(
        "Forest",
        ("forest", "woods", "jungle", "trees", "grove"),
        "a green forest: dark soil with roots and stones, a mossy grass top edge",
        "rolling green hills and misty far-off trees under a soft blue sky",
        "tall tree trunks, ferns and big mushrooms",
        "tree stump, mushroom cluster, wooden sign, berry bush, mossy rock",
    ),
    Place(
        "Castle",
        ("castle", "fortress", "knight", "knights", "kingdom", "dungeon"),
        "a stone castle: grey cut stone blocks with a darker stone trim on top",
        "far-off castle towers and hills under a cloudy sky",
        "castle walls with arched windows and hanging banners",
        "wall torch, suit of armour, wooden barrel, banner on a pole, treasure chest",
    ),
    Place(
        "Cave",
        ("cave", "caves", "cavern", "mine", "mines", "underground", "crystal", "crystals"),
        "a deep cave: dark rough rock with glowing crystals, an uneven rocky top edge",
        "a huge dark cavern with faint glowing crystals far away",
        "rock pillars, hanging stalactites and crystal clusters",
        "crystal cluster, mine cart, lantern on a post, wooden crate, glowing mushroom",
    ),
)

DEFAULT_STYLE = "Hand-drawn 2D game art with clean outlines and rich colours"
EXAMPLES = (
    "An Egyptian warrior with a blue shield and a gold sword runs and jumps through an old temple.",
    "A small fox in a red scarf explores a misty forest.",
    "A brave knight in silver armour escapes from a stone castle.",
)
# Where the hero's description ends and the story begins: an action first,
# then (only when there is no action) where they are.
_ACTION_STARTS = (
    " who ", " that ", " runs", " jumps", " explores", " fights", " goes", " travels", " escapes",
    " climbs", " races", " adventures", " searches", " walks", " flies", " sneaks", " to find", ",",
)
_WHERE_STARTS = (" through ", " across ", " inside ", " in a ", " in an ", " in the ", " at ", " on a ", " on the ")
# The hero's main word comes before these: "an Egyptian warrior | with a shield".
_DETAIL_STARTS = (" with ", " in ", " wearing ", " holding ", " carrying ", " who ", " that ", ",")
_SMALL_WORDS = {"a", "an", "the", "of", "with", "and", "in", "on", "his", "her", "their", "its"}


class GamePlan(BaseModel):
    """What Make a game will make. Every field is plain text the user may change."""

    model_config = ConfigDict(extra="ignore")

    idea: str = Field(default="", max_length=600)
    title: str = Field(min_length=1, max_length=80)
    hero_name: str = Field(min_length=1, max_length=60)
    hero_look: str = Field(min_length=1, max_length=600)
    style: str = Field(default=DEFAULT_STYLE, max_length=300)
    place_label: str = Field(default="Level", max_length=40)
    place: str = Field(min_length=1, max_length=600)
    far: str = Field(default="", max_length=400)
    middle: str = Field(default="", max_length=400)
    props: str = Field(default="", max_length=400)
    hero_picture: str | None = None  # the user's own picture of the hero, if any


class LevelSpec(BaseModel):
    """One level of a game: where it takes place, and its shape."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=60)
    place_label: str = Field(default="Level", max_length=40)
    place: str = Field(min_length=1, max_length=600)
    far: str = Field(default="", max_length=400)
    middle: str = Field(default="", max_length=400)
    props: str = Field(default="", max_length=400)
    seed: int = Field(default=0, ge=0)  # 0: the hand-made first level; others are made from the number


MusicStyle = Literal["place", "ancient", "dark", "bright", "calm"]
AudioSource = Literal["komaya", "ai"]


class FeelSpec(BaseModel):
    """How the game feels: sounds, music and small effects. All on unless the user turns one off."""

    model_config = ConfigDict(extra="ignore")

    sounds: bool = True  # footsteps, jump, landing
    music: bool = True  # a looping tune that fits the first level's place
    effects: bool = True  # dust puffs, a small shake on hard landings, flickering flames
    tune: int = Field(default=0, ge=0)  # which tune: "Make a new tune" counts up
    # Fine-tuning (the Feeling screen). Volumes are 0-100; 0 is silent.
    sound_volume: int = Field(default=80, ge=0, le=100)
    music_volume: int = Field(default=50, ge=0, le=100)
    music_style: MusicStyle = "place"  # "place": the first level's place decides
    music_speed: int = Field(default=100, ge=70, le=130)  # percent of the style's own speed
    dust: bool = True
    shake: bool = True
    shake_strength: int = Field(default=50, ge=0, le=100)
    flames: bool = True
    # Made by AI (ElevenLabs) instead of by Komaya; kept in the game's "AI audio" folder.
    sound_source: AudioSource = "komaya"
    music_source: AudioSource = "komaya"
    voice: bool = False  # the hero's voice sounds; only AI makes these


class GameSpec(BaseModel):
    """A game as saved in the project's ``game.json``: its hero and its levels, in order."""

    model_config = ConfigDict(extra="ignore")

    version: int = 1
    title: str = Field(min_length=1, max_length=80)
    idea: str = Field(default="", max_length=600)
    style: str = Field(default=DEFAULT_STYLE, max_length=300)
    hero_name: str = Field(min_length=1, max_length=60)
    hero_look: str = Field(min_length=1, max_length=600)
    hero_picture: str | None = None
    levels: list[LevelSpec] = Field(min_length=1, max_length=50)
    feel: FeelSpec = Field(default_factory=FeelSpec)


def spec_from_plan(plan: "GamePlan") -> GameSpec:
    level = LevelSpec(
        name=plan.place_label or "Level 1",
        place_label=plan.place_label,
        place=plan.place,
        far=plan.far,
        middle=plan.middle,
        props=plan.props,
        seed=0,
    )
    return GameSpec(
        title=plan.title,
        idea=plan.idea,
        style=plan.style,
        hero_name=plan.hero_name,
        hero_look=plan.hero_look,
        hero_picture=plan.hero_picture,
        levels=[level],
    )


def _label(text: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z]+", text) if w.casefold() not in _SMALL_WORDS]
    return " ".join(w.capitalize() for w in words[:2]) or "Level"


def plan_level(idea: str, game: GameSpec) -> LevelSpec:
    """The next level of ``game`` from one sentence, with a name no other level has."""
    idea = " ".join(idea.split())
    if not idea:
        raise ValueError("Describe the new level, such as a dark cave with glowing crystals.")
    words = _place_part(idea)
    place = match_place(idea) if len(words.split()) <= 2 else None
    if place is not None:
        label, fields = place.label, {"place": place.place, "far": place.far, "middle": place.middle, "props": place.props}
    else:
        # The user's own words; the drawing prompts fill in the sky, the middle layer and the props.
        label, fields = _label(words), {"place": words}
    taken = {level.name.casefold() for level in game.levels}
    name, number = label, 2
    while name.casefold() in taken:
        name, number = f"{label} {number}", number + 1
    return LevelSpec(name=name, place_label=label, seed=len(game.levels), **fields)


def match_place(idea: str) -> Place | None:
    words = set(re.findall(r"[a-z]+", idea.casefold()))
    best, score = None, 0
    for place in PLACES:
        hits = len(words & set(place.words))
        if hits > score:
            best, score = place, hits
    return best


def _first(text: str, markers: tuple[str, ...]) -> int | None:
    found = [i for marker in markers if (i := text.casefold().find(marker, 2)) > 0]
    return min(found) if found else None


def _hero_part(idea: str) -> str:
    text = " " + idea.strip().rstrip(".!") + " "
    cut = _first(text, _ACTION_STARTS)
    if cut is None:
        cut = _first(text, _WHERE_STARTS)
    return text[: cut if cut is not None else len(text)].strip() or idea.strip()


def _place_part(idea: str) -> str:
    text = idea.strip().rstrip(".!")
    for marker in (" through ", " across ", " inside ", " in an ", " in a ", " in the ", " explores ", " escapes from "):
        index = text.casefold().find(marker)
        if index >= 0:
            return text[index + len(marker):].strip()
    return text


def _hero_name(idea: str, hero: str) -> str:
    # A name the user wrote, such as "Ahmose, a warrior..." or "...named Nefer".
    named = re.search(r"\b(?:named|called)\s+([A-Z][\w'-]+)", idea)
    if named:
        return named.group(1)
    first = idea.strip().split(" ", 1)[0].strip(",.")
    if first[:1].isupper() and first.casefold() not in _SMALL_WORDS and idea.strip()[len(first):].startswith(","):
        return first
    text = " " + hero + " "
    core = text[: _first(text, _DETAIL_STARTS) or len(text)]
    words = [w for w in re.findall(r"[A-Za-z]+", core) if w.casefold() not in _SMALL_WORDS]
    return (words[-1].capitalize() if words else "Hero")[:60]


def plan_game(idea: str) -> GamePlan:
    """A first plan from one sentence. It never fails on plain text; empty text is refused."""
    idea = " ".join(idea.split())
    if not idea:
        raise ValueError("Describe your game in a sentence, such as who the hero is and where they go.")
    hero = _hero_part(idea)
    place = match_place(idea)
    name = _hero_name(idea, hero)
    if place is not None:
        return GamePlan(
            idea=idea,
            title=f"{name} and the {place.label}"[:80],
            hero_name=name,
            hero_look=hero,
            place_label=place.label,
            place=place.place,
            far=place.far,
            middle=place.middle,
            props=place.props,
        )
    where = _place_part(idea)
    return GamePlan(
        idea=idea,
        title=f"{name}'s adventure"[:80],
        hero_name=name,
        hero_look=hero,
        place_label="Level",
        place=where,
    )


LEVEL_EXAMPLES = (
    "A dark cave with glowing blue crystals",
    "A frozen forest at night",
    "The roofs of a desert palace at sunset",
)

__all__ = [
    "AudioSource",
    "DEFAULT_STYLE",
    "EXAMPLES",
    "FeelSpec",
    "GamePlan",
    "GameSpec",
    "MusicStyle",
    "LEVEL_EXAMPLES",
    "LevelSpec",
    "PLACES",
    "Place",
    "match_place",
    "plan_game",
    "plan_level",
    "spec_from_plan",
]
