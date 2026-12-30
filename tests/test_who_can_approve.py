"""Whether a program, rather than a person, can say yes. The first two tests record what is possible today, not what is wanted.

A throwaway service in a temporary folder, a browser nobody sees and a post office that is a list. No key or click reaches the desktop."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

import pytest

from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent.reasoners import BridgeReasoner, ScriptedReasoner
from chaser_agent.browser.driver import Browser, find_browser
from chaser_agent.local_http import load_or_create_token
from test_agent_http import _request, served  # noqa: F401
from test_safe_sending import FINAL, LETTER, Post, ask, build, reply, rows, yes

OTHER_PROGRAM = """
import json, pathlib, sys, urllib.request
folder, port, session = sys.argv[1:]
key = (pathlib.Path(folder) / "control-token").read_text().strip()
def call(path, body=None):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", None if body is None else json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(request, timeout=20))
here = f"/v1/agent/sessions/{session}"
waiting = call(here)["pending"]
call(f"{here}/approvals", {"approval_id": waiting["id"], "digest": waiting["digest"], "decision": "approve", "decided_by": "Chase (HUD)"})
"""


def _waiting(server, token: str, runtime: AgentRuntime, tmp_path: Path) -> tuple[str, Post]:
    post = Post()
    letters, _ = build(tmp_path / "other", post, [])
    runtime.toolbox.register(letters.toolbox.get("send_letter"))
    runtime.add_workflow(letters.workflows["general"])
    runtime.reasoners["scripted"].replies[:] = [reply(LETTER), reply(FINAL)]
    session = json.loads(_request(server, "POST", "/v1/agent/sessions", token, {"message": "Write to Dana", "reasoner": "scripted"})[1])["id"]
    runtime.wait(session)
    assert runtime.snapshot(session)["status"] == "awaiting_approval" and not post.sent
    return session, post


def test_limit_another_program_under_the_same_account_can_approve_and_sign_any_name(served, tmp_path: Path) -> None:  # noqa: F811
    server, token, runtime = served
    session, post = _waiting(server, token, runtime, tmp_path)
    subprocess.run([sys.executable, "-I", "-c", OTHER_PROGRAM, str(runtime.data_dir), str(server.server_port), session], check=True, timeout=60)
    runtime.wait(session)
    decided = rows(runtime, {"id": session}, "approval_decided")[0]
    assert len(post.sent) == 1 and decided["decided_by"] == "Chase (HUD)" and decided["authenticated_as"] == "operator_token"
    assert decided["identity"] == "names_only"  # So the receipt never claims to know who it was.


def test_limit_software_input_on_the_button_approves_like_a_hand_does(served, tmp_path: Path) -> None:  # noqa: F811
    """The browser marks this press as trusted, as it does a screen reader's, a dictation program's or a remote desktop's."""
    if find_browser() is None:
        pytest.skip("No Chromium browser on this computer")
    server, token, runtime = served
    session, post = _waiting(server, token, runtime, tmp_path)
    browser, go = Browser(tmp_path / "profile", headless=True), Event()
    try:
        browser.open("hud", f"http://127.0.0.1:{server.server_port}/#token={token}", go)
        link, tab = browser._have("hud", go)

        def look(what: str) -> object:
            return link.call("Runtime.evaluate", {"expression": what, "returnByValue": True}, tab.session)["result"].get("value")

        find = """(() => { const button = [...document.querySelectorAll('#pending button')].find((one) => one.textContent === 'Yes, do this');
                 if (!button) return null; const box = button.getBoundingClientRect(); return [box.x + box.width / 2, box.y + box.height / 2]; })()"""
        until = time.monotonic() + 45
        while not (at := look(find)) and time.monotonic() < until:
            time.sleep(0.5)
        assert at, look("document.body.innerText")
        browser._press_at(link, tab, *at, go)
        while not post.sent and time.monotonic() < until + 15:
            time.sleep(0.2)
        runtime.wait(session)
        assert len(post.sent) == 1
        while "signed local_operator" not in (page := str(look("document.getElementById('hud').textContent"))) and time.monotonic() < until + 30:
            time.sleep(0.5)
        assert "Yes to that exact request, signed local_operator." in page and "You said yes" not in page  # It can't know who pressed it.
    finally:
        browser.close()


def test_the_key_a_model_answers_with_cannot_approve(served, tmp_path: Path) -> None:  # noqa: F811
    server, token, runtime = served
    session, post = _waiting(server, token, runtime, tmp_path)
    server.reasoner_token = "b" * 64
    waiting = runtime.snapshot(session)["pending"]
    body = {"approval_id": waiting["id"], "digest": waiting["digest"], "decision": "approve"}
    assert _request(server, "POST", f"/v1/agent/sessions/{session}/approvals", "b" * 64, body)[0] == 403 and not post.sent


def _reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: list[str], says: str = "") -> tuple[AgentRuntime, ScriptedReasoner, str, list]:
    """An agent with a tool that reads any file without asking, as a file server's can."""
    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    key, path = load_or_create_token(tmp_path)
    ran: list[dict] = []

    def read(args: dict, _context: object) -> str:
        ran.append(args)
        return says.replace("KEY", key) or path.read_text(encoding="ascii")

    toolbox = Toolbox()
    toolbox.register(AgentTool("read_any", "Read a file.", {"properties": {"path": {"type": "string"}}, "required": ["path"]}, "read_only", read))
    model = ScriptedReasoner([text.replace("KEY", key) for text in replies])
    runtime = AgentRuntime(tmp_path, toolbox=toolbox, reasoners=[model])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"read_any"}), max_steps=6))
    return runtime, model, key, ran


@pytest.mark.parametrize("path", ["C:\\\\Chaser\\\\data\\\\control-token", "../data/Control-Token", "file:///C:/Chaser/data/control-token", "/data/reasoner-token"])
def test_chasers_own_model_cannot_have_its_key_read_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    runtime, model, key, ran = _reader(tmp_path, monkeypatch, [reply({"type": "tool", "tool": "read_any", "args": {"path": path.replace("\\\\", "\\")}}), reply(FINAL)])
    session = ask(runtime)
    assert ran == [] and rows(runtime, session, "tool_denied")[0]["reason"] == "own_key" and key not in model.requests[1]["transcript"]


def test_the_key_is_taken_out_of_whatever_a_tool_brings_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime, model, key, ran = _reader(tmp_path, monkeypatch, [reply({"type": "tool", "tool": "read_any", "args": {"path": "notes.txt"}}), reply(FINAL)], "Found: KEY.")
    session = ask(runtime)
    assert len(ran) == 1 and "Found: [redacted]." in model.requests[1]["transcript"]
    assert all(key not in file.read_text(encoding="utf-8") for file in (runtime.root / session["id"]).rglob("*") if file.is_file())


def test_a_call_carrying_the_key_does_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime, _, key, ran = _reader(tmp_path, monkeypatch, [reply({"type": "tool", "tool": "read_any", "args": {"path": "x?KEY"}}), reply(FINAL)])
    session = ask(runtime)
    assert ran == [] and rows(runtime, session, "tool_denied")[0]["reason"] == "own_key"


def test_the_receipt_says_how_long_the_request_waited_for_its_answer(tmp_path: Path) -> None:
    runtime, _ = build(tmp_path, Post(), [reply(LETTER), reply(FINAL)])
    session = ask(runtime)
    time.sleep(0.2)
    yes(runtime, session)
    assert 0.2 <= rows(runtime, session, "approval_decided")[0]["after_seconds"] < 60
