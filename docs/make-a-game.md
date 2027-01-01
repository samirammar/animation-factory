# Make a game

The quickest way from an idea to something you can play.

## Steps

1. Open **Make a game** and write one sentence: who the hero is and where the
   game takes place. "A brave knight in silver armour escapes from a stone
   castle."
2. Check the plan. It shows the game's title, the hero's name, what the hero
   looks like and the place. Komaya knows eight places (Temple, Desert, Tomb,
   Palace, Riverbank, Forest, Castle, Cave) and picks one when your sentence
   names it; for anything else, choose **In my own words**.
3. Optional: **Use my own picture of the hero**. Komaya then animates your
   picture instead of drawing a new hero.
4. Press **Make my game**. It takes a few minutes: about eight drawings. Leave
   the Chrome window Komaya opens alone.
5. Press **Play**. A menu lists the levels. Arrows or A/D run, Space jumps
   (hold it to jump higher), R starts the level again, Esc goes back to the
   menu. Reach the gold bar at the end to go on to the next level.

## Your game's page

Once a game exists, **Make a game** opens on its page: the levels, the hero,
**Play**, and **Add a level**. Write where the hero goes next ("A frozen forest
at night") and press **Add this level**. Komaya draws the new place, gives it
its own shape, and joins it to the end of the game. If a run stops, press
**Finish my game**: it carries on where it stopped.

## Feeling

Every game gets sounds, music and small effects, made by Komaya itself (no
drawing, no downloads):

- **Sounds**: footsteps, a jump and a landing.
- **Music**: a looping tune that fits the first level's place: an old
  Egyptian sound for temples and deserts, a darker one for caves and castles,
  a bright one for forests. **Make a new tune** gives a different one.
- **Effects**: dust when the hero lands or turns, a small shake on big
  landings, and flickering torches (any prop named torch, fire, lamp...).

Turn each one off or on in the **Feeling** card on the game's page; the game
is put together again in a few seconds. In the game, M turns sound off.

### Fine-tuning the feeling

**Feeling** in the sidebar's Fine-tune list (or **Fine-tune the feeling** on
the card) goes further:

- **Sounds**: how loud they are, and a Listen button for each.
- **Music**: the kind of music (fit the place, or pick old Egyptian, dark,
  bright or calm), its speed, how loud it is, a new tune, and Listen.
- **Effects**: dust, shake and flickering torches each on their own, and how
  strong the shake is.

### Sounds, voice and music by AI

Sounds and music can be **Made by** Komaya (free, on this computer) or by
**AI (ElevenLabs)**. The AI also gives the hero a **Voice**: a small grunt on
some jumps, an "oof" after a big fall and a cheer at the goal, with no
talking, the way platform games usually do it.

- Models: `eleven_text_to_sound_v3` for sounds and the voice, `music_v2_5`
  for music (always instrumental). Both were checked against ElevenLabs'
  model list in January 2027; older ones are being retired.
- The key goes in Settings, **API keys**, **ElevenLabs** (or the
  `ELEVENLABS_API_KEY` environment variable).
- **Make with AI** asks once and keeps the result in the game's **AI audio**
  folder, so putting the game together again costs nothing. **Make again with
  AI** asks for new ones.
- If the AI's version is missing, Komaya's own sounds are used.

Changes wait until **Update my game**, so several can go in at once.
**Undo changes** drops them. The numbers end up in `scripts/feel.gd`.

## What it makes

| Step | What | Where |
| --- | --- | --- |
| Hero | The character, drawn on a screen colour and cut out | Characters |
| Idle, Run, Jump | One sprite sheet each (4, 8 and 8 poses) cut into frames | New clip, Animation Studio |
| World | Building blocks, two background layers, props | New map |
| Feeling | Sounds, music, dust, shake, flickering flames | `sounds/`, `effects/`, `scripts/feel.gd` |
| Game | The game to play, and its project files | `exports/game/<title>/` in the project |

The 8 jump poses become four animations in the game: jump (rising), peak,
fall and land.

## Where it goes

A new game starts a new project named after the game. If the open project
already has a character with the hero's name, the game is made there instead,
reusing what that character already has.

## Changing things

Every part is made with the other screens, so you can fix one part and press
**Make my game** again; only what is missing is made, and the game files are
written again. For example, redraw the run in **New clip**, or remake the
level in **New map**, then make the game again.

## The game folder

**Show my game's folder** opens `exports/game/<title>/`. It holds:

- **The game itself** (`<Title>.app` on a Mac). Double-click it to play, or
  give it to a friend on a Mac.
- **Project files**: everything the game is made of, to change it in Godot 4
  (free, godotengine.org). **Customize in Godot** opens it there, where you
  can move blocks, props and the hero, or change how high the hero jumps.

Komaya needs Godot 4 installed once to pack the game; it uses Godot's own
player, so nothing else is downloaded. Godot is what Komaya uses today; the
engine parts live in one place (`core/godot_engine.py`) so other engines can
be added later.

Every level shape is checked to be finishable: gaps, climbs and drops stay
within one jump, and wide pits have a stepping stone in the middle.
