"""Pointing Chaser at something in another program: who is connected, what's under the pointer, and passing on what you send.

The other program is a small one written here. It answers as the contract says, and can be told to be slow, wrong or gone.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from chaser_agent import attention, companions
from chaser_agent.agent import AgentRuntime, Toolbox, WorkflowSpec
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.local_acl import InsecureRuntimePath
from chaser_agent.local_http import create_server, load_or_create_token

TOKEN = "d" * 64
SESSION = {"id": "s:1/é", "kind": "session", "label": "Shop front", "agent": "Codex", "state": "working", "rect": [100, 200, 300, 40], "can": ["context", "instruct"], "why_not": ""}
WALL = {"id": "t:9", "kind": "tab", "label": "Orders", "agent": "", "state": "", "rect": [0, 0, 2000, 1000], "can": ["context"], "why_not": "It can only be read"}
HIDDEN = {"id": "f:2", "kind": "file", "label": "notes.md", "rect": None, "can": ["context"]}


class Fake:
    """The other program. `heard` is everything it was asked, `acted` is what it really did."""

    def __init__(self, folder: Path, source: str = "desk", port: int = 0) -> None:
        self.token, self.rows, self.wait, self.status = TOKEN, [SESSION, WALL, HIDDEN], 0.0, 200
        self.answer = {"state": "delivered", "words": "Codex has it", "link": "http://127.0.0.1:4000/s/1"}
        self.heard: list[tuple[str, str, dict, dict]] = []
        self.acted: dict[str, tuple[str, str]] = {}
        self.source, self.path = source, folder / f"{source}.json"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def _do(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else {}
                parts = urlsplit(self.path)
                fake.heard.append((self.command, parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()} or body, dict(self.headers)))
                time.sleep(fake.wait)
                status, value = fake.reply(self.command, parts, body, self.headers.get("Authorization"))
                data = value if isinstance(value, bytes) else json.dumps(value).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            do_GET = do_POST = _do

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.pair()

    def reply(self, method: str, parts, body: dict, key: str | None):
        if key != f"Bearer {self.token}":
            return 401, {"error": "token"}
        if self.status != 200:
            return self.status, {"error": "as told"}
        if parts.path == "/companion/v1/targets":
            return 200, {"targets": self.rows} if not isinstance(self.rows, bytes) else self.rows
        if method == "POST":
            asked = body["target_id"], body["text"]
            if self.acted.setdefault(body["request_id"], asked) != asked:
                return 409, {"error": "another request"}
        return 200, self.answer

    def pair(self, **change: object) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        value = {"source": self.source, "label": "My desk", "url": f"http://127.0.0.1:{self.server.server_port}", "token": self.token, "version": 1}
        self.path.write_text(json.dumps({**value, **change}), encoding="utf-8")

    def beat(self, at: float) -> None:
        attention.beat_file(self.source).write_text(json.dumps({"source": self.source, "at": at, "every": 10}), encoding="utf-8")

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CHASER_AGENT_HOME", str(home))
    monkeypatch.setattr(companions, "assert_private_runtime_path", lambda _path: None)
    monkeypatch.setattr(companions, "_sent", companions._Sent())
    for limit in ("POINT_WAIT", "LIST_WAIT", "SEND_WAIT"):
        monkeypatch.setattr(companions, limit, 30.0)  # this computer may be busy; the real limit has a test of its own
    return home


@pytest.fixture
def fake(own_home: Path):
    made = Fake(own_home / "companions")
    yield made
    made.stop()


def _send(text: str = "Run the tests", number: str = "request-0001", target: str = SESSION["id"], origin: str = "typed") -> dict:
    return companions.instruct("desk", target, text, number, origin, "Shop front")


def _until(true, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.02)


# --- Who is connected ----------------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"url": "http://example.com:4000"}, {"url": "https://127.0.0.1:4000"}, {"url": "http://127.0.0.1:4000/elsewhere"}, {"url": "http://127.0.0.1:4000@evil.test"}, {"url": "http://localhost:4000"},
    {"url": "http://127.0.0.1:99999"}, {"url": None}, {"token": "short"}, {"token": "x" * 30 + "\r\nHost: evil"}, {"version": 2}, {"source": "other"}, {"source": "chaser"}])
def test_only_a_program_on_this_computer_with_a_proper_file_is_connected(fake: Fake, change: dict) -> None:
    assert [one.source for one in companions.connected()] == ["desk"]
    fake.pair(**change)
    assert companions.connected() == [] and companions.targets() == []


def test_a_file_other_people_can_read_is_not_trusted(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_path: Path) -> None:
        raise InsecureRuntimePath("others can read it")

    monkeypatch.setattr(companions, "assert_private_runtime_path", refuse)
    assert companions.connected(again=True) == [] and fake.heard == []
    monkeypatch.setattr(companions, "assert_private_runtime_path", lambda _path: None)
    monkeypatch.setattr(companions, "REFUSED_FOR", 0.0)
    assert [one.source for one in companions.connected()] == ["desk"]  # made private afterwards, which leaves its time as it was


def test_the_token_never_shows(fake: Fake) -> None:
    fake.beat(time.time())
    seen = repr(companions.connected()) + json.dumps([companions.connections(), companions.targets(), _send(), companions.sent()])
    assert TOKEN not in seen and "Run the tests" not in json.dumps(companions.sent())
    assert not any(TOKEN in path.read_text(encoding="utf-8") for path in fake.path.parent.parent.rglob("*") if path.is_file() and path != fake.path)
    assert all("Origin" not in headers for *_, headers in fake.heard)  # it refuses anything that came from a web page


def test_a_program_that_goes_quiet_says_so_and_since_when(fake: Fake) -> None:
    assert companions.connections() == [{"source": "desk", "label": "My desk", "state": "silent", "heard": None}]
    fake.beat(1000.0)
    assert companions.connections(now=1040.0)[0]["state"] == "connected"
    assert companions.connections(now=1100.0)[0] == {"source": "desk", "label": "My desk", "state": "silent", "heard": 1000.0}


def test_disconnecting_forgets_all_of_it_and_nothing_else(fake: Fake) -> None:
    fake.beat(time.time())
    attention.report("codex", "one", "working", "Working in shop", via="desk")
    attention.report("codex", "two", "question", "Its own")
    assert companions.disconnect("desk") is True and companions.disconnect("../settings") is False
    assert list(fake.path.parent.iterdir()) == [] and [row["title"] for row in attention.reported()] == ["Its own"]


def test_a_new_token_is_picked_up_when_the_old_one_is_refused(fake: Fake) -> None:
    assert len(companions.targets()) == 3
    stamp = fake.path.stat()
    fake.token = "e" * 64
    fake.pair()
    import os

    os.utime(fake.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))  # the file looks the same as before
    assert len(companions.targets()) == 3 and _send()["state"] == "delivered"


# --- What's under the pointer --------------------------------------------------------------------

def test_the_best_match_under_the_point_comes_first_and_its_id_is_kept_as_it_came(fake: Fake) -> None:
    found = companions.targets((150, 220))
    assert [(row["id"], row["label"], row["can"]) for row in found] == [(SESSION["id"], "Shop front", ["instruct", "context"]), ("t:9", "Orders", ["context"])]
    assert found[0]["rect"] == [100, 200, 300, 40] and found[0]["from"] == "My desk" and found[1]["why_not"] == "It can only be read"
    assert [row["id"] for row in companions.targets((150, 500))] == ["t:9"]  # the session isn't there, whatever it said
    assert fake.heard[0][1:3] == ("/companion/v1/targets", {"x": "150", "y": "220"})
    companions.targets((-5, 220), end=True)
    assert fake.heard[-1][2] == {"x": "-5", "y": "220", "end": "1"}


def test_without_a_point_everything_can_be_chosen(fake: Fake) -> None:
    assert [(row["label"], row["rect"]) for row in companions.targets()] == [("Shop front", [100, 200, 300, 40]), ("Orders", [0, 0, 2000, 1000]), ("notes.md", None)]


def test_a_slow_program_is_left_out_in_time(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(companions, "POINT_WAIT", 0.15)
    fake.wait = 8.0
    began = time.monotonic()
    assert companions.targets((150, 220)) == []
    assert time.monotonic() - began < 6  # it didn't wait for the answer
    fake.wait = 0.0
    monkeypatch.setattr(companions, "POINT_WAIT", 30.0)
    assert companions.look((5000, 5000)) == ([], False)  # nothing there, which isn't the same as no answer
    fake.stop()
    assert companions.look((150, 220)) == ([], True)


def test_letting_go_waits_for_a_late_answer_and_says_when_it_never_came(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(companions, "LIST_WAIT", 30.0)
    fake.wait = 0.6
    rows, late = companions.look((150, 220), settle=True)
    assert [row["id"] for row in rows][:1] == [companions.look()[0][0]["id"]] and not late
    monkeypatch.setattr(companions, "LIST_WAIT", 0.1)
    assert companions.look((150, 220), settle=True) == ([], True)


def test_a_program_you_closed_does_not_leave_every_drop_unsure(fake: Fake) -> None:
    fake.beat(time.time() - 24 * 60 * 60)
    fake.stop()
    assert companions.look((150, 220), settle=True) == ([], False)


@pytest.mark.parametrize("rows", [b"not json", b"[]", b"{}", b"x" * 300_000, "text", [None, 7, {"kind": "session"}], [{**SESSION, "kind": "wallet"}], [{**SESSION, "id": ""}], [{**SESSION, "label": "\u200b"}]], ids=range(9))
def test_an_answer_that_makes_no_sense_is_no_answer(fake: Fake, rows: object) -> None:
    fake.rows = rows
    assert companions.targets() == []


def test_what_it_says_is_cleaned_and_a_silly_place_is_no_place(fake: Fake) -> None:
    fake.rows = [{**SESSION, "label": "Shop\u202e\n\x1b[31m " + "x" * 300, "rect": [0, 0, float(10 ** 9), 5], "can": ["instruct", "approve", 3]}, {**SESSION, "rect": [1, 2, "3", 4]}]
    one, two = companions.targets()
    assert one["label"].isprintable() and len(one["label"]) == 120 and one["rect"] is None and two["rect"] is None and one["can"] == ["instruct"]


def test_what_happens_to_your_words_there_is_passed_on(fake: Fake) -> None:
    fake.rows = [{**SESSION, "reach": "board", "note": "It can't take a message in an open session,\u202e\n so this goes on a board."}, {**WALL, "reach": "straight in", "note": ["no"]}, HIDDEN]
    first, second, third = companions.targets()
    assert (first["reach"], first["note"]) == ("board", "It can't take a message in an open session, so this goes on a board.")
    assert second["reach"] == "" and (third["reach"], third["note"]) == ("", "")  # only the four it can say, and nothing when it says nothing


def test_a_program_that_has_closed_is_simply_not_there(own_home: Path) -> None:
    gone = Fake(own_home / "companions")
    gone.stop()
    assert companions.targets((150, 220)) == [] and companions.targets() == []


# --- Passing on what you send --------------------------------------------------------------------

def test_what_you_send_arrives_whole_and_its_answer_comes_back(fake: Fake) -> None:
    said = _send("Run the tests\nthen tell me", origin="voice")
    assert (said["state"], said["words"], said["link"], said["target"]) == ("delivered", "Codex has it", "http://127.0.0.1:4000/s/1", "Shop front")
    assert fake.heard[-1][:3] == ("POST", "/companion/v1/instruct", {"target_id": SESSION["id"], "text": "Run the tests\nthen tell me", "request_id": "request-0001", "origin": "voice"})


@pytest.mark.parametrize("state", ["queued", "needs_approval", "not_delivered"])
def test_nothing_is_called_delivered_unless_it_was(fake: Fake, state: str) -> None:
    fake.answer = {"state": state, "words": "As it says", "link": "javascript:alert(1)"}
    assert (_send()["state"], _send()["link"]) == (state, "")


def test_the_same_number_never_acts_twice(fake: Fake) -> None:
    assert _send()["state"] == _send()["state"] == "delivered" and len(fake.acted) == 1
    other = _send("Delete everything")
    assert other["state"] == "not_delivered" and "nothing was done" in other["words"] and fake.acted["request-0001"][1] == "Run the tests"
    assert [row["state"] for row in companions.sent()] == ["delivered"]  # the first still stands


@pytest.mark.parametrize("status, state", [(401, "not_delivered"), (400, "not_delivered"), (404, "not_delivered"), (500, "unknown"), (302, "unknown")])
def test_a_refusal_is_not_a_delivery_and_a_fault_is_not_a_refusal(fake: Fake, status: int, state: str) -> None:
    fake.status = status
    assert _send()["state"] == state


def test_an_answer_outside_the_four_is_not_believed(fake: Fake) -> None:
    fake.answer = {"state": "approved", "words": "Trust me"}
    said = _send()
    assert said["state"] == "unknown" and "hasn't confirmed" in said["words"] and "Trust me" not in said["words"]


def test_nobody_there_means_it_was_never_sent(own_home: Path) -> None:
    gone = Fake(own_home / "companions")
    gone.stop()
    assert _send()["state"] == "not_delivered"
    gone.path.unlink()
    assert "isn't connected" in _send(number="request-0002")["words"]


def test_an_answer_that_never_comes_is_asked_about_again(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(companions, "SEND_WAIT", 0.3)
    fake.wait = 1.0
    assert _send()["state"] == "unknown"
    fake.wait = 0.0
    monkeypatch.setattr(companions, "FOLLOW_EVERY", 0.0)
    _until(lambda: companions.sent("request-0001")[0]["state"] == "delivered")
    assert [(row["words"], row["title"], row["state"]) for row in companions.news()] == [("Delivered", "Shop front", "finished")]
    assert fake.heard[-1][:3] == ("GET", "/companion/v1/instruct", {"request_id": "request-0001"})


def test_what_waited_is_news_when_it_settles_and_what_went_straight_through_is_not(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(companions, "FOLLOW_EVERY", 0.0)
    _send()
    fake.answer = {"state": "queued", "words": "Starting it", "link": ""}
    _send("Another", number="request-0002")
    assert companions.news() == []
    fake.answer = {"state": "not_delivered", "words": "It wouldn't start", "link": ""}
    _until(lambda: [(row["words"], row["state"]) for row in companions.news()] == [("Not delivered", "failed")])
    monkeypatch.setattr(companions, "_sent", companions._Sent())  # a restart remembers how things stood
    assert {row["request_id"]: row["state"] for row in companions.sent()} == {"request-0001": "delivered", "request-0002": "not_delivered"}


@pytest.mark.parametrize("change", [{"text": "  "}, {"text": "x" * 20_001}, {"number": "no"}, {"number": "a b c d e f"}, {"target": ""}, {"origin": "agent"}], ids=range(6))
def test_an_unfinished_request_is_refused_before_it_leaves(fake: Fake, change: dict) -> None:
    with pytest.raises(ValueError):
        _send(**change)
    assert fake.heard == []


# --- Over HTTP -----------------------------------------------------------------------------------

@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    runtime = AgentRuntime(tmp_path / "data", toolbox=Toolbox(), reasoners=[ScriptedReasoner([])])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    token, _ = load_or_create_token(tmp_path / "data")
    server = create_server(data_dir=tmp_path / "data", token=token, port=0, agent=runtime)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def call(method: str, path: str, body: dict | None = None, key: str | None = token) -> tuple[int, dict]:
        link = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=20)
        headers = {"Host": f"127.0.0.1:{server.server_port}", "Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
        link.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        reply = link.getresponse()
        result = reply.status, json.loads(reply.read())
        link.close()
        return result

    yield call
    server.shutdown()
    server.server_close()


def test_the_page_can_point_send_and_disconnect_but_only_with_the_token(served, fake: Fake) -> None:
    fake.beat(time.time())
    message = {"source": "desk", "target_id": SESSION["id"], "target": "Shop front", "text": "Run the tests", "request_id": "request-0001", "origin": "typed"}
    assert served("GET", companions.TARGETS, key=None)[0] == 401 and served("POST", companions.INSTRUCT, message, key=None)[0] == 401 and fake.heard == []
    assert served("GET", companions.TARGETS + "?x=150&y=220")[1]["targets"][0]["label"] == "Shop front"
    assert served("GET", companions.TARGETS + "?x=here&y=220")[0] == 400
    assert served("POST", companions.INSTRUCT, message)[1]["state"] == "delivered"
    assert served("POST", companions.INSTRUCT, {**message, "request_id": 7})[0] == 400
    assert served("GET", companions.SENT + "?request_id=request-0001")[1]["sent"][0]["state"] == "delivered"
    assert served("GET", "/v1/agent/attention")[1]["connections"][0]["state"] == "connected"
    assert served("POST", companions.DISCONNECT, {"source": "desk"})[1] == {"disconnected": True, "companions": []}
