"""Generate key-pose images from a prompt plus reference images.

Two routes, picked in Settings (``AppSettings.generation``):

* **Browser** (default): drives the Gemini website in Google Chrome with a
  dedicated profile, so the user signs in once and their normal browser is
  untouched. Needs the optional ``playwright`` package.
* **API**: the chosen service and model through the OpenAI package
  (:mod:`.openai_generation`): OpenAI, Google Gemini, xAI, or any other
  OpenAI-style service at its own address. For Google, pictures with
  reference images use Google's own ``generateContent``, because its
  OpenAI-style address takes words only. Model names change often, so none
  is hard-coded: ``list_models`` asks the service for its current ones.

Clips are cut from a generated **video** (``VideoGenerator``). Where the
video comes from is chosen separately (``GenerationSettings.video_source``),
and the model is always the user's choice:

* the Gemini website (needs a Google AI plan on that account),
* any OpenAI-style service through the OpenAI package (such as Sora),
* Google's Veo models through the Gemini API (``predictLongRunning``),
* any fal.ai image-to-video model, such as Kling 4.5 (``FAL_KEY``),
* a tool on any MCP server, local (a command) or remote (an address).

API keys come from environment variables or, when typed in Settings, from
Komaya's encrypted store (``settings_db``); environment variables win. Keys
are never logged.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import logging
import mimetypes
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from PIL import Image

from .mcp_client import TOKEN_ENV as MCP_TOKEN_ENV
from .mcp_client import McpClient, McpError, McpTool, is_http
from .models import GenerationRoute, GenerationSettings, ImageProvider, VideoSource

logger = logging.getLogger(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
OPENAI_BASE_URL = "https://api.openai.com"
API_KEY_ENV: dict[ImageProvider, tuple[str, ...]] = {
    ImageProvider.GEMINI: ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    ImageProvider.OPENAI: ("OPENAI_API_KEY",),
    ImageProvider.XAI: ("XAI_API_KEY",),
    ImageProvider.OTHER: ("OPENAI_COMPATIBLE_API_KEY",),
}
MODEL_EXAMPLES: dict[ImageProvider, str] = {
    ImageProvider.GEMINI: "gemini-3.1-flash-image-preview",
    ImageProvider.OPENAI: "gpt-image-2.6-flare",
    ImageProvider.XAI: "grok-2-image",
    ImageProvider.OTHER: "the model name your service uses",
}
VIDEO_MODEL_EXAMPLES: dict[ImageProvider, str] = {
    ImageProvider.OPENAI: "sora-2",
    ImageProvider.GEMINI: "a video model on your Gemini key",
    ImageProvider.XAI: "a video model on your xAI key",
    ImageProvider.OTHER: "the video model your service uses",
}
BROWSER_PROFILE_FOLDER = "browser-profile"
KEYCHAIN_ARGS = ["--use-mock-keychain", "--password-store=basic"]
BROWSER_NEEDS_PLAYWRIGHT = (
    "The browser route needs the Playwright package. Install it with "
    "'uv sync', then restart the app."
)
REQUEST_TIMEOUT_S = 300.0
# Gemini's website can take over 5 minutes per image when busy; it keeps drawing, so wait longer.
BROWSER_TIMEOUT_S = 600.0


class GenerationError(RuntimeError):
    """A generation request failed; the message is safe to show to the user."""


class GenerationBlocked(GenerationError):
    """The drawing site wants a person to act first; trying again at once will not help."""


GOOGLE_CHECK = (
    "Google is showing its \"unusual traffic\" check instead of Gemini, after many drawings in a row. "
    "Open Settings, Image generation, Open browser to sign in, and complete the check yourself "
    "(or wait an hour or so). Then press the button again: everything made so far is kept."
)


@dataclass(frozen=True)
class GenerationRequest:
    prompt: str
    images: tuple[Path, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.prompt.strip():
            raise GenerationError("The prompt is empty.")
        for path in self.images:
            if not Path(path).is_file():
                raise GenerationError(f"Reference image not found: {path}")


class ImageGenerator(Protocol):
    def generate(self, request: GenerationRequest) -> bytes:
        """Return the generated image as PNG bytes."""
        ...


VIDEO_DURATIONS = (4, 6, 8)
VIDEO_ASPECTS = ("16:9", "9:16")
# Video jobs take minutes; Veo usually needs 1-6, a busy website longer.
VIDEO_TIMEOUT_S = 900.0


@dataclass(frozen=True)
class VideoRequest:
    """Animate ``image`` (the first frame) as ``prompt`` describes.

    ``last_frame`` asks the model to end on that image; giving the start
    image again makes the video come back to where it began, which helps
    loops. Only the API route can honour it.
    """

    prompt: str
    image: Path | None = None
    last_frame: Path | None = None
    duration_s: int = 8
    aspect_ratio: str = "16:9"

    def __post_init__(self) -> None:
        if not self.prompt.strip():
            raise GenerationError("The prompt is empty.")
        for path in (self.image, self.last_frame):
            if path is not None and not Path(path).is_file():
                raise GenerationError(f"Image not found: {path}")
        if self.last_frame is not None and self.image is None:
            raise GenerationError("A last frame needs a first frame too.")
        if self.duration_s not in VIDEO_DURATIONS:
            raise GenerationError("Video length must be 4, 6 or 8 seconds.")
        if self.aspect_ratio not in VIDEO_ASPECTS:
            raise GenerationError("Video shape must be 16:9 or 9:16.")


class VideoGenerator(Protocol):
    def generate_video(self, request: VideoRequest) -> bytes:
        """Return the generated video as MP4 (or WebM) bytes."""
        ...


def check_video(data: bytes) -> bytes:
    """Make sure ``data`` looks like an MP4/MOV or WebM file."""
    if len(data) > 12 and (data[4:8] == b"ftyp" or data[:4] == b"\x1a\x45\xdf\xa3"):
        return data
    raise GenerationError("The returned file is not a video.")


# --------------------------------------------------------------------- HTTP


class HttpClient(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> tuple[int, bytes]: ...


class UrllibClient:
    """Minimal HTTP client on the standard library (no extra dependency)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> tuple[int, bytes]:
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310 - https only
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GenerationError(f"Could not reach {url.split('?')[0]}: {exc}") from exc


def _json_or_error(status: int, payload: bytes, provider: str) -> dict:
    try:
        data = json.loads(payload.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}
    if status >= 400:
        message = ""
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or "")
            elif isinstance(err, str):
                message = err
        hint = {
            401: " Check the API key.",
            403: " The key is not allowed to use this model.",
            404: " The model name may be wrong; use Load models to see what is available.",
            429: " Rate limit or quota reached; try again later.",
        }.get(status, "")
        raise GenerationError(f"{provider} returned HTTP {status}. {message}{hint}".strip())
    if not isinstance(data, dict):
        raise GenerationError(f"{provider} returned an unexpected response.")
    return data


def to_png(data: bytes) -> bytes:
    """Normalise any image bytes to RGBA PNG."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            out = io.BytesIO()
            image.convert("RGBA").save(out, format="PNG")
            return out.getvalue()
    except Exception as exc:  # Pillow raises several types for bad data
        raise GenerationError(f"The returned image could not be read: {exc}") from exc


def _mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "image/png"


# ------------------------------------------------------------------- keys


_saved_keys: Callable[[], Mapping[str, str]] | None = None


def use_saved_keys(source: Callable[[], Mapping[str, str]] | None) -> None:
    """Where keys come from when no ``env`` is given: the app passes its settings store here."""
    global _saved_keys
    _saved_keys = source


def environment(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """``env`` when given; else environment variables, then keys saved in Komaya (environment wins)."""
    if env is not None:
        return env
    if _saved_keys is not None:
        try:
            return _saved_keys()
        except Exception:  # saved keys are a convenience; never block on them  # noqa: BLE001
            logger.warning("Could not read saved keys", exc_info=True)
    return os.environ


def api_key_env(provider: ImageProvider, env: Mapping[str, str] | None = None) -> tuple[tuple[str, ...], str | None]:
    """Environment variable names for ``provider`` and the one that is set."""
    env = environment(env)
    names = API_KEY_ENV[provider]
    for name in names:
        if env.get(name, "").strip():
            return names, name
    return names, None


def _api_key(provider: ImageProvider, env: Mapping[str, str] | None) -> str:
    names, found = api_key_env(provider, env)
    if found is None:
        raise GenerationError(
            f"No API key found. Set {' or '.join(names)} in the environment, then restart the app."
        )
    return environment(env)[found].strip()


# ----------------------------------------------------------------- Gemini


class GeminiApiGenerator:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        http: HttpClient | None = None,
        base_url: str = GEMINI_BASE_URL,
    ) -> None:
        if not model:
            raise GenerationError("Choose an image model in Settings first.")
        self.model = model
        self._key = api_key
        self._http = http or UrllibClient()
        self._base = base_url.rstrip("/")

    def generate(self, request: GenerationRequest) -> bytes:
        parts: list[dict] = [{"text": request.prompt}]
        for path in request.images:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": _mime(Path(path)),
                        "data": base64.b64encode(Path(path).read_bytes()).decode("ascii"),
                    }
                }
            )
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        status, payload = self._http.request(
            "POST",
            f"{self._base}/v1beta/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self._key, "Content-Type": "application/json"},
            body=json.dumps(body).encode("utf-8"),
        )
        data = _json_or_error(status, payload, "Gemini")
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        if blocked:
            raise GenerationError(f"Gemini blocked the request ({blocked}).")
        notes: list[str] = []
        for candidate in data.get("candidates") or []:
            for part in (candidate.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return to_png(base64.b64decode(inline["data"]))
                if part.get("text"):
                    notes.append(str(part["text"]))
            reason = candidate.get("finishReason")
            if reason and reason not in ("STOP", "MAX_TOKENS"):
                notes.append(f"finish reason {reason}")
        detail = f" It said: {' '.join(notes)[:200]}" if notes else ""
        raise GenerationError(f"Gemini returned no image.{detail}")

    def list_models(self) -> list[str]:
        status, payload = self._http.request(
            "GET",
            f"{self._base}/v1beta/models?pageSize=1000",
            headers={"x-goog-api-key": self._key},
        )
        data = _json_or_error(status, payload, "Gemini")
        found = []
        for entry in data.get("models") or []:
            name = str(entry.get("name", "")).removeprefix("models/")
            methods = entry.get("supportedGenerationMethods") or []
            if name and "image" in name.lower() and "generateContent" in methods:
                found.append(name)
        return sorted(set(found))


def _inline_image(path: Path) -> dict:
    return {
        "inlineData": {
            "mimeType": _mime(Path(path)),
            "data": base64.b64encode(Path(path).read_bytes()).decode("ascii"),
        }
    }


class GeminiVeoGenerator:
    """Google Veo through the Gemini API: start a job, poll it, download the video."""

    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        http: HttpClient | None = None,
        base_url: str = GEMINI_BASE_URL,
        poll_s: float = 10.0,
        timeout_s: float = VIDEO_TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not model:
            raise GenerationError("Choose a video model in Settings first.")
        self.model = model
        self._key = api_key
        self._http = http or UrllibClient()
        self._base = base_url.rstrip("/")
        self._poll_s = poll_s
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._clock = clock

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self._key, "Content-Type": "application/json"}

    def generate_video(self, request: VideoRequest) -> bytes:
        instance: dict = {"prompt": request.prompt}
        parameters: dict = {
            "aspectRatio": request.aspect_ratio,
            "durationSeconds": str(request.duration_s),
        }
        if request.image is not None:
            instance["image"] = _inline_image(request.image)
            parameters["personGeneration"] = "allow_adult"
        if request.last_frame is not None:
            instance["lastFrame"] = _inline_image(request.last_frame)
        status, payload = self._http.request(
            "POST",
            f"{self._base}/v1beta/models/{self.model}:predictLongRunning",
            headers=self._headers(),
            body=json.dumps({"instances": [instance], "parameters": parameters}).encode("utf-8"),
        )
        operation = _json_or_error(status, payload, "Veo")
        name = operation.get("name")
        if not name:
            raise GenerationError("Veo did not start a video job.")
        deadline = self._clock() + self._timeout_s
        while not operation.get("done"):
            if self._clock() > deadline:
                raise GenerationError("Veo did not finish the video in time.")
            self._sleep(self._poll_s)
            status, payload = self._http.request(
                "GET", f"{self._base}/v1beta/{name}", headers={"x-goog-api-key": self._key}
            )
            operation = _json_or_error(status, payload, "Veo")
        if operation.get("error"):
            message = (operation["error"] or {}).get("message") or "unknown error"
            raise GenerationError(f"Veo could not make the video: {message}")
        result = (operation.get("response") or {}).get("generateVideoResponse") or {}
        samples = result.get("generatedSamples") or []
        uri = ((samples[0] if samples else {}).get("video") or {}).get("uri")
        if not uri:
            reasons = result.get("raiMediaFilteredReasons") or []
            detail = f" It said: {' '.join(map(str, reasons))[:200]}" if reasons else ""
            raise GenerationError(f"Veo returned no video.{detail}")
        status, data = self._http.request("GET", uri, headers={"x-goog-api-key": self._key})
        if status >= 400:
            raise GenerationError(f"Could not download the video from Veo (HTTP {status}).")
        return check_video(data)

    def list_models(self) -> list[str]:
        status, payload = self._http.request(
            "GET",
            f"{self._base}/v1beta/models?pageSize=1000",
            headers={"x-goog-api-key": self._key},
        )
        data = _json_or_error(status, payload, "Gemini")
        found = []
        for entry in data.get("models") or []:
            name = str(entry.get("name", "")).removeprefix("models/")
            methods = entry.get("supportedGenerationMethods") or []
            if name and "veo" in name.lower() and "predictLongRunning" in methods:
                found.append(name)
        return sorted(set(found))


# ----------------------------------------------------------------- OpenAI


def _multipart(fields: Sequence[tuple[str, str]], files: Sequence[tuple[str, Path]]) -> tuple[bytes, str]:
    boundary = f"komaya-{uuid.uuid4().hex}"
    out = io.BytesIO()
    for name, value in fields:
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        out.write(value.encode("utf-8") + b"\r\n")
    for name, path in files:
        out.write(
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{path.name}\"\r\nContent-Type: {_mime(path)}\r\n\r\n"
            ).encode()
        )
        out.write(path.read_bytes() + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


# ---------------------------------------------------------------- browser

# Selectors for the Gemini web app; they are the ones the hand-run pipeline
# used. If Google changes the page, these are the lines to update.
_GEMINI_FILE_INPUT = 'input[type=file][accept="image/*,video/*"]'
_GEMINI_TEXTBOX = 'div.ql-editor[role="textbox"]'
_GEMINI_IMAGE = "img.image"
_GEMINI_VIDEO = "video"
_GEMINI_REPLY = "message-content"
# A text-only reply that stops changing for this long means no image is coming.
REPLY_SETTLE_S = 30.0
_SAVE_LAST_IMAGE_JS = (
    "async () => { const imgs=[...document.querySelectorAll('img.image')];"
    " const im=imgs[imgs.length-1];"
    " await new Promise(r=>{ if(im.complete && im.naturalWidth) r(); else im.onload=r; });"
    " const c=document.createElement('canvas'); c.width=im.naturalWidth; c.height=im.naturalHeight;"
    " c.getContext('2d').drawImage(im,0,0); return c.toDataURL('image/png'); }"
)


def playwright_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def _sync_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise GenerationError(BROWSER_NEEDS_PLAYWRIGHT) from exc
    return sync_playwright


def browser_profile_dir(settings: GenerationSettings, data_dir: Path) -> Path:
    return settings.browser_profile_dir or (Path(data_dir) / BROWSER_PROFILE_FOLDER)


# Words Gemini uses when an account may not make videos.
_VIDEO_PLAN_WORDS = ("upgrade", "google ai plan", "ai pro", "ai ultra", "subscription", "ترقية", "اشتراك")
VIDEO_NEEDS_PLAN = (
    "Gemini's website makes videos only for accounts on a Google AI plan. Upgrade the "
    "Google account signed in to Komaya's browser, or choose another video maker in "
    "Settings: the Veo API, a fal.ai model or an MCP server."
)
_FETCH_AS_BASE64_JS = (
    "async (u) => { const r = await fetch(u); if (!r.ok) throw new Error('HTTP ' + r.status);"
    " const b = new Uint8Array(await r.arrayBuffer()); let s = '';"
    " for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode.apply(null, b.subarray(i, i + 32768));"
    " return btoa(s); }"
)


class _GeminiBrowser:
    """Shared Chrome + Gemini page handling for the image and video routes."""

    def __init__(
        self, url: str, profile_dir: Path, *, visible: bool = True, timeout_s: float = BROWSER_TIMEOUT_S
    ) -> None:
        self.url = url
        self.visible = visible
        self.profile_dir = Path(profile_dir)
        self.timeout_s = timeout_s

    def _launch(self, pw):
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            return pw.chromium.launch_persistent_context(
                str(self.profile_dir),
                channel="chrome",
                headless=not self.visible,
                viewport={"width": 1280, "height": 900},
                # Playwright's defaults give Chrome a fake keychain, so it cannot
                # read the sign-in cookies saved when the user signed in.
                ignore_default_args=KEYCHAIN_ARGS,
            )
        except Exception as exc:  # Playwright raises its own Error type
            raise GenerationError(f"Could not start Google Chrome: {exc}") from exc

    def _open(self, context):
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(self.url)
        try:
            page.locator(_GEMINI_TEXTBOX).wait_for(timeout=30_000)
        except Exception as exc:
            if "google.com/sorry" in (page.url or ""):
                raise GenerationBlocked(GOOGLE_CHECK) from exc
            raise GenerationError(
                "Gemini's prompt box did not appear. Sign in first from "
                "Settings, Image generation, Open browser to sign in."
            ) from exc
        return page

    def _send(self, page, prompt: str, images: Sequence[Path]) -> None:
        if images:
            page.locator(_GEMINI_FILE_INPUT).set_input_files([str(p) for p in images])
            page.wait_for_timeout(3000 + 1500 * len(images))
        page.locator(_GEMINI_TEXTBOX).fill(prompt)
        page.keyboard.press("Enter")

    def _wait_for(self, page, selector: str, before: int, replies_before: int, what: str) -> None:
        """Wait until a new ``selector`` element appears; fail fast on a words-only reply."""
        deadline = time.monotonic() + self.timeout_s
        last_reply, quiet_since = "", time.monotonic()
        while page.locator(selector).count() <= before:
            now = time.monotonic()
            if now > deadline:
                raise GenerationError(f"Gemini did not return {what} in time." + self._explain(page))
            reply = self._new_reply(page, replies_before)
            if reply != last_reply:
                last_reply, quiet_since = reply, now
            elif reply and now - quiet_since > REPLY_SETTLE_S:
                # Gemini answered in words only (a refusal, an error or an upsell).
                self._raise_words_only(page, reply, what)
            page.wait_for_timeout(3000)

    def _raise_words_only(self, page, reply: str, what: str) -> None:
        raise GenerationError(f"Gemini replied without {what}." + self._explain(page))

    @staticmethod
    def _new_reply(page, replies_before: int) -> str:
        try:
            replies = page.locator(_GEMINI_REPLY)
            if replies.count() <= replies_before:
                return ""
            return replies.last.inner_text(timeout=1000).strip()
        except Exception:  # noqa: BLE001 - the page may be re-rendering
            return ""

    def _explain(self, page) -> str:
        """Save a screenshot of the page and return Gemini's last reply, for the error."""
        parts = []
        try:
            reply = page.locator(_GEMINI_REPLY).last.inner_text(timeout=2000).strip()
            if reply:
                parts.append(f" Gemini replied: {reply[:300]}")
        except Exception:  # noqa: BLE001 - best effort only
            pass
        try:
            shot = self.profile_dir.parent / "browser-last-failure.png"
            page.screenshot(path=str(shot))
            parts.append(f" Screenshot: {shot}")
        except Exception:  # noqa: BLE001 - best effort only
            pass
        return "".join(parts)

    def sign_in(self) -> None:
        """Open plain Chrome on this profile and wait until the user closes it.

        Sign-in deliberately happens in a normal Chrome window, not one driven
        by Playwright: Google refuses sign-in from automated browsers, and the
        user should type their password into real Chrome themselves. The
        saved session is then reused by the generators.
        """
        chrome = find_chrome()
        if chrome is None:
            raise GenerationError("Google Chrome was not found. Install Chrome, then try again.")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed executable and arguments
                [
                    chrome,
                    f"--user-data-dir={self.profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    self.url,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise GenerationError(f"Could not start Google Chrome: {exc}") from exc
        process.wait()


WINDOW_CLOSED = (
    "The Gemini window closed before the answer came back. Leave the Chrome window "
    "Komaya opens alone until it closes by itself."
)


def _window_closed(exc: BaseException) -> bool:
    """True for Playwright's error when the page, context or browser went away."""
    return type(exc).__name__ in {"TargetClosedError"} or "has been closed" in str(exc)


def _close_quietly(context) -> None:
    try:
        context.close()
    except Exception:  # noqa: BLE001 - already closed by the user or by Chrome
        pass


class BrowserGenerator(_GeminiBrowser):
    """Send one image request through the Gemini website in a dedicated Chrome profile."""

    def generate(self, request: GenerationRequest) -> bytes:
        with _sync_playwright()() as pw:
            context = self._launch(pw)
            try:
                page = self._open(context)
                before = page.locator(_GEMINI_IMAGE).count()
                replies_before = page.locator(_GEMINI_REPLY).count()
                self._send(page, request.prompt, request.images)
                self._wait_for(page, _GEMINI_IMAGE, before, replies_before, "an image")
                page.wait_for_timeout(4000)  # let the full-size image finish loading
                data_url = page.evaluate(_SAVE_LAST_IMAGE_JS)
            except GenerationError:
                raise
            except Exception as exc:  # Playwright's own errors
                if _window_closed(exc):
                    raise GenerationError(WINDOW_CLOSED) from exc
                raise
            finally:
                _close_quietly(context)
        if not isinstance(data_url, str) or "," not in data_url:
            raise GenerationError("Could not read the image from the Gemini page.")
        return to_png(base64.b64decode(data_url.split(",", 1)[1]))


def video_plan_reply(reply: str) -> bool:
    """True when Gemini's words say the account needs a paid plan for video."""
    text = reply.casefold()
    return ("video" in text or "فيديو" in text) and any(word in text for word in _VIDEO_PLAN_WORDS)


class BrowserVideoGenerator(_GeminiBrowser):
    """Ask the Gemini website for a video (Veo) from a start image.

    The website cannot take a last frame, so ``last_frame`` is ignored here;
    the cycle finder copes with videos that do not end where they began.
    """

    def __init__(self, url: str, profile_dir: Path, *, visible: bool = True, timeout_s: float = VIDEO_TIMEOUT_S) -> None:
        super().__init__(url, profile_dir, visible=visible, timeout_s=timeout_s)

    def _raise_words_only(self, page, reply: str, what: str) -> None:
        if video_plan_reply(reply):
            raise GenerationError(VIDEO_NEEDS_PLAN + self._explain(page))
        super()._raise_words_only(page, reply, what)

    def generate_video(self, request: VideoRequest) -> bytes:
        images = [request.image] if request.image is not None else []
        with _sync_playwright()() as pw:
            context = self._launch(pw)
            try:
                page = self._open(context)
                before = page.locator(_GEMINI_VIDEO).count()
                replies_before = page.locator(_GEMINI_REPLY).count()
                self._send(page, request.prompt, images)
                self._wait_for(page, _GEMINI_VIDEO, before, replies_before, "a video")
                data = self._read_last_video(page, context)
            except GenerationError:
                raise
            except Exception as exc:  # Playwright's own errors
                if _window_closed(exc):
                    raise GenerationError(WINDOW_CLOSED) from exc
                raise
            finally:
                _close_quietly(context)
        return check_video(data)

    def _read_last_video(self, page, context) -> bytes:
        deadline = time.monotonic() + 60
        src = ""
        while time.monotonic() < deadline:
            src = page.evaluate(
                "() => { const v = [...document.querySelectorAll('video')].pop();"
                " return v ? (v.currentSrc || v.src || (v.querySelector('source') || {}).src || '') : ''; }"
            )
            if src:
                break
            page.wait_for_timeout(2000)
        if not src:
            raise GenerationError("Gemini showed a video but its file could not be found." + self._explain(page))
        if not src.startswith("blob:"):
            try:  # same cookies as the page, no CORS limits
                response = context.request.get(src, timeout=120_000)
                if response.ok:
                    return response.body()
            except Exception:  # noqa: BLE001 - fall back to fetching inside the page
                pass
        try:
            encoded = page.evaluate(_FETCH_AS_BASE64_JS, src)
        except Exception as exc:  # noqa: BLE001 - Playwright error types vary
            raise GenerationError(f"Could not download the video from Gemini: {exc}") from exc
        return base64.b64decode(encoded)


_CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def find_chrome() -> str | None:
    for path in _CHROME_PATHS:
        if Path(path).is_file():
            return path
    for name in ("google-chrome", "google-chrome-stable", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


# ------------------------------------------------------------ fal.ai / MCP

FAL_QUEUE_URL = "https://queue.fal.run"
FAL_KEY_ENV = ("FAL_KEY",)
# Samir's pick; any fal.ai image-to-video endpoint id works.
FAL_EXAMPLE_MODEL = "kling/v4.5-preview/image-to-video"
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".m4v")
_PLACEHOLDERS = ("{image}", "{prompt}", "{duration}")


class GenerationSetupError(GenerationError):
    """Settings are missing or wrong; trying again will not help."""


def _data_uri(path: Path) -> str:
    return f"data:{_mime(path)};base64,{base64.b64encode(Path(path).read_bytes()).decode('ascii')}"


def parse_video_options(text: str) -> dict:
    """The user's extra model inputs (a JSON object) or an empty dict."""
    if not text.strip():
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GenerationSetupError(f"Video options must be JSON: {exc.msg}.") from exc
    if not isinstance(value, dict):
        raise GenerationSetupError("Video options must be a JSON object.")
    return value


def _fill(options: dict, values: Mapping[str, object]) -> tuple[dict, set[str]]:
    """Put the image, prompt and length into ``{image}``-style placeholders."""
    used: set[str] = set()
    filled: dict = {}
    for key, value in options.items():
        if isinstance(value, str) and value in _PLACEHOLDERS:
            name = value[1:-1]
            used.add(name)
            filled[key] = values[name]
        else:
            filled[key] = value
    return filled, used


def _video_urls(value: object) -> list[str]:
    """Every http(s) address in a JSON value, video files first."""
    found: list[str] = []

    def walk(item: object) -> None:
        if isinstance(item, dict):
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)
        elif isinstance(item, str):
            for word in item.replace('"', " ").replace("'", " ").replace("(", " ").replace(")", " ").split():
                if word.startswith(("https://", "http://")):
                    found.append(word.rstrip(".,;]>"))

    walk(value)
    images = (".png", ".jpg", ".jpeg", ".webp", ".gif")
    seen = [u for u in dict.fromkeys(found) if not u.split("?")[0].lower().endswith(images)]
    return sorted(seen, key=lambda url: not url.split("?")[0].lower().endswith(VIDEO_EXTENSIONS))


def _fal_message(status: int, payload: bytes) -> str:
    try:
        data = json.loads(payload.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):  # input validation: [{loc, msg}]
        parts = []
        for item in detail:
            if isinstance(item, dict):
                where = ".".join(str(p) for p in item.get("loc") or [] if p != "body")
                parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
        return "; ".join(parts)
    return str(detail or (data.get("error") if isinstance(data, dict) else "") or "")


class FalVideoGenerator:
    """Any fal.ai image-to-video model through fal's queue: submit, poll, download.

    The model is the user's choice (an endpoint id such as
    ``kling/v4.5-preview/image-to-video``). Komaya sends the prompt, the start
    image as a data URI and the length; ``options`` adds or overrides inputs,
    and a value of ``"{image}"``, ``"{prompt}"`` or ``"{duration}"`` puts that
    value under a field name the model uses.
    """

    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        options: Mapping[str, object] | None = None,
        http: HttpClient | None = None,
        base_url: str = FAL_QUEUE_URL,
        poll_s: float = 5.0,
        timeout_s: float = VIDEO_TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        model = model.strip().strip("/")
        if not model:
            raise GenerationSetupError(
                f"Enter a fal.ai model in Settings, such as {FAL_EXAMPLE_MODEL}."
            )
        self.model = model
        self._key = api_key
        self._options = dict(options or {})
        self._http = http or UrllibClient()
        self._base = base_url.rstrip("/")
        self._poll_s = poll_s
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._clock = clock

    def _auth(self, url: str | None = None) -> dict[str, str]:
        # The key only ever goes to fal's own servers.
        host = urllib.parse.urlsplit(url or self._base).hostname or ""
        own = urllib.parse.urlsplit(self._base).hostname or ""
        if host == own or host.endswith((".fal.run", ".fal.ai")) or host in ("fal.run", "fal.ai"):
            return {"Authorization": f"Key {self._key}"}
        return {}

    def image_field(self) -> str:
        # Kling 4.5 names its first frame start_image_url; most fal models use image_url.
        return "start_image_url" if "kling/v4.5" in self.model else "image_url"

    def build_input(self, request: VideoRequest) -> dict:
        values = {
            "image": _data_uri(request.image) if request.image is not None else None,
            "prompt": request.prompt,
            "duration": request.duration_s,
        }
        filled, used = _fill(self._options, values)
        body: dict = {}
        if "prompt" not in used:
            body["prompt"] = request.prompt
        if "duration" not in used:
            body["duration"] = request.duration_s
        if "image" not in used and request.image is not None:
            body[self.image_field()] = values["image"]
        body.update(filled)
        return body

    def _check(self, status: int, payload: bytes, what: str) -> dict:
        if status >= 400:
            message = _fal_message(status, payload)
            hint = {
                401: " Check FAL_KEY.",
                403: " The key may not use this model, or the account needs credit.",
                404: " Check the model id on fal.ai.",
                422: " The model wants other inputs; set them in Settings, Video options.",
            }.get(status, "")
            error = GenerationSetupError if status in (401, 403, 404, 422) else GenerationError
            raise error(f"fal.ai {what} failed (HTTP {status}). {message}{hint}".strip())
        try:
            data = json.loads(payload.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GenerationError("fal.ai returned an unexpected response.") from exc
        if not isinstance(data, dict):
            raise GenerationError("fal.ai returned an unexpected response.")
        return data

    def generate_video(self, request: VideoRequest) -> bytes:
        headers = {**self._auth(), "Content-Type": "application/json"}
        status, payload = self._http.request(
            "POST",
            f"{self._base}/{self.model}",
            headers=headers,
            body=json.dumps(self.build_input(request)).encode("utf-8"),
        )
        job = self._check(status, payload, "request")
        status_url, response_url = job.get("status_url"), job.get("response_url")
        if not status_url or not response_url:
            raise GenerationError("fal.ai did not start a video job.")
        deadline = self._clock() + self._timeout_s
        state = job
        while state.get("status") != "COMPLETED":
            if self._clock() > deadline:
                raise GenerationError("fal.ai did not finish the video in time.")
            self._sleep(self._poll_s)
            status, payload = self._http.request("GET", status_url, headers=self._auth(status_url))
            state = self._check(status, payload, "status check")
        if state.get("error"):
            raise GenerationError(f"fal.ai could not make the video: {str(state['error'])[:300]}")
        status, payload = self._http.request("GET", response_url, headers=self._auth(response_url))
        result = self._check(status, payload, "result")
        video = result.get("video")
        url = video.get("url") if isinstance(video, dict) else None
        if not url:
            urls = _video_urls(result)
            url = urls[0] if urls else None
        if not url:
            raise GenerationError("fal.ai returned no video.")
        status, data = self._http.request("GET", url, headers={})  # public file; no key to other hosts
        if status >= 400:
            raise GenerationError(f"Could not download the video from fal.ai (HTTP {status}).")
        return check_video(data)


_IMAGE_WORDS = ("image", "frame", "img", "picture", "photo")
_NOT_START_WORDS = ("end", "last", "tail", "negative", "mask", "final")
_PROMPT_NAMES = ("prompt", "text", "motion", "description", "instruction", "input", "query")
_DURATION_WORDS = ("duration", "seconds", "length")


def _pick(names: Sequence[str], test: Callable[[str], bool], prefer: Sequence[str] = ()) -> str | None:
    matches = [n for n in names if test(n.lower())]
    for word in prefer:
        for name in matches:
            if word in name.lower():
                return name
    return matches[0] if matches else None


def mcp_arguments(tool: McpTool, request: VideoRequest, options: Mapping[str, object], image_value: str | None) -> dict:
    """Map the prompt, start image and length onto the tool's own argument names."""
    values = {"image": image_value, "prompt": request.prompt, "duration": request.duration_s}
    filled, used = _fill(dict(options), values)
    props = tool.properties
    names = [n for n in props if n not in filled]
    args: dict = {}
    if "image" not in used and request.image is not None:
        field_name = _pick(
            names,
            lambda n: any(w in n for w in _IMAGE_WORDS) and not any(w in n for w in _NOT_START_WORDS),
            prefer=("start", "first", "input", "image"),
        )
        if field_name is None:
            raise GenerationSetupError(
                f"Komaya could not tell which input of the tool {tool.name} takes the start image. "
                'In Settings, Video options, name it, such as {"image_url": "{image}"}.'
            )
        args[field_name] = image_value
        names.remove(field_name)
    if "prompt" not in used:
        field_name = next((n for p in _PROMPT_NAMES for n in names if n.lower() == p), None)
        if field_name is None:
            field_name = _pick(names, lambda n: "prompt" in n and "negative" not in n)
        if field_name is None:
            strings = [n for n in tool.required if n in names and props[n].get("type", "string") == "string"]
            field_name = strings[0] if strings else None
        if field_name is None:
            raise GenerationSetupError(
                f"Komaya could not tell which input of the tool {tool.name} takes the prompt. "
                'In Settings, Video options, name it, such as {"prompt": "{prompt}"}.'
            )
        args[field_name] = request.prompt
        names.remove(field_name)
    if "duration" not in used:
        field_name = _pick(names, lambda n: any(w in n for w in _DURATION_WORDS))
        if field_name is not None:
            kind = props[field_name].get("type")
            args[field_name] = (
                str(request.duration_s) if kind == "string" else float(request.duration_s) if kind == "number" else request.duration_s
            )
    args.update(filled)
    return args


def _is_gradio(server: str) -> bool:
    return "/gradio_api/mcp" in server


class McpVideoGenerator:
    """Make the video with a tool on an MCP server the user chose.

    The start image goes as a data URI (as a file path for a ``*path*``
    input on a local server). Gradio apps (Hugging Face Spaces) only take
    image addresses, so for them the image is uploaded to the app first.
    The video can come back as an embedded file, a link or a local path.
    """

    def __init__(
        self,
        server: str,
        tool: str,
        *,
        options: Mapping[str, object] | None = None,
        env: Mapping[str, str] | None = None,
        http: HttpClient | None = None,
        connect: Callable[..., McpClient] | None = None,
        timeout_s: float = VIDEO_TIMEOUT_S,
    ) -> None:
        if not server.strip():
            raise GenerationSetupError("Enter the MCP server command or address in Settings.")
        if not tool.strip():
            raise GenerationSetupError("Choose the MCP tool that makes videos in Settings (Load tools lists them).")
        self.server = server.strip()
        self.tool = tool.strip()
        self._options = dict(options or {})
        self._env = environment(env)
        self._http = http or UrllibClient()
        self._connect = connect or McpClient.connect
        self._timeout_s = timeout_s

    def _token_headers(self) -> dict[str, str]:
        token = self._env.get(MCP_TOKEN_ENV, "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _gradio_base(self) -> str:
        return self.server.split("/gradio_api/mcp")[0].rstrip("/")

    def _upload_to_gradio(self, path: Path) -> str:
        body, kind = _multipart([], [("files", Path(path))])
        base = self._gradio_base()
        status, payload = self._http.request(
            "POST", f"{base}/gradio_api/upload", headers={**self._token_headers(), "Content-Type": kind}, body=body
        )
        try:
            paths = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            paths = None
        if status >= 400 or not isinstance(paths, list) or not paths:
            raise GenerationError(f"Could not upload the start image to the Gradio app (HTTP {status}).")
        return f"{base}/gradio_api/file={paths[0]}"

    def _image_value(self, tool: McpTool, request: VideoRequest) -> str | None:
        if request.image is None:
            return None
        if _is_gradio(self.server):
            return self._upload_to_gradio(request.image)
        wants_path = any("path" in n.lower() for n in tool.properties) and not is_http(self.server)
        return str(Path(request.image).resolve()) if wants_path else _data_uri(request.image)

    def generate_video(self, request: VideoRequest) -> bytes:
        try:
            with self._connect(self.server, env=self._env) as client:
                tools = {t.name: t for t in client.list_tools()}
                tool = tools.get(self.tool)
                if tool is None:
                    listed = ", ".join(sorted(tools)) or "none"
                    raise GenerationSetupError(f"The MCP server has no tool named {self.tool}. Its tools: {listed}.")
                args = mcp_arguments(tool, request, self._options, self._image_value(tool, request))
                result = client.call_tool(self.tool, args, timeout=self._timeout_s)
        except McpError as exc:
            raise GenerationError(str(exc)) from exc
        return self._video_from(result)

    def _download(self, url: str) -> bytes:
        same_host = is_http(self.server) and url.split("/")[2] == self.server.split("/")[2]
        status, data = self._http.request("GET", url, headers=self._token_headers() if same_host else {})
        if status >= 400:
            raise GenerationError(f"Could not download the video (HTTP {status}).")
        return check_video(data)

    def _video_from(self, result: Mapping) -> bytes:
        content = [c for c in result.get("content") or [] if isinstance(c, dict)]
        for item in content:
            resource = item.get("resource") if isinstance(item.get("resource"), dict) else item
            blob = resource.get("blob") or resource.get("data")
            if blob and str(resource.get("mimeType", "video/")).startswith("video/"):
                try:
                    return check_video(base64.b64decode(blob))
                except (ValueError, GenerationError):
                    continue
        texts = [c.get("text", "") for c in content if c.get("type") == "text"]
        for text in texts:
            for word in text.split():
                if word.startswith("data:video/") and "," in word:
                    return check_video(base64.b64decode(word.split(",", 1)[1]))
        links = [str((c.get("resource") or {}).get("uri") or c.get("uri") or "") for c in content]
        urls = _video_urls([links, texts, result.get("structuredContent")])
        if urls:
            return self._download(urls[0])
        if not is_http(self.server):  # a local server may answer with a file path
            for text in [*texts, *links]:
                candidate = Path(text.strip().removeprefix("file://"))
                if candidate.suffix.lower() in VIDEO_EXTENSIONS and candidate.is_file():
                    return check_video(candidate.read_bytes())
        sample = " ".join(texts)[:200]
        raise GenerationError(f"The tool {self.tool} returned no video.{' It said: ' + sample if sample else ''}")


def list_mcp_tools(server: str, *, env: Mapping[str, str] | None = None) -> list[McpTool]:
    try:
        with McpClient.connect(server, env=env) as client:
            return client.list_tools()
    except McpError as exc:
        raise GenerationError(str(exc)) from exc


# ---------------------------------------------------------------- factory


def make_api_client(
    settings: GenerationSettings,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
    client=None,
):
    """The picture maker for the API route: the chosen service through the OpenAI package."""
    from . import openai_generation as oa

    key = _api_key(settings.provider, env)
    environ = environment(env)
    url = oa.base_url(settings.provider, settings.api_base_url if settings.provider is ImageProvider.OTHER else "", environ)
    references = None
    if settings.provider is ImageProvider.GEMINI:
        # Google's OpenAI-style address takes words only; pictures with references use Google's own.
        references = GeminiApiGenerator(settings.model, key, http=http)
    return oa.OpenAIStyleImageGenerator(
        settings.provider, settings.model, client or oa.make_client(key, url), with_references=references, http=http
    )


def make_generator(
    settings: GenerationSettings,
    data_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
) -> ImageGenerator:
    if settings.route is GenerationRoute.BROWSER:
        return BrowserGenerator(
            settings.browser_url,
            browser_profile_dir(settings, data_dir),
            visible=settings.browser_visible,
        )
    return make_api_client(settings, env=env, http=http)


def list_models(
    settings: GenerationSettings,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
) -> list[str]:
    """Image models the provider offers right now (needs the API key; free)."""
    probe = settings.model_copy(update={"model": settings.model or "probe"})
    if probe.provider is ImageProvider.GEMINI:
        # Google's own list says which image models take reference pictures.
        return GeminiApiGenerator(probe.model, _api_key(probe.provider, env), http=http).list_models()
    return make_api_client(probe, env=env, http=http).list_models()


VIDEO_NEEDS_GEMINI = (
    "The Veo API needs a Gemini key. Choose Gemini as the provider in Settings, "
    "or make videos with fal.ai or an MCP server."
)


def _key_from(names: Sequence[str], env: Mapping[str, str] | None, what: str) -> str:
    environ = environment(env)
    for name in names:
        if environ.get(name, "").strip():
            return environ[name].strip()
    raise GenerationSetupError(f"No API key found for {what}. Set {' or '.join(names)} in the environment, then restart the app.")


def make_video_generator(
    settings: GenerationSettings,
    data_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
) -> VideoGenerator:
    """The video maker chosen in Settings (Make videos with)."""
    source = settings.video_source
    if source is VideoSource.GEMINI_WEBSITE:
        return BrowserVideoGenerator(
            settings.browser_url,
            browser_profile_dir(settings, data_dir),
            visible=settings.browser_visible,
        )
    options = parse_video_options(settings.video_options)
    if source is VideoSource.FAL:
        return FalVideoGenerator(settings.video_model, _key_from(FAL_KEY_ENV, env, "fal.ai"), options=options, http=http)
    if source is VideoSource.MCP:
        return McpVideoGenerator(settings.mcp_server, settings.mcp_tool, options=options, env=env, http=http)
    if source is VideoSource.OPENAI_STYLE:
        return _openai_video(settings, env, options)
    if settings.provider is not ImageProvider.GEMINI:
        raise GenerationSetupError(VIDEO_NEEDS_GEMINI)
    return GeminiVeoGenerator(settings.video_model, _api_key(settings.provider, env), http=http)


def _openai_video(settings: GenerationSettings, env: Mapping[str, str] | None, options: dict, client=None):
    from . import openai_generation as oa

    provider = settings.video_provider
    key = _api_key(provider, env)
    environ = environment(env)
    url = oa.base_url(provider, settings.video_base_url if provider is ImageProvider.OTHER else "", environ)
    return oa.OpenAIStyleVideoGenerator(provider, settings.video_model, client or oa.make_client(key, url), options=options)


def list_video_models(
    settings: GenerationSettings,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
) -> list[str]:
    """Video models on offer right now: the API service's, or Veo on the Gemini key (free to ask)."""
    if settings.video_source is VideoSource.OPENAI_STYLE:
        return _openai_video(settings.model_copy(update={"video_model": settings.video_model or "probe"}), env, {}).list_models()
    if settings.provider is not ImageProvider.GEMINI:
        raise GenerationSetupError(VIDEO_NEEDS_GEMINI)
    return GeminiVeoGenerator("probe", _api_key(settings.provider, env), http=http).list_models()


def generate_video_with_retries(
    generator: VideoGenerator, request: VideoRequest, attempts: int
) -> bytes:
    """Try up to ``attempts`` times; a missing plan or key is not retried."""
    last: GenerationError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return generator.generate_video(request)
        except GenerationError as exc:
            last = exc
            logger.warning("Video attempt %d/%d failed: %s", attempt, attempts, exc)
            if isinstance(exc, (GenerationSetupError, GenerationBlocked)) or str(exc).startswith(
                (VIDEO_NEEDS_PLAN, VIDEO_NEEDS_GEMINI, "No API key")
            ):
                break
    assert last is not None
    raise last


def generate_with_retries(
    generator: ImageGenerator, request: GenerationRequest, attempts: int
) -> bytes:
    """Try up to ``attempts`` times; raise the last error if all fail."""
    last: GenerationError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return generator.generate(request)
        except GenerationBlocked:
            raise
        except GenerationError as exc:
            last = exc
            logger.warning("Generation attempt %d/%d failed: %s", attempt, attempts, exc)
    assert last is not None
    raise last
