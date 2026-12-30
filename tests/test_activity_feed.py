"""What a watcher is told about a task: enough to show it, never anything private, and never able to disturb it."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent.activity import ActivityFeed, shown_target
from chaser_agent.agent.reasoners import ReasonerUnavailable, ScriptedReasoner

SECRET = "the-lighthouse-codeword"
FIELDS = {
    "session", "seq", "at", "event", "state", "title", "started_by", "task", "for_client", "workflow", "turn", "step", "of", "tool", "side_effect",
    "label", "ask_label", "on", "waiting_for", "until", "outcome", "reason", "retry_in", "route", "model", "decided_by", "decision", "receipt",
}


def reply(*actions: dict, thought: str = f"thinking about {SECRET}") -> str:
    return json.dumps({"thought": thought, "actions": list(actions)})


def tool(tool_id: str, **args: object) -> dict:
    return {"type": "tool", "tool": tool_id, "args": args}


FINAL = {"type": "final", "answer": f"The answer is {SECRET}."}
ASK = {"type": "ask_human", "question": f"Is it {SECRET}?", "kind": "preference"}


def build(data_dir: Path, replies: list, *, work_for: str | None = None) -> tuple[AgentRuntime, list[dict]]:
    toolbox = Toolbox()
    text = {"type": "string"}
    toolbox.register(AgentTool("read_file", "Read a file.", {"properties": {"path": text, "note": text}, "required": ["path"]}, "read_only",
                               lambda _a, _c: {"text": SECRET}, label="Read a file", shows=("file", "path")))
    toolbox.register(AgentTool("look_up", "Look something up.", {"properties": {"query": text}, "required": ["query"]}, "read_only", lambda _a, _c: SECRET))
    toolbox.register(AgentTool("save_note", "Save a note.", {"properties": {"text": text}, "required": ["text"]}, "local_write",
                               lambda _a, _c: "saved", requires_approval=True, ask_label="Save this note"))
    runtime = AgentRuntime(data_dir, toolbox=toolbox, reasoners=[ScriptedReasoner(replies)])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"read_file", "look_up", "save_note"}), max_steps=8, work_for=work_for))
    heard: list[dict] = []
    runtime.watch(heard.append, "test")
    return runtime, heard


def run(runtime: AgentRuntime, message: str = "Sort out the harbour notes", **given: object) -> dict:
    session = runtime.create_session(message, **given)
    runtime.wait(session["id"])
    assert runtime.activity.settle()
    return runtime.snapshot(session["id"])


def test_a_task_is_told_from_start_to_finish_in_order(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(tool("read_file", path="docs/harbour.md", note=SECRET)), reply(FINAL)])
    session = run(runtime)
    assert [(row["event"], row["state"], row["step"]) for row in heard] == [
        ("session_created", "queued", 0), ("reasoner_request", "thinking", 1), ("reasoner_reply", "thinking", 1), ("tool_started", "working", 1),
        ("tool_finished", "thinking", 1), ("reasoner_request", "thinking", 2), ("reasoner_reply", "thinking", 2), ("turn_finished", "finished", 2),
    ]
    assert {row["session"] for row in heard} == {session["id"]} and {row["task"] for row in heard} == {"Sort out the harbour notes"}
    assert [row["seq"] for row in heard] == sorted(row["seq"] for row in heard) and all(row["of"] == 8 for row in heard)
    started, finished = (next(row for row in heard if row["event"] == name) for name in ("tool_started", "tool_finished"))
    assert started["on"] == finished["on"] == {"kind": "file", "name": "docs/harbour.md"}
    assert started["label"] == "Read a file" and finished["outcome"] == "ok" and heard[1]["waiting_for"] == "model"


def test_nothing_private_is_ever_passed_on(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(tool("read_file", path="a.md", note=SECRET), tool("look_up", query=SECRET)), reply(ASK)])
    run(runtime)
    assert heard and SECRET not in json.dumps(heard) and all(set(row) == FIELDS for row in heard)
    assert next(row for row in heard if row["tool"] == "look_up")["on"] is None  # It never said its query may be shown.


def test_a_short_request_never_runs_on_into_attached_context(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(FINAL), reply(FINAL)])
    session = run(runtime, f"Sort the notes\n\n---\nContext: {SECRET}")
    runtime.send_message(session["id"], f"Now draft it\n\n---\nContext: {SECRET}")
    runtime.wait(session["id"])
    assert runtime.activity.settle()
    assert {row["task"] for row in heard} == {"Sort the notes", "Now draft it"} and SECRET not in json.dumps(heard)
    assert {row["title"] for row in heard} == {"Sort the notes"}  # Its name stays the same however many messages follow.


def test_client_work_shows_only_its_workflow(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(tool("read_file", path="clients/harbour.md")), reply(FINAL)], work_for="client")
    run(runtime, "Review the Harbour Ltd contract", started_by={"kind": "task", "name": "Harbour Ltd contract", "id": "harbour-7"})
    assert {row["task"] for row in heard} == {row["title"] for row in heard} == {"General"} and all(row["on"] is None and row["for_client"] for row in heard)
    assert "arbour" not in json.dumps(heard) and all(row["started_by"] == {"kind": "task"} for row in heard)


@pytest.mark.parametrize(("given", "told"), [
    ({}, None),
    ({"job": {"interactive": True}}, {"kind": "person"}),
    ({"schedule": {"id": "sch-0a1b2c3d", "name": "Morning round"}}, {"kind": "schedule", "name": "Morning round", "id": "sch-0a1b2c3d"}),
    ({"job": {"interactive": True}, "started_by": {"kind": "agent", "name": " Another\nagent ", "id": "other-0123"}},
     {"kind": "agent", "name": "Another agent", "id": "other-0123"}),
])
def test_a_task_says_what_started_it_to_watchers_and_never_to_the_model(tmp_path: Path, given: dict, told: dict | None) -> None:
    runtime, heard = build(tmp_path, [reply(FINAL)])
    session = run(runtime, **given)
    assert heard and all(row["started_by"] == told for row in heard)
    assert session["started_by"] == told == runtime.list_sessions()[0]["started_by"]
    asked = json.dumps(runtime.reasoners["scripted"].requests)
    assert asked != "[]" and "Another" not in asked and "other-0123" not in asked


def test_saying_a_person_started_it_opens_nothing(tmp_path: Path) -> None:
    runtime, _ = build(tmp_path, [reply(tool("save_note", text="x"))])
    session = run(runtime, started_by={"kind": "person", "name": "The owner"})
    assert session["status"] == "awaiting_approval" and session["job"]["interactive"] is False


@pytest.mark.parametrize("given", [{"kind": "boss"}, {"name": "No kind"}, {"kind": "task", "id": "has a space"}, {"kind": "task", "approve": True}, {"kind": "task", "name": 3}, "person"])
def test_a_label_that_is_not_one_starts_nothing(tmp_path: Path, given: object) -> None:
    runtime, heard = build(tmp_path, [reply(FINAL)])
    with pytest.raises(ValueError, match="started_by"):
        runtime.create_session("Sort out the harbour notes", started_by=given)
    assert runtime.list_sessions() == [] and not heard


@pytest.mark.parametrize(("action", "waiting_for"), [(ASK, "answer"), (tool("save_note", text=SECRET), "approval")])
def test_a_task_waiting_for_a_person_says_so(tmp_path: Path, action: dict, waiting_for: str) -> None:
    runtime, heard = build(tmp_path, [reply(action)])
    session = run(runtime)
    assert heard[-1]["state"] == "waiting" and heard[-1]["waiting_for"] == waiting_for
    now = runtime.activity_now()
    assert [(row["session"], row["waiting_for"]) for row in now] == [(session["id"], waiting_for)] and SECRET not in json.dumps(now)


def test_a_decision_is_told_with_who_made_it(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(tool("save_note", text="x")), reply(FINAL)])
    pending = run(runtime)["pending"]
    session_id = heard[-1]["session"]
    runtime.decide(session_id, pending["id"], pending["digest"], "approve", "owner")
    runtime.wait(session_id)
    assert runtime.activity.settle()
    row = next(row for row in heard if row["event"] == "approval_decided")
    assert (row["decision"], row["decided_by"], row["outcome"]) == ("approve", "owner", "ok") and row["receipt"]
    assert runtime.activity_now() == []


def test_a_failed_task_gives_a_code_and_never_the_error_text(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [ReasonerUnavailable("not_authorised", f"refused while reading {SECRET}")])
    assert run(runtime)["status"] == "failed"
    assert heard[-1]["state"] == "failed" and heard[-1]["outcome"] == "failed" and SECRET not in json.dumps(heard)


def test_a_task_cut_short_by_a_restart_is_told_to_the_next_watcher(tmp_path: Path) -> None:
    runtime, _ = build(tmp_path, [reply(ASK)])
    session_id = run(runtime)["id"]
    path = tmp_path / "agent" / "sessions" / session_id / "session.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "status": "reasoning", "pending": None}), encoding="utf-8")
    later, heard = build(tmp_path, [])
    assert later.activity.settle() and later.snapshot(session_id)["status"] == "interrupted"
    assert [(row["session"], row["event"], row["state"], row["reason"]) for row in heard] == [(session_id, "interrupted", "failed", "service_restarted")]


def test_a_broken_or_stuck_watcher_never_touches_the_task(tmp_path: Path) -> None:
    runtime, heard = build(tmp_path, [reply(tool("look_up", query="q")), reply(FINAL)])
    release, let_go = threading.Event(), []

    def broken(_activity: dict) -> None:
        raise OSError("disk full")

    runtime.watch(broken, "broken")
    runtime.watch(lambda _activity: let_go.append(release.wait(300)), "stuck")
    session = runtime.create_session("Carry on regardless")
    runtime.wait(session["id"])
    assert runtime.snapshot(session["id"])["status"] == "finished" and not let_go  # It finished while the watcher was still stuck.
    release.set()
    assert runtime.activity.settle()
    status = {row["listener"]: row for row in runtime.activity.status()}
    assert status["broken"]["failed"] == status["test"]["delivered"] == len(heard) and status["broken"]["last_error"] == "OSError"


def test_a_full_queue_drops_and_counts_instead_of_waiting() -> None:
    feed, release = ActivityFeed(limit=2), threading.Event()
    feed.listen(lambda _activity: release.wait(30))
    for number in range(20):
        feed.tell({"seq": number})
    assert feed.status()[0]["dropped"] >= 17
    release.set()
    assert feed.settle()


def test_a_page_never_carries_its_query_or_a_password() -> None:
    assert shown_target(("page", "url"), {"url": "https://me:pw@docs.example.com/guide/a/?token=abc#part"}) == {"kind": "page", "name": "docs.example.com/guide/a"}
    assert shown_target(("site", "url"), {"url": "https://mail.example.com/inbox/42"}) == {"kind": "page", "name": "mail.example.com"}
    assert shown_target(("page", "url"), {"url": "not a page"}) is None and shown_target(None, {"url": "x"}) is None


@pytest.mark.parametrize("shows", [("file", "missing"), ("everything", "path"), ("file",)])
def test_a_tool_can_only_show_an_argument_it_has(shows: tuple) -> None:
    with pytest.raises(ValueError, match="shows must name"):
        Toolbox().register(AgentTool("t", "d", {"properties": {"path": {"type": "string"}}}, "read_only", lambda _a, _c: "", shows=shows))
