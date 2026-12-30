"""What happens when the model can't answer: it says why and until when, tries again only where that can help, and never spends money unasked.

Stand-in routes and a stand-in Codex prove the rules, not model quality.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event

import pytest

from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent import runtime as loop
from chaser_agent.agent.limits import limit_until, own_words
from chaser_agent.agent.reasoners import ClaudeCliReasoner, CodexPlanReasoner, ReasonerReply, ReasonerUnavailable, ReserveChain
from chaser_agent.agent.routes import Job, choose

FAKE_CODEX = [sys.executable, str(Path(__file__).with_name("fake_codex.py"))]
SECRET = "plan-session-secret-7f3a"
FINAL = json.dumps({"thought": "done", "actions": [{"type": "final", "answer": "Done."}]})
LOOK = json.dumps({"thought": "look", "actions": [{"type": "tool", "tool": "look", "args": {}}]})
UNTIL = "2099-01-01T00:00:00Z"


class Plan:
    """A stand-in route that stops with each code in `faults` in turn, then answers."""

    def __init__(self, *faults: str, kind: str = "plan", reasoner_id: str = "plan", until: str | None = None, replies: list[str] | None = None) -> None:
        self.reasoner_id = self.label = reasoner_id
        self.route_kind, self.provider, self.model = kind, "someone", "a-model"
        self.faults, self.until, self.replies = list(faults), until, list(replies or [])
        self.calls, self.ready = 0, True

    @property
    def limit_key(self) -> str:
        return f"{self.reasoner_id}:{self.model}"

    def status(self) -> dict:
        return {"id": self.reasoner_id, "label": self.label, "available": self.ready, "reason": None if self.ready else "Sign in first."}

    def complete(self, system: str, transcript: str, *, timeout: float, cancel: Event) -> ReasonerReply:
        self.calls += 1
        if self.faults:
            code = self.faults.pop(0)
            if code == "OSError":
                raise PermissionError(13, "in use")
            raise ReasonerUnavailable(code, f"it stopped with {code}.", until=self.until)
        return ReasonerReply(self.replies.pop(0) if self.replies else FINAL, self.reasoner_id, self.model, 0.01)


def agent(folder: Path, *plans: Plan, waits: tuple[float, ...] = (0.0, 0.0), **budget: int) -> AgentRuntime:
    looked: list[int] = []
    toolbox = Toolbox()
    toolbox.register(AgentTool("look", "Look.", {"properties": {}}, "read_only", lambda _a, _c: looked.append(1) or "seen"))
    runtime = AgentRuntime(folder, toolbox=toolbox, reasoners=list(plans))
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"look"}), **budget))
    runtime.retry_waits, runtime.looked = waits, looked
    return runtime


def run(runtime: AgentRuntime, **kwargs: object) -> tuple[dict, dict[str, list[dict]]]:
    session = runtime.create_session("Sort my notes.", **kwargs)
    runtime.wait(session["id"], 60)
    events: dict[str, list[dict]] = {}
    for row in runtime.events(session["id"]):
        events.setdefault(row["type"], []).append(row["data"])
    return runtime.snapshot(session["id"]), events


# --- reading when a plan comes back -------------------------------------------------------------------------------


@pytest.mark.parametrize("said, year, month, day, hour, minute", [
    ("ERROR: You've hit your usage limit. Upgrade to Pro or try again at Dec 27th, 2026 1:33 AM.", 2026, 12, 27, 1, 33),
    ("You've hit your usage limit. Try again at 3:45 PM.", 2026, 12, 22, 15, 45),
    ("You've hit your usage limit. Try again at 11:05 AM.", 2026, 12, 23, 11, 5),  # Already past today, so tomorrow.
    ("5-hour limit reached ∙ resets 3pm", 2026, 12, 22, 15, 0),
    ("usage limit reached, resets Jan 2, 12:00 AM", 2027, 1, 2, 0, 0),
    ("You've hit your usage limit. Try again in 2 days 4 hours 5 minutes.", 2026, 12, 24, 16, 5),
])
def test_the_time_a_plan_comes_back_is_read_on_this_computers_clock(said: str, year: int, month: int, day: int, hour: int, minute: int) -> None:
    noon = datetime(2026, 12, 22, 12, 0).astimezone()
    expected = datetime(year, month, day, hour, minute).astimezone().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert limit_until(said, noon) == expected


def test_a_time_given_in_seconds_is_read_too() -> None:
    back = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=3)
    assert limit_until(f"Claude AI usage limit reached|{int(back.timestamp())}") == back.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize("said", [
    "You've hit your usage limit.", "try again at Feb 31st, 2026 1:00 AM", "try again at Dec 1st, 2026 1:00 AM",
    "try again at Dec 27th, 2031 1:00 AM", "try again at Foo 3rd, 2026 1:00 AM", "usage limit reached|0000000001", "",
])
def test_a_time_that_is_missing_or_cannot_be_right_is_left_out(said: str) -> None:
    assert limit_until(said, datetime(2026, 12, 22, 12, 0).astimezone()) is None


def test_what_we_sent_is_not_taken_for_what_the_program_said() -> None:
    assert own_words("user\n  Why did I hit my usage limit?\nERROR: broken", "Rules\nWhy did I hit my usage limit?") == "user\nERROR: broken"


# --- a used-up plan ------------------------------------------------------------------------------------------------


def test_a_used_up_plan_says_when_it_comes_back_and_the_next_task_hears_it_at_once(tmp_path: Path) -> None:
    plan = Plan("plan_limit", until=UNTIL)
    runtime = agent(tmp_path, plan)
    first, events = run(runtime)
    assert first["status"] == "failed" and first["stopped"] == {"code": "plan_limit", "until": UNTIL}
    assert events["turn_finished"][0]["code"] == "plan_limit" and events["turn_finished"][0]["until"] == UNTIL
    second, events = run(runtime)
    assert second["stopped"] == first["stopped"] and second["error"] == first["error"]
    assert plan.calls == 1 and "reasoner_request" not in events  # Nothing was asked, so the receipt doesn't say it was.


@pytest.mark.parametrize("job, minutes, asked_again", [
    ({"interactive": False}, 14, False), ({"interactive": False}, 16, True), ({"interactive": True}, 1, False), ({"interactive": True}, 3, True),
])
def test_a_used_up_plan_is_checked_again_sooner_for_a_person(tmp_path: Path, job: dict, minutes: int, asked_again: bool) -> None:
    plan = Plan("plan_limit", until=UNTIL)
    runtime = agent(tmp_path, plan)
    run(runtime)
    runtime.used_up_plans._clock = lambda: time.time() + minutes * 60
    snapshot, _ = run(runtime, job=job)
    assert (plan.calls == 2 and snapshot["status"] == "finished") is asked_again
    assert (plan.calls == 1 and snapshot["status"] == "failed") is not asked_again


def test_a_used_up_plan_is_remembered_across_a_restart_and_forgotten_once_it_answers(tmp_path: Path) -> None:
    run(agent(tmp_path, Plan("plan_limit", until=UNTIL)))
    plan = Plan()
    runtime = agent(tmp_path, plan)
    assert run(runtime)[0]["status"] == "failed" and plan.calls == 0
    runtime.used_up_plans._clock = lambda: time.time() + 3600
    assert run(runtime)[0]["status"] == "finished"
    assert json.loads((tmp_path / "agent" / "route-limits.json").read_text(encoding="utf-8")) == {}


def test_a_plan_is_asked_again_once_its_time_has_come(tmp_path: Path) -> None:
    plan = Plan("plan_limit", until=(datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    runtime = agent(tmp_path, plan)
    run(runtime)
    runtime.used_up_plans._clock = lambda: time.time() + 6 * 60
    assert run(runtime)[0]["status"] == "finished"


def test_one_used_up_model_does_not_close_another(tmp_path: Path) -> None:
    plan = Plan("plan_limit", until=UNTIL)
    runtime = agent(tmp_path, plan)
    run(runtime)
    plan.model = "a-smaller-model"
    assert run(runtime)[0]["status"] == "finished"


@pytest.mark.parametrize("damage", ["not json", "[]", '{"plan:a-model": {"message": 1}}', '{"plan:a-model": {"message": "x", "until": "soon", "tried_at": 99999999999}}'])
def test_a_damaged_memory_only_means_the_plan_is_asked(tmp_path: Path, damage: str) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "route-limits.json").write_text(damage, encoding="utf-8")
    assert run(agent(tmp_path, Plan()))[0]["status"] == "finished"


def test_the_status_page_says_a_plan_is_used_up_before_anyone_gives_it_a_task(tmp_path: Path) -> None:
    runtime = agent(tmp_path, Plan("plan_limit", until=UNTIL))
    run(runtime)
    runtime.status()
    deadline = time.monotonic() + 10
    while not (rows := runtime.status()["reasoners"]["routes"]) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert rows[0]["available"] is False and rows[0]["until"] == UNTIL


# --- never spending money unasked ----------------------------------------------------------------------------------


def test_an_owner_can_stop_a_used_up_plan_from_moving_to_a_route_that_costs_money(tmp_path: Path) -> None:
    key, cloud = Plan(kind="api_key", reasoner_id="key"), Plan(kind="cloud", reasoner_id="cloud")
    runtime = agent(tmp_path, Plan("plan_limit", until=UNTIL), key, cloud)
    runtime.paid_fallback = False
    snapshot, events = run(runtime)
    assert snapshot["status"] == "failed" and snapshot["stopped"]["code"] == "plan_limit"
    assert key.calls == cloud.calls == 0 and "route_fallback" not in events
    assert run(runtime)[0]["status"] == "failed" and key.calls == cloud.calls == 0  # Nor when it's remembered.


def test_a_free_local_model_can_still_take_over(tmp_path: Path) -> None:
    local, cloud = Plan(kind="local", reasoner_id="local"), Plan(kind="cloud", reasoner_id="cloud")
    runtime = agent(tmp_path, Plan("plan_limit", until=UNTIL), cloud, local)
    runtime.paid_fallback = False
    snapshot, _ = run(runtime)
    assert snapshot["status"] == "finished" and snapshot["route"]["reasoner"] == "local" and cloud.calls == 0


def test_a_remembered_stop_hands_over_without_asking_the_plan(tmp_path: Path) -> None:
    plan, cloud = Plan("plan_limit", until=UNTIL), Plan(kind="cloud", reasoner_id="cloud")
    runtime = agent(tmp_path, plan, cloud)
    run(runtime)
    snapshot, events = run(runtime)
    assert snapshot["status"] == "finished" and snapshot["steps_used"] == 1 and plan.calls == 1
    assert events["route_fallback"][0]["fallback_from"]["code"] == "plan_limit"


def test_a_plan_that_is_not_ready_does_not_start_the_job_on_a_route_that_costs_money(tmp_path: Path) -> None:
    plan, cloud = Plan(), Plan(kind="cloud", reasoner_id="cloud")
    plan.ready = False
    runtime = agent(tmp_path, plan, cloud)
    runtime.default_reasoner, runtime.paid_fallback = "plan", False
    snapshot, events = run(runtime)
    assert snapshot["status"] == "failed" and cloud.calls == 0
    assert [(row["reasoner"], row["reason"]) for row in events["route_refused"][0]["passed_over"]] == [("plan", "not_ready"), ("cloud", "would_cost_money")]
    assert "Sign in first." in snapshot["error"] and "only when you choose it" in snapshot["error"]
    assert run(runtime, reasoner_id="cloud")[0]["status"] == "finished"  # Asked for by name.
    runtime.default_reasoner = "cloud"
    assert run(runtime)[0]["status"] == "finished"  # The owner's own pick.
    runtime.default_reasoner, runtime.paid_fallback = "plan", True
    assert run(runtime)[0]["status"] == "finished" and cloud.calls == 3


def paid() -> tuple[Plan, Plan]:
    return Plan(kind="api_key", reasoner_id="key"), Plan(kind="cloud", reasoner_id="cloud")


def test_a_job_that_may_not_pay_stops_when_the_plan_runs_out_although_the_owner_allows_paid_routes(tmp_path: Path) -> None:
    key, cloud = paid()
    runtime = agent(tmp_path, Plan("plan_limit", until=UNTIL), key, cloud)
    assert runtime.paid_fallback is True
    for _ in range(2):  # Just used up, then remembered as used up.
        snapshot, events = run(runtime, may_pay=False)
        assert snapshot["status"] == "failed" and snapshot["may_pay"] is False and "route_fallback" not in events
        assert snapshot["stopped"]["code"] == "plan_limit" and "may not spend any" in snapshot["error"]
    assert key.calls == cloud.calls == 0
    snapshot, _ = run(runtime)  # Without the field, nothing changes.
    assert snapshot["status"] == "finished" and snapshot["may_pay"] is True and key.calls == 1


def test_a_job_that_may_not_pay_never_starts_on_a_paid_route_the_owner_prefers_or_the_caller_names(tmp_path: Path) -> None:
    plan, (key, cloud) = Plan(), paid()
    runtime = agent(tmp_path, cloud, key, plan)
    runtime.default_reasoner = "cloud"
    snapshot, _ = run(runtime, may_pay=False)
    assert snapshot["status"] == "finished" and snapshot["route"]["reasoner"] == "plan"
    plan.ready = False
    snapshot, _ = run(runtime, may_pay=False)
    assert snapshot["status"] == "failed" and "cloud costs money" in snapshot["error"] and "Sign in first." in snapshot["error"]
    assert run(runtime, may_pay=False, reasoner_id="cloud")[0]["status"] == "failed"
    assert run(runtime, may_pay=False, job={"work_for": "client"})[0]["status"] == "failed"  # No plan may take it, and nothing else is free.
    assert key.calls == cloud.calls == 0


def test_a_job_that_may_not_pay_passes_over_a_paid_reserve_and_takes_a_free_one(tmp_path: Path) -> None:
    key, cloud = paid()
    runtime = agent(tmp_path, ReserveChain(Plan("plan_limit", until=UNTIL), [cloud, key]))
    snapshot, _ = run(runtime, may_pay=False)
    assert snapshot["status"] == "failed" and key.calls == cloud.calls == 0
    runtime = agent(tmp_path / "free", ReserveChain(cloud, [key, Plan(kind="local", reasoner_id="local")]))
    snapshot, _ = run(runtime, may_pay=False)
    assert snapshot["status"] == "finished" and snapshot["route"]["reasoner"] == "local" and key.calls == cloud.calls == 0


def test_a_later_message_keeps_to_it_and_so_does_a_restart(tmp_path: Path) -> None:
    plan, (_, cloud) = Plan(), paid()
    runtime = agent(tmp_path, plan, cloud)
    snapshot, _ = run(runtime, may_pay=False)
    assert snapshot["status"] == "finished"
    plan.faults = ["plan_limit"]
    runtime.send_message(snapshot["id"], "And now this.")
    runtime.wait(snapshot["id"], 60)
    after = runtime.snapshot(snapshot["id"])
    assert after["status"] == "failed" and after["may_pay"] is False and cloud.calls == 0
    again = agent(tmp_path, Plan("plan_limit"), cloud)
    again.send_message(snapshot["id"], "And this.")
    again.wait(snapshot["id"], 60)
    assert again.snapshot(snapshot["id"])["status"] == "failed" and cloud.calls == 0


def test_a_route_that_turns_paid_between_two_tries_or_steps_is_not_asked(tmp_path: Path) -> None:
    class Picker(Plan):
        """The owner's model picker, moved to a paid provider during its first call."""

        def complete(self, *args: object, **kwargs: object) -> ReasonerReply:
            self.route_kind = "cloud"
            return super().complete(*args, **kwargs)

    for name, picker in (("tries", Picker("route_error")), ("steps", Picker(replies=[LOOK, FINAL]))):
        snapshot, _ = run(agent(tmp_path / name, picker), may_pay=False)
        assert snapshot["status"] == "failed" and picker.calls == 1 and "may not spend any" in snapshot["error"], name


def test_a_route_whose_cost_is_not_known_is_not_used_by_a_job_that_may_not_pay() -> None:
    for kind in ("unknown", "bridge", "something-new"):
        with pytest.raises(RuntimeError, match="isn't known"):
            choose({"odd": Plan(kind=kind, reasoner_id="odd")}, Job(may_pay=False), requested="odd")
    with pytest.raises(ValueError, match="may_pay must be true or false"):
        Job(may_pay="false")  # type: ignore[arg-type]


def test_client_work_still_goes_to_a_paid_route_because_no_plan_may_take_it() -> None:
    plan, local, cloud = Plan(), Plan(kind="local", reasoner_id="local"), Plan(kind="cloud", reasoner_id="cloud")
    client = Job(work_for="client")
    assert choose({"plan": plan, "cloud": cloud}, client, preferred="plan", may_pay=False).route.reasoner_id == "cloud"
    local.ready = False  # A local model may take client work, so it's the free one that should have.
    with pytest.raises(RuntimeError, match="only when you choose it"):
        choose({"plan": plan, "local": local, "cloud": cloud}, client, preferred="plan", may_pay=False)


def test_a_sign_in_check_that_times_out_is_not_taken_for_signed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_slow(command: list[str], **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(command, 45)
    monkeypatch.setattr("chaser_agent.agent.reasoners.subprocess.run", too_slow)
    claude = ClaudeCliReasoner()
    claude.executable = "claude"
    for state in (CodexPlanReasoner(command=FAKE_CODEX).status(), claude.status()):
        assert state["available"] is True and "too busy" in state["reason"]


# --- trying again --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", ["route_error", "codex_unavailable", "empty_reply", "bad_output", "timeout", "rate_limited", "OSError"])
def test_a_fault_that_passes_is_asked_again_and_costs_no_step(tmp_path: Path, fault: str) -> None:
    plan = Plan(fault)
    snapshot, events = run(agent(tmp_path, plan))
    assert snapshot["status"] == "finished" and snapshot["steps_used"] == 1 and plan.calls == 2
    assert [(row["attempt"], row["retry_in"]) for row in events["route_failed"]] == [(1, 0.0)]


def test_a_fault_that_lasts_stops_after_three_tries_and_says_so(tmp_path: Path) -> None:
    plan = Plan(*["route_error"] * 9)
    snapshot, events = run(agent(tmp_path, plan))
    assert plan.calls == 3 and snapshot["status"] == "failed" and snapshot["stopped"]["code"] == "route_error"
    assert "after 3 tries" in snapshot["error"] and len(events["route_failed"]) == 2


def test_a_route_that_is_slow_to_fail_gets_one_more_try_not_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = Plan(*["timeout"] * 9)
    assert run(agent(tmp_path / "timeout", plan))[0]["status"] == "failed" and plan.calls == 2
    monkeypatch.setattr(loop, "THIRD_TRY_WITHIN_SECONDS", -1.0)  # As if each try had taken minutes.
    plan = Plan(*["route_error"] * 9)
    assert run(agent(tmp_path / "fault", plan))[0]["status"] == "failed" and plan.calls == 2


@pytest.mark.parametrize("code", ["sign_in_required", "not_installed", "model_unavailable", "not_authorised", "plan_limit"])
def test_what_waiting_cannot_fix_is_not_tried_again(tmp_path: Path, code: str) -> None:
    plan = Plan(code)
    snapshot, _ = run(agent(tmp_path, plan))
    assert snapshot["status"] == "failed" and snapshot["stopped"]["code"] == code and plan.calls == 1


@pytest.mark.parametrize("kind", ["api_key", "cloud", "bridge"])
def test_a_route_that_charges_or_belongs_to_another_program_is_not_asked_again(tmp_path: Path, kind: str) -> None:
    plan = Plan("bad_output", kind=kind)
    assert run(agent(tmp_path, plan), reasoner_id="plan")[0]["status"] == "failed" and plan.calls == 1


def test_a_tool_never_runs_twice_because_the_model_was_asked_twice(tmp_path: Path) -> None:
    plan = Plan(replies=[LOOK, FINAL])
    runtime = agent(tmp_path, plan)
    answer = plan.complete

    def fails_after_the_tool(*args: object, **kwargs: object) -> ReasonerReply:
        if plan.calls == 1:
            plan.faults.append("route_error")
        return answer(*args, **kwargs)
    plan.complete = fails_after_the_tool
    snapshot, _ = run(runtime)
    assert snapshot["status"] == "finished" and runtime.looked == [1] and plan.calls == 3


def test_cancelling_ends_the_wait(tmp_path: Path) -> None:
    runtime = agent(tmp_path, Plan("route_error"), waits=(60.0,))
    session = runtime.create_session("Sort my notes.")
    while not any(row["type"] == "route_failed" for row in runtime.events(session["id"])):
        time.sleep(0.02)
    runtime.cancel(session["id"])
    runtime.wait(session["id"], 10)
    assert runtime.snapshot(session["id"])["status"] == "cancelled"


def test_nothing_is_tried_again_past_the_turns_own_time(tmp_path: Path) -> None:
    plan = Plan("route_error")
    assert run(agent(tmp_path, plan, waits=(60.0,), max_seconds=30))[0]["status"] == "failed" and plan.calls == 1


# --- replies that break the format ---------------------------------------------------------------------------------


def test_a_long_task_that_slips_now_and_then_carries_on(tmp_path: Path) -> None:
    snapshot, _ = run(agent(tmp_path, Plan(replies=["no", LOOK] * 4 + [FINAL])))
    assert snapshot["status"] == "finished" and snapshot["invalid_replies"] == 4


def test_three_refused_replies_in_a_row_still_stop_it_and_a_new_message_starts_afresh(tmp_path: Path) -> None:
    plan = Plan(replies=["no", "no", "no", "no", FINAL])
    runtime = agent(tmp_path, plan)
    snapshot, _ = run(runtime)
    assert snapshot["status"] == "failed" and snapshot["stopped"]["code"] == "protocol" and plan.calls == loop.MAX_INVALID_REPLIES
    runtime.send_message(snapshot["id"], "Try again.")
    runtime.wait(snapshot["id"], 60)
    assert runtime.snapshot(snapshot["id"])["status"] == "finished" and runtime.snapshot(snapshot["id"])["stopped"] is None


# --- the ChatGPT plan through Codex --------------------------------------------------------------------------------


def ask_codex(monkeypatch: pytest.MonkeyPatch, mode: str, *, task: str = "T", timeout: float = 300) -> ReasonerReply:
    monkeypatch.setenv("FAKE_CODEX_MODE", mode)
    return CodexPlanReasoner(command=FAKE_CODEX).complete("R", task, timeout=timeout, cancel=Event())


def test_codex_says_when_the_plan_comes_back_and_nothing_else_it_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    back = (datetime.now() + timedelta(days=5)).replace(second=0, microsecond=0)
    monkeypatch.setenv("FAKE_CODEX_UNTIL", f"{back:%b} {back.day}th, {back.year} {back.hour % 12 or 12}:{back:%M %p}")
    with pytest.raises(ReasonerUnavailable) as stopped:
        ask_codex(monkeypatch, "used-up")
    assert stopped.value.code == "plan_limit" and stopped.value.until == back.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert f"{back.day} {back:%B at %H:%M}" in stopped.value.message and SECRET not in str(stopped.value)


def test_a_task_about_usage_limits_is_not_taken_for_a_used_up_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ReasonerUnavailable) as stopped:
        ask_codex(monkeypatch, "echo", task="Why did I hit my usage limit? It said 429, try again at 3pm.")
    assert stopped.value.code == "route_error"


def test_a_lost_sign_in_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ReasonerUnavailable) as stopped:
        ask_codex(monkeypatch, "signed-out")
    assert stopped.value.code == "sign_in_required" and "codex login" in stopped.value.message and SECRET not in str(stopped.value)


def test_an_answer_is_kept_when_something_still_has_its_file_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    assert "Done on the ChatGPT plan." in ask_codex(monkeypatch, "held").text
    assert not list(tmp_path.glob("chaser-codex-*"))  # And it isn't left behind once the file is let go.


def test_a_stuck_codex_is_ended_with_everything_it_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mark = tmp_path / "pids.txt"
    monkeypatch.setenv("FAKE_CODEX_MARK", str(mark))
    for patience in (20, 90, 300):  # On a full computer the stand-in can be ended before it has started anything.
        with pytest.raises(ReasonerUnavailable) as stopped:
            ask_codex(monkeypatch, "hang", timeout=patience)
        assert stopped.value.code == "timeout"
        if mark.exists():
            break
    for pid in mark.read_text(encoding="utf-8").split():
        deadline = time.monotonic() + 10
        while _running(int(pid)) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _running(int(pid))


def _running(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FI", "IMAGENAME eq python.exe", "/NH"], capture_output=True, text=True)
    return str(pid) in listed.stdout
