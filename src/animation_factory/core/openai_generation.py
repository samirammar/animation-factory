"""Pictures and videos through the OpenAI package, from any OpenAI-style service.

OpenAI, Google Gemini and xAI all answer the OpenAI API at their own address,
and "Other" is any service the user points at (a web address in Settings).
One client (``openai.OpenAI`` with that address) covers them all:

* pictures: ``images.generate``, or ``images.edit`` when there are reference
  pictures (the hero's look, the style);
* videos: ``videos.create`` with the first frame as the reference, polled
  until done, then downloaded;
* model lists: ``models.list``.

Google's OpenAI-style address makes pictures from words only, so for pictures
with references the Gemini provider hands over to Google's own connection
(``GeminiApiGenerator``); everything else stays on the package.

Keys come from environment variables or Komaya's encrypted store. No Flet imports.
"""

from __future__ import annotations

import base64
import io
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from PIL import Image

from .generation_service import (
    REQUEST_TIMEOUT_S,
    VIDEO_TIMEOUT_S,
    GenerationError,
    GenerationRequest,
    GenerationSetupError,
    HttpClient,
    ImageGenerator,
    UrllibClient,
    VideoRequest,
    _data_uri,
    _fill,
    check_video,
    to_png,
)
from .models import ImageProvider

BASE_URLS: dict[ImageProvider, str] = {
    ImageProvider.OPENAI: "https://api.openai.com/v1",
    ImageProvider.GEMINI: "https://generativelanguage.googleapis.com/v1beta/openai/",
    ImageProvider.XAI: "https://api.x.ai/v1",
}
VIDEO_SIZES = {"16:9": "1280x720", "9:16": "720x1280"}
OPENAI_SECONDS = (4, 8, 12)  # what OpenAI's video models accept
POLL_S = 5.0
_IMAGE_WORDS = ("image", "imagen", "dall", "flux", "diffusion", "sdxl", "recraft", "ideogram")
_VIDEO_WORDS = ("video", "sora", "veo", "kling", "wan", "hailuo", "seedance")
NEEDS_PACKAGE = "Pictures and videos through an API need the openai package. Run: uv sync"


def base_url(provider: ImageProvider, custom: str = "", env: Mapping[str, str] | None = None) -> str:
    """The provider's OpenAI-style address; ``custom`` (Settings) wins when given."""
    custom = custom.strip()
    if custom:
        return custom
    if provider is ImageProvider.OPENAI and env is not None and env.get("OPENAI_BASE_URL", "").strip():
        return env["OPENAI_BASE_URL"].strip()
    if provider in BASE_URLS:
        return BASE_URLS[provider]
    raise GenerationSetupError("Enter the service's web address in Settings (it ends in /v1 for most services).")


def make_client(api_key: str, url: str):
    try:
        from openai import OpenAI
    except ImportError as exc:  # the package is a dependency; this only helps a broken install
        raise GenerationError(NEEDS_PACKAGE) from exc
    return OpenAI(api_key=api_key, base_url=url, timeout=REQUEST_TIMEOUT_S, max_retries=1)


_HINTS = {
    400: " The service did not accept the request; the model may not take these inputs.",
    401: " The API key was not accepted.",
    403: " The key is not allowed to use this model, or the account needs credit.",
    404: " The model name may be wrong, or this service does not offer this; use Load models.",
    429: " Too many requests or no credit left; wait a little and try again.",
}


def _problem(exc: Exception, provider: str) -> GenerationError:
    """An OpenAI package error in plain words."""
    try:
        import openai
    except ImportError:
        return GenerationError(str(exc))
    if isinstance(exc, openai.APIStatusError):
        message = ""
        body = exc.body if isinstance(exc.body, dict) else {}
        error = body.get("error") if isinstance(body.get("error"), dict) else body
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        return GenerationError(
            f"{provider} returned HTTP {exc.status_code}. {message[:300]}{_HINTS.get(exc.status_code, '')}".strip()
        )
    if isinstance(exc, openai.APIConnectionError):
        return GenerationError(f"Could not reach {provider}. Check the internet connection and the web address.")
    if isinstance(exc, openai.OpenAIError):
        return GenerationError(f"{provider}: {exc}")
    return GenerationError(str(exc))


def _errors() -> tuple[type[Exception], ...]:
    try:
        import openai

        return (openai.OpenAIError,)
    except ImportError:
        return ()


def _file(path: Path) -> tuple[str, bytes, str]:
    path = Path(path)
    kind = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(path.suffix.lower(), "image/png")
    return (path.name, path.read_bytes(), kind)


def _names(models, words: tuple[str, ...]) -> list[str]:
    ids = sorted({str(getattr(m, "id", "")).removeprefix("models/") for m in models} - {""})
    wanted = [i for i in ids if any(w in i.lower() for w in words)]
    return wanted


class OpenAIStyleImageGenerator:
    """Pictures from any OpenAI-style service, through the OpenAI package."""

    def __init__(
        self,
        provider: ImageProvider,
        model: str,
        client,
        *,
        with_references: ImageGenerator | None = None,
        http: HttpClient | None = None,
    ) -> None:
        if not model:
            raise GenerationError("Choose an image model in Settings first.")
        self.provider = provider
        self.model = model
        self._client = client
        self._with_references = with_references
        self._http = http or UrllibClient()

    def generate(self, request: GenerationRequest) -> bytes:
        if request.images and self._with_references is not None:
            return self._with_references.generate(request)
        extra = {} if self.provider is ImageProvider.OPENAI else {"response_format": "b64_json"}
        try:
            if request.images:
                response = self._client.images.edit(
                    model=self.model, prompt=request.prompt, image=[_file(p) for p in request.images], n=1, **extra
                )
            else:
                response = self._client.images.generate(model=self.model, prompt=request.prompt, n=1, **extra)
        except _errors() as exc:
            raise _problem(exc, self.provider.label) from exc
        for item in getattr(response, "data", None) or []:
            if getattr(item, "b64_json", None):
                return to_png(base64.b64decode(item.b64_json))
            if getattr(item, "url", None):
                status, data = self._http.request("GET", item.url, headers={})
                if status < 400:
                    return to_png(data)
        raise GenerationError(f"{self.provider.label} returned no picture.")

    def list_models(self) -> list[str]:
        try:
            models = list(self._client.models.list())
        except _errors() as exc:
            raise _problem(exc, self.provider.label) from exc
        names = _names(models, _IMAGE_WORDS)
        if not names and self.provider is ImageProvider.OTHER:  # unknown naming: show everything
            names = sorted({str(getattr(m, "id", "")) for m in models} - {""})
        return names


def _fit(path: Path, size: str) -> tuple[str, bytes, str]:
    """The first frame at exactly the video's size: OpenAI's video models need that.

    The picture is scaled to fit and the rest is filled with its own corner
    colour, so a character on a plain screen colour stays on that colour.
    """
    width, height = (int(n) for n in size.split("x"))
    with Image.open(path) as source:
        picture = source.convert("RGB")
    scale = min(width / picture.width, height / picture.height)
    resized = picture.resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGB", (width, height), picture.getpixel((0, 0)))
    canvas.paste(resized, ((width - resized.width) // 2, (height - resized.height) // 2))
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return ("first_frame.png", buffer.getvalue(), "image/png")


class OpenAIStyleVideoGenerator:
    """Videos from any OpenAI-style service, through the OpenAI package."""

    def __init__(
        self,
        provider: ImageProvider,
        model: str,
        client,
        *,
        options: Mapping[str, object] | None = None,
        timeout_s: float = VIDEO_TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not model:
            raise GenerationSetupError("Choose a video model in Settings first (Load models lists them).")
        self.provider = provider
        self.model = model
        self._client = client
        self._options = dict(options or {})
        self._timeout_s = timeout_s
        self._sleep = sleep

    def _seconds(self, wanted: int) -> str:
        if self.provider is ImageProvider.OPENAI and wanted not in OPENAI_SECONDS:
            wanted = min(OPENAI_SECONDS, key=lambda s: (abs(s - wanted), -s))
        return str(wanted)

    def generate_video(self, request: VideoRequest) -> bytes:
        size = VIDEO_SIZES[request.aspect_ratio]
        arguments: dict = {"model": self.model, "prompt": request.prompt, "seconds": self._seconds(request.duration_s), "size": size}
        if request.image is not None:
            arguments["input_reference"] = _fit(request.image, size)
        label = self.provider.label
        extra, _used = _fill(self._options, {
            "image": _data_uri(request.image) if request.image is not None else "",
            "prompt": request.prompt,
            "duration": request.duration_s,
        })
        try:
            video = self._client.videos.create(**arguments, extra_body=extra or None)
            waited = 0.0
            while video.status in ("queued", "in_progress"):
                if waited >= self._timeout_s:
                    raise GenerationError(f"{label} did not finish the video in {round(self._timeout_s / 60)} minutes.")
                self._sleep(POLL_S)
                waited += POLL_S
                video = self._client.videos.retrieve(video.id)
            if video.status != "completed":
                reason = getattr(getattr(video, "error", None), "message", "") or "no reason given"
                raise GenerationError(f"{label} could not make the video: {reason}")
            content = self._client.videos.download_content(video.id)
        except _errors() as exc:
            raise _problem(exc, label) from exc
        data = content.content if hasattr(content, "content") else content.read()
        return check_video(data)

    def list_models(self) -> list[str]:
        try:
            models = list(self._client.models.list())
        except _errors() as exc:
            raise _problem(exc, self.provider.label) from exc
        return _names(models, _VIDEO_WORDS)


__all__ = [
    "BASE_URLS",
    "OpenAIStyleImageGenerator",
    "OpenAIStyleVideoGenerator",
    "base_url",
    "make_client",
]
