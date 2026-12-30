"""What Chaser remembers, what it did, what it may do and what it could do next: the person's own view of it."""

from __future__ import annotations

import base64
import io
import json
import struct
import threading
import wave
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from chaser_agent import chaser_home, voice
from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec, record, suggestions
from chaser_agent.agent.builtin import register_builtin_tools
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.agent.schedules import ScheduleStore, to_cron
from chaser_agent.memory.book import MemoryBook
from test_agent_loop import final, reply, tool


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _runtime(folder: Path, replies: list[str], handler=lambda _a, _c: {"done": True}) -> AgentRuntime:
    toolbox = Toolbox()
    book = register_builtin_tools(toolbox, memory_database=folder / "memory.db")
    toolbox.register(AgentTool("post_note", "Post a note.", {"properties": {"text": {"type": "string"}}, "required": ["text"]}, "external_effect", handler,
                               requires_approval=True, label="Posted a note", ask_label="Post this note"))
    runtime = AgentRuntime(folder, toolbox=toolbox, reasoners=[ScriptedReasoner(replies)])
    runtime.memory = book
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset(toolbox.ids()), max_steps=8))
    return runtime


def _run(runtime: AgentRuntime, message: str = "Do the thing") -> dict:
    session = runtime.create_session(message)
    runtime.wait(session["id"])
    return runtime.snapshot(session["id"])


# --- Memory -----------------------------------------------------------------------------------------------

def test_a_suggestion_does_nothing_until_it_is_kept(tmp_path: Path) -> None:
    book = MemoryBook(tmp_path / "memory.db")
    made = book.suggest("Prefers short answers", "Said so", kind="preference", session_id="as-1")
    assert made["status"] == "suggested" and book.relevant("anything") == [] and book.search("short") == []
    kept = book.keep(made["id"], text="Prefers very short answers", by="Sam")
    assert kept["text"] == "Prefers very short answers" and kept["earlier"][0]["text"] == "Prefers short answers"
    assert book.relevant("anything")[0]["why"].startswith("Always used")
    assert book.suggest("prefers VERY short answers", "Again")["status"] == "already_remembered"


def test_no_means_no_and_the_words_go(tmp_path: Path) -> None:
    book = MemoryBook(tmp_path / "memory.db")
    made = book.suggest("Lives at 12 Zanzibar Lane", "Guess")
    book.decline(made["id"])
    assert book.suggest("Lives at 12 Zanzibar Lane.", "Guess again")["status"] == "declined_before"
    assert b"Zanzibar" not in (tmp_path / "memory.db").read_bytes()


def test_deleting_removes_every_version_from_the_file(tmp_path: Path) -> None:
    book = MemoryBook(tmp_path / "memory.db")
    row = book.add("Client is Quixotic Limited", kind="project", by="Sam")
    book.edit(row["id"], text="Client is Quixotic Holdings", by="Sam")
    book.delete(row["id"])
    with pytest.raises(KeyError):
        book.get(row["id"])
    data = b"".join(path.read_bytes() for path in tmp_path.glob("memory.db*"))
    assert b"Quixotic" not in data


def test_matching_prefers_rare_words_and_says_which(tmp_path: Path) -> None:
    book = MemoryBook(tmp_path / "memory.db")
    for text in ("The website uses Astro", "The website launch is in March", "Invoices go out on Fridays"):
        book.add(text, by="Sam")
    rows = book.relevant("Draft the invoice for the website")
    assert rows[0]["text"] == "Invoices go out on Fridays" and "invoice" in rows[0]["why"]


def test_pausing_stops_using_and_suggesting(tmp_path: Path) -> None:
    book = MemoryBook(tmp_path / "memory.db")
    book.add("Prefers tea", kind="preference")
    book.pause(True)
    assert book.relevant("tea") == [] and book.suggest("Likes jam", "x")["status"] == "memory_paused" and len(book.overview()["kept"]) == 1


def test_a_task_uses_kept_memories_and_its_receipt_never_holds_their_words(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())])
    kept = runtime.memory.add("Prefers marmalade over jam", kind="preference")
    done = _run(runtime)
    assert done["memories"] == [{"id": kept["id"], "why": "Always used: how you like things"}]
    assert "marmalade" in runtime.reasoners["scripted"].requests[0]["system"]
    log = (tmp_path / "agent" / "sessions" / done["id"] / "events.jsonl").read_text(encoding="utf-8")
    assert kept["id"] in log and "marmalade" not in log
    assert runtime.memory.get(kept["id"])["used_in"][0]["session_id"] == done["id"]


def test_a_key_is_never_remembered(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("x", tool("memory_propose", statement="The key is sk-abcdefghijklmnopqrstuv", basis="chat")), reply("ok", final())])
    assert _run(runtime)["status"] == "finished" and runtime.memory.overview()["suggested"] == []


# --- Stop, and switching a tool off --------------------------------------------------------------------------

def test_stop_during_an_approved_action_is_not_lost(tmp_path: Path) -> None:
    started, seen = threading.Event(), []

    def slow(_args: dict, context) -> dict:
        started.set()
        seen.append(context.cancel.wait(20))
        return {"stopped": True}

    runtime = _runtime(tmp_path, [reply("post", tool("post_note", text="hi")), reply("again", tool("post_note", text="more"))], slow)
    waiting = _run(runtime)
    after = runtime.decide(waiting["id"], waiting["pending"]["id"], waiting["pending"]["digest"], "approve")
    assert after["status"] in {"queued", "running_tool"} and started.wait(10)  # the answer came back while the action still ran
    runtime.cancel(waiting["id"])
    runtime.wait(waiting["id"])
    assert seen == [True] and runtime.snapshot(waiting["id"])["status"] == "cancelled"


def test_a_switched_off_tool_is_neither_offered_nor_run(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("post", tool("post_note", text="hi")), reply("ok", final())])
    runtime.toolbox.blocked.add("post_note")
    done = _run(runtime)
    assert done["status"] == "finished" and done["denied_calls"] == 1 and '"post_note"' not in runtime.reasoners["scripted"].requests[0]["system"]


# --- The record -------------------------------------------------------------------------------------------------

def test_the_record_ties_the_ask_the_yes_and_what_happened(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("post", tool("post_note", text="hi")), reply("ok", final("Posted."))])
    waiting = _run(runtime, "Post a hello")
    runtime.decide(waiting["id"], waiting["pending"]["id"], waiting["pending"]["digest"], "approve", "Sam (HUD)")
    runtime.wait(waiting["id"])
    rows = record.entries(runtime)["rows"]
    decision, action = (next(row for row in rows if row["group"] == group) for group in ("decision", "action"))
    assert (decision["words"], decision["detail"], decision["by"]) == ("Yes", "Posted a note", "Sam (HUD)")
    assert action["words"] == "Posted a note" and action["status"] == "ok" and action["args"] == {"text": "hi"}
    assert rows[0]["words"] == "Finished" and [row["words"] for row in record.entries(runtime, query="hello sam")["rows"]] == ["Yes"]
    assert record.entries(runtime, group="refused")["rows"] == []
    totals = record.summary(runtime)
    assert (totals["tasks"], totals["yes"], totals["no"]) == (1, 1, 0) and totals["tools"][0]["name"] == "Posted a note"


def _task_with_a_file_and_a_page(folder: Path) -> tuple[AgentRuntime, dict]:
    runtime = _runtime(folder, [reply("x", tool("workspace_write", name="notes/plan.txt", content="One")), reply("x", tool("web_fetch", url="https://www.example.org/a")), reply("ok", final())])
    runtime.toolbox.register(AgentTool("web_fetch", "Read a page.", {"properties": {"url": {"type": "string"}}, "required": ["url"]}, "read_only", lambda _a, _c: {"text": "Hello"}))
    runtime.add_workflow(WorkflowSpec("files", "Files", "Do it.", frozenset({"workspace_write", "web_fetch"})))
    session = runtime.create_session("Write a plan", workflow_id="files")
    runtime.wait(session["id"], 60)
    return runtime, runtime.snapshot(session["id"])


def test_files_and_pages_are_on_the_record_by_name(tmp_path: Path) -> None:
    runtime, session = _task_with_a_file_and_a_page(tmp_path)
    assert session["status"] == "finished"
    files = record.entries(runtime, group="file", session_id=session["id"])["rows"]
    assert [(row["file"], row["status"]) for row in files] == [("notes/plan.txt", "ok")]
    assert runtime.artifact_path(session["id"], "notes/plan.txt").read_text(encoding="utf-8") == "One"
    pages = record.entries(runtime, group="site")["rows"]
    assert [(row["site"], row["detail"]) for row in pages] == [("example.org", "https://www.example.org/a")]
    assert [(row["site"], row["visits"]) for row in record.summary(runtime)["sites"]] == [("example.org", 1)]


def test_a_blocked_site_is_blocked_for_every_tool_even_with_the_browser_off(tmp_path: Path) -> None:
    from chaser_agent.browser.rules import SiteRules
    from chaser_agent.browser.tools import add_browser
    from chaser_agent.tools.registry import ToolDenied

    runtime, _ = _task_with_a_file_and_a_page(tmp_path)
    SiteRules(Path(runtime.data_dir) / "agent" / "sites.json").set("example.org", "block")
    assert add_browser(runtime, {"browser": {"mode": "off"}}) is None
    grants = frozenset({"web_fetch"})
    for url in ("https://example.org/", "https://www.example.org/a", "https://docs.example.org/b"):
        with pytest.raises(ToolDenied, match="blocked in Permissions"):
            runtime.toolbox.authorize("web_fetch", {"url": url}, grants, {})
    assert runtime.toolbox.authorize("web_fetch", {"url": "https://example.com/"}, grants, {}).tool_id == "web_fetch"


def test_paging_the_record_loses_nothing(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())] * 6)
    for number in range(6):
        _run(runtime, f"Task {number}")
    whole = [(row["session"], row["seq"]) for row in record.entries(runtime, limit=500)["rows"]]
    paged, before = [], ""
    while True:
        page = record.entries(runtime, limit=4, before=before)
        paged += [(row["session"], row["seq"]) for row in page["rows"]]
        if not page["more"]:
            break
        before = page["rows"][-1]["at"]
    assert paged == whole


def test_a_changed_receipt_is_found(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())] * 2)
    one, two = _run(runtime, "First"), _run(runtime, "Second")
    assert record.check(runtime)["ok"] is True
    path = tmp_path / "agent" / "sessions" / one["id"] / "events.jsonl"
    path.write_text(path.read_text(encoding="utf-8").replace("First", "Fourth"), encoding="utf-8")
    result = record.check(runtime)
    assert result["ok"] is False and [row["session"] for row in result["broken"]] == [one["id"]] and two["id"] != one["id"]


# --- Suggestions ---------------------------------------------------------------------------------------------------

def test_a_habit_becomes_an_offer_to_schedule(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())] * 3)
    now = datetime.now().astimezone().replace(hour=12)
    for days in (1, 2, 3):
        done = _run(runtime, "Summarise the overnight build results")
        runtime._sessions[done["id"]]["created_at"] = (now - timedelta(days=days)).replace(hour=8, minute=32).isoformat()
    row = suggestions.suggestions(runtime, now)[0]
    assert row["kind"] == "schedule" and "3 times" in row["why"] and "08:30" in row["when"]
    assert to_cron(row["when"]).startswith("30 8 ")
    runtime.memory.hide(row["key"])
    assert suggestions.suggestions(runtime, now) == []


def test_unfinished_work_and_projects_are_offered_and_nothing_starts(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, ["bad", "bad", "bad"])
    failed = _run(runtime, "Compare the two suppliers")
    runtime.memory.add("Building a bakery site for launch in March", kind="project")
    rows = suggestions.suggestions(runtime)
    assert [row["kind"] for row in rows] == ["open", "ask"] and rows[0]["session"] == failed["id"] and all(row["why"] for row in rows)
    assert len(runtime.list_sessions()) == 1


# --- Voice -----------------------------------------------------------------------------------------------------------

def _sound(seconds: float, loud: int = 8000, rate: int = 16_000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as take:
        take.setnchannels(1)
        take.setsampwidth(2)
        take.setframerate(rate)
        take.writeframes(b"".join(struct.pack("<h", loud if n % 80 < 40 else -loud) for n in range(int(seconds * rate))))
    return out.getvalue()


def test_a_recording_is_checked_before_anything_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "engine", lambda _s: pytest.fail("nothing should listen to this"))
    for sound, words in ((_sound(0.1), "too short"), (_sound(1, loud=20), "heard nothing"), (_sound(1, rate=8000), "format"), (b"nonsense", "empty")):
        with pytest.raises(voice.VoiceProblem, match=words):
            voice.hear(sound, {})


def test_what_was_heard_is_tidied_and_the_recording_is_gone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    program, model = tmp_path / "whisper-cli.exe", tmp_path / "model.bin"
    program.write_bytes(b"")
    model.write_bytes(b"")
    seen: list[str] = []

    def run(command: list[str], _timeout: float, environment: dict[str, str]) -> str:
        seen.append(command[command.index("-f") + 1])
        assert Path(seen[0]).is_file()
        assert environment["OPENBLAS_NUM_THREADS"] == "1"  # without it whisper.cpp doesn't fit under the service's memory ceiling, and never hears a word
        return " [BLANK_AUDIO] Open the build\n log. (music)"

    monkeypatch.setattr(voice, "_run", run)
    heard = voice.hear(_sound(1), {"voice": {"whisper": {"program": str(program), "model": str(model)}}})
    assert heard["text"] == "Open the build log." and heard["engine"] == "whisper-cpp" and not Path(seen[0]).exists()


def test_only_plain_sentences_are_spoken() -> None:
    assert voice.spoken("**Done.** See [the log](https://x.y/z) and https://a.b/c\n```py\nx=1\n```") == "Done. See the log and a link"


# --- The routes -------------------------------------------------------------------------------------------------------

@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from chaser_agent.local_http import create_server, load_or_create_token

    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    data = tmp_path / "data"
    data.mkdir()
    token, _ = load_or_create_token(data)
    runtime = _runtime(data, [reply("post", tool("post_note", text="hi")), reply("ok", final())])
    server = create_server(data_dir=data, token=token, port=0, agent=runtime)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, token, runtime
    server.shutdown()
    server.server_close()


def _call(served, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    server, real, _ = served
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token or real}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310 - loopback only
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_memory_is_added_edited_paused_and_deleted_over_the_routes(served) -> None:
    status, made = _call(served, "POST", "/v1/agent/memory/add", {"text": "Prefers tea", "kind": "preference"})
    assert status == 201 and _call(served, "GET", f"/v1/agent/memory/{made['id']}")[1]["text"] == "Prefers tea"
    assert _call(served, "POST", "/v1/agent/memory/keep", {"id": made["id"], "text": "Prefers coffee"})[1]["text"] == "Prefers coffee"
    assert _call(served, "POST", "/v1/agent/memory/pause", {"paused": True})[1] == {"paused": True}
    assert _call(served, "POST", "/v1/agent/memory/delete-all", {})[0] == 400  # needs confirm
    assert _call(served, "POST", "/v1/agent/memory/delete", {"id": made["id"]})[0] == 200
    assert _call(served, "GET", f"/v1/agent/memory/{made['id']}")[0] == 404
    assert _call(served, "GET", "/v1/agent/memory", token="wrong" * 13)[0] == 401


def test_permissions_schedules_and_the_record_over_the_routes(served) -> None:
    status, shown = _call(served, "GET", "/v1/agent/permissions")
    rows = {row["id"]: row for row in shown["tools"]}
    assert status == 200 and rows["post_note"]["asks"] == "always" and rows["memory_search"]["asks"] == "never" and shown["browser"]["mode"] == "off"
    shown = _call(served, "POST", "/v1/agent/permissions/tool", {"tool": "post_note", "on": False})[1]
    assert next(row for row in shown["tools"] if row["id"] == "post_note")["off"] is True and chaser_home.load()["blocked_tools"] == ["post_note"]
    assert _call(served, "POST", "/v1/agent/permissions/tool", {"tool": "nothing", "on": False})[0] == 404

    class Running:
        store = ScheduleStore(served[2].data_dir)

    served[2].scheduler = Running()
    status, made = _call(served, "POST", "/v1/agent/schedules/add", {"when": "weekdays 8am", "message": "Brief me"})
    assert status == 201 and made["permission_mode"] == "ask" and made["standing_grant"] is None and made["next_run_epoch"]
    assert _call(served, "POST", "/v1/agent/schedules/add", {"when": "whenever", "message": "x"})[0] == 400
    assert _call(served, "POST", "/v1/agent/schedules/enable", {"id": made["id"], "on": False})[1]["enabled"] is False
    assert _call(served, "POST", "/v1/agent/schedules/remove", {"id": made["id"]})[0] == 200
    assert _call(served, "GET", "/v1/agent/record?limit=5")[1]["rows"] == [] and _call(served, "GET", "/v1/agent/record/check")[1]["ok"] is True
    assert _call(served, "GET", "/v1/agent/record?group=nonsense")[0] == 400


def test_a_recording_goes_in_and_words_come_back(served, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "hear", lambda sound, _s: {"text": f"{len(sound)} bytes"})
    long = base64.b64encode(_sound(20)).decode()  # bigger than an ordinary request may be
    assert _call(served, "POST", "/v1/agent/voice/hear", {"sound": long})[1]["text"].endswith("bytes")
    assert _call(served, "POST", "/v1/agent/voice/hear", {"sound": "%%%"})[0] == 400
    assert _call(served, "POST", "/v1/agent/voice/speak", {"when": "never"})[1]["speaks"] == "never"
    assert _call(served, "POST", "/v1/agent/voice/say", {"text": "Hello"})[0] == 422  # no voice of the person's own


def test_consent_topics_and_about_you_over_http(served) -> None:
    post = lambda path, body: _call(served, "POST", f"/v1/agent/memory/{path}", body)
    assert post("profile", {"call": "Sam", "work": "Developer"})[1]["call"] == "Sam"
    assert _call(served, "GET", "/v1/agent/memory/profile")[1]["on"] is True
    # Something sensitive comes back as a question about that one memory. A yes to it switches nothing on.
    status, answer = post("add", {"text": "Goes to church on Sundays"})
    assert status == 409 and answer["error"]["code"] == "sensitive"
    assert post("add", {"text": "Goes to church on Sundays", "allow": True})[0] == 201
    view = _call(served, "GET", "/v1/agent/memory")[1]
    assert view["settings"]["sensitive"] is False and view["settings"]["sensitive_kept"] == 1
    assert post("add", {"text": "My card is 4242 4242 4242 4242", "allow": True})[0] == 400  # never, whatever is said
    assert post("switch", {"name": "suggest", "on": False})[0] == 200 and post("switch", {"name": "everything", "on": True})[0] == 400
    made = post("add", {"text": "The launch is in March", "kind": "project", "topic": "Bakery"})[1]
    status, topic = post("topic", {"key": made["topic_key"], "title": "Bakery site", "summary": "Opens in spring"})
    assert status == 200 and topic["title"] == "Bakery site"
    assert "The launch is in March" in _call(served, "GET", "/v1/agent/memory/export")[1]["text"]
    assert post("bring", {"text": "Works in Leeds\nHas a dog"})[1]["suggested"] == 2
    assert post("delete-sensitive", {})[0] == 400 and post("delete-sensitive", {"confirm": True})[0] == 200
    assert _call(served, "GET", "/v1/agent/memory")[1]["settings"]["sensitive_kept"] == 0
