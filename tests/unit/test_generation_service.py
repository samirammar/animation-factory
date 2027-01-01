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


class FakeOpenAI:
    """Stands in for openai.OpenAI: records calls and returns one picture or video."""

    def __init__(self, picture: bytes = b"", statuses=("completed",), models=()):
        from types import SimpleNamespace as NS

        self.calls: list[tuple[str, dict]] = []
        answer = NS(data=[NS(b64_json=base64.b64encode(picture).decode(), url=None)])
        self.images = NS(
            generate=lambda **kw: (self.calls.append(("generate", kw)), answer)[1],
            edit=lambda **kw: (self.calls.append(("edit", kw)), answer)[1],
        )
        states = iter(statuses)
        job = lambda: NS(id="v1", status=next(states, "completed"), error=NS(message="too busy"))  # noqa: E731
        video = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 20
        self.videos = NS(
            create=lambda **kw: (self.calls.append(("create", kw)), job())[1],
            retrieve=lambda video_id: (self.calls.append(("retrieve", {"id": video_id})), job())[1],
            download_content=lambda video_id: NS(content=video),
        )
        self.models = NS(list=lambda: [NS(id=m) for m in models])


def test_openai_package_edits_with_every_reference(ref: Path) -> None:
    fake = FakeOpenAI(_png())
    settings = GenerationSettings(route=GenerationRoute.API, provider=ImageProvider.OPENAI, model="gpt-image-x")
    gen = gs.make_api_client(settings, env={"OPENAI_API_KEY": "sk"}, client=fake)
    assert gen.generate(gs.GenerationRequest("pose", (ref, ref))).startswith(b"\x89PNG")
    kind, call = fake.calls[0]
    assert kind == "edit" and call["model"] == "gpt-image-x" and len(call["image"]) == 2
    assert "response_format" not in call  # OpenAI's picture models reject it
    gen.generate(gs.GenerationRequest("pose"))
    assert fake.calls[1][0] == "generate"


def test_every_service_uses_its_own_address_and_key() -> None:
    from animation_factory.core import openai_generation as oa

    assert oa.base_url(ImageProvider.XAI) == "https://api.x.ai/v1"
    assert "generativelanguage" in oa.base_url(ImageProvider.GEMINI)
    assert oa.base_url(ImageProvider.OPENAI, env={"OPENAI_BASE_URL": "https://gw.example/v1"}) == "https://gw.example/v1"
    assert oa.base_url(ImageProvider.OTHER, "https://my.service/v1") == "https://my.service/v1"
    with pytest.raises(gs.GenerationSetupError, match="web address"):
        oa.base_url(ImageProvider.OTHER)
    other = GenerationSettings(route=GenerationRoute.API, provider=ImageProvider.OTHER, model="m", api_base_url="https://my.service/v1")
    with pytest.raises(gs.GenerationError, match="OPENAI_COMPATIBLE_API_KEY"):
        gs.make_api_client(other, env={})
    gen = gs.make_api_client(other, env={"OPENAI_COMPATIBLE_API_KEY": "k"})
    assert str(gen._client.base_url).startswith("https://my.service/v1")
    with pytest.raises(Exception, match="https://"):
        GenerationSettings(api_base_url="my.service")


def test_gemini_pictures_with_references_use_googles_own_connection(ref: Path) -> None:
    fake = FakeOpenAI(_png())
    http = FakeHttp((200, {"candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(_png()).decode()}}]}}]}))
    settings = GenerationSettings(route=GenerationRoute.API, provider=ImageProvider.GEMINI, model="gemini-x-image")
    gen = gs.make_api_client(settings, env={"GEMINI_API_KEY": "k"}, http=http, client=fake)
    gen.generate(gs.GenerationRequest("pose", (ref,)))
    assert fake.calls == [] and ":generateContent" in http.calls[0]["url"]
    gen.generate(gs.GenerationRequest("pose"))
    assert fake.calls[0][0] == "generate" and fake.calls[0][1]["response_format"] == "b64_json"


def test_openai_package_videos_are_polled_and_downloaded(ref: Path) -> None:
    from animation_factory.core import openai_generation as oa

    fake = FakeOpenAI(statuses=("queued", "in_progress", "completed"))
    gen = oa.OpenAIStyleVideoGenerator(ImageProvider.OPENAI, "sora-2", fake, sleep=lambda _s: None)
    data = gen.generate_video(gs.VideoRequest("walk", image=ref, duration_s=6))
    assert data[4:8] == b"ftyp"
    kind, call = fake.calls[0]
    assert kind == "create" and call["seconds"] == "8" and call["size"] == "1280x720"  # 6 s is not offered: 8
    assert call["input_reference"][1].startswith(b"\x89PNG")
    assert [k for k, _ in fake.calls].count("retrieve") == 2
    with_options = FakeOpenAI()
    oa.OpenAIStyleVideoGenerator(
        ImageProvider.OTHER, "m", with_options, options={"motion": "{prompt}", "fps": 24}, sleep=lambda _s: None
    ).generate_video(gs.VideoRequest("walk", image=ref))
    assert with_options.calls[0][1]["extra_body"] == {"motion": "walk", "fps": 24}
    failed = FakeOpenAI(statuses=("queued", "failed"))
    with pytest.raises(gs.GenerationError, match="too busy"):
        oa.OpenAIStyleVideoGenerator(ImageProvider.OPENAI, "sora-2", failed, sleep=lambda _s: None).generate_video(
            gs.VideoRequest("walk", image=ref)
        )


def test_video_source_api_service_uses_its_own_provider(tmp_path: Path) -> None:
    settings = GenerationSettings(video_source=VideoSource.OPENAI_STYLE, video_provider=ImageProvider.XAI, video_model="grok-video")
    gen = gs.make_video_generator(settings, tmp_path, env={"XAI_API_KEY": "k"})
    assert gen.provider is ImageProvider.XAI and gen.model == "grok-video"
    with pytest.raises(gs.GenerationError, match="XAI_API_KEY"):
        gs.make_video_generator(settings, tmp_path, env={})


def test_model_lists_keep_picture_or_video_models() -> None:
    from animation_factory.core import openai_generation as oa

    fake = FakeOpenAI(models=("gpt-image-2.6-flare", "gpt-5", "sora-2", "dall-e-3"))
    assert oa.OpenAIStyleImageGenerator(ImageProvider.OPENAI, "m", fake).list_models() == ["dall-e-3", "gpt-image-2.6-flare"]
    assert oa.OpenAIStyleVideoGenerator(ImageProvider.OPENAI, "m", fake).list_models() == ["sora-2"]
    odd = FakeOpenAI(models=("house-model-a",))
    assert oa.OpenAIStyleImageGenerator(ImageProvider.OTHER, "m", odd).list_models() == ["house-model-a"]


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
