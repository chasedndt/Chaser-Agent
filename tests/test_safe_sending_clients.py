"""Every place a person answers from says who asked, where it goes and what nobody is sure of. Nothing real is sent, and no real settings are read."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest

from chaser_agent import agent_cli, channels, chaser_cli, chaser_home, panel_http
from chaser_agent.agent import AgentRuntime, Toolbox, service
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.chaser_chat import Chat
from test_agent_http import _request, served  # noqa: F401 - the loopback service in a temporary folder
from test_chaser_channels import PENDING, FakeService, bridge
from test_safe_sending import FINAL, LETTER, Post, build, lose_the_line, reply

NOTES = ["Goes to: dana@harbour.example", "Asked by Chase"]
WARNING = "This may already have gone."


def test_the_service_keeps_who_asked_and_takes_what_a_person_found(served, tmp_path: Path) -> None:  # noqa: F811
    server, token, runtime = served
    post = Post()
    post.then = lose_the_line
    letters, _ = build(tmp_path / "other", post, [])
    runtime.toolbox.register(letters.toolbox.get("send_letter"))
    runtime.add_workflow(letters.workflows["general"])
    runtime.reasoners["scripted"].replies[:] = [reply(LETTER), reply(FINAL)]
    status, body, _ = _request(server, "POST", "/v1/agent/sessions", token, {"message": "Write to Dana", "reasoner": "scripted", "asked_by": "Chase (HUD)"})
    session_id = json.loads(body)["id"]
    runtime.wait(session_id)
    here = f"/v1/agent/sessions/{session_id}"
    pending = json.loads(_request(server, "GET", here, token)[1])["pending"]
    assert status == 201 and "Asked by Chase" in " ".join(pending["notes"])
    _request(server, "POST", f"{here}/approvals", token, {"approval_id": pending["id"], "digest": pending["digest"], "decision": "approve", "decided_by": "Sam (HUD)"})
    runtime.wait(session_id)
    call = json.loads(_request(server, "GET", here, token)[1])["unsure_calls"][0]
    assert call["state"] == "unsure" and "args" not in call
    for wrong in ("yes", None, 1):  # Never guessed at: a wrong "it isn't there" is how something gets sent twice.
        assert _request(server, "POST", f"{here}/outcomes", token, {"call_id": call["call_id"], "arrived": wrong})[0] == 400
    assert _request(server, "POST", f"{here}/outcomes", body={"call_id": call["call_id"], "arrived": True})[0] == 401
    status, body, _ = _request(server, "POST", f"{here}/outcomes", token, {"call_id": call["call_id"], "arrived": True, "decided_by": "Chase (HUD)"})
    assert status == 200 and json.loads(body)["unsure_calls"][0]["state"] == "arrived" and len(post.sent) == 1
    assert _request(server, "POST", f"{here}/messages", token, {"message": "Thanks", "asked_by": "Sam (HUD)"})[0] == 202
    runtime.wait(session_id)
    assert [one["name"] for one in runtime.snapshot(session_id)["asked_by"]] == ["Chase (HUD)", "Sam (HUD)"]


@pytest.mark.parametrize(("saved", "on"), [({}, False), ({"separate_approver": True}, True), ({"separate_approver": "yes"}, False)])
def test_the_setting_is_off_until_it_is_turned_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: dict, on: bool) -> None:
    monkeypatch.setattr(service, "assert_private_runtime_path", lambda _path: None, raising=False)
    chaser_home.save(saved)
    runtime = service.build_runtime(tmp_path / "data")
    try:
        rules = runtime.status()["approvals"]
        assert rules["separate_approver"] is on and rules["identity"] == "names_only" and "can't" in rules["words"]
        said = [line for line in panel_http.permissions(runtime)["always_asks"] if "whoever asked" in line]
        assert bool(said) is on and all(rules["words"] in line for line in said)  # It's never listed without what a name is worth.
    finally:
        runtime.shutdown() if hasattr(runtime, "shutdown") else None


def test_the_terminal_setting_says_what_a_name_is_worth(capsys: pytest.CaptureFixture[str]) -> None:
    chaser_cli.run_approvals(argparse.Namespace(different_person=None))
    assert "The person who asks can also say yes." in capsys.readouterr().out
    chaser_cli.run_approvals(argparse.Namespace(different_person="on"))
    said = capsys.readouterr().out
    assert chaser_home.load()["separate_approver"] is True and "restart" in said and "doesn't stop anyone who types another name" in said
    chaser_cli.run_approvals(argparse.Namespace(different_person="off"))
    assert chaser_home.load()["separate_approver"] is False


def _chat(call) -> tuple[Chat, io.StringIO]:
    out = io.StringIO()
    return Chat({"reviewer": "Chase", "data_dir": ".", "port": 1}, lambda text, _tone: text, call=call, ask=lambda _q: "", out=out, sleep=lambda _s: None), out


def test_chat_shows_where_it_goes_the_warning_and_what_nobody_is_sure_of() -> None:
    chat, out = _chat(lambda *_a: (202, {}))
    chat.answer({**PENDING, "notes": NOTES, "warning": WARNING})
    chat.show({"seq": 1, "type": "tool_finished", "data": {"tool": "send_letter", "status": "unknown", "check": "Look at dana@harbour.example."}})
    chat.show({"seq": 2, "type": "approval_outdated", "data": {}})
    said = out.getvalue()
    assert all(words in said for words in (*NOTES, WARNING, "Not sure it went", "Look at dana@harbour.example.", "Stopped just before acting"))


def test_chat_says_who_asked_and_still_works_with_an_older_service() -> None:
    posts: list[dict] = []

    def call(method: str, path: str, body=None):
        if method == "POST":
            posts.append(dict(body))
            return (400, {"error": {"message": "Unsupported session fields"}}) if "asked_by" in body else (201, {"id": "as-1"})
        return 200, {"events": []} if "/events" in path else {"status": "finished", "pending": None}

    chat, _ = _chat(call)
    assert chat.send("Hello") == "finished"
    assert posts[0]["asked_by"] == "Chase (terminal)" and "asked_by" not in posts[1] and len(posts) == 2


def test_a_channel_says_who_asked_and_shows_where_it_goes() -> None:
    door, adapter, calls = bridge(FakeService(pending={**PENDING, "notes": NOTES, "warning": WARNING}))
    door.handle(channels.Inbound("42", "42", "Write to Dana"))
    started = next(body for method, route, body in calls.calls if method == "POST" and route == "/v1/agent/sessions")
    assert started["asked_by"] == "Chase (Telegram)"
    door.follow()
    said = "\n".join(text for _, text, _ in adapter.sent)
    assert all(words in said for words in (*NOTES, WARNING))


def test_a_task_started_from_a_command_carries_the_saved_name() -> None:
    assert agent_cli._asked_by() == {}
    chaser_home.save({"reviewer": "Chase"})
    assert agent_cli._asked_by() == {"asked_by": "Chase (terminal)"}


def test_the_console_card_and_receipt_carry_the_new_words() -> None:
    console = Path(service.__file__).parents[1] / "console"
    app, panel = (console / "app.js").read_text(encoding="utf-8"), (console / "panel.js").read_text(encoding="utf-8")
    assert "pending.notes" in app and "/outcomes" in app and "asked_by: myName()" in app and "case 'approval_outdated'" in app
    assert "unknown: 'Not sure it went'" in panel and "row.asked_by" in panel
