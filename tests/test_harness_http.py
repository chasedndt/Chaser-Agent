"""The OpenAI-compatible harness: key required, one model per workflow, tools withheld, answers in the OpenAI shape."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from chaser_agent import harness_http

KEY = "k" * 40


class FakeRuntime:
    def __init__(self, answer="Measured reading.", status="finished"):
        self.workflows = {"general": object(), "market-reading": object()}
        self.answer, self.status, self.calls = answer, status, []
        self.toolbox = type("TB", (), {"ids": lambda self: ("graph_search", "web_fetch")})()

    def create_session(self, text, **kw):
        self.calls.append((text, kw))
        return {"id": "s1", "status": "running"}

    def wait(self, sid, timeout=2.0):
        pass

    def snapshot(self, sid):
        return {"id": sid, "status": self.status, "final_answer": self.answer if self.status == "finished" else None, "error": "route failed"}


@pytest.fixture
def server():
    runtime = FakeRuntime()
    srv = harness_http.start(runtime, "127.0.0.1:0", KEY)
    yield srv, runtime, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def call(url, path, body=None, key=KEY):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_health_needs_no_key_and_lists_workflows(server):
    _, _, url = server
    status, body = call(url, "/health", key=None)
    assert status == 200 and body["workflows"] == ["general", "market-reading"]


def test_models_and_completions_need_the_key(server):
    _, _, url = server
    assert call(url, "/v1/models", key="wrong")[0] == 401
    assert call(url, "/v1/chat/completions", {"model": "chaser/general", "messages": [{"role": "user", "content": "hi"}]}, key="wrong")[0] == 401


def test_models_are_the_workflows(server):
    _, _, url = server
    status, body = call(url, "/v1/models")
    assert status == 200 and [m["id"] for m in body["data"]] == ["chaser/general", "chaser/market-reading"]


def test_a_completion_runs_the_workflow_with_every_tool_withheld(server):
    _, runtime, url = server
    status, body = call(url, "/v1/chat/completions", {"model": "chaser/market-reading", "messages": [{"role": "user", "content": "Read BTC."}]})
    assert status == 200 and body["choices"][0]["message"]["content"] == "Measured reading."
    text, kw = runtime.calls[0]
    assert text == "Read BTC." and kw["workflow_id"] == "market-reading" and kw["withhold_tools"] == frozenset({"graph_search", "web_fetch"})


def test_an_unknown_model_and_a_failed_run_are_errors_not_answers(server):
    srv, runtime, url = server
    assert call(url, "/v1/chat/completions", {"model": "chaser/nope", "messages": [{"role": "user", "content": "x"}]})[0] == 404
    runtime.status = "failed"
    status, body = call(url, "/v1/chat/completions", {"model": "chaser/general", "messages": [{"role": "user", "content": "x"}]})
    assert status == 502 and "route failed" in body["error"]["message"]


def test_a_short_key_is_refused():
    with pytest.raises(ValueError):
        harness_http.HarnessServer(("127.0.0.1", 0), FakeRuntime(), "short")
