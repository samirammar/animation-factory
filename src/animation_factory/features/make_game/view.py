"""Make a game: one sentence in, a game you can play out; then grow it.

Two faces, both written for people who have never made a game:

- **New game**: the user writes what the game is about. A plan appears at
  once (title, hero, place) and can be changed in plain words. One button
  makes everything: the hero, the moves, the levels, a game to play and its project files.
- **My game** (once the project has a game): the game's hero and levels as
  pictures, a big Play button, and **Add a level** from one sentence.

Parts already made are kept, so pressing a button again after a problem
carries on. The run belongs to the app, not the screen: switching screens
keeps it going. Progress is told in plain words ("Drawing Fox running…");
the technical line sits underneath, small.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import webbrowser
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
from pydantic import ValidationError

from ...core import game_service
from ...core.game_plan import EXAMPLES, LEVEL_EXAMPLES, PLACES, GamePlan, GameSpec, plan_game
from ...core.game_service import GameCancelled, GameResult
from ...core.generation_service import GenerationError, make_generator
from ...core.models import Project
from ...core.project_manager import ProjectError
from ...processing.errors import ProcessingError
from ...ui.components.primitives import (
    compact_text_button,
    form_error_text,
    ghost_button,
    page_header,
    primary_button,
    secondary_button,
    set_form_error,
    stage,
    styled_dropdown,
    styled_text_field,
)
from ...ui.theme import COLORS
from ...utils.system import open_path
from ..new_clip.view import REEL_WIDTH, image_route_description, marked_preview

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

OWN_WORDS = "own"
PICTURE_TYPES = ("png", "jpg", "jpeg", "webp")
GODOT_URL = game_service.ENGINE.DOWNLOAD_URL
ENGINE = game_service.ENGINE.NAME
STEP_KEYS = [key for key, _ in game_service.STEPS]
LEVEL_CARD = 230
HERO_CARD = 120
_MOVE_WORDS = {"idle": "standing still", "run": "running", "jump": "jumping"}
MOOD_WORDS = {"ancient": "an old Egyptian sound", "dark": "a dark, tense sound", "bright": "a bright, happy sound", "calm": "a calm sound"}


class GameDraft:
    """What the screen holds between visits: the idea, the plan made from it, the next level's words."""

    def __init__(self) -> None:
        self.idea = ""
        self.plan: GamePlan | None = None
        self.level_idea = ""
        self.new_game = False  # the user asked to start a different game


_DRAFT = GameDraft()


def step_for(message: str) -> str | None:
    """Which step a log line belongs to: lines start with the step's name."""
    head = message.split(":", 1)[0].strip().casefold()
    head = {"feeling": "feel"}.get(head, head)
    return head if head in STEP_KEYS else None


def friendly(message: str, hero: str) -> str | None:
    """The log line in plain words, or None to keep the last plain line."""
    step = step_for(message)
    body = message.split(":", 1)[1].strip() if ":" in message else message
    if "drawing failed" in body:
        return "That drawing didn't work out. Trying once more…"
    if step == "hero":
        if body.startswith("drawing"):
            return f"Drawing {hero}…"
        if "picture" in body or body.endswith("is drawn."):
            return f"{hero} is ready."
        return None
    if step in _MOVE_WORDS:
        words = _MOVE_WORDS[step]
        if body.startswith("drawing"):
            return f"Drawing {hero} {words}…"
        if body in ("done.", "already made."):
            return f"{hero} {words}: ready."
        return None
    if step == "world":
        building = re.match(r"(?:drawing|adding) level (\d+), (.+?)[:.]", body)
        if building:
            return f"Building level {building.group(1)}, {building.group(2)}: the ground, a background and things to place…"
        return None
    if step == "feel":
        if body.startswith("asking the AI"):
            return body[0].upper() + body[1:]
        if "not made yet" in body:
            return None
        if body.startswith("saved"):
            return "Saved. Your game uses it once it is finished."
        return "Adding sounds, music and effects…"
    if step == "game":
        if "packing" in body or "checking" in body:
            return "Getting your game ready to play…"
        if "ready to play" in body:
            return "Your game is ready to play."
        return "Putting your game together…"
    return None


def project_for(app_project: Project | None, plan: GamePlan) -> Project | None:
    """Keep working in the open project when it already has this hero; otherwise start a new one."""
    if app_project is None:
        return None
    if any(c.name.casefold() == plan.hero_name.casefold() for c in app_project.characters):
        return app_project
    return None


def saved_game(project: Project | None) -> GameSpec | None:
    if project is None or project.directory is None:
        return None
    return game_service.load_game(project)


class GameJob:
    """One running job (a new game or a new level). Lives at module level so it survives screen changes."""

    def __init__(self, hero: str, what: str) -> None:
        self.hero = hero
        self.what = what  # "game", "level" or "feel"
        self.status = "Getting ready…"
        self.detail = ""
        self.step = STEP_KEYS[0]
        self.done: set[str] = set()
        self.running = True
        self.result: GameResult | None = None
        self.error: str | None = None
        self.cancelled = False
        self.cancel_event = threading.Event()
        self.project: Project | None = None
        self._listeners: list[Callable[[], None]] = []

    def listen(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    def unlisten(self, callback: Callable[[], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # a closed view must not stop the run
                logger.exception("Make a game listener failed")

    def log(self, message: str) -> None:
        step = step_for(message)
        if step is not None and step != self.step:
            self.done.update(STEP_KEYS[: STEP_KEYS.index(step)])
            self.step = step
        finished = message.endswith(("done.", "is drawn.")) or "picture" in message
        if step is not None and step != "world" and message.endswith("already made."):
            finished = True
        if step is not None and finished:
            self.done.add(step)
        plain = friendly(message, self.hero)
        if plain is not None:
            self.status = plain
        self.detail = message
        self.notify()


_JOB: GameJob | None = None


class MakeGameView:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.draft = _DRAFT
        self._disposed = False
        self.game = None if self.draft.new_game else saved_game(app.current_project)
        self.error_text = form_error_text()
        self.status_text = ft.Text("", size=15, weight=ft.FontWeight.W_600, color=COLORS.text)
        self.detail_text = ft.Text("", size=11, color=COLORS.text_dim, selectable=True)
        self.steps_row = ft.Row(spacing=8, wrap=True)
        self.progress = ft.ProgressBar(value=None, color=COLORS.accent, bgcolor=COLORS.surface_alt, height=4)
        self.wait_note = ft.Text("", size=11, color=COLORS.text_dim)
        self.progress_card = ft.Container(
            visible=False,
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=16,
            content=ft.Column(
                controls=[self.steps_row, self.status_text, self.progress, self.detail_text, self.wait_note],
                spacing=10,
                tight=True,
            ),
        )
        self.result_card = ft.Container(visible=False)
        self.make_button = primary_button("Make my game", icon=ft.Icons.SPORTS_ESPORTS_OUTLINED, on_click=self._on_make)
        self.add_button = primary_button("Add this level", icon=ft.Icons.ADD_ROAD_OUTLINED, on_click=self._on_add_level)
        self.finish_button = primary_button("Finish my game", icon=ft.Icons.PLAY_CIRCLE_OUTLINE, on_click=self._on_finish)
        self.stop_button = secondary_button("Stop", icon=ft.Icons.STOP_CIRCLE_OUTLINED, on_click=self._on_stop, disabled=True)
        self._job_listener = self._schedule_sync
        if _JOB is not None:
            _JOB.listen(self._job_listener)

    # ------------------------------------------------------------ building

    def build(self) -> ft.Control:
        if self.game is not None:
            body = self._build_home(self.game)
        else:
            body = self._build_new()
        self._sync_from_job()
        return body

    def _card(self, *controls: ft.Control, spacing: int = 14) -> ft.Container:
        return ft.Container(
            bgcolor=COLORS.surface,
            border=ft.Border.all(1, COLORS.border),
            border_radius=14,
            padding=18,
            content=ft.Column(controls=list(controls), spacing=spacing, tight=True),
        )

    # ------------------------------------------------------------- new game

    def _build_new(self) -> ft.Control:
        actions: list[ft.Control] = [self.stop_button, self.make_button]
        if saved_game(self.app.current_project) is not None:
            actions.insert(0, ghost_button("Back to my game", icon=ft.Icons.ARROW_BACK, on_click=self._on_back_home))
        header = page_header(
            "Make a game",
            "Say what your game is about. Komaya makes the hero, the moves, the level and a game you can play.",
            actions=actions,
        )
        self.plan_column = ft.Column(spacing=12, tight=True)
        self._fill_plan()
        body = ft.Column(
            spacing=14,
            controls=[self.error_text, self._idea_card(), self._card(self.plan_column), self.progress_card, self.result_card],
        )
        return ft.Column(controls=[header, body], spacing=22)

    def _idea_card(self) -> ft.Control:
        self.idea_field = styled_text_field(
            label="What is your game about?",
            value=self.draft.idea,
            hint_text="A brave fox in a red scarf runs and jumps through a misty forest.",
            multiline=True,
            min_lines=2,
            max_lines=4,
            on_change=self._on_idea,
            expand=True,
        )
        self.picture_text = ft.Text("", size=12, color=COLORS.text_muted)
        self._fill_picture()
        return self._card(
            self.idea_field,
            ft.Row(
                spacing=6,
                wrap=True,
                controls=[
                    ft.Text("Try one", size=12, color=COLORS.text_dim),
                    *[compact_text_button(_short(example), on_click=partial(self._on_example, example)) for example in EXAMPLES],
                ],
            ),
            ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ghost_button("Use my own picture of the hero", icon=ft.Icons.IMAGE_OUTLINED, on_click=self._on_picture),
                    self.picture_text,
                ],
            ),
        )

    def _fill_picture(self) -> None:
        plan = self.draft.plan
        if plan is not None and plan.hero_picture:
            self.picture_text.value = f"Using {Path(plan.hero_picture).name}. Komaya will not draw the hero."
        else:
            self.picture_text.value = "Optional. Without one, Komaya draws the hero from your words."

    def _fill_plan(self) -> None:
        plan = self.draft.plan
        if plan is None:
            self.plan_column.controls = [
                ft.Text("The plan", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Text(
                    "Write a sentence above and the plan appears here: who the hero is, where the game "
                    "takes place, and what Komaya will make.",
                    size=12,
                    color=COLORS.text_dim,
                ),
            ]
            return
        place_key = next((p.label for p in PLACES if p.label == plan.place_label), OWN_WORDS)
        self.title_field = styled_text_field(label="Game title", value=plan.title, on_change=partial(self._on_plan, "title"), expand=True)
        self.name_field = styled_text_field(label="Hero's name", value=plan.hero_name, on_change=partial(self._on_plan, "hero_name"), expand=True)
        self.look_field = styled_text_field(
            label="What the hero looks like",
            value=plan.hero_look,
            multiline=True,
            min_lines=1,
            max_lines=3,
            on_change=partial(self._on_plan, "hero_look"),
            expand=True,
        )
        self.place_dropdown = styled_dropdown(
            label="Where it takes place",
            value=place_key,
            options=[ft.DropdownOption(key=p.label, text=p.label) for p in PLACES]
            + [ft.DropdownOption(key=OWN_WORDS, text="In my own words")],
            on_select=self._on_place,
            expand=True,
        )
        self.place_field = styled_text_field(
            label="Describe the place",
            value=plan.place,
            on_change=partial(self._on_plan, "place"),
            expand=True,
        )
        self.place_field.visible = place_key == OWN_WORDS
        where = project_for(self.app.current_project, plan)
        saved_in = (
            f"It goes in the open project, {where.name}, which already has {plan.hero_name}."
            if where is not None
            else f"Komaya starts a new project called {plan.title} for it."
        )
        settings = self.app.settings_store.settings.generation
        self.plan_column.controls = [
            ft.Text("The plan", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
            ft.Row(spacing=12, controls=[self.title_field, self.name_field]),
            self.look_field,
            ft.Row(spacing=12, controls=[self.place_dropdown, self.place_field]),
            ft.Text(
                f"Komaya will make: {plan.hero_name} standing, running and jumping; a {plan.place_label.lower()} level "
                "with a background and things to place; sounds, music and small effects; and a game with all of it. "
                "You can add more levels after. "
                + saved_in,
                size=12,
                color=COLORS.text_muted,
            ),
            ft.Row(
                spacing=6,
                controls=[
                    ft.Text(f"Drawings: {image_route_description(settings)}", size=11, color=COLORS.text_dim),
                    compact_text_button("Change", on_click=partial(self.app.navigate, "settings")),
                ],
            ),
        ]

    # --------------------------------------------------------------- my game

    def _build_home(self, game: GameSpec) -> ft.Control:
        project = self.app.current_project
        assert project is not None
        folder = game_service.game_folder(project, game.title)
        built = (game_service.project_folder(project, game.title) / "project.godot").is_file() and all(
            game_service.level_made(project, game, level) for level in game.levels
        )
        play = primary_button("Play", icon=ft.Icons.PLAY_ARROW_ROUNDED, on_click=partial(self._on_play, False))
        actions: list[ft.Control] = [self.stop_button, play if built else self.finish_button]
        header = page_header(game.title, "Your game. Play it, or add another level.", actions=actions)
        controls: list[ft.Control] = [self.error_text]
        if not built:
            controls.append(
                self._card(
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.Icon(ft.Icons.HOURGLASS_EMPTY, color=COLORS.warning, size=18),
                            ft.Text(
                                "Your game isn't finished yet. Press Finish my game: Komaya carries on where it stopped.",
                                size=13,
                                color=COLORS.text,
                                expand=True,
                            ),
                        ],
                    )
                )
            )
        controls += [
            self._card(
                ft.Text("Levels", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Row(spacing=14, wrap=True, run_spacing=14, controls=[*self._level_cards(project, game), self._hero_card(project, game)]),
            ),
            self._add_level_card(game),
            self._feel_card(game),
            self.progress_card,
            self.result_card,
            ft.Row(
                spacing=8,
                controls=[
                    ghost_button(f"Customize in {ENGINE}", icon=ft.Icons.EDIT_OUTLINED, on_click=partial(self._on_play, True), disabled=not built),
                    ghost_button("Show my game's folder", icon=ft.Icons.FOLDER_OUTLINED, on_click=partial(self._open, folder), disabled=not built),
                    ft.Container(expand=True),
                    ghost_button("Start a different game", icon=ft.Icons.ADD, on_click=self._on_new_game),
                ],
            ),
        ]
        if built and not game_service.engine_installed():
            controls.insert(1, self._godot_note())
        return ft.Column(controls=[header, ft.Column(spacing=14, controls=controls)], spacing=22)

    def _picture(self, path: Path | None, width: int, height: int, empty: str) -> ft.Control:
        data = marked_preview(path, width) if path is not None and path.is_file() else None
        if data is None:
            return stage(
                ft.Column(
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[ft.Icon(ft.Icons.LANDSCAPE_OUTLINED, size=26, color=COLORS.text_dim), ft.Text(empty, size=11, color=COLORS.text_dim)],
                ),
                width=width,
                height=height,
                radius=10,
            )
        return stage(ft.Image(src=data, fit=ft.BoxFit.COVER, width=width, height=height), width=width, height=height, radius=10)

    def _level_cards(self, project: Project, game: GameSpec) -> list[ft.Control]:
        cards = []
        for number, level in enumerate(game.levels, start=1):
            recipe = game_service.map_recipe_for(level, game.style, project, None)
            from ...core import map_service

            preview = map_service.work_folder(project, recipe) / map_service.PREVIEW_NAME
            made = game_service.level_made(project, game, level)
            cards.append(
                ft.Column(
                    spacing=6,
                    tight=True,
                    controls=[
                        self._picture(preview, LEVEL_CARD, round(LEVEL_CARD * 9 / 16), "Not built yet"),
                        ft.Text(f"{number}. {level.name}", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                        ft.Text("Ready" if made else "Not built yet", size=11, color=COLORS.success if made else COLORS.text_dim),
                    ],
                )
            )
        return cards

    def _hero_card(self, project: Project, game: GameSpec) -> ft.Control:
        character = next((c for c in project.characters if c.name.casefold() == game.hero_name.casefold()), None)
        picture = None
        if character is not None and character.reference_images and project.directory is not None:
            picture = Path(project.directory) / character.reference_images[0]
        return ft.Column(
            spacing=6,
            tight=True,
            controls=[
                self._picture(picture, HERO_CARD, round(LEVEL_CARD * 9 / 16), "Not drawn yet"),
                ft.Text(f"Hero: {game.hero_name}", size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Text("Stands, runs and jumps", size=11, color=COLORS.text_dim),
            ],
        )

    def _add_level_card(self, game: GameSpec) -> ft.Control:
        self.level_field = styled_text_field(
            label="Describe the next level",
            value=self.draft.level_idea,
            hint_text="A dark cave with glowing blue crystals",
            on_change=self._on_level_idea,
            on_submit=self._on_add_level,
            expand=True,
        )
        return self._card(
            ft.Text("Add a level", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
            ft.Text(
                f"Say where {game.hero_name} goes next. Komaya builds a new level there, with its own shape, "
                "background and things to place, and joins it to the end of your game.",
                size=12,
                color=COLORS.text_dim,
            ),
            ft.Row(spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[self.level_field, self.add_button]),
            ft.Row(
                spacing=6,
                wrap=True,
                controls=[
                    ft.Text("Try one", size=12, color=COLORS.text_dim),
                    *[compact_text_button(example, on_click=partial(self._on_level_example, example)) for example in LEVEL_EXAMPLES],
                ],
            ),
            spacing=10,
        )

    def _feel_card(self, game: GameSpec) -> ft.Control:
        feel = game.feel
        busy = self._busy()
        mood = MOOD_WORDS.get(game_service.music_mood(game), "a calm sound")

        def row(key: str, label: str, about: str, *extra: ft.Control) -> ft.Control:
            return ft.Row(
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Switch(value=getattr(feel, key), active_color=COLORS.accent, disabled=busy, on_change=partial(self._on_feel, key)),
                    ft.Column(
                        spacing=2,
                        tight=True,
                        expand=True,
                        controls=[
                            ft.Text(label, size=13, weight=ft.FontWeight.W_600, color=COLORS.text),
                            ft.Text(about, size=12, color=COLORS.text_dim),
                        ],
                    ),
                    *extra,
                ],
            )

        tune = compact_text_button("Make a new tune", on_click=self._on_new_tune)
        tune.disabled = busy or not feel.music
        return self._card(
            ft.Text("Feeling", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
            ft.Text(
                "The sounds, music and small touches that make a game feel alive. Komaya makes them for you: "
                "nothing to draw, and a change takes a few seconds.",
                size=12,
                color=COLORS.text_dim,
            ),
            row("sounds", "Sounds", f"Footsteps, a jump and a landing for {game.hero_name}."),
            row("music", "Music", f"A tune that plays all through the game, with {mood} to fit the place.", tune),
            row(
                "effects",
                "Effects",
                f"Dust when {game.hero_name} lands or turns, a small shake on big landings, and flickering torches.",
            ),
            ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Text("While playing, press M to turn the sound off or on.", size=11, color=COLORS.text_dim, expand=True),
                    compact_text_button(
                        "Fine-tune the feeling",
                        icon=ft.Icons.TUNE,
                        on_click=lambda _e: self.app.navigate("feeling"),
                    ),
                ],
            ),
            spacing=10,
        )

    def _godot_note(self) -> ft.Control:
        return self._card(
            ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.INFO_OUTLINE, color=COLORS.warning, size=18),
                    ft.Text(f"To play and customize your game, install {ENGINE} once. It is free.", size=13, color=COLORS.text, expand=True),
                    secondary_button(f"Get {ENGINE}", icon=ft.Icons.OPEN_IN_NEW, on_click=partial(self._open_url, GODOT_URL)),
                ],
            )
        )

    # -------------------------------------------------------------- events

    def _busy(self) -> bool:
        return _JOB is not None and _JOB.running

    def _replan(self) -> None:
        picture = self.draft.plan.hero_picture if self.draft.plan else None
        try:
            plan = plan_game(self.draft.idea)
        except ValueError:
            self.draft.plan = None
        else:
            self.draft.plan = plan.model_copy(update={"hero_picture": picture})
        self._fill_plan()

    def _on_idea(self, event: ft.Event[ft.TextField]) -> None:
        self.draft.idea = event.control.value or ""
        self._replan()
        self.app.page.update()

    def _on_example(self, example: str, _event: object = None) -> None:
        self.draft.idea = example
        self.idea_field.value = example
        self._replan()
        self.app.page.update()

    def _on_plan(self, field: str, event: ft.Event[ft.TextField]) -> None:
        if self.draft.plan is None:
            return
        self.draft.plan = self.draft.plan.model_copy(update={field: event.control.value or ""})

    def _on_place(self, event: ft.Event[ft.Dropdown]) -> None:
        plan = self.draft.plan
        if plan is None:
            return
        key = event.control.value or OWN_WORDS
        place = next((p for p in PLACES if p.label == key), None)
        if place is not None:
            plan = plan.model_copy(
                update={"place_label": place.label, "place": place.place, "far": place.far, "middle": place.middle, "props": place.props}
            )
        else:
            plan = plan.model_copy(update={"place_label": "Level", "far": "", "middle": "", "props": ""})
        self.draft.plan = plan
        self._fill_plan()
        self.app.page.update()

    async def _on_picture(self, _event: object = None) -> None:
        if self.draft.plan is None:
            set_form_error(self.error_text, "Write what your game is about first.")
            self.app.page.update()
            return
        files = await self.app.pick_files(dialog_title="Choose a picture of your hero", allowed_extensions=list(PICTURE_TYPES))
        paths = [Path(f.path) for f in files or [] if f.path]
        if not paths:
            return
        self.draft.plan = self.draft.plan.model_copy(update={"hero_picture": str(paths[0])})
        set_form_error(self.error_text, None)
        self._fill_picture()
        self.app.page.update()

    def _on_level_idea(self, event: ft.Event[ft.TextField]) -> None:
        self.draft.level_idea = event.control.value or ""

    def _on_level_example(self, example: str, _event: object = None) -> None:
        self.draft.level_idea = example
        self.level_field.value = example
        self.app.page.update()

    def _on_new_game(self, _event: object = None) -> None:
        self.draft.new_game = True
        self.app.refresh()

    def _on_back_home(self, _event: object = None) -> None:
        self.draft.new_game = False
        self.app.refresh()

    def _plan_or_error(self) -> GamePlan | None:
        plan = self.draft.plan
        if plan is None:
            set_form_error(self.error_text, "Write what your game is about first, such as who the hero is and where they go.")
            self.app.page.update()
            return None
        try:
            plan = GamePlan(**plan.model_dump())
        except ValidationError as exc:
            first = exc.errors()[0]
            field = {"title": "Game title", "hero_name": "Hero's name", "hero_look": "What the hero looks like", "place": "Describe the place"}
            set_form_error(self.error_text, f"{field.get(str(first['loc'][0]), 'The plan')} needs a few words.")
            self.app.page.update()
            return None
        set_form_error(self.error_text, None)
        return plan

    def _project(self, plan: GamePlan) -> Project:
        project = project_for(self.app.current_project, plan)
        if project is not None:
            return project
        root = self.app.settings_store.settings.default_projects_root
        project = self.app.manager.create_project(plan.title, parent_dir=root)
        self.app.current_project = project
        return project

    def _start(self, project: Project, job: GameJob, work: Callable[..., GameResult], what: object) -> None:
        """Run ``work(manager, project, what, generator, ...)`` as the app's job, then redraw."""
        global _JOB
        settings = self.app.settings_store.settings.generation
        try:
            # Feeling changes draw nothing, so they need no drawing setup.
            generator = None if job.what == "feel" else make_generator(settings, self.app.settings_store.data_dir)
        except (GenerationError, OSError) as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        job.project = project
        _JOB = job
        self.app.page.run_task(_run_job, self.app, project, job, work, what, generator, settings.max_attempts)
        # Redraw the whole app: the sidebar shows the project, and the new copy of this screen follows the job.
        self.app.refresh()

    def _on_make(self, _event: object = None) -> None:
        if self._busy():
            return
        plan = self._plan_or_error()
        if plan is None:
            return
        try:
            project = self._project(plan)
        except (ProjectError, OSError) as exc:
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        self.draft.new_game = False
        self._start(project, GameJob(plan.hero_name, "game"), game_service.make_game, plan)

    def _on_finish(self, _event: object = None) -> None:
        project = self.app.current_project
        game = saved_game(project)
        if self._busy() or project is None or game is None:
            return
        self._start(project, GameJob(game.hero_name, "game"), game_service.make_game, game)

    def _on_add_level(self, _event: object = None) -> None:
        project = self.app.current_project
        game = saved_game(project)
        if self._busy() or project is None or game is None:
            return
        idea = self.draft.level_idea.strip()
        if not idea:
            set_form_error(self.error_text, "Describe the next level first, such as a dark cave with glowing crystals.")
            self.app.page.update()
            return
        set_form_error(self.error_text, None)
        self.draft.level_idea = ""
        self._start(project, GameJob(game.hero_name, "level"), game_service.add_level, idea)

    def _update_feel(self, changes: dict) -> None:
        project = self.app.current_project
        game = saved_game(project)
        if self._busy() or project is None or game is None:
            return
        self._start(project, GameJob(game.hero_name, "feel"), game_service.update_feel, changes)

    def _on_feel(self, key: str, event: ft.Event[ft.Switch]) -> None:
        self._update_feel({key: bool(event.control.value)})

    def _on_new_tune(self, _event: object = None) -> None:
        game = saved_game(self.app.current_project)
        if game is not None:
            self._update_feel({"tune": game.feel.tune + 1})

    def _on_stop(self, _event: object = None) -> None:
        if _JOB is not None and _JOB.running:
            _JOB.cancel_event.set()
            _JOB.status = "Stopping after the current drawing…"
            self._sync_from_job()
            self.app.page.update()

    async def _on_play(self, editor: bool = False, _event: object = None) -> None:
        project = self.app.current_project
        game = saved_game(project)
        if project is None or game is None:
            return
        if editor:
            if not game_service.engine_installed():
                self.app.show_snack(f"To customize your game, install {ENGINE} first. It is free: press Get {ENGINE}.", kind="error")
                return
            self.app.show_snack(f"Opening your game in {ENGINE}…", kind="info")
            await asyncio.to_thread(game_service.edit_game, project, game)
            return
        if game_service.playable(project, game) is None and not game_service.engine_installed():
            self.app.show_snack(f"To play, install {ENGINE} once. It is free: press Get {ENGINE}.", kind="error")
            return
        self.app.show_snack("Starting your game…", kind="info")
        try:
            await asyncio.to_thread(game_service.play_game, project, game)
        except game_service.ENGINE.BuildError as exc:
            self.app.show_snack(f"Your game could not start: {exc}", kind="error")

    def _open(self, path: Path, _event: object = None) -> None:
        try:
            open_path(path)
        except OSError as exc:
            self.app.show_snack(f"Could not open {path.name}: {exc}", kind="error")

    def _open_url(self, url: str, _event: object = None) -> None:
        webbrowser.open(url)

    # ----------------------------------------------------------------- sync

    def _schedule_sync(self) -> None:
        """Called from the worker thread: hop onto the UI loop."""
        if self._disposed:
            return
        try:
            self.app.page.run_task(self._apply_job)
        except Exception:  # scheduling boundary
            pass

    async def _apply_job(self) -> None:
        if self._disposed:
            return
        job = _JOB
        if job is not None and not job.running and self.game is None and saved_game(self.app.current_project) is not None:
            # A new game just finished: show its home.
            self.app.refresh()
            return
        if job is not None and not job.running and self.game is not None and (job.result is not None or job.what == "feel"):
            self.app.refresh()  # new level cards, the Play button, the Feeling switches
            return
        self._sync_from_job()
        self.app.page.update()

    def _step_pills(self, job: GameJob) -> list[ft.Control]:
        pills: list[ft.Control] = []
        for position, (key, label) in enumerate(game_service.STEPS):
            done = key in job.done or (not job.running and job.result is not None)
            active = key == job.step and job.running and not done
            color = COLORS.success if done else COLORS.accent if active else COLORS.text_dim
            icon = ft.Icons.CHECK_CIRCLE if done else ft.Icons.RADIO_BUTTON_CHECKED if active else ft.Icons.RADIO_BUTTON_UNCHECKED
            pills.append(ft.Row(spacing=4, tight=True, controls=[ft.Icon(icon, size=14, color=color), ft.Text(label, size=12, color=color)]))
            if position < len(game_service.STEPS) - 1:
                pills.append(ft.Container(width=18, height=1, bgcolor=COLORS.border))
        return pills

    def _sync_from_job(self) -> None:
        job = _JOB
        busy = job is not None and job.running
        for button in (self.make_button, self.add_button, self.finish_button):
            button.disabled = busy
        self.stop_button.disabled = not busy or (job is not None and job.cancel_event.is_set())
        self.progress_card.visible = busy
        if job is not None and busy:
            self.steps_row.controls = self._step_pills(job) if job.what != "feel" else []
            self.status_text.value = job.status
            self.detail_text.value = job.detail
            self.progress.value = (len(job.done) + 0.5) / len(STEP_KEYS)
            self.wait_note.value = (
                "This takes a few seconds. When the AI makes sounds or music, up to a minute or two."
                if job.what == "feel"
                else "A new game takes a few minutes (about eight drawings); a new level about four. Leave the Chrome "
                "window that opens alone. You can use other screens meanwhile."
            )
        self.result_card.visible = False
        if job is not None and not job.running and (job.error or job.cancelled):
            self.result_card.content = self._problem_card(job)
            self.result_card.visible = True

    def _problem_card(self, job: GameJob) -> ft.Control:
        color = COLORS.text_muted if job.cancelled else COLORS.error
        again = "Finish my game" if self.game is not None or job.what == "level" else "Make my game"
        return self._card(
            ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
                controls=[
                    ft.Icon(ft.Icons.INFO_OUTLINE if job.cancelled else ft.Icons.ERROR_OUTLINE, color=color, size=18),
                    ft.Text(job.error or "Stopped.", size=13, color=color, expand=True, selectable=True),
                ],
            ),
            ft.Text(
                "Your choices are kept. Fix the problem above, then try again."
                if job.what == "feel"
                else f"Everything made so far is kept. Press {again} to carry on from here.",
                size=12,
                color=COLORS.text_dim,
            ),
        )

    def dispose(self) -> None:
        self._disposed = True
        if _JOB is not None:
            _JOB.unlisten(self._job_listener)


def _short(example: str) -> str:
    words = example.rstrip(".").split()
    return " ".join(words[:6]) + ("…" if len(words) > 6 else "")


async def _run_job(app: "FactoryApp", project: Project, job: GameJob, work, what, generator, attempts: int) -> None:
    try:
        job.result = await asyncio.to_thread(
            work,
            app.manager,
            project,
            what,
            generator,
            attempts=attempts,
            log=job.log,
            cancel_event=job.cancel_event,
        )
    except GameCancelled as exc:
        job.cancelled = True
        job.error = str(exc)
    except (GenerationError, ProjectError, ProcessingError, ValueError) as exc:
        job.error = str(exc)
    except Exception as exc:  # unexpected boundary; keep the app alive
        logger.exception("Make a game run failed")
        job.error = f"Unexpected error: {exc}"
    job.running = False
    if app.current_project is project:
        try:
            app.manager.save_project(project)
        except ProjectError:
            logger.exception("Could not save the project after making a game")
    job.notify()
    if job.result is not None:
        what_done = {
            "level": "Your new level is ready",
            "feel": "Your game's feeling is updated",
        }.get(job.what, f"{job.result.title} is ready to play")
        app.show_snack(what_done, kind="success")


__all__ = ["GameDraft", "GameJob", "MakeGameView", "friendly", "project_for", "saved_game", "step_for"]
