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
    VideoSource,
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


# ------------------------------------------------------------------- video

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 256


def _veo(http: FakeHttp, **kwargs) -> gs.GeminiVeoGenerator:
    return gs.GeminiVeoGenerator("veo-3.1-fast-generate-preview", "secret", http=http, sleep=lambda _s: None, **kwargs)


def test_veo_starts_a_job_polls_it_and_downloads_the_video(ref: Path) -> None:
    http = FakeHttp(
        (200, {"name": "models/veo/operations/op1"}),
        (200, {"name": "models/veo/operations/op1", "done": False}),
        (
            200,
            {
                "name": "models/veo/operations/op1",
                "done": True,
                "response": {"generateVideoResponse": {"generatedSamples": [{"video": {"uri": "https://files.example/v1?alt=media"}}]}},
            },
        ),
        (200, MP4),
    )
    data = _veo(http).generate_video(gs.VideoRequest("Running in place.", image=ref, duration_s=6))
    assert data == MP4
    start = http.calls[0]
    assert start["url"].endswith("/v1beta/models/veo-3.1-fast-generate-preview:predictLongRunning")
    assert start["headers"]["x-goog-api-key"] == "secret"
    body = json.loads(start["body"])
    instance = body["instances"][0]
    assert instance["prompt"] == "Running in place."
    assert base64.b64decode(instance["image"]["inlineData"]["data"]) == ref.read_bytes()
    assert "lastFrame" not in instance
    assert body["parameters"] == {"aspectRatio": "16:9", "durationSeconds": "6", "personGeneration": "allow_adult"}
    assert http.calls[1]["url"].endswith("/v1beta/models/veo/operations/op1")
    assert http.calls[3]["url"] == "https://files.example/v1?alt=media"
    assert "secret" not in http.calls[3]["url"]  # the key travels in a header only


def test_veo_errors_are_explained(ref: Path) -> None:
    failed = FakeHttp(
        (200, {"name": "op"}),
        (200, {"name": "op", "done": True, "error": {"message": "quota exceeded"}}),
    )
    with pytest.raises(gs.GenerationError, match="quota exceeded"):
        _veo(failed).generate_video(gs.VideoRequest("Run.", image=ref))
    filtered = FakeHttp(
        (200, {"name": "op", "done": True, "response": {"generateVideoResponse": {"raiMediaFilteredReasons": ["blocked person"]}}}),
    )
    with pytest.raises(gs.GenerationError, match="blocked person"):
        _veo(filtered).generate_video(gs.VideoRequest("Run.", image=ref))
    refused = FakeHttp((403, {"error": {"message": "billing required"}}))
    with pytest.raises(gs.GenerationError, match="billing required"):
        _veo(refused).generate_video(gs.VideoRequest("Run."))
    not_video = FakeHttp(
        (200, {"name": "op", "done": True, "response": {"generateVideoResponse": {"generatedSamples": [{"video": {"uri": "https://x"}}]}}}),
        (200, b"<html>sign in</html>"),
    )
    with pytest.raises(gs.GenerationError, match="not a video"):
        _veo(not_video).generate_video(gs.VideoRequest("Run."))


def test_veo_gives_up_after_its_time_limit(ref: Path) -> None:
    ticks = iter(range(0, 10_000, 100))
    http = FakeHttp((200, {"name": "op"}), *[(200, {"name": "op", "done": False})] * 20)
    generator = _veo(http, timeout_s=250, clock=lambda: next(ticks))
    with pytest.raises(gs.GenerationError, match="in time"):
        generator.generate_video(gs.VideoRequest("Run.", image=ref))


def test_only_veo_models_are_listed() -> None:
    http = FakeHttp(
        (
            200,
            {
                "models": [
                    {"name": "models/veo-3.1-generate-preview", "supportedGenerationMethods": ["predictLongRunning"]},
                    {"name": "models/veo-2.0-generate-001", "supportedGenerationMethods": ["predictLongRunning"]},
                    {"name": "models/gemini-3.1-flash-image-preview", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/imagen-4", "supportedGenerationMethods": ["predict"]},
                ]
            },
        )
    )
    settings = GenerationSettings(route=GenerationRoute.API)
    assert gs.list_video_models(settings, env={"GEMINI_API_KEY": "k"}, http=http) == [
        "veo-2.0-generate-001",
        "veo-3.1-generate-preview",
    ]


def test_video_requests_are_checked(ref: Path, tmp_path: Path) -> None:
    with pytest.raises(gs.GenerationError, match="empty"):
        gs.VideoRequest("  ")
    with pytest.raises(gs.GenerationError, match="4, 6 or 8"):
        gs.VideoRequest("Run.", duration_s=5)
    with pytest.raises(gs.GenerationError, match="16:9 or 9:16"):
        gs.VideoRequest("Run.", aspect_ratio="1:1")
    with pytest.raises(gs.GenerationError, match="not found"):
        gs.VideoRequest("Run.", image=tmp_path / "missing.png")
    with pytest.raises(gs.GenerationError, match="first frame"):
        gs.VideoRequest("Run.", last_frame=ref)
    assert gs.check_video(MP4) == MP4
    assert gs.check_video(b"\x1a\x45\xdf\xa3" + b"\x00" * 20)  # WebM


def test_video_routes_follow_the_settings(tmp_path: Path) -> None:
    browser = gs.make_video_generator(GenerationSettings(browser_visible=False), tmp_path)
    assert isinstance(browser, gs.BrowserVideoGenerator) and browser.visible is False
    assert browser.timeout_s == gs.VIDEO_TIMEOUT_S
    api = GenerationSettings(route=GenerationRoute.API, video_model="veo-3.1-generate-preview")
    veo = gs.make_video_generator(api, tmp_path, env={"GEMINI_API_KEY": "k"})
    assert isinstance(veo, gs.GeminiVeoGenerator) and veo.model == "veo-3.1-generate-preview"
    with pytest.raises(gs.GenerationError, match="video model"):
        gs.make_video_generator(api.model_copy(update={"video_model": ""}), tmp_path, env={"GEMINI_API_KEY": "k"})
    openai = GenerationSettings(route=GenerationRoute.API, provider=ImageProvider.OPENAI, video_model="sora-2")
    # OpenAI images no longer decide the video maker: it stays on the website.
    assert openai.video_source is VideoSource.GEMINI_WEBSITE
    with pytest.raises(gs.GenerationSetupError, match="Gemini key"):
        gs.make_video_generator(
            openai.model_copy(update={"video_source": VideoSource.VEO}), tmp_path, env={"OPENAI_API_KEY": "k"}
        )
    with pytest.raises(gs.GenerationError, match="No API key"):
        gs.make_video_generator(api, tmp_path, env={})


def test_gemini_upsell_replies_are_recognised() -> None:
    assert gs.video_plan_reply("To create videos, upgrade to a Google AI plan.")
    assert gs.video_plan_reply("لإنشاء فيديو، يرجى الترقية")
    assert not gs.video_plan_reply("I encountered an error doing what you asked.")
    assert not gs.video_plan_reply("Upgrade your plan for more images.")


class _CountingVideo:
    def __init__(self, error: str) -> None:
        self.error = error
        self.calls = 0

    def generate_video(self, request):
        self.calls += 1
        raise gs.GenerationError(self.error)


def test_a_missing_plan_is_not_retried(ref: Path) -> None:
    plan = _CountingVideo(gs.VIDEO_NEEDS_PLAN + " Screenshot: x.png")
    with pytest.raises(gs.GenerationError, match="Google AI plan"):
        gs.generate_video_with_retries(plan, gs.VideoRequest("Run.", image=ref), 3)
    assert plan.calls == 1
    flaky = _CountingVideo("Gemini did not return a video in time.")
    with pytest.raises(gs.GenerationError):
        gs.generate_video_with_retries(flaky, gs.VideoRequest("Run.", image=ref), 3)
    assert flaky.calls == 3


def test_video_model_setting_is_cleaned() -> None:
    settings = GenerationSettings(video_model="  models/veo-3.1-generate-preview ")
    assert settings.video_model == "veo-3.1-generate-preview"
    with pytest.raises(ValidationError):
        GenerationSettings(video_model="veo 3")


class TargetClosedError(Exception):
    """Stands in for Playwright's error of the same name."""


def test_a_closed_gemini_window_is_a_plain_retryable_error(tmp_path: Path, monkeypatch) -> None:
    class Context:
        closed = False

        def close(self):
            if self.closed:
                raise TargetClosedError("Browser has been closed")
            self.closed = True

    class Page:
        def locator(self, _selector):
            raise TargetClosedError("Target page, context or browser has been closed")

    class Playwright:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    gen = gs.make_generator(GenerationSettings(), tmp_path)
    context = Context()
    monkeypatch.setattr(gs, "_sync_playwright", lambda: Playwright)
    monkeypatch.setattr(gen, "_launch", lambda _pw: context)
    monkeypatch.setattr(gen, "_open", lambda _context: Page())
    with pytest.raises(gs.GenerationError, match="Gemini window closed"):
        gen.generate(gs.GenerationRequest("pose"))
    assert context.closed
    # Plain generation errors are retried, so a closed window gets a fresh one.
    calls = []

    class Flaky:
        def generate(self, request):
            calls.append(request)
            if len(calls) == 1:
                raise gs.GenerationError(gs.WINDOW_CLOSED)
            return b"png"

    assert gs.generate_with_retries(Flaky(), gs.GenerationRequest("pose"), 2) == b"png"


def test_googles_traffic_check_is_reported_and_not_retried(tmp_path: Path) -> None:
    class Locator:
        def wait_for(self, timeout):
            raise TimeoutError("no prompt box")

    class Page:
        url = "https://www.google.com/sorry/index?continue=https://gemini.google.com/app"

        def goto(self, _url):
            pass

        def locator(self, _selector):
            return Locator()

    class Context:
        pages = [Page()]

    gen = gs.make_generator(GenerationSettings(), tmp_path)
    with pytest.raises(gs.GenerationBlocked, match="unusual traffic"):
        gen._open(Context())
    Page.url = "https://gemini.google.com/app"
    with pytest.raises(gs.GenerationError, match="Sign in first") as plain:
        gen._open(Context())
    assert not isinstance(plain.value, gs.GenerationBlocked)
    calls = []

    class Blocked:
        def generate(self, request):
            calls.append(request)
            raise gs.GenerationBlocked(gs.GOOGLE_CHECK)

    with pytest.raises(gs.GenerationBlocked):
        gs.generate_with_retries(Blocked(), gs.GenerationRequest("pose"), 3)
    assert len(calls) == 1
