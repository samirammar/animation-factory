# Building a clip from a recipe

Most people use the **New clip** screen, which writes the recipe for you and
saves it in the project's `recipes/` folder. This page covers the recipe file
and the `komaya build` command, for automation or batch runs.

`komaya build` takes one clip from a video, a sprite sheet or prompts to
Godot-ready files. Video is the default on the New clip screen: one
continuous video moves more naturally than frames drawn one by one, and the
frames match each other because they come from the same shot. A sprite sheet
gets the same match a different way: every pose is drawn together in one
image, by the same image setup that designs characters, which works on a free
Gemini account.

## From a video

1. **Video.** Komaya puts the character's first reference image, keyed, on a
   flat screen colour (`start_frame.png`) and asks for a video that starts
   from it. It can also use a video file you give it.
2. **Cycle.** It keys every video frame, compares the poses and finds the
   stretch where the movement repeats most cleanly (for a loop), or the whole
   movement (for play once). Still frames at the start and end are skipped.
3. **Frames.** It cuts the number of frames you asked for, evenly spread over
   that stretch, and processes them like any other frames.
4. **Check.** A flagged frame is swapped for its neighbour in the video.

Where the video is made is chosen in Settings, **Make clip videos with**.
The model is always your choice:

| Choice | What you need |
| --- | --- |
| **Gemini website** (default) | The Google account signed in to Komaya's browser must be on a Google AI plan. Free accounts are told to upgrade, and Komaya shows that instead of retrying. |
| **API service** | Any OpenAI-style service through the OpenAI package: OpenAI (Sora), Google Gemini, xAI, or **Other** with its web address. The service's key (see below) and a video model (Load models lists them). The first frame is fitted to the video's size. OpenAI offers 4, 8 or 12 seconds, so a 6-second clip is made as 8. |
| **Veo API** | `GEMINI_API_KEY` for a project with billing, and a Veo model (Load models lists them). |
| **fal.ai** | `FAL_KEY`, and any fal.ai image-to-video endpoint id, such as `kling/v4.5-preview/image-to-video` (Kling 4.5 Preview, the quick pick). fal.ai bills per second of video. |
| **MCP server** | A server command (started on this computer) or an `https://` address, and the tool that makes videos (Load tools lists them). A token for servers that need one, such as Hugging Face, is read from `KOMAYA_MCP_TOKEN`. |

Komaya sends the start image, the prompt and the length. Models name their
inputs differently, so Komaya guesses the names (for MCP it reads the tool's
input list) and **Video options** fixes the rest: a JSON object merged into
every request. A value of `"{image}"`, `"{prompt}"` or `"{duration}"` puts
that value under the model's own name:

```json
{"first_frame_url": "{image}", "resolution": "480p"}
```

Over MCP the video can come back as an embedded file, a link, or a file path
from a local server. Gradio apps (Hugging Face Spaces with MCP turned on)
only take image links, so Komaya uploads the start image to the app first.

AnimeGen I2V has no hosted API yet, and its demo Space does not have MCP
turned on. A copy of the Space with `mcp_server=True` would work through the
MCP route. Komaya never runs models on your own computer.

## Drawing with an API

With **Draw characters and frames with: API**, pictures are made through the
OpenAI package by the **Service** you pick, with the model you type or pick
from **Load models**:

| Service | Key (environment variable) | Notes |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `OPENAI_BASE_URL` points it at a gateway if you use one. |
| Google Gemini | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | Pictures with reference images use Google's own connection: its OpenAI-style address takes words only. |
| xAI | `XAI_API_KEY` | |
| Other | `OPENAI_COMPATIBLE_API_KEY` | Enter the service's web address (usually ending in `/v1`). |

Paste keys in Settings, **API keys** (saved encrypted; the unlock key stays in the system keychain), or set the environment variables, which are used first.

Komaya keeps the video next to the frames, in
`working/generated/<character>/<animation>/`:

| File | What it is |
| --- | --- |
| `source.mp4` | The video the frames were cut from. Running the build again reuses it. |
| `start_frame.png` | The image the video was asked to start from. |
| `cut.json` | Where the cycle starts, how long it is, which video frames were used and how well the cycle closes. |
| `frame_0001.png`… | The cut frames. |

## From a sprite sheet

1. **Sheet.** Komaya asks the image route from Settings, **Draw characters
   and frames with** (the Gemini website in Chrome, or an image API), for one
   image with every pose of the movement in a grid on a flat screen colour.
   The character's reference images are attached. The grid has no empty
   cells when it can and is at most 5 wide: 8 poses are 4 × 2, 6 are 3 × 2,
   12 are 4 × 3. It can also use a sheet you give it.
2. **Cut.** Image models rarely draw a neat grid, so Komaya cuts from the
   drawing, not from the grid. Every figure-sized shape is one pose, loose
   bits (a sword, dust) join the pose next to them, and specks far from every
   pose are left out. When poses touch, each row is split at the emptiest
   columns near where the cuts should be. A cut that would go through a body
   means the sheet has the wrong number of poses: Komaya says how many it saw
   and asks for a new sheet instead of guessing.
3. **Frames.** Each pose is cropped on the sheet's own backdrop and
   processed like any other frame: keyed, scaled together, feet aligned.
4. **Check.** If a frame is flagged, Komaya draws a new sheet, up to
   *attempts per frame* sheets, and keeps the sheet with the fewest problems.

Komaya keeps the sheet next to the frames, in
`working/generated/<character>/<animation>/`:

| File | What it is |
| --- | --- |
| `sheet.png` | The sheet the frames were cut from. Running the build again reuses it. |
| `sheet_cut.png` | The same sheet with every cut boxed and numbered. |
| `sheet_cut.json` | The grid asked for, how the sheet was cut, every pose's box and the backdrop. |
| `sheet.try1.png`… | Earlier sheets from the same run, kept for a look. |
| `frame_0001.png`… | The cut frames. |

Your own sheet works the same way (**My sheet** on New clip, or `file` in the
recipe): poses read left to right, top to bottom, on a plain or transparent
background, with the pose count set to match.

## From prompts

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

A video recipe has a `video` block instead of `frames`:

```json
{
  "version": 1,
  "character": "Tock",
  "animation": "Run",
  "fps": 18,
  "loop": true,
  "frame_width": 128,
  "frame_height": 128,
  "references": ["refs/tock.png"],
  "video": {
    "motion": "running at full speed, knees driving up, arms pumping",
    "frame_count": 8,
    "duration_s": 8
  }
}
```

| `video` field | Default | Meaning |
| --- | --- | --- |
| `motion` | required unless `file` | What the character does. |
| `frame_count` | 8 | Frames to cut, 2 to 64. |
| `duration_s` | 8 | Video length to ask for: 4, 6 or 8 seconds. |
| `file` | none | Use this video (mp4, mov, m4v or webm) instead of making one. Any flat backdrop works. |
| `start_image` | first reference | The image the video starts from. |

A sprite sheet recipe has a `sheet` block instead:

```json
{
  "version": 1,
  "character": "Tock",
  "animation": "Run",
  "fps": 18,
  "references": ["refs/tock.png"],
  "sheet": {
    "motion": "running at full speed, knees driving up, arms pumping",
    "frame_count": 8
  }
}
```

| `sheet` field | Default | Meaning |
| --- | --- | --- |
| `motion` | required unless `file` | What the character does. |
| `frame_count` | 8 | Poses on the sheet, 2 to 16. Make a video for longer clips. |
| `file` | none | Use this sheet (png, jpg, jpeg or webp) instead of drawing one. |

A recipe has one of `video`, `sheet` or `frames`.

A frame recipe lists the frames:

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
| `frames` | required without `video` | Each frame has a `prompt` (with an optional `pose` image) or a ready `image`. |
| `regenerate_on` | `["error"]` | Which quality issue levels cause a redraw. Add `"warning"` to be stricter. |

Generated frames are saved in `working/generated/<character>/<animation>/` in
the project. The preview video goes to `exports/previews/`.
