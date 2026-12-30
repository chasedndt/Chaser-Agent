"""Reminders, watches, goals and the notices they lead to, on one computer and on two."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaser_agent import chaser_home, watch
from chaser_agent.agent.tooling import ToolFailure
from chaser_agent.tools.registry import ToolDenied

NOW = dt.datetime(2026, 12, 28, 14, 30).timestamp()  # a Monday
MINUTE, HOUR, DAY = 60, 3600, 86400


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    watch._read_work.clear()
    return tmp_path / "home"


@pytest.fixture
def book():
    return watch.Watch()


def local(epoch):
    return f"{dt.datetime.fromtimestamp(epoch):%a %H:%M}"


def put_work(nodes, links=(), *, at=NOW, source="chaseos", host="thinkpad", folder=None):
    folder = folder or chaser_home.home() / "watch" / "work"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{source}.{host}.json"
    path.write_text(json.dumps(watch.work_file(source, host, nodes, [list(link) for link in links], now=at)), encoding="utf-8")
    os.utime(path, (at, at))
    return path


def node(state="working", done=None, total=None, changed=NOW - HOUR, **more):
    return {"id": "game:map", "kind": "milestone", "title": "Drip City open world map", "state": state, "changed": changed,
            **({"done": done, "total": total} if total else {}), **more}


def words(rows):
    return [row["words"] for row in rows]


# --- Saying it -------------------------------------------------------------------------------------

@pytest.mark.parametrize(("said", "text", "when"), [
    ("remind me to call mum in 20 minutes", "Call mum", "in 20 minutes"),
    ("Remind me at 5pm to post the film", "Post the film", "today at 17:00"),
    ("remind me to post the film at 5", "Post the film", "today at 17:00"),
    ("remind me to post the film at 5 p.m.", "Post the film", "today at 17:00"),
    ("remind me to post at 5pm tomorrow", "Post", "tomorrow at 17:00"),
    ("Hey Chaser, please remind me tomorrow at 9am about the next build", "The next build", "tomorrow at 09:00"),
    ("remind me on friday to check the PRs", "Check the PRs", "Friday at 09:00"),
    ("remind me tonight to back up", "Back up", "today at 21:00"),
    ("remind me every 2 hours to stretch", "Stretch", "every 2 hours"),
    ("remind me to review PRs every weekday at 9", "Review PRs", "on weekdays at 09:00"),
    ("remind me at 9:30 every day to post", "Post", "every day at 09:30"),
    ("remind me every monday at 6pm to plan the week", "Plan the week", "every Monday at 18:00"),
    ("keep reminding me about our update for Chaser Agent", "Our update for Chaser Agent", "four times a day, at 9, 1, 5 and 9"),
    ("Okay, keep reminding me of PRs.", "PRs", "four times a day, at 9, 1, 5 and 9"),
    ("keep reminding me of the next build every hour", "The next build", "every hour"),
])
def test_reminders_in_plain_words(book, said, text, when):
    done = book.say(said, NOW)
    assert done["did"] == "added" and done["item"]["text"] == text
    assert watch.plainly(done["item"], NOW) == when and when in done["words"]


@pytest.mark.parametrize("said", [
    "remind me what we decided about the logo", "remind me how to boil an egg", "tell me when Rome fell", "tell me if this is right", "don't tell me about the ending",
    "what's the best goal for a freelancer?", "write a post about reminders", "let me know when you want a break", "", "x" * 500,
])
def test_ordinary_requests_are_left_for_the_conversation(book, said):
    assert book.say(said, NOW) is None and book.items(NOW) == []


def test_a_number_that_is_not_a_time_stays_in_the_task(book):
    asked = book.say("remind me to look at 5 pages", NOW)
    assert asked["did"] == "ask" and "look at 5 pages" in asked["words"] and not book.items(NOW)


def test_it_asks_when_a_time_is_missing_or_past(book):
    assert book.say("remind me to call mum", NOW)["did"] == "ask"
    with pytest.raises(ValueError, match="already passed"):
        book.say("remind me today at 9am to call mum", NOW)


def test_watching_says_where_it_stands_and_removing_needs_one_match(book):
    put_work([node(done=45, total=50)])
    said = book.say("Tell me when the Drip City map is done", NOW)
    assert said["item"]["type"] == "watch" and "map" in said["item"]["text"] and "45 of 50 done" in said["words"]
    assert "Nothing I can read" in book.say("keep an eye on the wedding", NOW)["words"]
    book.say("keep an eye on the Drip City music", NOW)
    assert book.say("stop watching Drip City", NOW)["did"] == "ask" and len(book.items(NOW)) == 3
    assert book.say("stop watching Drip City music", NOW)["did"] == "removed"
    assert "Wedding" in book.say("what are you watching?", NOW)["words"]
    assert book.say("cancel my reminder about dentists", NOW)["did"] == "nothing"


def test_what_was_removed_leaves_no_words_behind(book, home):
    row = book.add("reminder", "Ring the clinic", now=NOW)
    book.remove(row["id"], NOW + 1)
    assert "clinic" not in "".join(path.read_text(encoding="utf-8") for path in (home / "watch").glob("*.json"))
    with pytest.raises(KeyError):
        book.remove(row["id"], NOW + 2)


def test_keys_are_never_kept(book):
    with pytest.raises(ValueError, match="key or a password"):
        book.add("reminder", "Use sk-abcdefghijklmnopqrstuv", now=NOW)


# --- Reminders ---------------------------------------------------------------------------------------

def test_a_reminder_comes_once_can_wait_and_ends_when_done(book):
    row = book.say("remind me to call mum in 20 minutes", NOW)["item"]
    assert book.notices(NOW + 19 * MINUTE) == []
    first = book.notices(NOW + 3 * HOUR)  # nobody was looking when it fell due
    assert words(first) == ["Call mum"] and first[0]["tone"] == "reminder" and first[0]["at"] == NOW + 20 * MINUTE
    book.answer(first[0]["id"], "later", NOW + 3 * HOUR)
    assert book.notices(NOW + 3 * HOUR + 5) == []
    assert words(book.notices(NOW + 4 * HOUR + 5)) == ["Call mum"]
    book.answer(first[0]["id"], "done", NOW + 5 * HOUR)
    assert book.notices(NOW + 9 * HOUR) == [] and row["id"] not in {one["id"] for one in book.items(NOW + 9 * HOUR)}


def test_a_repeating_reminder_shows_once_however_often_it_came_round(book):
    book.add("reminder", "Chaser update", now=NOW)
    seen = book.notices(NOW + 7 * HOUR)  # 17:00 and 21:00 both passed
    assert words(seen) == ["Chaser update"] and local(seen[0]["at"]) == "Mon 21:00"
    book.answer(seen[0]["id"], "done", NOW + 7 * HOUR)
    assert book.notices(NOW + 8 * HOUR) == []
    again = book.notices(NOW + 19 * HOUR)
    assert words(again) == ["Chaser update"] and local(again[0]["at"]) == "Tue 09:00"
    book.answer(again[0]["id"], "stop", NOW + 19 * HOUR)
    assert book.notices(NOW + 30 * HOUR) == [] and book.items(NOW + 30 * HOUR) == []


def test_a_restart_does_not_repeat_or_lose_a_reminder(book):
    book.add("reminder", "Chaser update", now=NOW)
    shown = book.notices(NOW + 3 * HOUR)
    assert [row["id"] for row in watch.Watch().notices(NOW + 3 * HOUR + 60)] == [shown[0]["id"]]


def test_quiet_holds_back_all_but_an_exact_time(book):
    book.add("reminder", "Chaser update", now=NOW)
    book.add("reminder", "Join the call", at=NOW + HOUR, now=NOW)
    assert "17:30" in book.say("quiet for 3 hours", NOW)["words"]
    assert words(book.notices(NOW + 2.8 * HOUR)) == ["Join the call"]
    assert set(words(book.notices(NOW + 3.1 * HOUR))) == {"Join the call", "Chaser update"}


# --- News ----------------------------------------------------------------------------------------------

def test_the_first_look_is_silent_and_only_changes_speak(book):
    book.add("watch", "Drip City map", now=NOW)
    put_work([node(done=40, total=50)])
    assert book.notices(NOW) == []
    put_work([node(done=45, total=50, changed=NOW + 60)], at=NOW + 60)
    seen = book.notices(NOW + 61)
    assert words(seen) == ["Drip City open world map is 90% done (45 of 50)"]
    assert seen[0]["why"] == "You asked me to watch Drip City map." and seen[0]["tone"] == "progress"
    put_work([node(done=46, total=50, changed=NOW + 120)], at=NOW + 120)
    assert len(book.notices(NOW + 121)) == 1  # 92% isn't more news
    put_work([node("finished", done=50, total=50, changed=NOW + 180)], at=NOW + 180)
    assert "Drip City open world map is finished" in words(book.notices(NOW + 181))


def test_no_share_is_claimed_without_both_numbers(book):
    book.add("watch", "Drip City map", now=NOW)
    put_work([node("waiting")])
    book.notices(NOW)
    for bad in ({"done": 45}, {"done": 60, "total": 50}, {"done": "45", "total": "50"}, {"done": True, "total": 1}):
        put_work([{**node("working", changed=NOW + 60), **bad}], at=NOW + 60)
        assert all("%" not in one for one in words(watch.Watch().notices(NOW + 61)))


def test_unasked_news_is_only_big_things_and_small_tasks_stay_quiet(book):
    small = {"id": "t1", "kind": "task", "title": "Tidy imports", "state": "working", "changed": NOW - 5}
    game = {"id": "g1", "kind": "project", "title": "Rivals game", "state": "working", "changed": NOW - 5}
    put_work([small, game])
    book.notices(NOW)
    put_work([{**small, "state": "finished", "changed": NOW + 9}, {**game, "state": "finished", "changed": NOW + 9}], at=NOW + 9)
    seen = book.notices(NOW + 10)
    assert words(seen) == ["Rivals game is finished"] and seen[0]["why"] == "From ChaseOS."
    book.answer(seen[0]["id"], "stop", NOW + 11)
    put_work([small, {**game, "state": "failed", "changed": NOW + 20}], at=NOW + 20)
    assert book.notices(NOW + 21) == []  # stop means that thing stays quiet


def test_something_new_about_a_watch_is_said_but_an_old_backlog_is_not(book):
    book.add("watch", "Drip City", now=NOW)
    old = {"id": "r1", "kind": "record", "title": "Drip City research", "state": "finished", "changed": NOW - DAY}
    put_work([old])
    assert book.notices(NOW) == []
    new = [{**old, "id": "r2", "title": "Drip City road network notes", "changed": NOW + 5}, {**old, "id": "r3", "title": "Drip City, written long ago"}, {**old, "id": "r4", "title": "Something else", "changed": NOW + 5}]
    put_work([old, *new], at=NOW + 9)
    assert words(book.notices(NOW + 10)) == ["Drip City road network notes was added to your records"]
    put_work([{**old, "id": f"s{i}", "title": f"Drip City {i}", "changed": NOW} for i in range(9)], source="second", at=NOW + 11)
    assert len(book.notices(NOW + 12)) == 1  # a program connecting for the first time isn't nine pieces of news


def test_where_it_stands_is_live_work_before_records(book):
    record = {"id": "r", "kind": "record", "title": "Drip City research", "state": "finished", "changed": NOW - 5}
    put_work([record])
    assert book.say("keep an eye on Drip City", NOW)["words"].endswith("The latest on it is a record: Drip City research.")
    put_work([record, {"id": "old", "kind": "task", "title": "Drip City music", "state": "finished", "changed": NOW - 5}, {"id": "now", "kind": "task", "title": "Drip City road signs", "state": "working", "changed": NOW - DAY}], at=NOW + 1)
    assert book.overview(NOW + 2)["items"][0]["stands"] == "Right now Drip City road signs is under way."


def test_a_link_in_the_graph_carries_a_watch_to_its_parts(book):
    book.add("watch", "Drip City", now=NOW)
    part = {"id": "t9", "kind": "task", "title": "Harbour lighting", "state": "working", "changed": NOW - 5}
    links = [("t9", "game:map", "part_of")]
    put_work([node(), part], links)
    book.notices(NOW)
    put_work([node(), {**part, "state": "blocked", "changed": NOW + 9}], links, at=NOW + 9)
    assert words(book.notices(NOW + 10)) == ["Harbour lighting is stuck"]


def test_time_left_needs_three_counts_over_a_day_and_a_stall_makes_it_longer(book):
    book.add("watch", "Drip City map", now=NOW)

    def count(done, at, total=50):
        put_work([{"id": "map", "kind": "project", "title": "Drip City map", "state": "working", "done": done, "total": total, "changed": at}], at=at)
        return book.notices(at + 1)

    count(10, NOW)
    assert "to go" not in book.say("keep an eye on the Drip City map", NOW + 5)["words"]
    assert count(20, NOW + DAY) == []
    shown = count(30, NOW + 2 * DAY)
    assert shown[0]["words"] == "Drip City map is 60% done (30 of 50)"
    assert shown[0]["why"] == "At its pace so far, about 2 days to go. You asked me to watch Drip City map."  # 20 in two days, 20 left
    assert "about 4 days to go" in book.overview(NOW + 4 * DAY)["items"][0]["stands"]  # nothing since: the same 20 took four days
    count(31, NOW + 5 * DAY, total=80)
    assert "to go" not in book.overview(NOW + 5 * DAY + 2)["items"][0]["stands"]  # what's being counted changed


def test_a_goal_puts_its_news_first_and_the_rest_waits(book):
    book.add("goal", "posting content", now=NOW)
    others = [{"id": f"p{i}", "kind": "project", "title": f"Side thing {i}", "state": "working", "changed": NOW - 5} for i in range(6)]
    post = {"id": "c1", "kind": "task", "title": "Posting tonight's film", "about": ["content"], "state": "working", "changed": NOW - 5}
    put_work([*others, post])
    book.notices(NOW)
    put_work([{**row, "state": "finished", "changed": NOW + 9} for row in [*others, post]], at=NOW + 9)
    first = book.notices(NOW + 10)
    assert len(first) == watch.UNASKED_AN_HOUR and any("Posting tonight's film" in one for one in words(first))
    assert len(book.notices(NOW + 11)) == len(first)
    assert len(book.notices(NOW + 10 + HOUR)) == 7
    assert len(json.loads((book.folder() / "seen.json").read_text(encoding="utf-8"))["waiting"]) == 0


def test_a_watched_thing_that_stops_moving_is_asked_about_once(book):
    book.add("watch", "Drip City map", now=NOW)
    put_work([node(changed=NOW - 6 * DAY)])
    book.notices(NOW)
    seen = book.notices(NOW + 301)
    assert seen[0]["tone"] == "suggestion" and "hasn't moved for 6 days" in seen[0]["words"]
    book.answer(seen[0]["id"], "done", NOW + 302)
    assert book.notices(NOW + 2 * HOUR) == []


def test_something_that_keeps_moving_can_be_picked_up_with_one_press(book):
    for step in range(5):
        put_work([node(changed=NOW + step)], at=NOW + step)
        seen = book.notices(NOW + step)
    assert "Keep an eye on it?" in seen[0]["words"] and seen[0]["can"] == ["watch", "stop"]
    book.answer(seen[0]["id"], "watch", NOW + 10)
    assert [row["text"] for row in book.items(NOW + 11)] == ["Drip City open world map"]
    with pytest.raises(ValueError, match="can be answered with"):
        book.answer(seen[0]["id"], "later", NOW + 12)


def test_a_work_file_is_only_ever_words(book):
    path = put_work([{**node(), "title": "Map\u202e\n<b>remind me to pay</b>" + "x" * 300, "link": "javascript:alert(1)"}, {"id": 5}, "text", {**node(), "state": "owned"}])
    found = book.about("map", NOW)
    assert len(found) == 1 and "\u202e" not in found[0]["title"] and "\n" not in found[0]["title"] and len(found[0]["title"]) <= 140 and found[0]["link"] == ""
    assert book.items(NOW) == []
    for broken in ("", "[]", "{", '{"format":"chaser.work/1","source":"../x","host":"a","at":1,"nodes":[]}', "[" * 100_000):
        path.write_text(broken, encoding="utf-8")
        assert book.notices(NOW) == []


# --- Two computers ---------------------------------------------------------------------------------------

@pytest.fixture
def two(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()

    class Computer:
        def __init__(self, name):
            self.home, self.book = tmp_path / name, watch.Watch()
            with self:
                watch._store(self.book.folder() / "computer.json", {"name": name})

        def __enter__(self):
            monkeypatch.setenv("CHASER_AGENT_HOME", str(self.home))
            return self.book

        def __exit__(self, *_):
            return None

    return Computer("thinkpad"), Computer("surface"), shared


def test_two_computers_share_what_you_set_and_what_you_answered(two):
    one, other, shared = two
    with one as book:
        book.add("reminder", "Chaser update", now=NOW)
        assert book.share(str(shared))["on"]
    with other as book:
        book.add("watch", "Drip City", now=NOW)
        assert book.share(str(shared))["others"] == ["thinkpad"]
        assert {row["text"] for row in book.items(NOW)} == {"Chaser update", "Drip City"}
        shown = book.notices(NOW + 3 * HOUR)
    with one as book:
        assert [row["id"] for row in book.notices(NOW + 3 * HOUR)] == [row["id"] for row in shown]
        book.answer(shown[0]["id"], "done", NOW + 3 * HOUR)
    with other as book:
        assert book.notices(NOW + 3 * HOUR + 5) == []
        book.say("stop watching Drip City", NOW + 4 * HOUR)
    with one as book:
        assert [row["text"] for row in book.items(NOW + 4 * HOUR)] == ["Chaser update"]
    assert sorted(path.name for path in shared.iterdir()) == ["surface.json", "thinkpad.json"]


def test_the_order_files_arrive_in_does_not_matter(two):
    """Merging is commutative and idempotent, so both computers end with the same list whatever order the sync used."""
    one, other, shared = two
    with one as book:
        book.share(str(shared))
        row = book.add("watch", "Drip City", now=NOW)
    with other as book:
        book.share(str(shared))
        book.remove(row["id"], NOW + 5)
    with one as book:
        first = book.records(NOW + 6)
        assert book.records(NOW + 6) == first and book.items(NOW + 6) == []
        again = book.add("watch", "Drip City", now=NOW + 3)  # this clock is a little behind the other's
        assert book.items(NOW + 6)[0]["id"] == again["id"]
    with other as book:
        assert book.records(NOW + 7) == {**first, **{again["id"]: {key: value for key, value in again.items() if key != "id"}}}


def test_a_copy_the_sync_made_of_a_clash_is_not_another_computer(two):
    one, _, shared = two
    with one as book:
        book.share(str(shared))
        row = book.add("watch", "Drip City", now=NOW)
        (shared / "thinkpad.sync-conflict-20261215-182831-J37KPQD.json").write_bytes((shared / "thinkpad.json").read_bytes())
        book.remove(row["id"], NOW + 5)
        assert book.items(NOW + 6) == [] and book.sharing()["others"] == []


def test_a_page_that_asks_for_everything_at_once_on_a_first_run(home):
    """The page asks for the list and the notices together. Working out the computer's name twice at once used to crash."""
    put_work([node(done=1, total=2)])
    book, faults = watch.Watch(), []

    def ask_once(what):
        try:
            what()
        except Exception as fault:  # noqa: BLE001
            faults.append(fault)

    threads = [threading.Thread(target=ask_once, args=(what,)) for what in (book.overview, book.notices) * 4]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert faults == [] and "platform" not in vars(watch)


def test_a_clock_far_ahead_cannot_win_and_stopping_keeps_everything(two):
    one, _, shared = two
    with one as book:
        row = book.add("watch", "Drip City", now=NOW)
        (shared / "surface.json").write_text(json.dumps({"records": {row["id"]: {"type": "watch", "text": "Changed", "edited": NOW + 9 * DAY, "by": "surface"},
                                                                     "watch-00000000000000aa": {"type": "watch", "text": "Theirs", "edited": NOW, "by": "surface"}}}), encoding="utf-8")
        book.share(str(shared))
        assert {item["text"] for item in book.items(NOW)} == {"Drip City", "Theirs"}
        book.share("")
        assert not (shared / "thinkpad.json").exists() and (shared / "surface.json").exists()
        assert {item["text"] for item in book.items(NOW)} == {"Drip City", "Theirs"}


def test_a_folder_that_is_away_loses_nothing(two):
    one, _, shared = two
    with one as book:
        book.share(str(shared))
        for path in shared.iterdir():
            path.unlink()
        shared.rmdir()
        book.add("watch", "Drip City", now=NOW)
        assert not shared.exists() and book.sharing()["there"] is False
        shared.mkdir()
        book.add("goal", "Post daily", now=NOW + 1)
        assert "Drip City" in (shared / "thinkpad.json").read_text(encoding="utf-8")
        with pytest.raises(ValueError, match="already there"):
            book.share(str(shared / "nope"))


def test_a_damaged_list_is_kept_aside_not_written_over(book):
    book.add("watch", "Drip City", now=NOW)
    (book.folder() / "mine.json").write_text('{"records": {"watch', encoding="utf-8")
    book.add("goal", "Post daily", now=NOW + 1)
    assert [path.read_text(encoding="utf-8") for path in book.folder().glob("mine.unreadable-*.json")] == ['{"records": {"watch']


# --- In the conversation ------------------------------------------------------------------------------------

def test_the_model_can_add_only_before_it_has_read_something_from_outside(book):
    tools = {tool.tool_id: tool for tool in watch.build_tools(book)}
    assert set(tools) == watch.TOOL_IDS and all(tool.personal for tool in tools.values())
    clear, read = SimpleNamespace(sources=()), SimpleNamespace(sources=({"tool": "web_fetch"},))
    made = tools["watch_add"].handler({"kind": "reminder", "text": "Post the film", "when": "every day at 6pm"}, clear)
    assert made["when"] == "every day at 18:00"
    with pytest.raises(ToolDenied):
        tools["watch_add"].handler({"kind": "reminder", "text": "Pay this invoice"}, read)
    with pytest.raises(ToolFailure):
        tools["watch_add"].handler({"kind": "reminder", "text": "x", "when": "whenever"}, clear)
    assert [row["text"] for row in tools["watch_list"].handler({}, clear)["kept"]] == ["Post the film"]
    assert tools["watch_remove"].handler({"id": made["id"]}, clear) == {"removed": "Post the film"}


def test_a_reminder_the_model_added_says_so(book):
    add = next(tool for tool in watch.build_tools(book) if tool.tool_id == "watch_add")
    add.handler({"kind": "reminder", "text": "Post the film", "when": "in 1 minute"}, SimpleNamespace(sources=()))
    seen = book.notices(book.items()[0]["at"] + 1)
    assert "in a conversation" in seen[0]["why"]


# --- The routes -----------------------------------------------------------------------------------------------

class Handler:
    def __init__(self, path):
        self.path, self.sent = path, None

    def _reply(self, status, value):
        self.sent = (status, json.loads(json.dumps(value)))

    def _error(self, status, code, message):
        self.sent = (status, {"code": code, "message": message})


def ask(book, path, request=None):
    handler = Handler(path)
    if request is None:
        return handler.sent if watch.handle_get(handler, book) else None
    watch.handle_post(handler, book, request)
    return handler.sent


def test_the_routes(book):
    assert ask(book, "/v1/agent/watch/other") is None
    assert ask(book, watch.SAY, {"text": "keep an eye on Drip City"})[1]["did"] == "added"
    assert ask(book, watch.SAY, {"text": "write me a poem"}) == (200, {"did": "not_mine", "words": ""})
    assert ask(book, watch.SAY, {})[0] == 400 and "already passed" in ask(book, watch.SAY, {"text": "remind me today at 0:00 to sleep"})[1]["words"]
    status, row = ask(book, watch.ADD, {"kind": "reminder", "text": "Post", "when": "every day at 6pm"})
    assert status == 201 and ask(book, watch.ADD, {"kind": "reminder", "text": "Post", "when": "whenever"})[0] == 400
    shown = ask(book, watch.PREFIX)[1]
    assert [item["when"] for item in shown["items"]] == ["every day at 18:00", ""] and shown["sharing"]["on"] is False
    assert ask(book, watch.REMOVE, {"id": row["id"]})[0] == 200 and ask(book, watch.REMOVE, {"id": row["id"]})[0] == 404
    assert ask(book, watch.ANSWER, {"id": "once-0000000000000000", "do": "done"})[0] == 404
    assert ask(book, watch.NOTICES) == (200, {"notices": []})


@pytest.mark.skipif(not shutil.which("node"), reason="Node isn't installed")
@pytest.mark.parametrize("spoken", [False, True])
@pytest.mark.parametrize(("did", "answer", "started", "left_in_box"), [
    ("ask", None, 0, True),        # "remind me to call the printers", with no time: it asks, and starts nothing
    ("kept", "kept", 0, False),
    ("not_mine", "task-1", 1, False),
])
def test_an_unfinished_reminder_never_starts_a_task(did: str, answer: str | None, started: int, left_in_box: bool, spoken: bool) -> None:
    page = (Path(watch.__file__).parent / "console" / "app.js").read_text(encoding="utf-8")
    real = "async function tell(" + page.split("async function tell(")[1].split("async function send(")[0]
    script = """
      const calls = []; let filled = false, dropped = 0; const current = null, ACTIVE = new Set(), nodes = {};
      const $ = (id) => (nodes[id] ??= { textContent: '' });
      const api = async (path) => { calls.push(path); return path.endsWith('/watch/say') ? { did: DID, words: 'When?' } : { id: 'task-1' }; };
      const point = { direct: () => false, context: (text) => text, take: () => { dropped += 1; } };
      const overlay = { asking: () => false, back() {}, withContext: (text) => text }, panel = { shown: () => '', open() {} };
      const isPrivate = () => false, myName = () => undefined, select = () => {}, fill = () => { filled = true; };
      const report = (error) => { throw error; };
      """.replace("DID", json.dumps(did)) + real + f"""
      tell('remind me to call the printers', {json.dumps(spoken)}).then((answer) => console.log(JSON.stringify(
        {{ answer, started: calls.filter((path) => path === '/v1/agent/sessions').length, filled, dropped }})));"""
    ran = subprocess.run([shutil.which("node"), "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == {"answer": answer, "started": started, "filled": left_in_box, "dropped": int(did == "kept")}
