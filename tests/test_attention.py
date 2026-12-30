"""The one list of what needs you: other agents' reports, hooks, a pack's source, and the routes that serve it."""

from __future__ import annotations

import http.client
import io
import json
import threading
import time
from pathlib import Path

import pytest

from chaser_agent import attention, chaser_cli
from chaser_agent.agent import AgentRuntime, Toolbox, WorkflowSpec
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.local_http import create_server, load_or_create_token


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def runtime(tmp_path: Path) -> AgentRuntime:
    ask = json.dumps({"thought": "I need to know.", "actions": [{"type": "ask_human", "kind": "preference", "question": "Which one?", "options": ["A", "B"]}]})
    made = AgentRuntime(tmp_path / "data", toolbox=Toolbox(), reasoners=[ScriptedReasoner([ask])])
    made.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    return made


def _wait_until(true, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.02)


# --- Reports -------------------------------------------------------------------------------------

def test_the_same_task_replaces_its_last_report() -> None:
    attention.report("codex", "one", "working", "Working in shop")
    attention.report("codex", "one", "approval", "Needs your yes in shop")
    attention.report("codex", "two", "finished", "Finished its turn")
    assert sorted((row["kind"], row["title"]) for row in attention.reported()) == [("approval", "Needs your yes in shop"), ("finished", "Finished its turn")]
    assert attention.clear("codex", "one") == 1 and attention.clear("codex") == 1 and attention.reported() == []


def test_a_report_goes_stale_and_takes_its_file_with_it() -> None:
    attention.report("codex", "one", "approval", "Needs your yes", now=1000.0)
    assert len(attention.reported(now=1000.0 + 29 * 60)) == 1
    assert attention.reported(now=1000.0 + 31 * 60) == []
    assert list(attention.folder().glob("*.json")) == []


def _states(now: float) -> list[tuple[str, str, float]]:
    return [(row["kind"], row["state"], row["heard"]) for row in attention.reported(now=now)]


def test_an_agent_that_goes_quiet_is_never_shown_as_working_or_idle() -> None:
    attention.report("codex", "one", "working", "Working in shop", now=1000.0)
    assert _states(1000.0 + attention.QUIET_AFTER) == [("working", "working", 1000.0)]
    assert _states(1000.0 + attention.QUIET_AFTER + 1) == [("working", "silent", 1000.0)]  # with when it was last heard from
    assert _states(1000.0 + 3 * 3600) == [("working", "silent", 1000.0)]  # and it doesn't just vanish, which would look like nothing was on
    attention.report("codex", "one", "working", "Working in shop", every=20, now=5000.0)
    assert _states(5000.0 + 89)[0][1] == "working" and _states(5000.0 + 91)[0][1] == "silent"  # it promised a word every 20 seconds
    attention.report("codex", "one", "approval", "Needs your yes", now=9000.0)
    assert _states(9000.0 + 29 * 60) == [("approval", "needs", 9000.0)]  # waiting for you is quiet by nature


def test_what_happened_stands_whoever_goes_quiet() -> None:
    attention.report("codex", "one", "failed", "Couldn't build", every=10, now=1000.0)
    attention.report("codex", "two", "finished", "Built", every=10, now=1000.0)
    assert {state for _, state, _ in _states(1000.0 + 600)} == {"failed", "finished"}


def test_a_connected_programs_beat_speaks_for_every_report_it_left(own_home: Path) -> None:
    beat = attention.beat_file("desk")
    beat.parent.mkdir(parents=True)
    attention.report("codex", "one", "approval", "Needs your yes", via="desk", now=1000.0)
    attention.report("hermes", "two", "working", "Working", via="desk", now=1000.0)
    assert {row[1] for row in _states(1001.0)} == {"silent"}  # it says somebody carries it, and nobody does
    beat.write_text(json.dumps({"source": "desk", "at": 1700.0, "every": 10}), encoding="utf-8")
    assert {row[1] for row in _states(1744.0)} == {"needs", "working"}  # still there, however old its reports are
    assert {(row[1], row[2]) for row in _states(1746.0)} == {("silent", 1700.0)}
    for broken in ("", "[]", '{"at": "soon"}', "{}", "x" * 2000, json.dumps({"at": 10 ** 12})):
        beat.write_text(broken, encoding="utf-8")
        assert {row[1] for row in _states(1701.0)} == {"silent"}


def test_nobody_else_can_speak_as_chaser() -> None:
    with pytest.raises(ValueError):
        attention.report("chaser", "one", "approval", "Say yes")
    attention.report("codex", "one", "approval", "Say yes")
    path = next(attention.folder().glob("codex--*.json"))
    value = json.loads(path.read_text(encoding="utf-8"))
    forged = path.with_name(path.name.replace("codex--", "chaser--"))
    forged.write_text(json.dumps({**value, "source": "chaser"}), encoding="utf-8")
    path.with_name("claude-code--" + "0" * 20 + ".json").write_text(json.dumps(value), encoding="utf-8")  # says codex, filed as another agent
    assert [row["source"] for row in attention.reported()] == ["codex"]


@pytest.mark.parametrize("link", ["javascript:alert(1)", "http://example.com/", "file:///C:/x", "http://127.0.0.1.evil.test/", "https://a b", "http://127.0.0.1:80@evil.test/"])
def test_only_safe_links_are_taken(link: str) -> None:
    with pytest.raises(ValueError):
        attention.report("codex", "one", "question", "Look", link=link)


def test_a_link_changed_on_disk_is_dropped_but_the_report_stands() -> None:
    attention.report("codex", "one", "question", "Look", link="http://127.0.0.1:3000/x")
    path = next(attention.folder().glob("*.json"))
    assert attention.reported()[0]["link"] == "http://127.0.0.1:3000/x"
    path.write_text(path.read_text(encoding="utf-8").replace("http://127.0.0.1:3000/x", "javascript:1"), encoding="utf-8")
    assert attention.reported()[0]["link"] == "" and attention.reported()[0]["title"] == "Look"


def test_hidden_and_direction_characters_never_reach_the_screen() -> None:
    item = attention.report("codex", "one", "question", "Safe\u202egnp.exe\u200b\n\x1b[31mred " + "x" * 400)
    assert item["title"].isprintable() and "\n" not in item["title"] and len(item["title"]) == 140 and item["title"].endswith("…")


@pytest.mark.parametrize("text", ["", "[]", "{", '{"source": "codex"}', '{"source": "codex", "kind": "approval", "at": "soon", "until": 1}',
                                  '{"source": "codex", "kind": "order", "at": 1, "until": 2}', "x" * 9000])
def test_a_broken_file_is_ignored(text: str) -> None:
    attention.report("codex", "good", "question", "Still here")
    (attention.folder() / ("codex--" + "a" * 20 + ".json")).write_text(text, encoding="utf-8")
    assert [row["title"] for row in attention.reported()] == ["Still here"]


def test_a_report_dated_ahead_of_time_cannot_outstay_the_rest() -> None:
    attention.report("codex", "one", "approval", "Later", now=time.time() + 10_000)
    assert attention.reported() == []


@pytest.mark.parametrize("key", ["", "../settings", "codex--zz", "codex--" + "a" * 20 + "/../../settings", "as-20261223000000-0000000000"])
def test_dismiss_only_touches_reports(own_home: Path, key: str) -> None:
    own_home.mkdir(parents=True, exist_ok=True)
    (own_home / "settings.json").write_text("{}", encoding="utf-8")
    assert attention.dismiss(key) is False
    assert (own_home / "settings.json").is_file()


# --- Hooks ---------------------------------------------------------------------------------------

def _claude(name: str, **more: str) -> dict:
    return {"hook_event_name": name, "session_id": "s1", "cwd": r"C:\work\web-shop", "message": "PRIVATE WORDS", "prompt": "PRIVATE WORDS", **more}


def test_claude_code_waiting_then_answered_then_done() -> None:
    attention.from_hook("claude-code", _claude("Notification", notification_type="permission_prompt"))
    assert [(r["kind"], r["title"]) for r in attention.reported()] == [("approval", "Needs your yes in web-shop")]
    attention.from_hook("claude-code", _claude("UserPromptSubmit"))
    assert [r["kind"] for r in attention.reported()] == ["working"]
    attention.from_hook("claude-code", _claude("Stop"))
    assert [r["kind"] for r in attention.reported()] == ["finished"]
    attention.from_hook("claude-code", _claude("SessionEnd"))
    assert attention.reported() == []


def test_a_turn_that_ended_on_an_error_is_a_failure_not_a_finish() -> None:
    attention.from_hook("claude-code", _claude("StopFailure", error="PRIVATE WORDS"))
    assert [(r["state"], r["title"]) for r in attention.reported()] == [("failed", "Stopped on an error in web-shop")]
    assert "PRIVATE" not in next(attention.folder().glob("*.json")).read_text(encoding="utf-8")


def test_a_hook_keeps_that_it_waits_and_never_what_was_said() -> None:
    attention.from_hook("claude-code", _claude("Notification", notification_type="idle_prompt"))
    attention.from_hook("codex", {"type": "agent-turn-complete", "thread-id": "t", "cwd": "/home/me/api", "input-messages": ["PRIVATE WORDS"], "last-assistant-message": "PRIVATE WORDS"})
    kept = "".join(path.read_text(encoding="utf-8") for path in attention.folder().glob("*.json"))
    assert "PRIVATE" not in kept and "web-shop" in kept and "in api" in kept


def test_events_that_need_nobody_are_left_out() -> None:
    assert attention.from_hook("claude-code", _claude("Notification", notification_type="auth_success")) is None
    assert attention.from_hook("claude-code", _claude("PreToolUse")) is None
    assert attention.from_hook("codex", {"type": "something-new"}) is None
    assert attention.reported() == []


def test_a_hook_command_never_fails_the_agent_that_ran_it(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for text in ("not json", "[]", json.dumps({"hook_event_name": "Stop"})):
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        assert chaser_cli.main(["attention", "hook", "claude-code"]) == 0
    assert chaser_cli.main(["attention", "hook", "someone-else", "{}"]) == 0
    assert chaser_cli.main(["attention", "hook", "codex", '{"type": "approval-requested", "cwd": "/w/api"}']) == 0
    assert capsys.readouterr().out == ""
    assert {row["source"] for row in attention.reported()} == {"claude-code", "codex"}


def test_the_suggested_setup_is_valid_and_only_shown(capsys: pytest.CaptureFixture[str], own_home: Path) -> None:
    assert chaser_cli.main(["attention", "setup", "claude-code"]) == 0
    hooks = json.loads(capsys.readouterr().out)["hooks"]
    assert set(hooks) == {"Notification", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"}
    assert all(entry["command"] == "chaser attention hook claude-code" and entry["async"] for rows in hooks.values() for row in rows for entry in row["hooks"])
    assert not own_home.exists() or not any(own_home.iterdir())


# --- The list ------------------------------------------------------------------------------------

def test_chasers_own_question_sits_beside_another_agents(runtime: AgentRuntime) -> None:
    attention.report("codex", "one", "approval", "Needs your yes in shop", now=time.time() - 600)
    attention.report("codex", "two", "working", "Working in api")
    session = runtime.create_session("Choose a colour", reasoner_id="scripted")
    runtime.wait(session["id"])
    found = attention.overview(runtime)
    assert (found["waiting"], found["working"]) == (2, 1)
    assert [(row["source"], row["kind"]) for row in found["items"]] == [("codex", "approval"), ("chaser", "question"), ("codex", "working")]  # the longest wait first
    own = found["items"][1]
    assert own["session"] == session["id"] and own["detail"] == "Which one?" and own["can_dismiss"] is False
    assert found["labels"] == {"chaser": "Chaser", "codex": "Codex"}


def test_what_failed_comes_after_what_waits_and_silence_is_counted_apart(runtime: AgentRuntime) -> None:
    now = time.time()
    attention.report("codex", "a", "finished", "Done", now=now)
    attention.report("codex", "b", "working", "Long gone", now=now - 3600)
    attention.report("codex", "c", "failed", "Couldn't build", now=now)
    attention.report("codex", "d", "working", "Working", now=now)
    attention.report("codex", "e", "question", "Which one?", now=now)
    found = attention.overview(runtime)
    assert [row["state"] for row in found["items"]] == ["needs", "failed", "working", "silent", "finished"]
    assert [found[name] for name in ("waiting", "failed", "working", "silent")] == [1, 1, 1, 1]


def test_an_ended_task_is_news_once_and_a_stopped_one_is_not(tmp_path: Path, runtime: AgentRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    done = json.dumps({"thought": "Done.", "actions": [{"type": "final", "answer": "Blue."}]})
    made = AgentRuntime(tmp_path / "other", toolbox=Toolbox(), reasoners=[ScriptedReasoner([done])])
    made.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    session = made.create_session("Pick a colour", reasoner_id="scripted")
    made.wait(session["id"])
    news = attention.overview(made)["just_ended"]
    assert [(row["words"], row["title"]) for row in news] == [("Finished", "Pick a colour")] and news[0]["key"].startswith(session["id"])
    assert (news[0]["state"], news[0]["session"]) == ("finished", session["id"])
    monkeypatch.setattr(attention, "NEWS_FOR", 0)
    assert attention.overview(made)["just_ended"] == []
    monkeypatch.setattr(attention, "NEWS_FOR", 180)
    asked =runtime.create_session("Choose a colour", reasoner_id="scripted")
    runtime.wait(asked["id"])
    runtime.cancel(asked["id"])
    assert attention.overview(runtime)["just_ended"] == []


def test_a_task_with_an_action_nobody_can_vouch_for_ends_as_not_sure() -> None:
    call = {"words": "Send the price list", "check": "Look in Sent.", "state": "unsure"}
    rows = [{"id": name, "title": "Prices", "status": status, "updated_at": time.time()} for name, status in (("a", "finished"), ("b", "failed"), ("c", "finished"), ("d", "finished"))]
    calls = {"a": [call], "b": [call], "c": [{**call, "state": "arrived"}], "d": None}

    class Ended:
        def list_sessions(self) -> list[dict]:
            return rows

        def snapshot(self, session_id: str) -> dict:
            return {"unsure_calls": calls[session_id]} if calls[session_id] is not None else {}

    news = attention._just_ended(Ended())
    assert [(row["state"], row["words"]) for row in news] == [("unknown", "Not sure it went")] * 2 + [("finished", "Finished")] * 2
    assert news[0]["title"] == "Send the price list. Look in Sent." and news[2]["title"] == "Prices"  # it says what to look at, and once you've said, it's an ordinary ending


def test_a_packs_source_joins_the_list_and_its_faults_stay_its_own(runtime: AgentRuntime) -> None:
    attention.add_source(runtime, "task-board", lambda: [{"id": "7", "kind": "approval", "title": "Approve the post", "link": "javascript:1"}, {"id": "8", "kind": "nonsense", "title": "x"}])

    def broken() -> list:
        raise RuntimeError("no such board")

    attention.add_source(runtime, "other", broken)
    attention.overview(runtime)  # the first look starts the reading
    _wait_until(lambda: attention.overview(runtime)["waiting"] == 1 and attention.overview(runtime)["unreadable"] == ["other"])
    row = attention.overview(runtime)["items"][0]
    assert (row["source"], row["title"], row["link"], row["can_dismiss"]) == ("task-board", "Approve the post", "", False)
    assert attention.overview(runtime)["labels"]["task-board"] == "Task board"


def test_a_slow_source_never_holds_the_list_up(runtime: AgentRuntime) -> None:
    release = threading.Event()
    attention.add_source(runtime, "slow", lambda: release.wait(30) and [])
    began = time.monotonic()
    assert attention.overview(runtime)["waiting"] == 0
    assert time.monotonic() - began < 5
    release.set()


# --- Over HTTP -----------------------------------------------------------------------------------

@pytest.fixture
def served(tmp_path: Path, runtime: AgentRuntime, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    token, _ = load_or_create_token(tmp_path / "data")
    server = create_server(data_dir=tmp_path / "data", token=token, port=0, agent=runtime)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield server, token
    server.shutdown()
    server.server_close()


def _call(server, method: str, path: str, token: str | None, body: dict | None = None) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=20)
    headers = {"Host": f"127.0.0.1:{server.server_port}", "Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    reply = connection.getresponse()
    result = reply.status, reply.read()
    connection.close()
    return result


def test_the_list_and_dismiss_need_the_token(served) -> None:
    server, token = served
    attention.report("codex", "one", "question", "Look")
    key = attention.reported()[0]["key"]
    assert _call(server, "GET", "/v1/agent/attention", None)[0] == 401
    assert _call(server, "POST", "/v1/agent/attention/dismiss", None, {"key": key})[0] == 401
    status, body = _call(server, "GET", "/v1/agent/attention", token)
    assert status == 200 and json.loads(body)["items"][0]["title"] == "Look"
    assert json.loads(_call(server, "POST", "/v1/agent/attention/dismiss", token, {"key": key})[1]) == {"dismissed": True}
    assert json.loads(_call(server, "POST", "/v1/agent/attention/dismiss", token, {"key": key})[1]) == {"dismissed": False}


def test_the_page_brings_the_overlays_files_with_it(served) -> None:
    server, _ = served
    page = _call(server, "GET", "/?overlay=1", None)[1].decode()
    for name in ("overlay.js", "overlay.css", "app.js"):
        assert f"/console/{name}" in page
        assert _call(server, "GET", f"/console/{name}", None)[0] == 200
    assert page.index("overlay.js") < page.index("app.js")  # app.js uses it as it starts
