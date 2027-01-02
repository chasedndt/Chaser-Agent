"""What finished, failed or needed you since you last looked: the journal, the words, two computers, and the routes."""

from __future__ import annotations

import http.client
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from chaser_agent import catch_up, fleet_sync, service_record
from chaser_agent.agent import AgentRuntime, Toolbox, WorkflowSpec
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.local_http import create_server, load_or_create_token
from chaser_agent.watch import Watch

NOW = datetime(2026, 12, 9, 15, 0).timestamp()
HOUR, DAY = 3600.0, 86400.0


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COMPUTERNAME", "DESK")
    monkeypatch.setenv("CHASEOS_EXCHANGE", str(tmp_path / "exchange"))
    monkeypatch.setattr(fleet_sync, "_exchange_root", lambda: None)
    return tmp_path / "home"


def _row(key: str, state: str, at: float, title: str = "", **more) -> dict:
    return {"key": key, "state": state, "at": at, "since": at, "title": title or key, "source": "codex", **more}


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Keeping it ----------------------------------------------------------------------------------

def test_the_first_look_is_only_where_it_starts_from() -> None:
    journal = catch_up.Journal()
    assert journal.look([_row("old", "finished", NOW - 60), _row("busy", "working", NOW - 60)], NOW) == []
    (ended,) = journal.look([_row("busy", "finished", NOW + 540)], NOW + 560)
    assert (ended["task"], ended["state"], ended["took"]) == ("busy", "finished", 600)


def test_a_task_that_began_and_ended_between_two_looks_is_still_there() -> None:
    journal = catch_up.Journal()
    journal.look([], NOW)
    found = journal.look([_row("quick", "finished", NOW + 10), _row("listed-late", "finished", NOW - HOUR)], NOW + 20)
    assert [row["task"] for row in found] == ["quick"]  # the other ended before Chaser was looking, so it isn't news


def test_silence_is_not_an_ending_and_one_ending_is_told_once() -> None:
    journal = catch_up.Journal()
    for at, state in enumerate(("working", "silent", "working", "finished", "finished")):
        journal.look([_row("one", state, NOW + at)], NOW + at)
    assert [row["state"] for row in journal.events()] == ["finished"]


def test_what_ends_while_chaser_is_off_is_found_when_it_comes_back() -> None:
    catch_up.Journal().look([_row("long", "working", NOW)], NOW)
    (ended,) = catch_up.Journal().look([_row("long", "failed", NOW + HOUR)], NOW + 2 * HOUR)  # a new service reads what the last one wrote
    assert ended["state"] == "failed" and ended["at"] == NOW + HOUR


def test_old_lines_go_and_a_secret_in_a_title_is_hidden() -> None:
    journal = catch_up.Journal()
    journal.look([], NOW)
    journal.look([_row("one", "finished", NOW + 1, "Fix login with sk-" + "a1b2" * 8)], NOW + 2)
    assert "a1b2" not in (journal.folder() / "journal.json").read_text(encoding="utf-8")
    journal.look([_row("two", "finished", NOW + 15 * DAY)], NOW + 15 * DAY)
    assert [row["task"] for row in journal.events()] == ["two"]


# --- Saying it -----------------------------------------------------------------------------------

def test_each_task_has_one_line_and_the_sentence_counts_them() -> None:
    journal = catch_up.Journal()
    journal.look([], NOW)
    for at in range(1, 5):  # a session ends its turn, and is asked for more
        journal.look([_row("chat", "working" if at % 2 else "finished", NOW + at * 100, "Shop page"), _row("bad", "failed", NOW + 50), _row("ask", "needs", NOW + 60), _row("asked", "needs" if at < 3 else "working", NOW + 70)], NOW + at * 100)
    standing = [_row("chat", "working", NOW + 500, "Shop page"), _row("ask", "needs", NOW + 60), _row("since-ever", "needs", NOW - DAY)]
    story = journal.story(NOW, now=NOW + 600, rows=standing)
    assert story["counts"] == {"finished": 1, "failed": 1, "needs": 2, "asked": 1}
    assert story["words"] == "1 task finished, 1 failed and 2 need you."
    (shop,) = [one for one in story["lines"] if one["task"] == "chat"]
    assert shop["times"] == 2 and shop["took"] == 200 and shop["again"]
    assert journal.story(NOW + 450, now=NOW + 600)["words"] == "Nothing finished, failed or asked for you."


def test_it_says_when_chaser_was_off_and_for_how_long(tmp_path: Path) -> None:
    rows = [("starting", NOW - 9 * DAY, {}), ("stopped", NOW - 2 * DAY, {"why": "asked to stop"}), ("starting", NOW - 2 * DAY + 30, {}), ("cut_off", NOW - HOUR, {"last_seen": _stamp(NOW - 6 * HOUR)}), ("starting", NOW - HOUR, {})]
    (tmp_path / "service-history.jsonl").write_text("".join(json.dumps({"at": _stamp(at), "event": event, **more}) + "\n" for event, at, more in rows), encoding="utf-8")
    (gap,) = service_record.off_between(tmp_path, NOW - 3 * DAY, NOW, at_least=120)  # an update's half minute isn't worth a line
    assert gap == {"from": NOW - 6 * HOUR, "to": NOW - HOUR, "why": "cut off"}
    story = catch_up.Journal().story(NOW - 3 * DAY, now=NOW, data_dir=tmp_path)
    assert story["words"].endswith("Chaser was off for 5 hours, from 09:00.")


def test_only_using_chaser_counts_as_being_here() -> None:
    journal = catch_up.Journal()
    assert journal.left_at(NOW) is None  # never here before: nothing was missed
    journal.here(NOW)
    assert journal.left_at(NOW + 60) is None and journal.left_at(NOW + HOUR) == NOW
    journal.here(NOW + HOUR)
    journal.here(NOW + HOUR + 60)
    assert journal.left_at(NOW + HOUR + 60) == NOW  # using it doesn't hide what was missed
    journal.done(NOW + HOUR + 90)
    assert journal.left_at(NOW + HOUR + 120) is None


def test_the_first_time_it_says_how_long_chaser_had_been_off(tmp_path: Path) -> None:
    journal = catch_up.Journal()
    journal.begin(tmp_path, NOW)
    assert journal.left_at(NOW) is None  # a new person missed nothing
    rows = [{"at": _stamp(NOW - 60), "event": "cut_off", "last_seen": _stamp(NOW - 39 * HOUR)}, {"at": _stamp(NOW - 60), "event": "starting"}]
    (tmp_path / "service-history.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    journal.begin(tmp_path, NOW)
    journal.here(NOW)
    assert journal.left_at(NOW) == NOW - 39 * HOUR
    journal.done(NOW)
    journal.begin(tmp_path, NOW + 60)
    assert journal.left_at(NOW + 120) is None  # and only once


@pytest.mark.parametrize(("words", "when"), [("catch me up", ""), ("Hey Chaser, what did I miss?", ""), ("what happened while I was away", "while i was away"), ("Catch me up on today please", "today"),
                                             ("what did I miss in the last 3 hours", "in the last 3 hours"), ("did anything happen overnight?", "overnight")])
def test_asking_to_be_caught_up_is_understood(words: str, when: str) -> None:
    assert (catch_up.said(words) or "").casefold() == when and catch_up.said(words) is not None


@pytest.mark.parametrize("words", ["what happened?", "what happened to the invoice yesterday", "what did I miss in the contract", "catch the bug", "write what happened today into a note", ""])
def test_a_question_about_something_is_left_for_the_conversation(words: str) -> None:
    assert catch_up.said(words) is None


def test_the_times_people_say() -> None:
    midnight = datetime(2026, 12, 9).timestamp()
    assert catch_up.period("today", NOW, None) == (midnight, NOW) and catch_up.period("yesterday", NOW, None) == (midnight - DAY, midnight)
    assert catch_up.period("since yesterday", NOW, None) == (midnight - DAY, NOW) and catch_up.period("the last 3 hours", NOW, None) == (NOW - 3 * HOUR, NOW)
    assert catch_up.period("while i was away", NOW, NOW - 5 * HOUR) == (NOW - 5 * HOUR, NOW) and catch_up.period("", NOW, None) == (NOW - DAY, NOW)


# --- More than one computer ------------------------------------------------------------------------

def test_two_computers_catch_each_other_up_through_one_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    both = tmp_path / "both"
    both.mkdir()
    desk, laptop = catch_up.Journal(), catch_up.Journal()
    desk.look([], NOW)
    desk.look([_row("here", "finished", NOW + 10, "Write the quote"), _row("relayed", "failed", NOW + 20, "Render the film", computer="LAPTOP")], NOW + 30)
    desk.share(both, "desk", NOW + 30)
    assert [row["title"] for row in json.loads((both / "catch-up" / "desk.json").read_text(encoding="utf-8"))["events"]] == ["Write the quote"]  # it speaks only for itself

    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "laptop"))
    monkeypatch.setenv("COMPUTERNAME", "LAPTOP")
    laptop.look([], NOW)
    laptop.look([_row("there", "failed", NOW + 20, "Render the film", session="private-to-the-laptop", link="http://127.0.0.1:1/x")], NOW + 30)
    laptop.share(both, "laptop", NOW + 30)
    story = laptop.story(NOW, now=NOW + 60, shared=both, host="laptop")
    assert [(one["title"], one["computer"]) for one in story["lines"]] == [("Render the film", ""), ("Write the quote", "DESK")]

    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COMPUTERNAME", "DESK")
    story = desk.story(NOW, now=NOW + 60, shared=both, host="desk")
    assert story["counts"]["failed"] == 1  # heard of twice, from Personal Command and from the laptop itself, and told once
    (film,) = [one for one in story["lines"] if one["computer"]]
    assert film["computer"] == "LAPTOP" and not film["session"] and not film["link"]  # neither would open anything here
    assert [(place["name"], place["here"]) for place in story["computers"]] == [("DESK", True), ("LAPTOP", False)]


def test_a_file_that_chaser_could_not_have_written_is_not_believed(tmp_path: Path) -> None:
    folder = tmp_path / "both" / "catch-up"
    folder.mkdir(parents=True)
    good = {"task": "a", "state": "finished", "title": "Real", "source": "codex", "at": NOW - 5}
    bad = [{**good, "state": "approved"}, {**good, "source": "not a name"}, {**good, "at": NOW + DAY}, {**good, "title": ""}, "words", {**good, "at": "soon"}]
    (folder / "laptop.json").write_text(json.dumps({"format": catch_up.FORMAT, "host": "laptop", "name": "<b>", "at": NOW, "events": [good, *bad]}), encoding="utf-8")
    (folder / "liar.json").write_text(json.dumps({"format": catch_up.FORMAT, "host": "desk", "at": NOW, "events": [good]}), encoding="utf-8")
    (folder / "broken.json").write_text("{", encoding="utf-8")
    rows, places = catch_up.Journal().others(tmp_path / "both", "desk", NOW)
    assert [row["title"] for row in rows] == ["Real"] and [place["name"] for place in places] == ["laptop"]


def test_it_stays_here_until_a_folder_is_shared_and_is_taken_back_when_it_stops(tmp_path: Path) -> None:
    both, journal, mind = tmp_path / "both", catch_up.Journal(), Watch()
    both.mkdir()
    journal.look([], NOW)
    journal.look([_row("here", "finished", NOW + 1)], NOW + 2)
    journal.share(mind.shared(), mind.host(), NOW + 3)
    assert list(both.iterdir()) == []
    mind.share(str(both))
    journal.share(mind.shared(), mind.host(), NOW + 3)
    assert (both / "catch-up" / f"{mind.host()}.json").is_file()
    mind.share("")
    assert not (both / "catch-up" / f"{mind.host()}.json").exists()


# --- The service -------------------------------------------------------------------------------------

@pytest.fixture
def runtime(tmp_path: Path) -> AgentRuntime:
    done = json.dumps({"thought": "Done.", "actions": [{"type": "final", "answer": "Done."}]})
    made = AgentRuntime(tmp_path / "data", toolbox=Toolbox(), reasoners=[ScriptedReasoner([done] * 4)])
    made.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    made.journal, made.mind = catch_up.Journal(), Watch()
    return made


def _finished(runtime: AgentRuntime, message: str, **more) -> str:
    made = runtime.create_session(message, reasoner_id="scripted", **more)["id"]
    deadline = time.monotonic() + 20
    while runtime.snapshot(made)["status"] != "finished":
        assert time.monotonic() < deadline, runtime.snapshot(made)["status"]
        time.sleep(0.02)
    return made


def test_chasers_own_tasks_are_in_it_and_a_private_one_never_is(runtime: AgentRuntime) -> None:
    runtime.journal.look([], time.time() - 5)
    shown = _finished(runtime, "Plan the launch")
    _finished(runtime, "Something private", private=True)
    story = catch_up.caught_up(runtime)
    assert [(one["title"], one["session"], one["label"]) for one in story["lines"]] == [("Plan the launch", shown, "Chaser")]
    assert "private" not in (runtime.journal.folder() / "journal.json").read_text(encoding="utf-8").casefold()


def test_the_keeper_looks_with_no_window_open_and_survives_a_bad_look(runtime: AgentRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[int] = []
    monkeypatch.setattr(catch_up, "LOOK_EVERY", 0.01)

    def standing(_runtime: AgentRuntime, _now: float) -> list:
        looks.append(1)
        if len(looks) == 2:
            raise OSError(1450, "Insufficient system resources")
        return []

    monkeypatch.setattr(catch_up, "standing", standing)
    beacons: list[str] = []
    monkeypatch.setattr(fleet_sync, "write_local_beacon", lambda _runtime=None, port=None, state="online": beacons.append(state))
    keeper = catch_up.Keeper(runtime, 1).start()
    deadline = time.monotonic() + 20
    while len(looks) < 5:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    keeper.stop()
    assert beacons[0] == "online" and "off" in beacons  # the other computers hear it leave, too


def test_the_routes_need_the_token_and_the_words_need_no_ai(tmp_path: Path, runtime: AgentRuntime) -> None:
    runtime.journal.here(time.time() - 2 * HOUR)
    runtime.journal.look([], time.time() - HOUR)
    _finished(runtime, "Plan the launch")
    token, _ = load_or_create_token(tmp_path / "data")
    server = create_server(data_dir=tmp_path / "data", token=token, port=0, agent=runtime)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def ask(method: str, path: str, body: dict | None = None, key: str = token) -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=20)
        connection.request(method, path, None if body is None else json.dumps(body), {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        reply = connection.getresponse()
        return reply.status, json.loads(reply.read() or b"{}")

    try:
        assert ask("GET", "/v1/agent/catch-up", key="0" * 64)[0] == 401
        status, story = ask("GET", "/v1/agent/catch-up")
        assert status == 200 and story["waiting"] and story["words"] == "1 task finished."
        before = len(runtime.list_sessions())
        status, said = ask("POST", "/v1/agent/watch/say", {"text": "what did I miss?"})
        assert status == 200 and said == {"did": "caught_up", "words": "1 task finished.", "open": "catchup", "when": ""} and len(runtime.list_sessions()) == before
        assert ask("POST", "/v1/agent/watch/say", {"text": "what happened to the launch"})[1]["did"] == "not_mine"
        ask("POST", "/v1/agent/catch-up/here", {})
        assert ask("GET", "/v1/agent/catch-up")[1]["waiting"]  # still there once you're back
        ask("POST", "/v1/agent/catch-up/done", {})
        assert not ask("GET", "/v1/agent/catch-up")[1]["waiting"]
        assert ask("GET", "/v1/agent/catch-up?when=today")[1]["counts"]["finished"] == 1  # and the page still has it
    finally:
        server.shutdown()
        server.server_close()


def test_the_first_press_on_the_card_is_not_lost() -> None:
    """A press begins by saying you're here, which asks again. The same answer must leave the button under it alone."""
    source = (Path(catch_up.__file__).parent / "console" / "catchup.js").read_text(encoding="utf-8")
    card = source.split("function card(story)")[1].split("const refresh")[0]
    assert card.index("says === drawn") < card.index("replaceChildren(el(")
