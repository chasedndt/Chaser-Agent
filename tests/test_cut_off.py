"""The service is ended in the middle of a step. Nothing runs again by itself, and nobody is left thinking a cut-off action didn't happen.

A tool here copies the whole data folder while it runs. That copy is what a hard kill at that moment leaves on disk."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from chaser_agent import agent_cli
from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent.reasoners import ScriptedReasoner

SAVE = {"type": "tool", "tool": "save_note", "args": {"text": "Harbour opens at nine."}}
READ = {"type": "tool", "tool": "read_file", "args": {"path": "harbour.md"}}
LOOK = {"type": "tool", "tool": "look_up", "args": {"query": "harbour"}}
FINAL = {"type": "final", "answer": "Done."}


def reply(*actions: dict) -> str:
    return json.dumps({"thought": "next", "actions": list(actions)})


def build(home: Path, replies: list[str], *, killed_during: str = "", copy_to: Path | None = None) -> tuple[AgentRuntime, ScriptedReasoner, list[str]]:
    ran: list[str] = []

    def handler(name: str):
        def run(_args: dict, _context: object) -> str:
            ran.append(name)
            if name == killed_during and copy_to is not None:
                shutil.copytree(home, copy_to)
            return f"{name} result"
        return run

    toolbox = Toolbox()
    for name, argument, side_effect, asks in (("save_note", "text", "local_write", True), ("read_file", "path", "read_only", False), ("look_up", "query", "read_only", False)):
        toolbox.register(AgentTool(name, name, {"properties": {argument: {"type": "string"}}, "required": [argument]}, side_effect, handler(name), requires_approval=asks))
    model = ScriptedReasoner(replies)
    runtime = AgentRuntime(home, toolbox=toolbox, reasoners=[model])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"save_note", "read_file", "look_up"}), max_steps=8))
    return runtime, model, ran


def cut_off(tmp_path: Path, first: list[str], during: str, then: list[str]) -> tuple[AgentRuntime, ScriptedReasoner, list[str], str]:
    """A task whose service was ended while `during` ran, opened again by a new service."""
    runtime, _, _ = build(tmp_path / "first", first, killed_during=during, copy_to=tmp_path / "after-the-kill")
    session = runtime.create_session("Save the harbour hours")
    runtime.wait(session["id"])
    pending = runtime.snapshot(session["id"])["pending"]
    if pending:
        runtime.decide(session["id"], pending["id"], pending["digest"], "approve")
        runtime.wait(session["id"])
    return *build(tmp_path / "after-the-kill", then), session["id"]


def carry_on(runtime: AgentRuntime, session_id: str) -> dict:
    runtime.send_message(session_id, "Carry on")
    runtime.wait(session_id)
    return runtime.snapshot(session_id)


def test_an_approved_action_cut_off_midway_is_not_repeated_unawares(tmp_path: Path) -> None:
    runtime, model, ran, session_id = cut_off(tmp_path, [reply(SAVE), reply(FINAL)], "save_note", [reply(SAVE), reply(FINAL)])
    session = runtime.snapshot(session_id)
    assert session["status"] == "interrupted" and session["pending"] is None and ran == []  # The earlier yes was used up. It never runs anything again.
    assert session["error"] == "The service stopped during this step. This may already have been done, so check before asking for it again: save_note."
    session = carry_on(runtime, session_id)
    assert "save_note (c0001-1): It may already have been done. Check before asking for it again" in model.requests[0]["transcript"]
    assert session["status"] == "awaiting_approval" and ran == [] and "may already have been done" in session["pending"]["warning"]
    asked = [row["data"] for row in runtime.events(session_id) if row["type"] == "approval_requested"]
    assert "warning" not in asked[0] and asked[1]["warning"] == session["pending"]["warning"]


def test_an_ordinary_approval_carries_no_warning(tmp_path: Path) -> None:
    runtime, _, _ = build(tmp_path, [reply(SAVE)])
    session = runtime.create_session("Save the harbour hours")
    runtime.wait(session["id"])
    assert "warning" not in runtime.snapshot(session["id"])["pending"]


def test_a_cut_off_read_may_simply_be_asked_for_again(tmp_path: Path) -> None:
    runtime, model, _, session_id = cut_off(tmp_path, [reply(LOOK, READ, SAVE)], "read_file", [reply(FINAL)])
    assert runtime.snapshot(session_id)["error"] == "The service stopped during this step."
    assert carry_on(runtime, session_id)["final_answer"] == "Done."
    told = model.requests[0]["transcript"]
    assert "look_up result" in told and "look_up (c0001-1)" not in told  # Finished before the end, so its result is still there.
    assert "read_file (c0001-2): It only reads, so ask for it again if you still need it." in told
    assert "Any other call in your last reply with no result here never started." in told and "save_note (" not in told


def test_what_was_running_is_on_the_receipts_and_in_the_live_view(tmp_path: Path) -> None:
    runtime, _, _, session_id = cut_off(tmp_path, [reply(SAVE)], "save_note", [])
    row = next(row for row in runtime.events(session_id) if row["type"] == "interrupted")
    assert row["data"]["unfinished"] == [{"call_id": "c0001-1", "tool": "save_note", "side_effect": "local_write", "status": None}]
    assert runtime.verify_receipts()["damaged"] == []
    assert agent_cli._describe(row) == f"[interrupted] {runtime.snapshot(session_id)['error']}" and "save_note" in agent_cli._describe(row)
    shown = next(row for row in runtime.activity_now(cut_short=True) if row["session"] == session_id)
    assert (shown["state"], shown["reason"], shown["tool"]) == ("failed", "service_restarted", "save_note")


@pytest.mark.parametrize("finished_first", [False, True])
def test_a_task_cut_off_while_thinking_is_told_nothing_was_running(tmp_path: Path, finished_first: bool) -> None:
    home = tmp_path / "first"

    class Slow(ScriptedReasoner):
        def complete(self, *args: object, **kwargs: object):
            if len(self.requests) == (1 if finished_first else 0):
                shutil.copytree(home, tmp_path / "after-the-kill")
            return super().complete(*args, **kwargs)

    runtime, _, _ = build(home, [])
    runtime.reasoners["scripted"] = Slow([reply(READ), reply(FINAL)])
    session_id = runtime.create_session("Read the harbour file")["id"]
    runtime.wait(session_id)
    later, model, _ = build(tmp_path / "after-the-kill", [reply(FINAL)])
    assert later.snapshot(session_id)["status"] == "interrupted"
    assert carry_on(later, session_id)["status"] == "finished"
    assert "service stopped" not in model.requests[0]["transcript"] and ("read_file result" in model.requests[0]["transcript"]) is finished_first
