"""An OpenAI-compatible endpoint, so another application can use Chaser Agent as its model.

Many applications already speak the OpenAI chat API to whatever model they're given. This listener lets them use
Chaser Agent instead: each request runs one of Chaser Agent's workflows (the "model" is `chaser/<workflow>`), and the
answer comes back in the shape those applications expect. It is separate from Chaser Agent's own control API, and
narrower:

    GET  /health                 no key; says the listener is up and which workflows it offers
    GET  /v1/models              key; one model per workflow
    POST /v1/chat/completions    key; runs the workflow on the conversation and returns its final answer

Every tool is withheld from these runs. A caller gets text back, never actions, so no request can wait on an
approval nobody will see. It has its own key (a long random string the operator gives both sides), never Chaser
Agent's control token. Bind it to loopback, or to a private network the operator chose, such as a Docker network
with no published port.

    chaser-agent serve ... --harness 0.0.0.0:8766          # key from CHASER_HARNESS_KEY
"""

from __future__ import annotations

import hmac
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_BODY_BYTES = 256 * 1024
WAIT_SECONDS = 280
FINISHED = {"finished", "failed", "cancelled", "blocked", "interrupted", "awaiting_human", "awaiting_approval"}
MODEL_PREFIX = "chaser/"


def _transcript(messages: list[Any]) -> str:
    """The conversation as one message for the workflow: a single user message as it is, otherwise labelled turns."""
    rows = [m for m in messages if isinstance(m, dict) and isinstance(m.get("content"), str) and m["content"].strip()]
    if len(rows) == 1 and rows[0].get("role") == "user":
        return rows[0]["content"]
    labels = {"system": "Instructions", "user": "Request", "assistant": "Earlier answer"}
    return "\n\n".join(f"{labels.get(m.get('role'), 'Message')}:\n{m['content']}" for m in rows)


class HarnessServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], runtime: Any, key: str, *, max_running: int = 2) -> None:
        if len(key) < 32:
            raise ValueError("the harness key must be at least 32 characters")
        super().__init__(address, HarnessHandler)
        self.runtime = runtime
        self.key = key
        self.slots = threading.BoundedSemaphore(max_running)

    def workflows(self) -> list[str]:
        return sorted(self.runtime.workflows)


class HarnessHandler(BaseHTTPRequestHandler):
    server: HarnessServer
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:  # quiet: requests carry prompts
        pass

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, code: str, message: str) -> None:
        self._reply(status, {"error": {"code": code, "message": message, "type": code}})

    def _authorized(self) -> bool:
        provided = self.headers.get("Authorization", "")
        if hmac.compare_digest(provided.encode(), f"Bearer {self.server.key}".encode()):
            return True
        self._error(401, "unauthorized", "A valid harness key is required")
        return False

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/health":
            self._reply(200, {"status": "ok", "service": "chaser-agent-harness", "workflows": self.server.workflows()})
            return
        if path == "/v1/models":
            if self._authorized():
                self._reply(200, {"object": "list", "data": [{"id": MODEL_PREFIX + w, "object": "model", "owned_by": "chaser-agent"}
                                                             for w in self.server.workflows()]})
            return
        self._error(404, "not_found", "Route not found")

    def do_POST(self) -> None:  # noqa: N802
        if self.path.split("?")[0] != "/v1/chat/completions":
            self._error(404, "not_found", "Route not found")
            return
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_BODY_BYTES:
            self._error(413 if length > MAX_BODY_BYTES else 411, "invalid_body", f"Send one JSON body of at most {MAX_BODY_BYTES} bytes")
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "invalid_json", "The body is not JSON")
            return
        model = str(request.get("model") or "")
        workflow = model[len(MODEL_PREFIX):] if model.startswith(MODEL_PREFIX) else model
        if workflow not in self.server.runtime.workflows:
            self._error(404, "model_not_found", f"No workflow {workflow!r}. Models: {', '.join(MODEL_PREFIX + w for w in self.server.workflows())}")
            return
        text = _transcript(request.get("messages") or [])
        if not text:
            self._error(400, "empty_messages", "Send at least one message with text")
            return
        if not self.server.slots.acquire(timeout=30):
            self._error(429, "busy", "Chaser Agent is already answering its maximum number of requests")
            return
        started = time.monotonic()
        try:
            runtime = self.server.runtime
            snapshot = runtime.create_session(text, workflow_id=workflow, reasoner_id="auto", title=f"Harness: {workflow}",
                                              withhold_tools=frozenset(runtime.toolbox.ids()), set_by="harness",
                                              started_by={"kind": "program", "name": "An application that uses Chaser Agent as its model"})
            sid = snapshot["id"]
            while time.monotonic() - started < WAIT_SECONDS:
                runtime.wait(sid, timeout=2.0)
                snapshot = runtime.snapshot(sid)
                if snapshot.get("status") in FINISHED:
                    break
        finally:
            self.server.slots.release()
        answer = snapshot.get("final_answer") or ""
        if snapshot.get("status") != "finished" or not answer.strip():
            self._error(502, "no_answer", str(snapshot.get("error") or f"The workflow ended as {snapshot.get('status')} without an answer"))
            return
        self._reply(200, {
            "id": f"chatcmpl-{uuid.uuid4().hex}", "object": "chat.completion", "created": int(time.time()),
            "model": MODEL_PREFIX + workflow,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}],
            "usage": {"elapsed_ms": int((time.monotonic() - started) * 1000), "session": sid},
        })


def start(runtime: Any, address: str, key: str) -> HarnessServer:
    """Start the listener on a background thread at HOST:PORT and return it."""
    host, _, port = address.rpartition(":")
    server = HarnessServer((host or "127.0.0.1", int(port)), runtime, key)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True, name="chaser-harness").start()
    return server
