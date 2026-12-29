# Building a clip from a recipe

Most people use the **New clip** screen, which writes the recipe for you and
saves it in the project's `recipes/` folder. This page covers the recipe file
and the `komaya build` command, for automation or batch runs.

`komaya build` takes one clip from prompts to Godot-ready files:

1. **Generate** each missing frame with the route chosen in Settings, Image
   generation (the Gemini website in Chrome, or an image API).
2. **Process** the frames: key out the green background, fit them to the frame
   size, set the pivot.
3. **Check** them with Quality Control. A frame with an error, or an empty
   frame, is generated again, up to *attempts per frame* rounds. The rejected
   try is kept as `frame_0002.try1.png`.
4. **Export** a sprite sheet, the Godot files and a preview video.

It never approves a clip. Review it in Quality Control first.

```sh
uv run komaya build ahmose_idle.json --project ~/AnimationFactoryProjects/Ahmose
```

| Option | Effect |
| --- | --- |
| `--project DIR` | The project folder. It is created if it does not exist. |
| `--no-generate` | Use only frames already on disk. Stop if one is missing. |
| `--regenerate` | Draw every generated frame again, even ones already on disk. |
| `--no-export` | Stop after the quality check. |

Running it again reuses the frames already generated, so a second run only
fills gaps and redraws flagged frames.

## Recipe format

A recipe is a JSON file. Paths are relative to the recipe file.

```json
{
  "version": 1,
  "character": "Ahmose",
  "animation": "Idle relaxed",
  "fps": 12,
  "loop": true,
  "frame_width": 128,
  "frame_height": 128,
  "style_prompt": "Hand-drawn 2D game sprite, side view facing right, full body. Match the attached model sheet exactly.",
  "references": ["refs/ahmose_model_sheet.png"],
  "frames": [
    { "prompt": "Standing, weight even, chest at rest.", "pose": "poses/idle_01.png" },
    { "prompt": "Chest rises slightly, shoulders lift a little.", "pose": "poses/idle_02.png" },
    { "image": "frames/idle_03_final.png" }
  ]
}
```

| Field | Default | Meaning |
| --- | --- | --- |
| `character`, `animation` | required | Names in the project. Created if missing. Rebuilding replaces the animation's frames. |
| `fps`, `loop`, `direction` | 12, true, forward | Playback. |
| `frame_width`, `frame_height` | source size | Output frame size. |
| `scale_mode`, `pivot` | match, bottom_center | How frames are sized and anchored. `match` evens out the character's size across frames before fitting, since image models draw it a little bigger or smaller each time. |
| `screen_color` | `auto` | The flat color the art is drawn on, then removed: `#00FF00` green, `#FF00FF` magenta or `#0000FF` blue. `auto` picks the one that clashes least with the reference images, so a green character is drawn on magenta. Komaya adds the background line to every prompt, so leave the background out of your prompts. |
| `background` | screen | Background removal. The screen key clears that colour everywhere, including gaps between arm and body, and cleans tinted edges. |
| `style_prompt` | empty | Put before every frame's prompt. |
| `references` | none | Images sent with every frame, such as the model sheet. |
| `frames` | required | Each frame has a `prompt` (with an optional `pose` image) or a ready `image`. |
| `regenerate_on` | `["error"]` | Which quality issue levels cause a redraw. Add `"warning"` to be stricter. |

Generated frames are saved in `working/generated/<character>/<animation>/` in
the project. The preview video goes to `exports/previews/`.
