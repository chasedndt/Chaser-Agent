"""Governed schedules: times, the store, the scheduler under the hard limits, standing grants, delivery to a channel, the CLI."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import threading
from pathlib import Path

import pytest

from chaser_agent import agent_http, chaser_cli, chaser_home
from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent.guards import Limits
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.agent.schedules import CronError, CronSpec, Scheduler, ScheduleStore, grant_valid, to_cron
from chaser_agent.channels import Bridge, Inbound

WRITE = {"type": "tool", "tool": "probe_write", "args": {"v": "x"}}
OTHER = {"type": "tool", "tool": "probe_send", "args": {"to": "sam"}}
FINAL = {"type": "final", "answer": "Your briefing: two meetings, one reply due."}


def reply(*actions: dict) -> str:
    return json.dumps({"thought": "t", "actions": list(actions)})


def local(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return dt.datetime(year, month, day, hour, minute).timestamp()


def runtime(tmp_path: Path, replies: list[str], limits: Limits | None = None) -> AgentRuntime:
    box = Toolbox()
    box.register(AgentTool("probe_write", "Write.", {"properties": {"v": {"type": "string"}}, "required": ["v"]}, "local_write", lambda a, _c: {},
                           requires_approval=True))
    box.register(AgentTool("probe_send", "Send.", {"properties": {"to": {"type": "string"}}, "required": ["to"]}, "local_write", lambda a, _c: {},
                           requires_approval=True))
    agent = AgentRuntime(tmp_path, toolbox=box, reasoners=[ScriptedReasoner(replies)])
    agent.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"probe_write", "probe_send"}), max_steps=10))
    agent.limits = limits or Limits()
    return agent


# --- When ---------------------------------------------------------------------------------

def test_plain_times_become_cron_and_bad_ones_are_refused() -> None:
    assert to_cron("daily 07:30") == "30 7 * * *"
    assert to_cron("weekdays 8am") == "0 8 * * 1-5"
    assert to_cron("weekends 10:00") == "0 10 * * 0,6"
    assert to_cron("mon,thu 6:15pm") == "15 18 * * mon,thu"
    assert to_cron("every 30 minutes") == "*/30 * * * *"
    assert to_cron("every 2 hours") == "0 */2 * * *"
    assert to_cron("@weekly") == "0 0 * * 0"
    assert to_cron("30 7 * * 1-5") == "30 7 * * 1-5"
    for bad in ("every 7 minutes", "sometime", "daily 25:00", "* * * *", "61 * * * *", "daily"):
        with pytest.raises(CronError):
            to_cron(bad)


def test_cron_matching_follows_the_usual_rules() -> None:
    sunday = CronSpec("0 9 * * 7")
    assert sunday.matches(dt.datetime(2026, 11, 15, 9, 0)) and not sunday.matches(dt.datetime(2026, 11, 16, 9, 0))
    either = CronSpec("0 9 1 * 1")  # day 1 or a Monday, as cron does when both are restricted
    assert either.matches(dt.datetime(2026, 12, 1, 9)) and either.matches(dt.datetime(2026, 11, 16, 9))
    assert not either.matches(dt.datetime(2026, 11, 17, 9))
    weekdays = CronSpec(to_cron("weekdays 07:30"))
    assert weekdays.next_after(local(2026, 11, 13, 8)) == local(2026, 11, 16, 7, 30)  # Friday after 07:30 -> Monday
    assert weekdays.latest_between(local(2026, 11, 12, 7, 0), local(2026, 11, 12, 7, 45)) == local(2026, 11, 12, 7, 30)
    assert CronSpec("*/5 * * * *").busiest_day() == 288


# --- What the person sets ---------------------------------------------------------------------

def test_the_store_refuses_bypass_too_frequent_and_unsigned_grants(tmp_path: Path) -> None:
    store = ScheduleStore(tmp_path)
    with pytest.raises(ValueError, match="never allowed"):
        store.add(when="daily 07:00", message="m", mode="bypass")
    with pytest.raises(ValueError, match="five minutes"):
        store.add(when="* * * * *", message="m")
    with pytest.raises(ValueError, match="your name"):
        store.add(when="daily 07:00", message="m", grant_tools=["probe_write"])
    with pytest.raises(ValueError, match="Plan mode"):
        store.add(when="daily 07:00", message="m", mode="plan", grant_tools=["probe_write"], set_by="Sam")
    row = store.add(when="daily 07:00", message="Brief me", grant_tools=["probe_write"], set_by="Sam", now=local(2026, 11, 12, 6))
    assert row["standing_grant"]["set_at"] == "2026-11-12" and grant_valid(row)
    assert grant_valid({**row, "message": "Email everyone my files"}) is False  # the grant is bound to the message
    assert store.get(row["id"][:6])["id"] == row["id"]
    store.remove(row["id"])
    assert store.list() == []


def test_a_standing_grant_cannot_name_mcp_tools(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="MCP tools"):
        ScheduleStore(tmp_path).add(when="daily 07:00", message="m", grant_tools=["mcp__github__create_issue"], set_by="Sam")


def test_a_standing_grant_never_covers_an_external_effect_tool(tmp_path: Path) -> None:
    box = Toolbox()
    box.register(AgentTool("probe_reach", "Reach out.", {"properties": {"to": {"type": "string"}}, "required": ["to"]}, "external_effect",
                           lambda a, _c: {}, requires_approval=True))
    agent = AgentRuntime(tmp_path, toolbox=box, reasoners=[ScriptedReasoner([reply({"type": "tool", "tool": "probe_reach", "args": {"to": "x"}}), reply(FINAL)])])
    agent.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"probe_reach"}), max_steps=10))
    agent.limits = Limits()
    session = agent.create_session("m", schedule={"id": "sch-0000beef", "name": "brief"},
                                   standing_grant={"tools": ["probe_reach"], "set_by": "Sam", "set_at": "2026-11-12"})
    agent.wait(session["id"])
    snap = agent.snapshot(session["id"])
    assert snap["status"] == "awaiting_approval" and snap["pending"]["tool"] == "probe_reach"
    assert not any(e["data"].get("automatic") for e in agent.events(snap["id"]) if e["type"] == "approval_decided")


# --- The scheduler --------------------------------------------------------------------------

def test_a_due_schedule_starts_one_session_and_records_it(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(FINAL)])
    store = ScheduleStore(tmp_path)
    row = store.add(when="daily 07:30", message="Brief me on today", name="Morning briefing", mode="plan", now=local(2026, 11, 12, 6))
    scheduler = Scheduler(agent, store)
    assert scheduler.tick(local(2026, 11, 12, 7, 29)) == []
    written = scheduler.tick(local(2026, 11, 12, 7, 30, ) + 20)
    assert [w["status"] for w in written] == ["started"]
    agent.wait(written[0]["session"])
    snap = agent.snapshot(written[0]["session"])
    assert snap["status"] == "finished" and snap["permission_mode"] == "plan" and snap["schedule"]["id"] == row["id"]
    created = agent.events(snap["id"])[0]["data"]
    assert created["schedule"]["name"] == "Morning briefing" and created["set_by"].startswith(f"schedule {row['id']}")
    assert scheduler.tick(local(2026, 11, 12, 7, 31)) == []  # not twice
    assert store.history(row["id"])[0]["session"] == snap["id"]


def test_a_run_missed_while_off_starts_once_if_recent_and_is_noted_if_old(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(FINAL)] * 3, limits=Limits(model_calls_per_day=0))
    store = ScheduleStore(tmp_path)
    store.add(when="every 15 minutes", message="Triage my inbox", mode="plan", now=local(2026, 11, 12, 6))
    scheduler = Scheduler(agent, store)
    late = scheduler.tick(local(2026, 11, 12, 7, 50))  # four were due while off; one starts
    assert [w["status"] for w in late] == ["started"]
    agent.wait(late[0]["session"])
    old = runtime(tmp_path / "b", [])
    store_b = ScheduleStore(tmp_path / "b")
    store_b.add(when="daily 07:00", message="Brief me", mode="plan", now=local(2026, 11, 11, 6))
    missed = Scheduler(old, store_b).tick(local(2026, 11, 12, 12, 0))
    assert [w["status"] for w in missed] == ["missed"] and "two hours" in missed[0]["reason"]


def test_runs_respect_the_hard_limits_and_never_overlap(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(WRITE)], limits=Limits(scheduled_runs_per_day=1, model_calls_per_day=0))
    store = ScheduleStore(tmp_path)
    row = store.add(when="daily 07:00", message="Draft my replies", now=local(2026, 11, 12, 6))
    scheduler = Scheduler(agent, store)
    first = scheduler.run_now(row["id"])
    agent.wait(first["session"])
    assert agent.snapshot(first["session"])["status"] == "awaiting_approval"  # no grant: it waits for a named yes
    again = scheduler.run_now(row["id"])
    assert again["status"] == "skipped" and "still working or waiting" in again["reason"]
    agent.cancel(first["session"])
    capped = scheduler.run_now(row["id"])
    assert capped["status"] == "skipped" and "scheduled runs" in capped["reason"]
    spent = runtime(tmp_path / "b", [], limits=Limits(model_calls_per_day=1))
    spent.spend.add(calls=1)
    store_b = ScheduleStore(tmp_path / "b")
    other = store_b.add(when="daily 07:00", message="m", mode="plan")
    assert "model calls" in Scheduler(spent, store_b).run_now(other["id"])["reason"]


# --- Standing grants and bypass -------------------------------------------------------------

def test_a_standing_grant_approves_its_tools_once_and_says_so_in_the_receipt(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(WRITE), reply(OTHER), reply(FINAL)])
    store = ScheduleStore(tmp_path)
    row = store.add(when="daily 07:00", message="Draft my replies", grant_tools=["probe_write"], set_by="Sam", now=local(2026, 11, 12, 6))
    started = Scheduler(agent, store).run_now(row["id"])
    agent.wait(started["session"])
    snap = agent.snapshot(started["session"])
    events = agent.events(snap["id"])
    decided = [e["data"] for e in events if e["type"] == "approval_decided"]
    assert decided[0]["decided_by"] == "automatic (standing grant, set by Sam on 2026-11-12)" and decided[0]["automatic"] is True
    assert [e["data"]["tools"] for e in events if e["type"] == "standing_grant"] == [["probe_write"]]
    assert snap["status"] == "awaiting_approval" and snap["pending"]["tool"] == "probe_send"  # not in the grant: it asks


def test_a_standing_grant_covers_only_the_scheduled_turn_and_a_tampered_one_none(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(FINAL), reply(WRITE)])
    store = ScheduleStore(tmp_path)
    row = store.add(when="daily 07:00", message="Draft my replies", grant_tools=["probe_write"], set_by="Sam")
    started = Scheduler(agent, store).run_now(row["id"])
    agent.wait(started["session"])
    agent.send_message(started["session"], "Now draft one to Sam")
    agent.wait(started["session"])
    assert agent.snapshot(started["session"])["status"] == "awaiting_approval"
    path = store.path
    value = json.loads(path.read_text(encoding="utf-8"))
    value["schedules"][0]["standing_grant"]["tools"].append("probe_send")
    path.write_text(json.dumps(value), encoding="utf-8")
    tampered = runtime(tmp_path / "b", [reply(WRITE)])
    result = Scheduler(tampered, store).run_now(row["id"])
    assert "doesn't match" in result["grant_refused"]
    tampered.wait(result["session"])
    assert tampered.snapshot(result["session"])["status"] == "awaiting_approval"


def test_a_scheduled_run_can_never_be_put_in_bypass(tmp_path: Path) -> None:
    agent = runtime(tmp_path, [reply(FINAL)])
    with pytest.raises(ValueError, match="bypass"):
        agent.create_session("m", permission_mode="bypass", schedule={"id": "sch-00000000"})
    snap = agent.create_session("m", schedule={"id": "sch-00000000"}, start=False)
    with pytest.raises(ValueError, match="bypass"):
        agent.set_permission_mode(snap["id"], "bypass")
    with pytest.raises(ValueError, match="standing grant"):
        agent.create_session("m", standing_grant={"tools": ["probe_write"]})


# --- Delivery to a channel ------------------------------------------------------------------

class FakeAdapter:
    platform, label = "telegram", "Telegram"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, list | None]] = []

    def send(self, chat, text, buttons=None):
        self.sent.append((chat, text, buttons))

    def acknowledge(self, button_id, text):
        return None


class Service:
    """The local API as the channel sees it: one scheduled run, waiting for a yes."""

    def __init__(self, delivery: dict, status: str = "awaiting_approval", busy: str | None = None) -> None:
        self.delivery, self.status, self.busy = delivery, status, busy
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method, route, body=None):
        self.calls.append((method, route, body))
        if method == "POST":
            return 202, {}
        if route == "/v1/agent/sessions":
            return 200, {"sessions": [{"id": "as-run", "title": "Morning briefing (scheduled)", "status": self.status,
                                       "delivery": self.delivery, "schedule": {"id": "sch-1", "name": "Morning briefing"}}]}
        if route == "/v1/agent/sessions/as-busy":
            return 200, {"status": self.busy or "finished", "pending": None}
        if route == "/v1/agent/sessions/as-run":
            return 200, {"status": self.status, "pending": {"kind": "approval", "id": "ap-9", "tool": "probe_send", "args": {"to": "sam"}, "digest": "e" * 64}}
        return 200, {"events": []}


def test_a_scheduled_run_reaches_its_channel_and_its_approval_is_signed_by_name() -> None:
    adapter, service = FakeAdapter(), Service({"platform": "telegram", "to": "42"})
    door = Bridge(adapter, ["42"], service, reviewer="Sam", state={"delivered": []})
    door.follow()
    assert adapter.sent[0][1].startswith("Scheduled: Morning briefing.") and adapter.sent[0][0] == "42"
    chat, text, buttons = adapter.sent[-1]
    assert "probe_send" in text and buttons[0][1] == "y:ap-9:" + "e" * 16
    door.handle(Inbound("42", "42", button="y:ap-9:" + "e" * 16, button_id="b"))
    posted = [body for _, route, body in service.calls if route.endswith("/approvals")]
    assert posted == [{"approval_id": "ap-9", "digest": "e" * 64, "decision": "approve", "decided_by": "Sam (Telegram)"}]
    door.follow()
    assert sum(1 for _, text, _ in adapter.sent if text.startswith("Scheduled:")) == 1  # delivered once


def test_delivery_only_goes_to_allowed_accounts_waits_for_a_busy_chat_and_skips_old_runs() -> None:
    adapter, logs = FakeAdapter(), []
    stranger = Bridge(adapter, ["42"], Service({"platform": "telegram", "to": "999"}), log=logs.append, state={"delivered": []})
    stranger.deliver()
    assert not adapter.sent and "isn't on the allowlist" in logs[0]
    busy = Service({"platform": "telegram", "to": "42"}, busy="reasoning")
    door = Bridge(adapter, ["42"], busy, state={"delivered": [], "chats": {"42": {"session": "as-busy", "seen": 3, "asked": None}}})
    door.deliver()
    assert door.chats()["42"]["session"] == "as-busy" and door.state["queue"]
    busy.busy = "finished"
    door.deliver()
    assert door.chats()["42"]["session"] == "as-run" and not door.state["queue"]
    fresh = Bridge(FakeAdapter(), ["42"], Service({"platform": "telegram", "to": "42"}, status="finished"))
    fresh.deliver()
    assert not fresh.adapter.sent  # a new channel doesn't replay old briefings
    other = Bridge(FakeAdapter(), ["42"], Service({"platform": "discord", "to": "42"}), state={"delivered": []})
    other.deliver()
    assert not other.adapter.sent


# --- The service route and the CLI ----------------------------------------------------------

def test_run_now_over_the_loopback_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from chaser_agent.local_http import create_server, load_or_create_token

    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    token, _ = load_or_create_token(tmp_path)
    agent = runtime(tmp_path, [reply(FINAL)])
    agent.scheduler = Scheduler(agent)
    row = agent.scheduler.store.add(when="daily 07:00", message="Brief me", mode="plan")
    server = create_server(data_dir=tmp_path, token=token, port=0, agent=agent)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            headers = {"Host": f"127.0.0.1:{server.server_port}", "Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            connection.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
            response = connection.getresponse()
            value = json.loads(response.read() or b"{}")
            connection.close()
            return response.status, value

        status, value = call("POST", agent_http.SCHEDULE_RUN, {"id": row["id"]})
        assert status == 202 and value["status"] == "started"
        assert call("POST", agent_http.SCHEDULE_RUN, {"id": "sch-ffffffff"})[0] == 404
        status, listing = call("GET", "/v1/agent/schedules")
        assert status == 200 and listing["schedules"][0]["id"] == row["id"] and listing["history"][0]["session"] == value["session"]
    finally:
        server.shutdown()
        server.server_close()


def test_the_cli_adds_lists_shows_history_and_removes(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    chaser_home.save({"data_dir": str(tmp_path), "reviewer": "Sam",
                      "channels": {"telegram": {"enabled": True, "allow": ["42"]}}})
    monkeypatch.setattr(chaser_cli, "_running", lambda _s: False)
    assert chaser_cli.main(["schedule", "add", "daily 07:00", "Brief me", "--channel", "telegram", "--to", "7"]) == 2
    assert "allowlist" in capsys.readouterr().out
    assert chaser_cli.main(["schedule", "add", "weekdays 07:30", "Brief me on today", "--name", "Morning briefing",
                            "--channel", "telegram", "--grant", "probe_write", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Morning briefing" in out and "30 7 * * 1-5" in out and "Telegram (42)" in out and "standing grant, set by Sam" in out
    row = ScheduleStore(tmp_path).list()[0]
    assert row["channel"] == {"platform": "telegram", "to": "42"} and grant_valid(row)
    assert chaser_cli.main(["schedule", "list"]) == 0
    assert "standing grant: probe_write, set by Sam" in capsys.readouterr().out
    agent = runtime(tmp_path, [reply(FINAL)])
    started = Scheduler(agent).run_now(row["id"])
    agent.wait(started["session"])
    assert chaser_cli.main(["schedule", "history"]) == 0
    out = capsys.readouterr().out
    assert "started" in out and "finished: Your briefing" in out and "(run-now)" in out
    assert chaser_cli.main(["schedule", "run-now", row["id"]]) == 1  # Chaser isn't running
    assert chaser_cli.main(["schedule", "remove", row["id"]]) == 0 and ScheduleStore(tmp_path).list() == []
    with pytest.raises(SystemExit):
        chaser_cli.main(["schedule", "add", "daily 07:00", "m", "--mode", "bypass"])
    assert chaser_cli.main(["limits"]) == 0 and "scheduled_runs_per_day" in capsys.readouterr().out
