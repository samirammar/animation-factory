"""Feeling: fine-tune how the game sounds and feels.

The Make a game home has the three quick switches (sounds, music, effects).
This screen goes further: how loud the sounds and the music are, which kind of
music, how fast it goes, and each small effect on its own. Every sound can be
heard here before the game is updated.

Changes wait in a draft until **Update my game**, so moving a few sliders puts
the game together once. The draft lives at module level: leaving the screen
and coming back keeps it.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING

import flet as ft

from ...core import audio_generation, game_service
from ...core.game_plan import GameSpec
from ...ui.components.primitives import (
    compact_text_button,
    ghost_button,
    page_header,
    primary_button,
    secondary_button,
    styled_dropdown,
)
from ...ui.theme import COLORS
from ...utils.system import play_sound, stop_sound
from ..make_game.view import MOOD_WORDS, GameJob, MakeGameView, saved_game

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

logger = logging.getLogger(__name__)

STYLE_WORDS = {
    "ancient": "Old Egyptian",
    "dark": "Dark and tense",
    "bright": "Bright and happy",
    "calm": "Calm",
}
LISTEN_WORDS = {
    "step": "Footstep",
    "jump": "Jump",
    "land": "Landing",
    "music": "The tune",
    "voice_jump": "Jump",
    "voice_land": "Big fall",
    "voice_win": "Cheer",
}
SOURCE_WORDS = {"komaya": "Komaya (free)", "ai": "AI (ElevenLabs)"}
AI_WORDS = {"sounds": "the sounds", "voice": "the voice", "music": "the music"}

# Changes not yet put into the game, per game: {(project folder, title): {field: value}}.
_PENDING: dict[tuple[str, str], dict] = {}


class FeelingView(MakeGameView):
    def __init__(self, app: "FactoryApp") -> None:
        super().__init__(app)
        self.game = saved_game(app.current_project)
        self.update_button = primary_button("Update my game", icon=ft.Icons.AUTO_FIX_HIGH, on_click=self._on_update)
        self.undo_button = ghost_button("Undo changes", icon=ft.Icons.UNDO, on_click=self._on_undo)
        self.pending_note = ft.Text("", size=12, color=COLORS.warning)
        self._needs: list[tuple[ft.Control, str]] = []  # controls that follow a switch

    # ------------------------------------------------------------- state

    @property
    def _key(self) -> tuple[str, str]:
        project = self.app.current_project
        assert project is not None and self.game is not None
        return (str(project.directory), self.game.title)

    @property
    def _pending(self) -> dict:
        return _PENDING.setdefault(self._key, {})

    def _draft(self) -> GameSpec:
        """The saved game with the changes not yet put in."""
        assert self.game is not None
        game = self.game.model_copy(deep=True)
        game.feel = game.feel.model_copy(update=self._pending)
        return game

    def _set(self, key: str, value: object) -> None:
        assert self.game is not None
        if getattr(self.game.feel, key) == value:
            self._pending.pop(key, None)
        else:
            self._pending[key] = value
        self._sync_draft()
        self.app.page.update()

    # ------------------------------------------------------------ building

    def build(self) -> ft.Control:
        if self.game is None:
            return self._build_empty()
        game = self._draft()
        project = self.app.current_project
        assert project is not None
        self._made = game_service.ai_made(project, self.game)
        self._has_key = audio_generation.api_key() is not None
        header = page_header(
            "Feeling",
            f"Fine-tune how {self.game.title} sounds and feels. Listen first, then update your game.",
            actions=[self.stop_button, self.undo_button, self.update_button],
        )
        body = ft.Column(
            spacing=14,
            controls=[
                self.error_text,
                self._sounds_card(game),
                self._voice_card(game),
                self._music_card(game),
                self._effects_card(game),
                ft.Text(
                    "While playing, press M to turn the sound off or on. "
                    "To change the numbers by hand, open scripts/feel.gd in your game's project files.",
                    size=11,
                    color=COLORS.text_dim,
                ),
                self.pending_note,
                self.progress_card,
                self.result_card,
            ],
        )
        self._sync_from_job()
        self._sync_draft()
        return ft.Column(controls=[header, body], spacing=22)

    def _build_empty(self) -> ft.Control:
        return ft.Column(
            spacing=22,
            controls=[
                page_header("Feeling", "Fine-tune how your game sounds and feels."),
                self._card(
                    ft.Text("There is no game in this project yet.", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
                    ft.Text(
                        "Make a game first. Komaya adds sounds, music and effects to it, and you can fine-tune them here.",
                        size=12,
                        color=COLORS.text_dim,
                    ),
                    ft.Row(controls=[primary_button("Make a game", icon=ft.Icons.SPORTS_ESPORTS_OUTLINED, on_click=lambda _e: self.app.navigate("make_game"))]),
                ),
            ],
        )

    def _title(self, key: str, label: str, about: str) -> ft.Control:
        assert self.game is not None
        switch = ft.Switch(
            value=getattr(self._draft().feel, key),
            active_color=COLORS.accent,
            on_change=lambda e: self._set(key, bool(e.control.value)),
        )
        return ft.Row(
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                switch,
                ft.Column(
                    spacing=2,
                    tight=True,
                    expand=True,
                    controls=[
                        ft.Text(label, size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
                        ft.Text(about, size=12, color=COLORS.text_dim),
                    ],
                ),
            ],
        )

    def _slider(self, key: str, label: str, low: str, high: str, *, start: int, end: int, needs: str) -> ft.Control:
        value = getattr(self._draft().feel, key)
        # CupertinoSlider, not ft.Slider: the Material one covers the sidebar (see the Animation Studio).
        slider = ft.CupertinoSlider(
            min=start,
            max=end,
            divisions=(end - start) // 5,
            value=value,
            active_color=COLORS.accent,
            thumb_color=COLORS.text,
            expand=True,
            on_change_end=lambda e: self._set(key, int(round(e.control.value))),
        )
        row = ft.Row(
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Text(label, size=12, color=COLORS.text_muted, width=110),
                ft.Text(low, size=11, color=COLORS.text_dim),
                slider,
                ft.Text(high, size=11, color=COLORS.text_dim),
            ],
        )
        self._needs.append((slider, needs))
        return row

    def _listen_row(self, *what: str, needs: str) -> ft.Control:
        buttons: list[ft.Control] = []
        for item in what:
            button = compact_text_button(LISTEN_WORDS[item], icon=ft.Icons.PLAY_ARROW_ROUNDED, on_click=partial(self._on_listen, item))
            self._needs.append((button, needs))
            buttons.append(button)
        stop = compact_text_button("Stop", icon=ft.Icons.STOP_ROUNDED, on_click=lambda _e: stop_sound(), color=COLORS.text_muted)
        return ft.Row(spacing=4, wrap=True, controls=[ft.Text("Listen", size=12, color=COLORS.text_muted, width=110), *buttons, stop])

    def _source(self, key: str, needs: str) -> ft.Control:
        """Who makes this part: Komaya or the AI."""
        picker = styled_dropdown(
            label="Made by",
            value=getattr(self._draft().feel, key),
            options=[ft.DropdownOption(key=k, text=words) for k, words in SOURCE_WORDS.items()],
            on_select=lambda e: self._set_source(key, e.control.value or "komaya"),
        )
        picker.width = 300
        self._needs.append((picker, needs))
        return picker

    def _ai_row(self, part: str, needs: str) -> ft.Control:
        """Whether the AI has made this part, and the button that asks it."""
        made = part in self._made
        button = secondary_button(
            "Make again with AI" if made else "Make with AI",
            icon=ft.Icons.AUTO_AWESOME_OUTLINED,
            on_click=partial(self._on_ai, part),
        )
        if not self._has_key:
            button.disabled = True
            note = ft.Row(
                spacing=4,
                tight=True,
                controls=[
                    ft.Text("Needs an ElevenLabs key.", size=12, color=COLORS.warning),
                    compact_text_button("Add it in Settings", on_click=lambda _e: self.app.navigate("settings")),
                ],
            )
        else:
            self._needs.append((button, needs))
            note = ft.Text(
                "Made. Press the button for new ones; each time costs a little on your ElevenLabs plan."
                if made
                else "Not made yet. It takes a few seconds and costs a little on your ElevenLabs plan.",
                size=12,
                color=COLORS.text_dim,
            )
        return ft.Row(spacing=12, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[button, note])

    def _sounds_card(self, game: GameSpec) -> ft.Control:
        ai = game.feel.sound_source == "ai"
        return self._card(
            self._title("sounds", "Sounds", f"Footsteps, a jump and a landing for {game.hero_name}."),
            self._source("sound_source", "sounds"),
            *([self._ai_row("sounds", "sounds")] if ai else []),
            self._slider("sound_volume", "Volume", "Quiet", "Loud", start=0, end=100, needs="sounds"),
            self._listen_row("step", "jump", "land", needs="sounds"),
            spacing=10,
        )

    def _voice_card(self, game: GameSpec) -> ft.Control:
        return self._card(
            self._title(
                "voice",
                "Voice",
                f"Short sounds from {game.hero_name}: a small grunt on some jumps, an \"oof\" after a big fall, "
                "and a cheer at the goal. No talking, so it never gets in the way. Made by AI.",
            ),
            self._ai_row("voice", "voice"),
            self._listen_row("voice_jump", "voice_land", "voice_win", needs="voice_made"),
            ft.Text("Uses the Sounds volume.", size=11, color=COLORS.text_dim),
            spacing=10,
        )

    def _music_card(self, game: GameSpec) -> ft.Control:
        place = game_service.place_mood(game)
        options = [ft.DropdownOption(key="place", text=f"Fit the place ({STYLE_WORDS[place].lower()})")]
        options += [ft.DropdownOption(key=key, text=words) for key, words in STYLE_WORDS.items()]
        style = styled_dropdown(
            label="Kind of music",
            value=game.feel.music_style,
            options=options,
            on_select=lambda e: self._set("music_style", e.control.value or "place"),
        )
        style.width = 300
        new_tune = compact_text_button("Make a new tune", icon=ft.Icons.SHUFFLE, on_click=self._on_new_tune)
        self._needs += [(style, "music"), (new_tune, "music")]
        mood = MOOD_WORDS.get(game_service.music_mood(game), "a calm sound")
        ai = game.feel.music_source == "ai"
        if ai:
            new_tune.visible = False  # the AI makes a new one with its own button
        return self._card(
            self._title("music", "Music", f"A tune that plays all through the game, with {mood}."),
            self._source("music_source", "music"),
            *([self._ai_row("music", "music")] if ai else []),
            ft.Row(spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[style, new_tune]),
            self._slider("music_speed", "Speed", "Slower", "Faster", start=70, end=130, needs="music"),
            self._slider("music_volume", "Volume", "Quiet", "Loud", start=0, end=100, needs="music"),
            self._listen_row("music", needs="music"),
            spacing=10,
        )

    def _effects_card(self, game: GameSpec) -> ft.Control:
        def part(key: str, label: str, about: str) -> ft.Control:
            checkbox = ft.Checkbox(
                label=label,
                value=getattr(game.feel, key),
                active_color=COLORS.accent,
                on_change=lambda e: self._set(key, bool(e.control.value)),
            )
            self._needs.append((checkbox, "effects"))
            return ft.Column(
                spacing=0,
                tight=True,
                controls=[checkbox, ft.Container(ft.Text(about, size=12, color=COLORS.text_dim), padding=ft.Padding.only(left=44))],
            )

        return self._card(
            self._title("effects", "Effects", "Small touches that make the world react. Turn each one on or off."),
            part("dust", "Dust", f"Puffs of dust when {game.hero_name} lands, jumps or turns fast."),
            part("shake", "Shake", "The view shakes a little after a big fall."),
            self._slider("shake_strength", "Shake strength", "Soft", "Strong", start=0, end=100, needs="shake"),
            part("flames", "Flickering torches", "Torches, fires and lamps flicker and glow."),
            spacing=10,
        )

    # ---------------------------------------------------------------- sync

    def _sync_draft(self) -> None:
        """Grey out what a switched-off part controls; show whether there is something to update."""
        if self.game is None:
            return
        feel = self._draft().feel
        on = {
            "sounds": feel.sounds,
            "music": feel.music,
            "effects": feel.effects,
            "shake": feel.effects and feel.shake,
            "voice": feel.voice,
            "voice_made": feel.voice and "voice" in getattr(self, "_made", set()),
        }
        for control, needs in self._needs:
            control.disabled = not on[needs] or self._busy()
        changed = bool(self._pending)
        self.update_button.disabled = not changed or self._busy()
        self.undo_button.disabled = not changed or self._busy()
        self.pending_note.value = "You have changes that are not in your game yet. Press Update my game." if changed else ""

    def _sync_from_job(self) -> None:
        super()._sync_from_job()
        if self.game is not None:
            self._sync_draft()

    # -------------------------------------------------------------- actions

    def _on_update(self, _event: object = None) -> None:
        project = self.app.current_project
        if self._busy() or project is None or self.game is None or not self._pending:
            return
        changes = dict(self._pending)
        _PENDING.pop(self._key, None)
        stop_sound()
        self._start(project, GameJob(self.game.hero_name, "feel"), game_service.update_feel, changes)

    def _on_undo(self, _event: object = None) -> None:
        if self.game is not None:
            _PENDING.pop(self._key, None)
            self.app.refresh()

    def _set_source(self, key: str, value: str) -> None:
        self._set(key, value)
        self.app.refresh()  # show or hide the AI row

    def _on_ai(self, part: str, _event: object = None) -> None:
        project = self.app.current_project
        if self._busy() or project is None or self.game is None:
            return
        request = {"parts": [part], "changes": dict(self._pending)}
        _PENDING.pop(self._key, None)
        stop_sound()
        self._start(project, GameJob(self.game.hero_name, "feel"), game_service.make_ai_audio, request)

    def _on_new_tune(self, _event: object = None) -> None:
        self._set("tune", self._draft().feel.tune + 1)

    async def _on_listen(self, what: str, _event: object = None) -> None:
        if self.game is None:
            return
        game = self._draft()
        folder = self.app.settings_store.data_dir / "listen"
        project = self.app.current_project
        ai_folder = game_service.ai_audio_folder(project, self.game.title) if project is not None else None
        try:
            data = await asyncio.to_thread(game_service.listen, game, what, ai_folder)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{what}.wav"
            path.write_bytes(data)
            played = play_sound(path)
        except (OSError, ValueError) as exc:
            logger.exception("Could not play a sound")
            self.app.show_snack(f"Could not play that sound: {exc}", kind="error")
            return
        if not played:
            self.app.show_snack("This computer has no sound player Komaya can use.", kind="warning")

    def dispose(self) -> None:
        stop_sound()
        super().dispose()
