"""A small MCP client: list a server's tools and call one.

Komaya only needs ``initialize``, ``tools/list`` and ``tools/call``, so this
speaks JSON-RPC itself instead of adding a dependency. Two transports:

* **stdio**: ``server`` is a command line (``npx -y some-mcp-server``). The
  process is started for the session and stopped afterwards.
* **Streamable HTTP**: ``server`` is an ``https://`` (or local ``http://``)
  address. Replies may come as JSON or as a server-sent event stream.

An optional bearer token for HTTP servers is read from ``KOMAYA_MCP_TOKEN``
(Hugging Face Spaces, for example, take an HF token). It is never stored.
"""

from __future__ import annotations

import json
import os
import queue
import shlex
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "komaya", "version": "0.1"}
TOKEN_ENV = "KOMAYA_MCP_TOKEN"
DEFAULT_TIMEOUT_S = 60.0


class McpError(RuntimeError):
    """The MCP server could not be reached or answered with an error."""


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str = ""
    input_schema: dict = field(default_factory=dict)

    @property
    def properties(self) -> dict[str, dict]:
        props = self.input_schema.get("properties") or {}
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in props.items()}

    @property
    def required(self) -> list[str]:
        return [str(n) for n in self.input_schema.get("required") or []]


class Transport(Protocol):
    def send(self, message: dict, *, timeout: float) -> dict | None:
        """Send one JSON-RPC message; return the reply for requests, None for notifications."""
        ...

    def close(self) -> None: ...


def is_http(server: str) -> bool:
    return server.startswith(("https://", "http://"))


# ------------------------------------------------------------------ HTTP


def _sse_messages(body: str) -> list[dict]:
    messages: list[dict] = []
    data: list[str] = []
    for line in [*body.splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line.strip() and data:
            try:
                parsed = json.loads("\n".join(data))
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                messages.append(parsed)
            data = []
    return messages


class HttpTransport:
    """Streamable HTTP: POST each message, keep the session id the server gives."""

    def __init__(self, url: str, *, token: str | None = None, opener=None) -> None:
        host = urllib.parse.urlsplit(url).hostname or ""
        if url.startswith("http://") and host not in ("127.0.0.1", "localhost", "::1"):
            raise McpError("Use an https:// address for an MCP server that is not on this computer.")
        self.url = url
        self._token = token
        self._session: str | None = None
        self._open = opener or urllib.request.urlopen

    def send(self, message: dict, *, timeout: float) -> dict | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(
            self.url, data=json.dumps(message).encode("utf-8"), method="POST", headers=headers
        )
        try:
            with self._open(req, timeout=timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self._session = session
                kind = response.headers.get("Content-Type", "")
                body = response.read().decode("utf-8", "replace")
                status = response.status
        except urllib.error.HTTPError as exc:
            hint = {401: " The server wants a token: set KOMAYA_MCP_TOKEN.", 404: " Check the address."}
            raise McpError(f"The MCP server returned HTTP {exc.code}.{hint.get(exc.code, '')}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise McpError(f"Could not reach the MCP server: {exc}") from exc
        if "id" not in message or status == 202:
            return None
        replies = _sse_messages(body) if "text/event-stream" in kind else [json.loads(body or "{}")]
        for reply in replies:
            if reply.get("id") == message["id"]:
                return reply
        raise McpError("The MCP server did not answer the request.")

    def close(self) -> None:
        return None


# ----------------------------------------------------------------- stdio


class StdioTransport:
    """Start the server command and talk over its stdin and stdout, one JSON per line."""

    def __init__(self, command: str, *, env: Mapping[str, str] | None = None) -> None:
        try:
            args = shlex.split(command)
        except ValueError as exc:
            raise McpError(f"The MCP server command could not be read: {exc}") from exc
        if not args:
            raise McpError("Enter the MCP server command or address in Settings.")
        try:
            self._proc = subprocess.Popen(  # noqa: S603 - the user's own server command
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=dict(os.environ if env is None else env),
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise McpError(f"Could not start the MCP server '{args[0]}': {exc}") from exc
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._errors: list[str] = []
        threading.Thread(target=self._read, args=(self._proc.stdout, self._lines), daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    @staticmethod
    def _read(stream, out: queue.Queue) -> None:
        for line in stream:
            out.put(line)
        out.put(None)

    def _read_errors(self) -> None:
        for line in self._proc.stderr:
            self._errors = [*self._errors[-19:], line.rstrip()]

    def _stopped(self) -> McpError:
        tail = " ".join(self._errors[-3:])
        return McpError(f"The MCP server stopped.{' It said: ' + tail[:300] if tail else ''}")

    def send(self, message: dict, *, timeout: float) -> dict | None:
        if self._proc.poll() is not None:
            raise self._stopped()
        try:
            self._proc.stdin.write(json.dumps(message) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise self._stopped() from exc
        if "id" not in message:
            return None
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty as exc:
                raise McpError("The MCP server took too long to answer.") from exc
            if line is None:
                raise self._stopped()
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                continue  # servers sometimes print logs on stdout
            if not isinstance(reply, dict):
                continue
            if reply.get("id") == message["id"] and ("result" in reply or "error" in reply):
                return reply
            if "method" in reply and "id" in reply:  # a request from the server, e.g. ping
                answer = (
                    {"jsonrpc": "2.0", "id": reply["id"], "result": {}}
                    if reply["method"] == "ping"
                    else {"jsonrpc": "2.0", "id": reply["id"], "error": {"code": -32601, "message": "Not supported"}}
                )
                self._proc.stdin.write(json.dumps(answer) + "\n")
                self._proc.stdin.flush()

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                self._proc.stdin.close()
                self._proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self._proc.kill()


# ---------------------------------------------------------------- client


class McpClient:
    """One session with an MCP server. Use as a context manager."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._next_id = 0
        self.server_name = ""

    @classmethod
    def connect(cls, server: str, *, env: Mapping[str, str] | None = None) -> McpClient:
        server = server.strip()
        if not server:
            raise McpError("Enter the MCP server command or address in Settings.")
        environ = os.environ if env is None else env
        if is_http(server):
            transport: Transport = HttpTransport(server, token=environ.get(TOKEN_ENV, "").strip() or None)
        else:
            transport = StdioTransport(server, env=environ)
        client = cls(transport)
        try:
            client.initialize()
        except Exception:
            transport.close()
            raise
        return client

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._transport.close()

    def _request(self, method: str, params: dict, *, timeout: float = DEFAULT_TIMEOUT_S) -> dict:
        self._next_id += 1
        reply = self._transport.send(
            {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}, timeout=timeout
        )
        if reply is None:
            raise McpError(f"The MCP server did not answer {method}.")
        if reply.get("error"):
            error = reply["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise McpError(f"The MCP server refused {method}: {message}")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def initialize(self) -> None:
        result = self._request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
        )
        self.server_name = str((result.get("serverInfo") or {}).get("name") or "")
        self._transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=DEFAULT_TIMEOUT_S)

    def list_tools(self) -> list[McpTool]:
        tools: list[McpTool] = []
        cursor: str | None = None
        for _ in range(50):  # pages
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            for entry in result.get("tools") or []:
                if isinstance(entry, dict) and entry.get("name"):
                    tools.append(
                        McpTool(
                            name=str(entry["name"]),
                            description=str(entry.get("description") or ""),
                            input_schema=entry.get("inputSchema") if isinstance(entry.get("inputSchema"), dict) else {},
                        )
                    )
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float) -> dict:
        """Return the tool result (``content``, ``structuredContent``); raise if it failed."""
        result = self._request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if result.get("isError"):
            texts = [c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict)]
            detail = " ".join(t for t in texts if t).strip()
            raise McpError(f"The tool {name} failed{': ' + detail[:400] if detail else '.'}")
        return result
