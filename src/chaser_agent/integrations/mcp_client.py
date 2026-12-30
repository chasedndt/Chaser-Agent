"""An MCP client over stdio and Streamable HTTP, standard library only.

The official Python SDK (mcp 2.3.0 in November 2026) pulls in pydantic, starlette, uvicorn, httpx2, jsonschema and
pywin32, while Chaser's core has no dependencies at all. A client needs only a small part of the protocol: find out
what the server speaks, list its tools, call one. So this file implements that part directly.

It is dual-era, as the specification asks of a client that must work with servers already in use:
- Modern (2026-07-28): stateless. Every request carries its protocol version, client identity and capabilities in
  `_meta`; there is no handshake and no session. Over HTTP the version, method and tool name are mirrored into
  headers, and parameters a tool marks with `x-mcp-header` are mirrored too.
- Legacy (2025-11-25, 2025-06-18, 2025-03-26): an `initialize` handshake, then `notifications/initialized`; over
  HTTP the server may assign an `Mcp-Session-Id`.
The era is detected once per connection: `server/discover` first, falling back to `initialize` on any error that is
not a recognised modern one, or on silence.

This client declares no capabilities: it never answers sampling, elicitation or roots requests. A server that asks
for more input mid-call gets a clear failure, not a guess.

Server output is someone else's writing. This module only moves it; deciding what may run and fencing what comes back
is the job of the caller (see chaser_agent/mcp_servers.py and the agent loop).
"""

from __future__ import annotations

import base64
import json
import os
import queue
import shutil
import socket
import ssl
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from typing import Any

MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
# Errors only a modern server sends: header mismatch, missing client capability, unsupported version.
MODERN_ERRORS = frozenset({-32020, -32021, -32022})
UNSUPPORTED_VERSION = -32022
CLIENT_INFO = {"name": "chaser-agent", "version": "0.3"}
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
DISCOVER_TIMEOUT = 8.0  # silence this long reads as a legacy server; the process is kept, so slow starters lose nothing
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# What a stdio server inherits from this process: enough to start a program, and no keys. A server that needs a token
# gets it by name through the encrypted store, never by inheriting whatever happens to be in Chaser's environment.
PASSED_ENVIRONMENT = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "USERNAME",
    "USERDOMAIN", "LANG", "LC_ALL", "TERM", "SHELL", "USER", "LOGNAME", "XDG_RUNTIME_DIR",
)


class McpError(RuntimeError):
    """The server could not be reached or did not do what was asked. Messages are safe to show.

    `unsent` is set only when the request certainly never reached the server, so nothing can have been done."""

    def __init__(self, message: str, *, unsent: bool = False) -> None:
        super().__init__(message)
        self.unsent = unsent


class McpRpcError(McpError):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message[:400] or f"MCP error {code}")
        self.code = code
        self.data = data


def _meta(version: str) -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": CLIENT_INFO,
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def header_value(value: Any) -> str:
    """A value as an HTTP header, Base64-wrapped when it is not plain visible ASCII (the spec's sentinel form)."""
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    plain = all(0x20 <= ord(ch) <= 0x7E for ch in text) and text == text.strip()
    if plain and not (text.startswith("=?base64?") and text.endswith("?=")):
        return text
    return "=?base64?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def mirrored_headers(schema: dict[str, Any], arguments: dict[str, Any]) -> dict[str, str]:
    """`Mcp-Param-*` headers for parameters a tool marks with `x-mcp-header`, reachable only through `properties`."""
    headers: dict[str, str] = {}

    def walk(node: Any, value: Any) -> None:
        if not isinstance(node, dict) or not isinstance(value, dict):
            return
        for name, child in (node.get("properties") or {}).items():
            if not isinstance(child, dict) or name not in value:
                continue
            label = child.get("x-mcp-header")
            item = value[name]
            if isinstance(label, str) and label and isinstance(item, (str, int, bool)) and not isinstance(item, float):
                headers[f"Mcp-Param-{label}"] = header_value(item)
            walk(child, item)

    walk(schema, arguments)
    return headers


def _error_from(message: dict[str, Any]) -> McpRpcError:
    error = message.get("error") or {}
    code = error.get("code") if isinstance(error.get("code"), int) else -32603
    return McpRpcError(code, str(error.get("message") or "MCP error"), error.get("data"))


# --- stdio ---------------------------------------------------------------------------------------------------------


class StdioTransport:
    """One server process, newline-delimited JSON-RPC on its stdin and stdout. Its stderr is kept, briefly, for errors."""

    def __init__(self, command: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None,
                 timeout: float = 60.0, environ: dict[str, str] | None = None) -> None:
        if not command or not all(isinstance(part, str) and part for part in command):
            raise ValueError("A stdio server needs a command")
        self.command = list(command)
        self.extra_env = dict(env or {})
        self.cwd = cwd
        self.timeout = timeout
        self.environ = os.environ if environ is None else environ
        self.stderr_tail: deque[str] = deque(maxlen=20)
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._write_lock = threading.Lock()

    def environment(self) -> dict[str, str]:
        base = {name: self.environ[name] for name in PASSED_ENVIRONMENT if self.environ.get(name)}
        return {**base, **self.extra_env}

    def _resolved(self) -> list[str]:
        # Windows can't start `npx` or `uvx` by bare name from a list; find the .cmd or .exe the shell would.
        found = shutil.which(self.command[0], path=self.environment().get("PATH"))
        return [found or self.command[0], *self.command[1:]]

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self.alive:
            return
        self.close()
        self._lines = queue.Queue()
        try:
            process = subprocess.Popen(
                self._resolved(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=self.environment(), cwd=self.cwd or None, creationflags=NO_WINDOW,
            )
        except OSError as exc:
            raise McpError(f"Could not start the server: {exc.strerror or type(exc).__name__}", unsent=True) from exc
        self._process = process
        threading.Thread(target=self._pump, args=(process,), daemon=True, name="mcp-stdio-out").start()
        threading.Thread(target=self._pump_errors, args=(process,), daemon=True, name="mcp-stdio-err").start()

    def _pump(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdout is not None
        while True:
            line = process.stdout.readline(MAX_MESSAGE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_MESSAGE_BYTES and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):  # drop the rest of an oversized message
                    line = process.stdout.readline(MAX_MESSAGE_BYTES)
                self.stderr_tail.append("[a message over 8 MB was dropped]")
                continue
            self._lines.put(line)
        self._lines.put(None)

    def _pump_errors(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stderr is not None
        for raw in process.stderr:
            self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip()[:300])

    def send(self, message: dict[str, Any]) -> None:
        self.start()
        process = self._process
        assert process is not None and process.stdin is not None
        data = (json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        try:
            with self._write_lock:
                process.stdin.write(data)
                process.stdin.flush()
        except OSError as exc:
            raise McpError("The server closed its input") from exc

    def exchange(self, message: dict[str, Any], *, timeout: float | None = None, **_headers: Any) -> dict[str, Any]:
        """Send a request and wait for the reply with its id, answering anything the server asks meanwhile."""
        self.send(message)
        identifier = message["id"]
        wait = self.timeout if timeout is None else timeout
        while True:
            try:
                line = self._lines.get(timeout=wait)
            except queue.Empty as exc:
                raise TimeoutError(f"The server did not answer {message.get('method')} within {wait:g} seconds") from exc
            if line is None:
                self._lines.put(None)  # stay closed for the next reader
                raise McpError("The server stopped" + (f": {self.stderr_tail[-1]}" if self.stderr_tail else ""))
            try:
                reply = json.loads(line)
            except ValueError:
                continue  # stdout noise is not a message
            if not isinstance(reply, dict):
                continue
            if "method" in reply and "id" in reply:
                self._answer_server_request(reply)
                continue
            if reply.get("id") == identifier:
                return reply

    def _answer_server_request(self, request: dict[str, Any]) -> None:
        # A legacy server may ping, or ask for roots, sampling or elicitation. Chaser declared none of those.
        if request.get("method") == "ping":
            self.send({"jsonrpc": "2.0", "id": request["id"], "result": {}})
        else:
            self.send({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Chaser does not support this"}})

    def notify(self, message: dict[str, Any], **_headers: Any) -> None:
        self.send(message)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
            process.wait(2)
        except (OSError, subprocess.SubprocessError):
            pass
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(3)
            except (OSError, subprocess.SubprocessError):
                process.kill()


# --- Streamable HTTP -----------------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the server's token to another host, so none are followed."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise McpError(f"The server redirected to another address ({code}); Chaser doesn't follow MCP redirects",
                       unsent=code in (307, 308))  # Those two mean "ask there instead". The others can follow a request that was carried out.


class HttpStatus(McpError):
    def __init__(self, status: int, body: dict[str, Any] | None) -> None:
        super().__init__(f"The server answered HTTP {status}")
        self.status = status
        self.body = body


def check_url(url: str) -> str:
    """https anywhere; plain http only to this computer, where nothing on the network can read the token."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("An HTTP server's address starts with https://")
    if parsed.username or parsed.password:
        raise ValueError("Put the server's token in the key store (--token), not in the address")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Plain http is allowed only for a server on this computer; use https")
    return url


class HttpTransport:
    def __init__(self, url: str, *, token: str = "", timeout: float = 60.0,
                 opener: Callable[..., Any] | None = None) -> None:
        self.url = check_url(url)
        self.token = token
        self.timeout = timeout
        self.session_id = ""
        self._open = opener or urllib.request.build_opener(_NoRedirect()).open

    alive = True

    def start(self) -> None:
        return None

    def _post(self, message: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
        sent = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "User-Agent": "ChaserAgent/1", **headers}
        if self.token:
            sent["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            sent["Mcp-Session-Id"] = self.session_id
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(self.url, data=data, headers=sent, method="POST")
        try:
            return self._open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            body = None
            try:
                parsed = json.loads(exc.read(MAX_MESSAGE_BYTES).decode("utf-8", "replace") or "null")
                body = parsed if isinstance(parsed, dict) else None
            except (OSError, ValueError):
                pass
            raise HttpStatus(exc.code, body) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            unsent = isinstance(reason, (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError))
            raise McpError(f"Could not reach the server: {reason}", unsent=unsent) from None

    def exchange(self, message: dict[str, Any], *, timeout: float | None = None,
                 headers: dict[str, str] | None = None) -> dict[str, Any]:
        reply = self._post(message, headers or {}, self.timeout if timeout is None else timeout)
        with reply:
            session = reply.headers.get("Mcp-Session-Id")
            if session and message.get("method") == "initialize":
                self.session_id = session.strip()[:200]
            kind = (reply.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind == "text/event-stream":
                return self._from_stream(reply, message["id"])
            raw = reply.read(MAX_MESSAGE_BYTES + 1)
        if len(raw) > MAX_MESSAGE_BYTES:
            raise McpError("The server's reply was over 8 MB")
        try:
            value = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise McpError("The server's reply was not JSON") from exc
        if isinstance(value, list):  # a legacy batch: pick our reply out of it
            value = next((item for item in value if isinstance(item, dict) and item.get("id") == message["id"]), None)
        if not isinstance(value, dict):
            raise McpError("The server's reply was not a JSON-RPC message")
        return value

    @staticmethod
    def _from_stream(reply: Any, identifier: Any) -> dict[str, Any]:
        """Read SSE events until the response with our id; notifications before it are ignored."""
        data: list[str] = []
        total = 0
        while True:
            line = reply.readline(MAX_MESSAGE_BYTES + 1)
            if not line:
                break
            total += len(line)
            if total > MAX_MESSAGE_BYTES:
                raise McpError("The server's reply was over 8 MB")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if text.startswith("data:"):
                data.append(text[5:].lstrip(" ") if text[5:6] == " " else text[5:])
                continue
            if text or not data:
                continue  # comments, event names and ids; or a blank line with nothing pending
            try:
                message = json.loads("\n".join(data))
            except ValueError:
                message = None
            data = []
            if isinstance(message, dict) and message.get("id") == identifier and "method" not in message:
                return message
        raise McpError("The server's stream ended without an answer")

    def notify(self, message: dict[str, Any], *, headers: dict[str, str] | None = None) -> None:
        reply = self._post(message, headers or {}, self.timeout)
        with reply:
            reply.read(65536)

    def close(self) -> None:
        if not self.session_id:
            return
        # A legacy session is ended with DELETE; a server that doesn't allow it answers 405, which is fine.
        headers = {"Mcp-Session-Id": self.session_id, "User-Agent": "ChaserAgent/1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.session_id = ""
        try:
            with self._open(urllib.request.Request(self.url, headers=headers, method="DELETE"), timeout=5):
                pass
        except Exception:  # noqa: BLE001 - closing is best effort
            pass


# --- the protocol --------------------------------------------------------------------------------------------------


class McpClient:
    """Era detection, tool listing and tool calls over either transport. One request at a time per server."""

    def __init__(self, transport: StdioTransport | HttpTransport, *, era_hint: str = "") -> None:
        self.transport = transport
        self.era_hint = era_hint  # the era seen last time, so a known legacy server skips the probe's wait
        self.era = ""          # "modern" or "legacy" once connected
        self.version = ""
        self.server_info: dict[str, Any] = {}
        self.instructions = ""
        self._probe_timed_out = False
        self._next_id = 0
        self._lock = threading.RLock()

    @property
    def is_http(self) -> bool:
        return isinstance(self.transport, HttpTransport)

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _headers(self, method: str, params: dict[str, Any], extra: dict[str, str] | None = None) -> dict[str, str]:
        if not self.is_http or not self.version:
            return dict(extra or {})
        headers = {"MCP-Protocol-Version": self.version}
        if self.era == "modern":
            headers["Mcp-Method"] = method
            name = params.get("name") if method in {"tools/call", "prompts/get"} else params.get("uri") if method == "resources/read" else None
            if isinstance(name, str):
                headers["Mcp-Name"] = header_value(name)
        return {**headers, **(extra or {})}

    def _send(self, method: str, params: dict[str, Any], *, timeout: float | None = None,
              headers: dict[str, str] | None = None) -> dict[str, Any]:
        params = dict(params)
        if self.era == "modern":
            params["_meta"] = {**(params.get("_meta") or {}), **_meta(self.version)}
        message = {"jsonrpc": "2.0", "id": self._id(), "method": method, "params": params}
        try:
            reply = self.transport.exchange(message, timeout=timeout, headers=self._headers(method, params, headers))
        except HttpStatus as status:
            if status.body and "error" in status.body:
                raise _error_from(status.body) from None
            raise
        if "error" in reply:
            raise _error_from(reply)
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    # Connecting --------------------------------------------------------------------------------------------------

    def connect(self) -> dict[str, Any]:
        with self._lock:
            if self.era and self.transport.alive:
                return self.describe()
            self.era = self.version = ""
            self.transport.start()
            if self.era_hint == "legacy":
                try:
                    self._initialize()
                    return self.describe()
                except McpRpcError:
                    self.era = self.version = ""  # it has become modern since; probe as usual
            if not self._try_modern():
                try:
                    self._initialize()
                except McpRpcError:
                    if not self._probe_timed_out:
                        raise
                    # The probe's silence was a slow start, not a legacy server: ask again, patiently.
                    if not self._try_modern(timeout=self.transport.timeout):
                        raise
            return self.describe()

    def describe(self) -> dict[str, Any]:
        return {"era": self.era, "protocol_version": self.version, "server": self.server_info}

    def _try_modern(self, timeout: float | None = None) -> bool:
        """server/discover, as the spec's probe. True when the server is modern and speaks our modern version."""
        self._probe_timed_out = False
        message = {"jsonrpc": "2.0", "id": self._id(), "method": "server/discover", "params": {"_meta": _meta(MODERN_VERSION)}}
        headers = {"MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": "server/discover"} if self.is_http else {}
        wait = timeout if timeout is not None else min(DISCOVER_TIMEOUT, self.transport.timeout)
        try:
            reply = self.transport.exchange(message, timeout=wait, headers=headers)
        except HttpStatus as status:
            body = status.body or {}
            error = body.get("error") if isinstance(body.get("error"), dict) else None
            if error and status.status == 404 and error.get("code") == -32601:
                self.era, self.version = "modern", MODERN_VERSION  # a modern endpoint that lacks discover
                return True
            if error and error.get("code") in MODERN_ERRORS:
                reply = body
            else:
                return False
        except TimeoutError:
            # Silence: a legacy server that ignores unknown requests, or one still starting. Keep the process either
            # way; a late reply to the probe carries the probe's id and is skipped.
            self._probe_timed_out = True
            return False
        except McpError:
            if isinstance(self.transport, StdioTransport):
                self.transport.close()  # some legacy servers exit on an unknown first request
                return False
            raise
        if "error" in reply:
            error = reply["error"] if isinstance(reply["error"], dict) else {}
            code = error.get("code")
            if code == UNSUPPORTED_VERSION:
                supported = (error.get("data") or {}).get("supported") or []
                if MODERN_VERSION not in supported and any(v in LEGACY_VERSIONS for v in supported):
                    return False
                raise McpError(f"The server speaks MCP {', '.join(map(str, supported)) or 'versions'} that Chaser doesn't")
            if code in MODERN_ERRORS:
                raise McpError(str(error.get("message") or "The server refused the request")[:400])
            if isinstance(self.transport, StdioTransport) and not self.transport.alive:
                self.transport.close()
            return False
        result = reply.get("result") if isinstance(reply.get("result"), dict) else {}
        supported = result.get("supportedVersions") or []
        if MODERN_VERSION not in supported:
            return False
        self.era, self.version = "modern", MODERN_VERSION
        meta = result.get("_meta") or {}
        self.server_info = meta.get("io.modelcontextprotocol/serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")[:2000]
        return True

    def _initialize(self) -> None:
        self.transport.start()
        if isinstance(self.transport, HttpTransport):
            self.transport.session_id = ""
        result = self._send("initialize", {"protocolVersion": LEGACY_VERSIONS[0], "capabilities": {}, "clientInfo": CLIENT_INFO})
        version = str(result.get("protocolVersion") or "")
        if version not in LEGACY_VERSIONS + ("2024-11-05",):
            raise McpError(f"The server answered with MCP version {version or 'unknown'}, which Chaser doesn't speak")
        self.era, self.version = "legacy", version
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")[:2000]
        try:
            self.transport.notify({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                  headers=self._headers("notifications/initialized", {}))
        except HttpStatus as status:
            if status.status >= 500:
                raise

    # Using it ----------------------------------------------------------------------------------------------------

    def _request(self, method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self.connect()
            try:
                result = self._send(method, params, **kwargs)
            except HttpStatus as status:
                # A legacy HTTP session the server forgot: start a new one once, then try again.
                if status.status == 404 and self.era == "legacy" and isinstance(self.transport, HttpTransport) and self.transport.session_id:
                    self.era = ""
                    self.connect()
                    result = self._send(method, params, **kwargs)
                else:
                    raise
            if result.get("resultType") == "input_required":
                raise McpError("The server asked for more input mid-call (sampling, elicitation or roots), which Chaser doesn't answer")
            return result

    def list_tools(self, *, max_pages: int = 20) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor = None
        for _ in range(max_pages):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(tool for tool in result.get("tools") or [] if isinstance(tool, dict) and isinstance(tool.get("name"), str))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any], *, schema: dict[str, Any] | None = None,
                  timeout: float | None = None) -> dict[str, Any]:
        extra = mirrored_headers(schema or {}, arguments) if self.is_http else {}
        return self._request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout, headers=extra)

    def close(self) -> None:
        with self._lock:
            self.era = self.version = ""
            self.transport.close()


def result_text(result: dict[str, Any], limit: int = 200_000) -> str:
    """What a tool result says, as text: its text parts, else its structured content, with other parts named."""
    parts: list[str] = []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            parts.append(str(part.get("text") or ""))
        elif kind == "resource" and isinstance(part.get("resource"), dict) and "text" in part["resource"]:
            parts.append(str(part["resource"].get("text") or ""))
        elif kind == "resource_link":
            parts.append(f"[link: {str(part.get('uri') or '')[:300]}]")
        else:
            parts.append(f"[{kind or 'unknown'} content omitted]")
    text = "\n".join(p for p in parts if p)
    if not text.strip() and result.get("structuredContent") is not None:
        text = json.dumps(result["structuredContent"], ensure_ascii=False, indent=1)
    if len(text) > limit:
        text = text[:limit] + f"\n[cut at {limit} characters]"
    return text
