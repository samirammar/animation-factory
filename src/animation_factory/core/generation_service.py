"""Generate key-pose images from a prompt plus reference images.

Two routes, picked in Settings (``AppSettings.generation``):

* **Browser** (default): drives the Gemini website in Google Chrome with a
  dedicated profile, so the user signs in once and their normal browser is
  untouched. Needs the optional ``playwright`` package.
* **API**: calls an image API with whatever model the user chooses. Google
  Gemini (``generateContent`` image models) and OpenAI (GPT Image models,
  or any OpenAI-compatible endpoint via ``OPENAI_BASE_URL``) are supported.
  Model names change often, so none is hard-coded: ``list_models`` asks the
  provider for its current image models.

API keys are read from environment variables only and are never stored in
settings or logged.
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
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from PIL import Image

from .models import GenerationRoute, GenerationSettings, ImageProvider

logger = logging.getLogger(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
OPENAI_BASE_URL = "https://api.openai.com"
API_KEY_ENV: dict[ImageProvider, tuple[str, ...]] = {
    ImageProvider.GEMINI: ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    ImageProvider.OPENAI: ("OPENAI_API_KEY",),
}
MODEL_EXAMPLES: dict[ImageProvider, str] = {
    ImageProvider.GEMINI: "gemini-3.1-flash-image-preview",
    ImageProvider.OPENAI: "gpt-image-2",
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


def api_key_env(provider: ImageProvider, env: Mapping[str, str] | None = None) -> tuple[tuple[str, ...], str | None]:
    """Environment variable names for ``provider`` and the one that is set."""
    env = os.environ if env is None else env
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
    return (os.environ if env is None else env)[found].strip()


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


class OpenAIApiGenerator:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        http: HttpClient | None = None,
        base_url: str = OPENAI_BASE_URL,
    ) -> None:
        if not model:
            raise GenerationError("Choose an image model in Settings first.")
        self.model = model
        self._key = api_key
        self._http = http or UrllibClient()
        self._base = base_url.rstrip("/").removesuffix("/v1")

    def generate(self, request: GenerationRequest) -> bytes:
        auth = {"Authorization": f"Bearer {self._key}"}
        if request.images:
            body, content_type = _multipart(
                [("model", self.model), ("prompt", request.prompt), ("n", "1")],
                [("image[]", Path(p)) for p in request.images],
            )
            status, payload = self._http.request(
                "POST",
                f"{self._base}/v1/images/edits",
                headers={**auth, "Content-Type": content_type},
                body=body,
            )
        else:
            status, payload = self._http.request(
                "POST",
                f"{self._base}/v1/images/generations",
                headers={**auth, "Content-Type": "application/json"},
                body=json.dumps({"model": self.model, "prompt": request.prompt, "n": 1}).encode(),
            )
        data = _json_or_error(status, payload, "OpenAI")
        for item in data.get("data") or []:
            if item.get("b64_json"):
                return to_png(base64.b64decode(item["b64_json"]))
        raise GenerationError("OpenAI returned no image.")

    def list_models(self) -> list[str]:
        status, payload = self._http.request(
            "GET", f"{self._base}/v1/models", headers={"Authorization": f"Bearer {self._key}"}
        )
        data = _json_or_error(status, payload, "OpenAI")
        return sorted(
            {str(m.get("id")) for m in data.get("data") or [] if "image" in str(m.get("id", "")).lower()}
        )


# ---------------------------------------------------------------- browser

# Selectors for the Gemini web app; they are the ones the hand-run pipeline
# used. If Google changes the page, these are the lines to update.
_GEMINI_FILE_INPUT = 'input[type=file][accept="image/*,video/*"]'
_GEMINI_TEXTBOX = 'div.ql-editor[role="textbox"]'
_GEMINI_IMAGE = "img.image"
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


class BrowserGenerator:
    """Send one request through the Gemini website in a dedicated Chrome profile."""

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

    def generate(self, request: GenerationRequest) -> bytes:
        with _sync_playwright()() as pw:
            context = self._launch(pw)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(self.url)
                try:
                    page.locator(_GEMINI_TEXTBOX).wait_for(timeout=30_000)
                except Exception as exc:
                    raise GenerationError(
                        "Gemini's prompt box did not appear. Sign in first from "
                        "Settings, Image generation, Open browser to sign in."
                    ) from exc
                before = page.locator(_GEMINI_IMAGE).count()
                replies_before = page.locator(_GEMINI_REPLY).count()
                if request.images:
                    page.locator(_GEMINI_FILE_INPUT).set_input_files([str(p) for p in request.images])
                    page.wait_for_timeout(3000 + 1500 * len(request.images))
                page.locator(_GEMINI_TEXTBOX).fill(request.prompt)
                page.keyboard.press("Enter")
                deadline = time.monotonic() + self.timeout_s
                last_reply, quiet_since = "", time.monotonic()
                while page.locator(_GEMINI_IMAGE).count() <= before:
                    now = time.monotonic()
                    if now > deadline:
                        raise GenerationError(
                            "Gemini did not return an image in time." + self._explain(page)
                        )
                    reply = self._new_reply(page, replies_before)
                    if reply != last_reply:
                        last_reply, quiet_since = reply, now
                    elif reply and now - quiet_since > REPLY_SETTLE_S:
                        # Gemini answered in words only (a refusal or an error).
                        raise GenerationError(
                            "Gemini replied without an image." + self._explain(page)
                        )
                    page.wait_for_timeout(3000)
                page.wait_for_timeout(4000)  # let the full-size image finish loading
                data_url = page.evaluate(_SAVE_LAST_IMAGE_JS)
            finally:
                context.close()
        if not isinstance(data_url, str) or "," not in data_url:
            raise GenerationError("Could not read the image from the Gemini page.")
        return to_png(base64.b64decode(data_url.split(",", 1)[1]))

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
        saved session is then reused by :meth:`generate`.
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


# ---------------------------------------------------------------- factory


def make_api_client(
    settings: GenerationSettings,
    *,
    env: Mapping[str, str] | None = None,
    http: HttpClient | None = None,
) -> GeminiApiGenerator | OpenAIApiGenerator:
    key = _api_key(settings.provider, env)
    environ = os.environ if env is None else env
    if settings.provider is ImageProvider.GEMINI:
        return GeminiApiGenerator(settings.model, key, http=http)
    base = environ.get("OPENAI_BASE_URL", "").strip() or OPENAI_BASE_URL
    return OpenAIApiGenerator(settings.model, key, http=http, base_url=base)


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
    return make_api_client(probe, env=env, http=http).list_models()


def generate_with_retries(
    generator: ImageGenerator, request: GenerationRequest, attempts: int
) -> bytes:
    """Try up to ``attempts`` times; raise the last error if all fail."""
    last: GenerationError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return generator.generate(request)
        except GenerationError as exc:
            last = exc
            logger.warning("Generation attempt %d/%d failed: %s", attempt, attempts, exc)
    assert last is not None
    raise last
