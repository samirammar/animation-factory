# Komaya brand

<img src="../packaging/icons/animation-factory.svg" width="120" alt="Komaya mark">

**Komaya** (コマ屋, "the frame shop"). Tagline: *Frames in, Godot out.*

This app used to be called Animation Factory.

## Where the identity comes from

The app's work is what a Japanese animation studio does by hand: key
drawings (genga) and in-betweens (douga) become timed frames (koma) on a
timesheet, get checked, and ship. The brand borrows from that desk and from
manga printing, not from anime characters or any particular studio or title.

| Source | What it gives the brand |
| --- | --- |
| **Koma (コマ)** | In animation a *koma* is one frame; "on twos" means each drawing is held for two koma. In manga a *koma* is one panel. The same word covers both things this app handles. |
| **The animator's pencils** | Animators rough in coloured pencil (traditionally red) and use non-photo blue for construction lines the scanner drops; the graphite line is what ships. In Komaya the blue pencil marks what you can act on, and the red pencil marks "now". |
| **Screentone (網点, amiten)** | Manga greys are dots on adhesive tone sheets. Small dots read as light grey and large dots as dark. The mark uses a graded tone. |
| **Manga panels and gutters** | Slanted gutters signal action and turn a page into a sequence. The mark is a single page split into two panels. |
| **Sumi ink and washi paper** | Dark surfaces are warm ink rather than blue-grey slate, and text is paper white, so the screen feels like a lit desk at night. |

### Names considered

- **Koma.** The clearest word, but already used by a GPL "AI anime" tool and by
  a stop-motion app (KOMA KOMA).
- **Sakuga** (作画). This is the fandom's word for standout animation, used for
  communities and booru sites, so it would be crowded and slightly off-meaning.
- **Nakawari** (中割り, in-betweening). Accurate, but hard to say and spell.
- **Komaya.** Chosen. *-ya* (屋) names a trade shop, as in a ramen-ya or a
  hon-ya (bookshop), so the name keeps the spirit of "factory" while saying
  exactly what is made there. A search found no app or tool by this name.

## Mark

A sheet of washi paper with two inked panels split by a slanted gutter. The
upper panel is filled with the red pencil (shu). The lower panel carries a
screentone in sumi ink that grows from fine to heavy toward the corner. At
16 px it still reads as a red and grey diagonal on paper, in light and dark
browser tabs alike.

- Source of truth: `scripts/make_brand_assets.py`. It writes
  `packaging/icons/animation-factory.svg` and `.png` (the file names are kept
  for the packaging scripts), plus `src/animation_factory/assets/icon.png`
  (window and dock icon), `favicon.png` (web) and `mark-64.png` (sidebar).
- Do not recolour it, put it on a red background, or add a glow. On dark UI
  surfaces it sits as is, because the paper tile is its own background.
- The wordmark is "Komaya" at 17/700 with コマ屋 below it at 10/400 in
  `text_dim` (`ui/brand.py`).

## Palette

The hex values are Komaya's own readings of the traditional colours, tuned
for contrast on dark surfaces. They are not quoted from any one colour atlas,
since published values for the same name vary between sources.

| Role | Token | Hex | Named after |
| --- | --- | --- | --- |
| Workspace | `bg` / `surface` / `surface_alt` | `#100E12` / `#19161C` / `#211D25` | sumi (墨), warm ink black |
| Lines | `border` / `border_strong` | `#2F2A35` / `#453E4D` | thinned sumi |
| Text | `text` / `text_muted` / `text_dim` | `#F0E9DE` / `#A89F97` / `#766E73` | washi (和紙) paper |
| Actions, selection | `accent` | `#5A73FF` | gunjō (群青) ultramarine, the blue pencil |
| Now, brand | `playhead` | `#FF5B36` | shu (朱) vermilion, the red pencil |
| Done | `success` | `#5CCB98` | wakatake (若竹), young bamboo |
| Needs a look | `warning` | `#F4B63F` | yamabuki (山吹), kerria gold |
| Broken | `error` | `#F2557F` | beni (紅), safflower crimson, kept pinker than shu |
| Information | `info` | `#5EC4E0` | mizu (水), water |
| Stage | `stage` / `stage_glow` | `#0A0809` / `#211B24` | a darker pool of ink under the art |

Rules: the red pencil appears only for time (the playhead, the current-frame
timecode) and for the mark. Blue is the only colour that means "click".
Everything else stays ink and paper, so the sprite on stage is the brightest
thing on screen.

## Voice

Plain and exact, like a timesheet: "12 frames, 18 fps, loops". Sentence case,
no hype, and no Japanese in the UI beyond the wordmark. Terms such as koma and
genga belong in this document and in tooltips, not in labels.

## What did not change

So existing installs keep working, the internal identifiers stay as they
were: the Python package `animation_factory`, the `animation-factory`
command (a `komaya` command is added next to it), the settings folder, the
default `AnimationFactoryProjects` folder, and the packaging file names.

## Research notes

- On koma, genga, douga and timing on ones or twos: standard Japanese production
  terms, cross-checked against studio credit roles. For example,
  [Sakugabooru's KyoAni pipeline notes](https://blog.sakugabooru.com/2021/10/31/rebuilding-kyoani-unique-pipeline-miss-kobayashis-dragon-maid-s-production-notes/).
- On coloured and non-photo-blue pencils in animation:
  [Why animators use red pencils](https://ghostfantasyart.blogspot.com/2020/03/why-animators-use-red-pencils.html)
  and [Why is everyone using blue pencils](https://lothlenan.squarespace.com/tutorialsblog/2021/5/2/why-is-everyone-using-blue-pencils-part-1?format=amp).
- On screentone, amiten and speed lines:
  [Manga iconography](https://en.wikipedia.org/wiki/Manga_iconography),
  [Amiten](https://www.japanesewithanime.com/2020/04/amiten.html) and
  [Motion lines](https://en.wikipedia.org/wiki/Motion_lines).
- On traditional colour names: [Traditional colors of Japan](https://www.wikipedia.com/wiki/Japanese_colors).
  The values vary between sources, as noted above.
- On name collisions: [KOMA KOMA](https://apps.apple.com/us/app/koma-koma-for-ipad/id635794784)
  and a GPL "Koma" AI-anime tool listed on
  [repohot](https://repohot.pages.dev/en/tools/koma/).
