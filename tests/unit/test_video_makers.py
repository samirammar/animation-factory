"""Video makers where the model is the user's choice: fal.ai and MCP servers."""

from __future__ import annotations

import base64
import io
import json
import sys
import textwrap
from pathlib import Path

import pytest
from PIL import Image

from animation_factory.core import generation_service as gs
from animation_factory.core.mcp_client import HttpTransport, McpClient, McpError, McpTool, _sse_messages
from animation_factory.core.models import GenerationSettings, VideoSource

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 256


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
def start(tmp_path: Path) -> Path:
    path = tmp_path / "start_frame.png"
    out = io.BytesIO()
    Image.new("RGBA", (8, 8), (10, 200, 30, 255)).save(out, format="PNG")
    path.write_bytes(out.getvalue())
    return path


def _request(start: Path) -> gs.VideoRequest:
    return gs.VideoRequest(prompt="Tock runs in place", image=start, duration_s=8)


# ------------------------------------------------------------------ settings


def test_video_source_is_chosen_separately_and_old_files_keep_veo() -> None:
    assert GenerationSettings().video_source is VideoSource.GEMINI_WEBSITE
    old = GenerationSettings.model_validate({"route": "api", "video_model": "veo-3.1"})
    assert old.video_source is VideoSource.VEO
    fal = GenerationSettings(video_source=VideoSource.FAL, video_model="kling/v4.5-preview/image-to-video")
    assert fal.video_model == "kling/v4.5-preview/image-to-video"
    with pytest.raises(ValueError, match="JSON object"):
        GenerationSettings(video_options="[1, 2]")
    with pytest.raises(ValueError, match="JSON"):
        GenerationSettings(video_options="{nope")


def test_the_factory_builds_the_chosen_maker(tmp_path: Path) -> None:
    fal = GenerationSettings(
        video_source=VideoSource.FAL,
        video_model="kling/v4.5-preview/image-to-video",
        video_options='{"resolution": "480p"}',
    )
    maker = gs.make_video_generator(fal, tmp_path, env={"FAL_KEY": "k"})
    assert isinstance(maker, gs.FalVideoGenerator) and maker.model == "kling/v4.5-preview/image-to-video"
    with pytest.raises(gs.GenerationSetupError, match="FAL_KEY"):
        gs.make_video_generator(fal, tmp_path, env={})
    with pytest.raises(gs.GenerationSetupError, match="fal.ai model"):
        gs.make_video_generator(fal.model_copy(update={"video_model": ""}), tmp_path, env={"FAL_KEY": "k"})
    mcp = GenerationSettings(video_source=VideoSource.MCP, mcp_server="my-server", mcp_tool="make_video")
    assert isinstance(gs.make_video_generator(mcp, tmp_path, env={}), gs.McpVideoGenerator)
    with pytest.raises(gs.GenerationSetupError, match="tool"):
        gs.make_video_generator(mcp.model_copy(update={"mcp_tool": ""}), tmp_path, env={})


def test_setup_errors_are_not_retried(start: Path) -> None:
    class Broken:
        calls = 0

        def generate_video(self, request):
            Broken.calls += 1
            raise gs.GenerationSetupError("Check FAL_KEY.")

    with pytest.raises(gs.GenerationSetupError):
        gs.generate_video_with_retries(Broken(), _request(start), attempts=3)
    assert Broken.calls == 1


# --------------------------------------------------------------------- fal


def test_fal_submits_polls_and_downloads(start: Path) -> None:
    status_url = "https://queue.fal.run/kling/v4.5-preview/requests/abc/status"
    response_url = "https://queue.fal.run/kling/v4.5-preview/requests/abc"
    http = FakeHttp(
        (200, {"status": "IN_QUEUE", "request_id": "abc", "status_url": status_url, "response_url": response_url}),
        (202, {"status": "IN_PROGRESS"}),
        (200, {"status": "COMPLETED"}),
        (200, {"video": {"url": "https://v3.fal.media/files/tock.mp4"}}),
        (200, MP4),
    )
    maker = gs.FalVideoGenerator(
        "kling/v4.5-preview/image-to-video", "secret", options={"resolution": "480p"}, http=http, sleep=lambda s: None
    )
    assert maker.generate_video(_request(start)) == MP4
    submit = http.calls[0]
    assert submit["url"] == "https://queue.fal.run/kling/v4.5-preview/image-to-video"
    assert submit["headers"]["Authorization"] == "Key secret"
    body = json.loads(submit["body"])
    assert body["prompt"] == "Tock runs in place" and body["duration"] == 8 and body["resolution"] == "480p"
    assert body["start_image_url"].startswith("data:image/png;base64,")
    assert [c["url"] for c in http.calls[1:4]] == [status_url, status_url, response_url]
    assert "Authorization" not in http.calls[4]["headers"]  # the key stays with fal


def test_fal_placeholders_rename_inputs_for_other_models(start: Path) -> None:
    maker = gs.FalVideoGenerator(
        "fal-ai/some/model", "k", options={"first_frame_url": "{image}", "duration": "8s", "seed": 3}
    )
    body = maker.build_input(_request(start))
    assert "image_url" not in body and body["first_frame_url"].startswith("data:image/png")
    assert body["duration"] == "8s" and body["seed"] == 3 and body["prompt"] == "Tock runs in place"
    assert gs.FalVideoGenerator("fal-ai/wan/i2v", "k").build_input(_request(start))["image_url"].startswith("data:")


def test_fal_explains_wrong_inputs(start: Path) -> None:
    http = FakeHttp((422, {"detail": [{"loc": ["body", "duration"], "msg": "must be one of 5, 10"}]}))
    maker = gs.FalVideoGenerator("fal-ai/x", "k", http=http)
    with pytest.raises(gs.GenerationSetupError, match="duration: must be one of 5, 10.*Video options"):
        maker.generate_video(_request(start))


def test_fal_reports_a_failed_job(start: Path) -> None:
    http = FakeHttp(
        (200, {"status": "IN_QUEUE", "status_url": "https://q/s", "response_url": "https://q/r"}),
        (200, {"status": "COMPLETED", "error": "content flagged"}),
    )
    maker = gs.FalVideoGenerator("fal-ai/x", "k", http=http, sleep=lambda s: None)
    with pytest.raises(gs.GenerationError, match="content flagged"):
        maker.generate_video(_request(start))


# ------------------------------------------------------------- MCP mapping


def _tool(props: dict, required=()) -> McpTool:
    return McpTool("make_video", "", {"type": "object", "properties": props, "required": list(required)})


def test_mcp_arguments_follow_the_tools_names(start: Path) -> None:
    tool = _tool(
        {
            "start_image_url": {"type": "string"},
            "end_image_url": {"type": "string"},
            "negative_prompt": {"type": "string"},
            "prompt": {"type": "string"},
            "duration": {"type": "string"},
        }
    )
    args = gs.mcp_arguments(tool, _request(start), {}, "data:image/png;base64,AA")
    assert args == {"start_image_url": "data:image/png;base64,AA", "prompt": "Tock runs in place", "duration": "8"}


def test_mcp_arguments_fall_back_to_the_required_text_input(start: Path) -> None:
    tool = _tool({"image": {"type": "string"}, "caption": {"type": "string"}, "seconds": {"type": "integer"}}, ["caption"])
    args = gs.mcp_arguments(tool, _request(start), {"fps": 16}, "IMG")
    assert args == {"image": "IMG", "caption": "Tock runs in place", "seconds": 8, "fps": 16}


def test_mcp_arguments_ask_for_help_when_unclear(start: Path) -> None:
    with pytest.raises(gs.GenerationSetupError, match="start image"):
        gs.mcp_arguments(_tool({"source": {"type": "string"}, "prompt": {"type": "string"}}), _request(start), {}, "IMG")
    args = gs.mcp_arguments(
        _tool({"source": {"type": "string"}, "prompt": {"type": "string"}}), _request(start), {"source": "{image}"}, "IMG"
    )
    assert args == {"source": "IMG", "prompt": "Tock runs in place"}


# ------------------------------------------------------------ MCP results


class _Client:
    def __init__(self, tools, result) -> None:
        self.tools, self.result, self.calls = tools, result, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def list_tools(self):
        return self.tools

    def call_tool(self, name, arguments, *, timeout):
        self.calls.append((name, arguments))
        return self.result


def _maker(result, *, server="https://tools.example/mcp", http=None, tools=None):
    tool = _tool({"image_url": {"type": "string"}, "prompt": {"type": "string"}})
    client = _Client(tools or [tool], result)
    maker = gs.McpVideoGenerator(server, "make_video", env={}, http=http or FakeHttp(), connect=lambda s, env: client)
    return maker, client


def test_mcp_video_can_come_back_embedded(start: Path) -> None:
    blob = base64.b64encode(MP4).decode()
    maker, client = _maker({"content": [{"type": "resource", "resource": {"uri": "x", "mimeType": "video/mp4", "blob": blob}}]})
    assert maker.generate_video(_request(start)) == MP4
    name, args = client.calls[0]
    assert name == "make_video" and args["image_url"].startswith("data:image/png;base64,")


def test_mcp_video_can_come_back_as_a_link(start: Path) -> None:
    http = FakeHttp((200, MP4))
    maker, _ = _maker(
        {"content": [{"type": "text", "text": "Done! Your video: https://cdn.example/out/tock.mp4."}]}, http=http
    )
    assert maker.generate_video(_request(start)) == MP4
    assert http.calls[0]["url"] == "https://cdn.example/out/tock.mp4"


def test_mcp_skips_the_echoed_start_image_link(start: Path) -> None:
    http = FakeHttp((200, MP4))
    text = "Input https://cdn.example/in/start_frame.png became https://cdn.example/out/12345"
    maker, _ = _maker({"content": [{"type": "text", "text": text}]}, http=http)
    assert maker.generate_video(_request(start)) == MP4
    assert http.calls[0]["url"] == "https://cdn.example/out/12345"


def test_fal_key_stays_on_fal_hosts() -> None:
    maker = gs.FalVideoGenerator("fal-ai/x", "secret")
    assert maker._auth("https://queue.fal.run/fal-ai/x/requests/1") == {"Authorization": "Key secret"}
    assert maker._auth("https://evil.example/status") == {}


def test_mcp_names_the_tools_when_the_choice_is_wrong(start: Path) -> None:
    maker, _ = _maker({}, tools=[McpTool("text_to_speech"), McpTool("upscale")])
    with pytest.raises(gs.GenerationSetupError, match="text_to_speech, upscale"):
        maker.generate_video(_request(start))


def test_mcp_without_a_video_says_what_the_tool_said(start: Path) -> None:
    maker, _ = _maker({"content": [{"type": "text", "text": "GPU quota used up"}]})
    with pytest.raises(gs.GenerationError, match="GPU quota used up"):
        maker.generate_video(_request(start))


def test_gradio_apps_get_the_image_uploaded_first(start: Path) -> None:
    http = FakeHttp((200, ["/tmp/gradio/abc/start_frame.png"]), (200, MP4))
    server = "https://someone-animegen.hf.space/gradio_api/mcp/"
    maker, client = _maker(
        {"content": [{"type": "text", "text": "https://someone-animegen.hf.space/gradio_api/file=/tmp/out.mp4"}]},
        server=server,
        http=http,
    )
    assert maker.generate_video(_request(start)) == MP4
    assert http.calls[0]["url"] == "https://someone-animegen.hf.space/gradio_api/upload"
    image = client.calls[0][1]["image_url"]
    assert image == "https://someone-animegen.hf.space/gradio_api/file=/tmp/gradio/abc/start_frame.png"


# -------------------------------------------------------------- MCP client


FAKE_SERVER = textwrap.dedent(
    """
    import base64, json, sys
    MP4 = base64.b64encode(b"\\x00\\x00\\x00\\x18ftypmp42" + b"\\x00" * 256).decode()
    print("starting up")  # a log line on stdout must not confuse the client
    sys.stdout.flush()
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        method = msg["method"]
        if method == "initialize":
            result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake-video"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "make_video", "description": "Image to video",
                                 "inputSchema": {"type": "object", "properties": {
                                     "image": {"type": "string"}, "prompt": {"type": "string"}},
                                     "required": ["image", "prompt"]}}]}
        elif method == "tools/call":
            args = msg["params"]["arguments"]
            ok = args["image"].startswith("data:image/png;base64,") and args["prompt"]
            result = {"content": [{"type": "resource", "resource": {"uri": "mem://v", "mimeType": "video/mp4",
                                   "blob": MP4}}]} if ok else {"isError": True,
                                   "content": [{"type": "text", "text": "bad input"}]}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "nope"}}))
            sys.stdout.flush()
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}))
        sys.stdout.flush()
    """
)


@pytest.fixture
def server_command(tmp_path: Path) -> str:
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    return f'"{sys.executable}" -I "{script}"'


def test_stdio_server_end_to_end(server_command: str, start: Path) -> None:
    tools = gs.list_mcp_tools(server_command)
    assert [t.name for t in tools] == ["make_video"]
    maker = gs.McpVideoGenerator(server_command, "make_video")
    assert maker.generate_video(_request(start)) == MP4


def test_a_server_that_cannot_start_is_explained() -> None:
    with pytest.raises(gs.GenerationError, match="Could not start"):
        gs.list_mcp_tools("/no/such/mcp-server --flag")


class _Response:
    def __init__(self, body: str, kind: str, session: str | None = None, status: int = 200) -> None:
        self._body = body.encode()
        self.status = status
        self.headers = {"Content-Type": kind, **({"Mcp-Session-Id": session} if session else {})}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def read(self):
        return self._body


def test_http_transport_keeps_the_session_and_reads_event_streams() -> None:
    sent = []

    def opener(req, timeout):
        message = json.loads(req.data)
        sent.append((message.get("method"), req.get_header("Mcp-session-id"), req.get_header("Authorization")))
        if message["method"] == "initialize":
            return _Response(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {}}), "application/json", "s1")
        if "id" not in message:
            return _Response("", "", status=202)
        reply = {"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [{"name": "make_video"}]}}
        stream = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'notifications/progress'})}\n\n"
        stream += f"event: message\ndata: {json.dumps(reply)}\n\n"
        return _Response(stream, "text/event-stream")

    client = McpClient(HttpTransport("https://tools.example/mcp", token="hf_x", opener=opener))
    client.initialize()
    assert [t.name for t in client.list_tools()] == ["make_video"]
    assert sent[0] == ("initialize", None, "Bearer hf_x")
    assert sent[1][:2] == ("notifications/initialized", "s1")
    assert sent[2][:2] == ("tools/list", "s1")


def test_plain_http_is_only_for_this_computer() -> None:
    with pytest.raises(McpError, match="https"):
        HttpTransport("http://tools.example/mcp")
    with pytest.raises(McpError, match="https"):
        HttpTransport("http://localhost.tools.example/mcp")
    HttpTransport("http://127.0.0.1:8000/mcp")


def test_event_stream_parsing_skips_noise() -> None:
    body = ": keep-alive\n\ndata: {\"id\": 1, \"result\": {}}\n\ndata: not json\n\n"
    assert _sse_messages(body) == [{"id": 1, "result": {}}]
