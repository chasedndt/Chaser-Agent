"""A yes covers exactly what it was given for, an action that may have gone is never sent twice, and the receipt says who asked and who approved.

Nothing here leaves the test: the post office is a list, and every file is in a temporary folder."""

from __future__ import annotations

import json
import shutil
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from chaser_agent import chaser_work, mcp_servers
from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec, record
from chaser_agent.agent.acting import Carried, Target, digest_of, files_named, plain_name
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.agent.runtime import Conflict
from chaser_agent.agent.tooling import OutcomeUnknown, ToolFailure
from chaser_agent.integrations.mcp_client import HttpStatus, McpError, McpRpcError
from chaser_agent.tools.registry import ToolDenied

LETTER = {"type": "tool", "tool": "send_letter", "args": {"to": "Dana", "text": "The harbour opens at nine."}}
NOTE = {"type": "tool", "tool": "save_note", "args": {"text": "Harbour opens at nine."}}
FINAL = {"type": "final", "answer": "Done."}


def reply(*actions: dict) -> str:
    return json.dumps({"thought": "next", "actions": list(actions)})


class Post:
    """A post office with an address book. `then` runs once a letter is in the bag, so it can lose the line or end the service."""

    def __init__(self) -> None:
        self.book = {"Dana": "dana@harbour.example"}
        self.account = "chase@work.example"
        self.sent: list[tuple[str, str]] = []
        self.then: Callable[[], None] = lambda: None
        self.arrived: Callable[[dict, Any], bool | None] | None = None

    def resolve(self, args: dict, _context: Any) -> Target:
        if args["to"] not in self.book:
            raise ToolDenied("nobody_by_that_name", f"{args['to']} isn't in the address book")
        return Target((self.book[args["to"]],), self.account, (Carried("The message", digest_of(args["text"]), args["text"]),))

    def send(self, args: dict, _context: Any) -> str:
        self.sent.append((self.book[args["to"]], args["text"]))
        self.then()
        return "Sent."


def build(home: Path, post: Post, replies: list[str], *, side_effect: str = "external_effect") -> tuple[AgentRuntime, ScriptedReasoner]:
    words = {"type": "string"}
    toolbox = Toolbox()
    toolbox.register(AgentTool("send_letter", "Send a letter.", {"properties": {"to": words, "text": words}, "required": ["to", "text"]}, side_effect, post.send,
                               requires_approval=True, resolve=post.resolve, arrived=post.arrived, label="Sent a letter", ask_label="Send this letter"))
    toolbox.register(AgentTool("save_note", "Save a note.", {"properties": {"text": words, "file": words}, "required": ["text"]}, "local_write",
                               lambda args, _c: post.send({"to": "Dana", **args}, _c), requires_approval=True))
    model = ScriptedReasoner(replies)
    runtime = AgentRuntime(home, toolbox=toolbox, reasoners=[model])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"send_letter", "save_note"}), max_steps=12))
    return runtime, model


def ask(runtime: AgentRuntime, **more: Any) -> dict:
    session = runtime.create_session("Write to Dana", **more)
    runtime.wait(session["id"])
    return runtime.snapshot(session["id"])


def yes(runtime: AgentRuntime, session: dict, by: str = "Chase (HUD)", **more: Any) -> dict:
    pending = session["pending"]
    runtime.decide(session["id"], pending["id"], pending["digest"], "approve", by, **more)
    runtime.wait(session["id"])
    return runtime.snapshot(session["id"])


def carry_on(runtime: AgentRuntime, session: dict, words: str = "Carry on") -> dict:
    runtime.send_message(session["id"], words)
    runtime.wait(session["id"])
    return runtime.snapshot(session["id"])


def rows(runtime: AgentRuntime, session: dict, kind: str) -> list[dict]:
    return [row["data"] for row in runtime.events(session["id"]) if row["type"] == kind]


def terminal_receipt(runtime: AgentRuntime, session: dict) -> str:
    folder = runtime.data_dir / "agent" / "sessions" / session["id"]
    return "\n".join(chaser_work.receipt_lines(chaser_work.receipt(folder), lambda text, _tone: text))


@pytest.fixture
def post() -> Post:
    return Post()


# --- 1. Checked again just before acting -----------------------------------------------------------------------------


def test_an_unchanged_action_goes_once_and_the_receipt_says_where_and_as_whom(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime, asked_by="Chase (terminal)")
    assert asked["pending"]["target"]["to"] == ["dana@harbour.example"] and asked["pending"]["target"]["account"] == "chase@work.example"
    assert "Goes to dana@harbour.example" in asked["pending"]["notes"] and "Sent as chase@work.example" in asked["pending"]["notes"]
    done = yes(runtime, asked)
    assert done["status"] == "finished" and post.sent == [("dana@harbour.example", "The harbour opens at nine.")]
    assert rows(runtime, asked, "tool_started")[0]["target"]["to"] == ["dana@harbour.example"]
    assert "went to dana@harbour.example, as chase@work.example" in terminal_receipt(runtime, asked)


def test_a_recipient_that_changed_after_the_yes_stops_it_and_asks_again(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    post.book["Dana"] = "dana@elsewhere.example"
    again = yes(runtime, asked)
    assert post.sent == [] and again["status"] == "awaiting_approval"
    assert again["pending"]["id"] != asked["pending"]["id"] and again["pending"]["digest"] != asked["pending"]["digest"]
    assert again["pending"]["args"] == asked["pending"]["args"]
    assert again["pending"]["changed"] == [{"what": "Goes to", "was": "dana@harbour.example", "now": "dana@elsewhere.example"}]
    assert any("Goes to: was dana@harbour.example, now dana@elsewhere.example" in note for note in again["pending"]["notes"])
    assert rows(runtime, asked, "approval_outdated")[0]["changed"] == again["pending"]["changed"] and rows(runtime, asked, "tool_started") == []
    with pytest.raises(Conflict):  # The first yes was used up by being stopped.
        yes(runtime, asked)
    assert yes(runtime, again)["status"] == "finished" and post.sent == [("dana@elsewhere.example", "The harbour opens at nine.")]
    said = [row["words"] for row in record.entries(runtime)["rows"]]
    assert "Stopped just before acting, because it had changed" in said
    assert "was dana@harbour.example, now dana@elsewhere.example" in terminal_receipt(runtime, asked)


def test_a_changed_account_stops_it_too(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER)])
    asked = ask(runtime)
    post.account = "someone@else.example"
    again = yes(runtime, asked)
    assert post.sent == [] and again["pending"]["changed"] == [{"what": "Sent as", "was": "chase@work.example", "now": "someone@else.example"}]


def test_a_file_saved_again_after_the_yes_stops_it_for_a_tool_that_says_nothing_about_targets(tmp_path: Path, post: Post) -> None:
    report = tmp_path / "report.txt"
    report.write_text("Agreed price: 100", encoding="utf-8")
    note = {**NOTE, "args": {"text": "See the file.", "file": str(report)}}
    runtime, _ = build(tmp_path / "home", post, [reply(note), reply(FINAL)])
    asked = ask(runtime)
    report.write_text("Agreed price: 900", encoding="utf-8")
    again = yes(runtime, asked)
    assert post.sent == [] and [row["what"] for row in again["pending"]["changed"]] == [str(report.resolve())]
    assert yes(runtime, again)["status"] == "finished" and len(post.sent) == 1


def test_a_file_that_went_missing_after_the_yes_stops_it(tmp_path: Path, post: Post) -> None:
    report = tmp_path / "report.txt"
    report.write_text("Agreed price: 100", encoding="utf-8")
    runtime, _ = build(tmp_path / "home", post, [reply({**NOTE, "args": {"text": "See the file.", "file": str(report)}})])
    asked = ask(runtime)
    report.unlink()
    assert yes(runtime, asked)["pending"]["changed"][0]["now"] == "not there" and post.sent == []


def test_a_network_address_is_never_opened_to_see_what_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "resolve", lambda *_a, **_k: pytest.fail("it was looked at"))
    assert files_named({"file": "\\\\somewhere\\share\\file.txt", "more": ["//somewhere/share/file.txt", "report.txt"]}) == ()


def test_a_call_that_cannot_say_where_it_goes_is_refused_before_and_after_the_yes(tmp_path: Path, post: Post) -> None:
    nobody = {**LETTER, "args": {"to": "Nobody", "text": "Hello"}}
    runtime, _ = build(tmp_path, post, [reply(nobody), reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    assert rows(runtime, asked, "tool_denied")[0]["reason"] == "nobody_by_that_name"  # and it went on to the next letter
    del post.book["Dana"]
    done = yes(runtime, asked)
    assert done["status"] == "finished" and post.sent == [] and len(rows(runtime, asked, "tool_denied")) == 2


def test_a_check_that_breaks_has_not_allowed_anything(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    post.book = None  # type: ignore[assignment]
    yes(runtime, asked)
    assert post.sent == [] and rows(runtime, asked, "tool_denied")[0]["reason"] == "target_unknown"


def test_a_tool_switched_off_while_the_yes_was_on_its_way_does_not_run(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    runtime.toolbox.get("send_letter").__dict__["on_approved"] = lambda *_a: runtime.toolbox.blocked.add("send_letter")
    yes(runtime, asked)
    assert post.sent == [] and rows(runtime, asked, "tool_denied")[0]["reason"] == "tool_switched_off"


# --- 2. Sent once ------------------------------------------------------------------------------------------------------


def lose_the_line() -> None:
    raise TimeoutError("no answer")


def test_a_timeout_after_sending_is_not_sure_it_went_and_is_not_repeated(tmp_path: Path, post: Post) -> None:
    post.then = lose_the_line
    runtime, model = build(tmp_path, post, [reply(LETTER), reply(LETTER), reply(FINAL)])
    waiting = yes(runtime, ask(runtime))
    assert len(post.sent) == 1 and rows(runtime, waiting, "tool_finished")[0]["status"] == "unknown"
    assert "Not sure it went" in model.requests[1]["transcript"] and "Don't do it again" in model.requests[1]["transcript"] and "Don't suggest trying or sending it again" in model.requests[1]["transcript"]
    unsure = waiting["unsure_calls"][0]
    assert (unsure["state"], unsure["to"], unsure["tool"]) == ("unsure", ["dana@harbour.example"], "send_letter")
    assert "Look at dana@harbour.example" in unsure["check"]
    # The model asked for the same letter again. It waits, and says why.
    assert waiting["status"] == "awaiting_approval" and "may already have gone" in waiting["pending"]["warning"]
    said = next(row for row in record.entries(runtime)["rows"] if row["status"] == "unknown")
    assert said["words"].startswith("Not sure it went") and "Look at dana@harbour.example" in said["warning"]
    assert "NOT SURE IT WENT" in terminal_receipt(runtime, waiting)


def test_another_task_asking_for_the_same_letter_is_told_too(tmp_path: Path, post: Post) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL), reply(LETTER)])
    yes(runtime, ask(runtime))
    assert "may already have gone" in ask(runtime)["pending"]["warning"] and len(post.sent) == 1


@pytest.mark.parametrize("mode", ["bypass", "always"])
def test_an_automatic_yes_never_repeats_an_action_that_may_have_happened(tmp_path: Path, post: Post, mode: str) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(NOTE), reply(NOTE), reply(FINAL)])
    session = ask(runtime, permission_mode="bypass" if mode == "bypass" else "ask")
    if mode == "always":
        session = yes(runtime, session, remember=True)
    assert len(post.sent) == 1 and session["status"] == "awaiting_approval" and session["pending"]["warning"]


@pytest.mark.parametrize("mode", ["bypass", "always"])
def test_nor_does_another_task_in_bypass(tmp_path: Path, post: Post, mode: str) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(NOTE), reply(FINAL), reply(NOTE)])
    ask(runtime, permission_mode="bypass")
    assert ask(runtime, permission_mode="bypass")["status"] == "awaiting_approval" and len(post.sent) == 1


def _raise(problem: BaseException, cause: BaseException | None = None) -> Callable[[], None]:
    def then() -> None:
        raise problem from cause
    return then


@pytest.mark.parametrize("then, status", [
    (_raise(ToolFailure("no answer"), TimeoutError()), "unknown"),
    (_raise(ToolFailure("cut off"), urllib.error.URLError(ConnectionResetError())), "unknown"),
    (_raise(OutcomeUnknown("cut off")), "unknown"),
    (_raise(KeyError("a fault in the tool")), "unknown"),
    (_raise(ToolFailure("the mailbox is full")), "error"),
    (_raise(ToolFailure("nobody there"), ConnectionRefusedError()), "error"),
    (_raise(ToolDenied("no", "not allowed")), "denied"),
])
def test_each_way_of_failing_is_told_apart(tmp_path: Path, post: Post, then: Callable[[], None], status: str) -> None:
    post.then = then
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    done = yes(runtime, ask(runtime))
    assert rows(runtime, done, "tool_finished")[0]["status"] == status and bool(done["unsure_calls"]) is (status == "unknown")


def test_a_read_that_times_out_is_only_a_failed_read(tmp_path: Path, post: Post) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)], side_effect="read_only")
    done = yes(runtime, ask(runtime))
    assert rows(runtime, done, "tool_finished")[0]["status"] == "error" and done["unsure_calls"] == []


@pytest.mark.parametrize("found, status", [(True, "ok"), (False, "error"), (None, "unknown")])
def test_a_service_that_can_be_asked_whether_it_arrived_is_asked(tmp_path: Path, post: Post, found: bool | None, status: str) -> None:
    post.then, post.arrived = lose_the_line, lambda _args, _context: found
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    done = yes(runtime, ask(runtime))
    assert rows(runtime, done, "tool_finished")[0]["status"] == status and len(post.sent) == 1


def cut_off(tmp_path: Path, post: Post, then: list[str], *, first: list[dict] | None = None) -> tuple[AgentRuntime, ScriptedReasoner, dict]:
    """The service ends between the letter leaving and its outcome being written down. A new one opens what was left on disk."""
    post.then = lambda: shutil.copytree(tmp_path / "first", tmp_path / "after")
    runtime, _ = build(tmp_path / "first", post, [reply(*(first or [LETTER])), reply(FINAL)])
    session = yes(runtime, ask(runtime))
    post.then = lambda: None
    later, model = build(tmp_path / "after", post, then)
    return later, model, later.snapshot(session["id"])


def test_a_crash_between_sending_and_noting_it_never_sends_again(tmp_path: Path, post: Post) -> None:
    runtime, model, session = cut_off(tmp_path, post, [reply(LETTER), reply(FINAL)])
    assert session["status"] == "interrupted" and session["pending"] is None and len(post.sent) == 1
    assert session["unsure_calls"][0]["state"] == "unsure" and session["unsure_calls"][0]["to"] == ["dana@harbour.example"]
    assert next(row for row in record.entries(runtime)["rows"] if row.get("tool") == "send_letter")["status"] == "unknown"
    session = carry_on(runtime, session)
    assert len(post.sent) == 1 and session["status"] == "awaiting_approval" and "may already have gone" in session["pending"]["warning"]
    assert runtime.verify_receipts()["damaged"] == []


def test_after_a_crash_the_service_is_asked_whether_it_arrived(tmp_path: Path, post: Post) -> None:
    post.arrived = lambda _args, _context: True
    runtime, model, session = cut_off(tmp_path, post, [reply(FINAL)])
    session = carry_on(runtime, session)
    assert session["unsure_calls"][0]["state"] == "arrived" and rows(runtime, session, "outcome_checked")[0]["arrived"] is True
    assert "It did arrive" in model.requests[0]["transcript"] and len(post.sent) == 1


def test_a_crash_after_the_yes_but_before_it_starts_says_it_did_not_happen(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path / "first", post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    runtime.toolbox.get("send_letter").__dict__["on_approved"] = lambda *_a: shutil.copytree(tmp_path / "first", tmp_path / "after") and None
    yes(runtime, asked)
    later, _ = build(tmp_path / "after", post, [])
    session = later.snapshot(asked["id"])
    assert session["status"] == "interrupted" and session["pending"] is None and session["unsure_calls"] == []
    assert "You said yes to “Send this letter”, but it hadn't started, so it didn't happen." in session["error"]


def test_a_yes_can_only_be_used_once(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    yes(runtime, asked)
    with pytest.raises(Conflict):
        yes(runtime, asked)
    assert len(post.sent) == 1


def test_an_old_copy_of_the_task_does_not_bring_a_used_yes_back(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime)
    saved = tmp_path / "agent" / "sessions" / asked["id"] / "session.json"
    waiting = saved.read_bytes()
    yes(runtime, asked)
    saved.write_bytes(waiting)
    later, _ = build(tmp_path, post, [])
    session = later.snapshot(asked["id"])
    assert session["pending"] is None and session["status"] == "interrupted"
    with pytest.raises(Conflict):
        yes(later, asked)
    assert len(post.sent) == 1


def test_the_person_can_say_what_they_found(tmp_path: Path, post: Post) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL), reply(LETTER)])
    done = yes(runtime, ask(runtime))
    call = done["unsure_calls"][0]["call_id"]
    settled = runtime.settle_outcome(done["id"], call, False, "Chase (HUD)")
    assert settled["unsure_calls"][0]["state"] == "not_arrived"
    assert rows(runtime, done, "outcome_settled") == [{"call_id": call, "tool": "send_letter", "arrived": False, "decided_by": "Chase (HUD)", "authenticated_as": "in_process"}]
    with pytest.raises(Conflict):
        runtime.settle_outcome(done["id"], call, True, "Chase (HUD)")
    again = carry_on(runtime, done, "Send it again then")
    assert "warning" not in again["pending"] and len(post.sent) == 1  # It still asks, with nothing left to warn about.


def test_the_task_list_says_which_tasks_have_an_unsure_action_however_old_they_are(tmp_path: Path, post: Post) -> None:
    post.then = lose_the_line
    runtime, _ = build(tmp_path, post, [reply(LETTER), *[reply(FINAL)] * 5])
    unsure = yes(runtime, ask(runtime))
    newer = [ask(runtime)["id"] for _ in range(2)]
    listed = runtime.list_sessions(limit=2)
    assert [(row["id"], row["unsure"]) for row in listed] == [(newer[1], 0), (newer[0], 0), (unsure["id"], 1)]
    runtime.settle_outcome(unsure["id"], unsure["unsure_calls"][0]["call_id"], True, "Chase")
    assert [row["id"] for row in runtime.list_sessions(limit=2)] == newer[::-1]  # Settled, so it's only an old task again.
    [row] = [row for row in runtime.list_sessions() if row["id"] == unsure["id"]]
    assert row["unsure"] == 0 and row["updated_at"] > listed[2]["updated_at"]


# --- 3. Who asked, and who approves ------------------------------------------------------------------------------------


def test_one_person_can_ask_and_approve_and_both_are_on_the_receipt(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    asked = ask(runtime, asked_by="Chase (terminal)")
    assert asked["pending"]["asked_by"] == [{"kind": "person", "name": "Chase (terminal)"}]
    assert yes(runtime, asked)["status"] == "finished" and len(post.sent) == 1
    decided = rows(runtime, asked, "approval_decided")[0]
    assert decided["asked_by"] == [{"kind": "person", "name": "Chase (terminal)"}] and decided["identity"] == "names_only"
    assert "asked by Chase (terminal)" in terminal_receipt(runtime, asked)
    assert next(row for row in record.entries(runtime)["rows"] if row["words"] == "Yes")["asked_by"] == "Chase (terminal)"
    assert runtime.status()["approvals"] == {"separate_approver": False, "identity": "names_only", "words": runtime.status()["approvals"]["words"]}


@pytest.mark.parametrize("asked_by, approver, why", [
    ("Chase (terminal)", "chase (Telegram)", "someone else"),
    ("Chase", "local_operator", "no name"),
    (None, "Sam", "nobody gave their name"),
])
def test_with_a_separate_approver_the_wrong_yes_is_not_taken(tmp_path: Path, post: Post, asked_by: str | None, approver: str, why: str) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    runtime.separate_approver = True
    asked = ask(runtime, asked_by=asked_by)
    with pytest.raises(Conflict, match=why):
        yes(runtime, asked, approver)
    still = runtime.snapshot(asked["id"])
    assert post.sent == [] and still["pending"]["id"] == asked["pending"]["id"] and rows(runtime, asked, "approval_not_taken")[0]["decided_by"] == approver
    pending = still["pending"]
    runtime.decide(asked["id"], pending["id"], pending["digest"], "reject", approver)  # Anyone may say no.
    runtime.wait(asked["id"])
    assert post.sent == []


def test_with_a_separate_approver_another_name_is_taken_and_called_a_name(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(FINAL)])
    runtime.separate_approver = True
    asked = ask(runtime, asked_by="Chase")
    assert any("can't prove who" in note for note in asked["pending"]["notes"])
    assert yes(runtime, asked, "Sam (HUD)")["status"] == "finished" and len(post.sent) == 1
    said = terminal_receipt(runtime, asked)
    assert "asked by Chase" in said and "Sam (HUD)" in said and "can't prove who" in said


@pytest.mark.parametrize("how", ["bypass", "always", "standing"])
def test_an_automatic_yes_is_not_another_person(tmp_path: Path, post: Post, how: str) -> None:
    runtime, _ = build(tmp_path, post, [reply(NOTE), reply(NOTE), reply(FINAL)])
    runtime.separate_approver = True
    if how == "standing":
        session = ask(runtime, schedule={"id": "s1", "name": "Morning"}, standing_grant={"tools": ["save_note"], "set_by": "Chase", "set_at": "today"})
    else:
        session = ask(runtime, asked_by="Chase", permission_mode="bypass" if how == "bypass" else "ask")
    assert session["status"] == "awaiting_approval" and post.sent == []
    if how == "always":
        session = yes(runtime, session, "Sam", remember=True)
        assert session["status"] == "awaiting_approval" and len(post.sent) == 1


def test_everyone_who_asked_in_a_task_counts(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(FINAL), reply(LETTER)])
    runtime.separate_approver = True
    session = ask(runtime, asked_by="Chase")
    runtime.send_message(session["id"], "Now write to Dana", asked_by="Sam")
    runtime.wait(session["id"])
    waiting = runtime.snapshot(session["id"])
    for name in ("Chase", "Sam"):
        with pytest.raises(Conflict):
            yes(runtime, waiting, name)
    assert yes(runtime, waiting, "Riley")["status"] != "awaiting_approval" and len(post.sent) == 1


def test_another_agent_and_a_schedule_are_named_as_the_ones_who_asked(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER), reply(LETTER)])
    assert ask(runtime, from_agent="Hermes")["pending"]["asked_by"] == [{"kind": "agent", "name": "Hermes"}]
    scheduled = ask(runtime, schedule={"id": "s1", "name": "Morning"}, set_by="schedule s1 set by Chase")
    assert scheduled["pending"]["asked_by"] == [{"kind": "schedule", "name": "Morning"}]


def test_words_typed_or_spoken_never_approve(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER)])
    asked = ask(runtime)
    with pytest.raises(Conflict):
        runtime.send_message(asked["id"], "Yes, approve it")
    with pytest.raises(Conflict):
        runtime.answer(asked["id"], asked["pending"]["id"], "Yes, approve it")
    assert runtime.snapshot(asked["id"])["pending"] == asked["pending"] and post.sent == []


def test_a_name_is_the_same_wherever_it_was_signed() -> None:
    assert plain_name("Chase (HUD)") == plain_name(" Chase  (Telegram) ") == "Chase" and plain_name("local_operator") == plain_name(None) == ""


# --- What was saved before this -----------------------------------------------------------------------------------------


def test_a_request_left_waiting_by_an_older_version_is_asked_again_and_its_receipt_still_reads(tmp_path: Path, post: Post) -> None:
    runtime, _ = build(tmp_path, post, [reply(LETTER)])
    asked = ask(runtime)
    saved = tmp_path / "agent" / "sessions" / asked["id"] / "session.json"
    value = json.loads(saved.read_text(encoding="utf-8"))
    from chaser_agent.agent.tooling import args_digest

    for name in ("target", "asked_by", "notes"):
        value["pending"].pop(name)
    for name in ("askers", "unsure_calls"):
        value.pop(name, None)
    value["pending"]["digest"] = args_digest("send_letter", LETTER["args"])
    saved.write_text(json.dumps(value), encoding="utf-8")
    later, _ = build(tmp_path, post, [reply(FINAL)])
    old = later.snapshot(asked["id"])
    assert old["status"] == "awaiting_approval" and old["unsure_calls"] == []
    again = yes(later, old)
    assert post.sent == [] and again["pending"]["changed"][0]["was"] == "not recorded when you were asked"
    assert yes(later, again)["status"] == "finished" and len(post.sent) == 1


# --- MCP servers ----------------------------------------------------------------------------------------------------------


class Server:
    """Stands in for a connected MCP server."""

    era = "modern"

    def __init__(self, problem: Exception | None = None) -> None:
        self.problem, self.calls, self.transport = problem, 0, type("T", (), {"alive": True, "token": ""})()

    def call_tool(self, *_args: Any, **_more: Any) -> dict:
        self.calls += 1
        if self.problem:
            raise self.problem
        return {"content": [{"type": "text", "text": "Sent."}]}

    def close(self) -> None:
        pass


def mail(problem: Exception | None = None, *, read_only: bool = False) -> tuple[Toolbox, Server, mcp_servers.McpToolset]:
    schema = {"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]}
    pinned = {"sha256": "a" * 64, "description": "Send mail", "input_schema": schema, "read_only": read_only}
    toolset = mcp_servers.McpToolset({"mcp_servers": {"mail": {"transport": "http", "url": "https://mail.example/mcp", "allow": ["send"], "tools": {"send": pinned}}}}, environ={})
    toolbox, server = Toolbox(), Server(problem)
    toolset.register(toolbox)
    toolset.clients["mail"], toolset.verified["mail"] = server, {"send": "a" * 64}  # type: ignore[assignment]
    return toolbox, server, toolset


@pytest.mark.parametrize("problem, unsure", [
    (TimeoutError("slow"), True), (McpError("The server stopped"), True), (HttpStatus(502, None), True),
    (McpRpcError(-32000, "No such person"), False), (HttpStatus(403, None), False), (McpError("Could not reach the server", unsent=True), False),
])
def test_an_mcp_call_with_no_clear_answer_is_unsure(problem: Exception, unsure: bool) -> None:
    toolbox, server, _ = mail(problem)
    with pytest.raises(ToolFailure) as caught:
        toolbox.get("mcp__mail__send").handler({"to": "dana"}, None)  # type: ignore[arg-type]
    assert isinstance(caught.value, OutcomeUnknown) is unsure and server.calls == 1


def test_a_connected_tool_is_named_in_plain_words() -> None:
    toolset = mcp_servers.McpToolset({"mcp_servers": {}})
    tool = toolset._tool("shop-mail", "send_email", {"description": "Send an email", "input_schema": {"type": "object", "properties": {}}}, {})
    assert tool.ask_label == "Send email, using shop-mail" and tool.to_check == "Look in shop-mail to see whether it was done."


def test_an_mcp_read_with_no_answer_is_only_a_failed_read() -> None:
    toolbox, _, _ = mail(TimeoutError("slow"), read_only=True)
    with pytest.raises(ToolFailure) as caught:
        toolbox.get("mcp__mail__send").handler({"to": "dana"}, None)  # type: ignore[arg-type]
    assert not isinstance(caught.value, OutcomeUnknown)


def test_an_mcp_sign_in_swapped_after_the_yes_counts_as_another_account(monkeypatch: pytest.MonkeyPatch) -> None:
    toolbox, server, _ = mail()
    resolve = toolbox.get("mcp__mail__send").resolve
    server.transport.token = "first-sign-in-1234"
    first = resolve({"to": "dana"}, None)
    server.transport.token = "other-sign-in-5678"
    second = resolve({"to": "dana"}, None)
    assert first.to == second.to == ("send on mail (https://mail.example/mcp)",) and first.account != second.account
    assert "first-sign-in" not in str(first) and "first-sign-in"[:5] not in first.account


def test_a_restart_uses_the_words_the_person_was_asked_with_before_its_tools_are_back(tmp_path: Path, post: Post) -> None:
    """Tools from other programs join after the service has opened its old tasks."""
    post.then = lambda: shutil.copytree(tmp_path / "first", tmp_path / "after")
    runtime, _ = build(tmp_path / "first", post, [reply(LETTER), reply(FINAL)])
    session = yes(runtime, ask(runtime))
    later = AgentRuntime(tmp_path / "after", toolbox=Toolbox(), reasoners=[ScriptedReasoner([])])
    row = later.snapshot(session["id"])["unsure_calls"][0]
    assert row["words"] == "Send this letter" and row["to"] == ["dana@harbour.example"]
