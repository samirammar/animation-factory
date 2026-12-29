"""Image generation routes: settings, API request shapes, errors, retries."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from animation_factory.core import generation_service as gs
from animation_factory.core.models import (
    AppSettings,
    GenerationRoute,
    GenerationSettings,
    ImageProvider,
)


def _png(color=(10, 200, 30, 255), size=(8, 8)) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", size, color).save(out, format="PNG")
    return out.getvalue()


class FakeHttp:
    def __init__(self, *responses: tuple[int, object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, body=None, timeout=0.0):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        status, payload = self.responses.pop(0)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, raw


@pytest.fixture
def ref(tmp_path: Path) -> Path:
    path = tmp_path / "pose.png"
    path.write_bytes(_png())
    return path


def test_browser_is_the_default_route() -> None:
    settings = AppSettings()
    assert settings.generation.route is GenerationRoute.BROWSER
    assert settings.generation.provider is ImageProvider.GEMINI
    assert settings.generation.model == ""


def test_old_settings_files_still_load() -> None:
    settings = AppSettings.model_validate({"restore_last_project": False})
    assert settings.generation.route is GenerationRoute.BROWSER


def test_model_names_are_cleaned_and_checked() -> None:
    assert GenerationSettings(model="  models/gemini-x-image  ").model == "gemini-x-image"
    with pytest.raises(ValidationError):
        GenerationSettings(model="two words")
    with pytest.raises(ValidationError):
        GenerationSettings(browser_url="http://gemini.google.com")


def test_api_keys_come_from_the_environment_only() -> None:
    names, found = gs.api_key_env(ImageProvider.GEMINI, {"GOOGLE_API_KEY": "k"})
    assert names == ("GEMINI_API_KEY", "GOOGLE_API_KEY") and found == "GOOGLE_API_KEY"
    assert gs.api_key_env(ImageProvider.OPENAI, {})[1] is None
    settings = GenerationSettings(route=GenerationRoute.API, model="m")
    with pytest.raises(gs.GenerationError, match="GEMINI_API_KEY"):
        gs.make_generator(settings, Path("."), env={})
    assert "key" not in GenerationSettings.model_fields


def test_gemini_request_carries_prompt_images_and_model(ref: Path) -> None:
    image = base64.b64encode(_png((1, 2, 3, 255))).decode()
    http = FakeHttp((200, {"candidates": [{"content": {"parts": [{"text": "ok"}, {"inlineData": {"mimeType": "image/png", "data": image}}]}}]}))
    settings = GenerationSettings(route=GenerationRoute.API, model="my-image-model")
    gen = gs.make_generator(settings, Path("."), env={"GEMINI_API_KEY": "secret"}, http=http)
    png = gen.generate(gs.GenerationRequest("draw a pose", (ref,)))
    assert Image.open(io.BytesIO(png)).getpixel((0, 0)) == (1, 2, 3, 255)
    call = http.calls[0]
    assert call["url"].endswith("/v1beta/models/my-image-model:generateContent")
    assert call["headers"]["x-goog-api-key"] == "secret"
    body = json.loads(call["body"])
    parts = body["contents"][0]["parts"]
    assert parts[0] == {"text": "draw a pose"}
    assert parts[1]["inlineData"]["mimeType"] == "image/png"
    assert "IMAGE" in body["generationConfig"]["responseModalities"]


def test_gemini_text_only_answer_is_an_error_with_the_reason() -> None:
    http = FakeHttp((200, {"candidates": [{"content": {"parts": [{"text": "I can't draw that"}]}, "finishReason": "STOP"}]}))
    gen = gs.GeminiApiGenerator("m", "k", http=http)
    with pytest.raises(gs.GenerationError, match="can't draw that"):
        gen.generate(gs.GenerationRequest("x"))


def test_http_errors_explain_what_to_check() -> None:
    gen = gs.GeminiApiGenerator("nope", "k", http=FakeHttp((404, {"error": {"message": "not found"}})))
    with pytest.raises(gs.GenerationError, match="Load models"):
        gen.generate(gs.GenerationRequest("x"))


def test_gemini_model_list_keeps_image_models_that_take_references() -> None:
    http = FakeHttp((200, {"models": [
        {"name": "models/gemini-a-image", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/imagen-b", "supportedGenerationMethods": ["predict"]},
        {"name": "models/gemini-text", "supportedGenerationMethods": ["generateContent"]},
    ]}))
    settings = GenerationSettings(route=GenerationRoute.API)
    assert gs.list_models(settings, env={"GEMINI_API_KEY": "k"}, http=http) == ["gemini-a-image"]


def test_openai_edit_sends_every_reference_as_multipart(ref: Path) -> None:
    image = base64.b64encode(_png()).decode()
    http = FakeHttp((200, {"data": [{"b64_json": image}]}))
    settings = GenerationSettings(route=GenerationRoute.API, provider=ImageProvider.OPENAI, model="gpt-image-x")
    gen = gs.make_generator(settings, Path("."), env={"OPENAI_API_KEY": "sk", "OPENAI_BASE_URL": "https://gw.example/v1"}, http=http)
    gen.generate(gs.GenerationRequest("pose", (ref, ref)))
    call = http.calls[0]
    assert call["url"] == "https://gw.example/v1/images/edits"
    assert call["headers"]["Authorization"] == "Bearer sk"
    assert call["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
    assert call["body"].count(b'name="image[]"') == 2
    assert b"gpt-image-x" in call["body"]


def test_openai_without_references_uses_generations() -> None:
    http = FakeHttp((200, {"data": [{"b64_json": base64.b64encode(_png()).decode()}]}))
    gs.OpenAIApiGenerator("m", "k", http=http).generate(gs.GenerationRequest("pose"))
    assert http.calls[0]["url"].endswith("/v1/images/generations")


def test_browser_route_uses_a_dedicated_profile(tmp_path: Path) -> None:
    gen = gs.make_generator(GenerationSettings(), tmp_path)
    assert isinstance(gen, gs.BrowserGenerator)
    assert gen.profile_dir == tmp_path / gs.BROWSER_PROFILE_FOLDER
    assert gen.url.startswith("https://gemini.google.com")


def test_retries_stop_at_the_limit() -> None:
    class Flaky:
        calls = 0

        def generate(self, request):
            Flaky.calls += 1
            if Flaky.calls < 3:
                raise gs.GenerationError("busy")
            return b"png"

    assert gs.generate_with_retries(Flaky(), gs.GenerationRequest("x"), 3) == b"png"
    Flaky.calls = -10
    with pytest.raises(gs.GenerationError, match="busy"):
        gs.generate_with_retries(Flaky(), gs.GenerationRequest("x"), 2)


def test_missing_reference_image_is_reported(tmp_path: Path) -> None:
    with pytest.raises(gs.GenerationError, match="not found"):
        gs.GenerationRequest("x", (tmp_path / "missing.png",))


def test_browser_window_setting_reaches_the_generator(tmp_path) -> None:
    from animation_factory.core.models import GenerationSettings

    shown = gs.make_generator(GenerationSettings(), tmp_path)
    hidden = gs.make_generator(GenerationSettings(browser_visible=False), tmp_path)
    assert shown.visible is True and hidden.visible is False
