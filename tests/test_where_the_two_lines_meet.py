"""Hard limits, reserves, images and "always allow" came from one line of work; retries, used-up plans and restarts from another.

Each half has its own tests. These cover what only goes wrong once they are together.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from threading import Event

import pytest

from chaser_agent.agent import AgentRuntime, AgentTool, Toolbox, WorkflowSpec
from chaser_agent.agent.guards import Limits
from chaser_agent.agent.limits import RouteLimits
from chaser_agent.agent.reasoners import ReasonerReply, ReasonerUnavailable, ReserveChain, ScriptedReasoner

FINAL = json.dumps({"thought": "done", "actions": [{"type": "final", "answer": "Done."}]})
WRITE = json.dumps({"thought": "write", "actions": [{"type": "tool", "tool": "note", "args": {"v": "x"}}]})
UNTIL = "2099-01-01T00:00:00Z"


class Route:
    """Stops with each fault in turn, then answers. Keeps the pictures it was handed each time."""

    def __init__(self, *faults: str, kind: str = "plan", name: str = "plan", until: str | None = None) -> None:
        self.reasoner_id = self.label = name
        self.route_kind, self.provider, self.model = kind, "someone", "a-model"
        self.faults, self.until, self.sees_images = list(faults), until, True
        self.calls, self.pictures = 0, []

    def status(self) -> dict:
        return {"id": self.reasoner_id, "label": self.label, "available": True, "reason": None}

    def complete(self, system: str, transcript: str, *, timeout: float, cancel: Event, images: list[Path] | None = None) -> ReasonerReply:
        self.calls += 1
        self.pictures.append([path.name for path in images or []])
        if self.faults:
            raise ReasonerUnavailable(self.faults.pop(0), f"{self.label} stopped.", until=self.until)
        return ReasonerReply(FINAL, self.reasoner_id, self.model, 0.01)


def agent(folder: Path, route: object, limits: Limits | None = None) -> AgentRuntime:
    toolbox = Toolbox()
    toolbox.register(AgentTool("note", "Write a note.", {"properties": {"v": {"type": "string"}}, "required": ["v"]}, "local_write",
                               lambda _a, _c: {}, requires_approval=True))
    runtime = AgentRuntime(folder, toolbox=toolbox, reasoners=[route])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset({"note"}), max_steps=10))
    runtime.retry_waits = (0.0, 0.0)
    runtime.limits = limits or Limits()
    return runtime


def run(runtime: AgentRuntime, **kwargs: object) -> dict:
    session = runtime.create_session("Sort my notes.", **kwargs)
    runtime.wait(session["id"], 60)
    return runtime.snapshot(session["id"])


def test_spending_limits_and_used_up_plans_are_kept_apart(tmp_path: Path) -> None:
    runtime = AgentRuntime(tmp_path, toolbox=Toolbox(), reasoners=[])
    assert isinstance(runtime.limits, Limits) and isinstance(runtime.used_up_plans, RouteLimits)


def test_setting_the_spending_limits_does_not_forget_a_used_up_plan(tmp_path: Path) -> None:
    route = Route("plan_limit", until=UNTIL)
    runtime = agent(tmp_path, route)
    assert run(runtime)["stopped"] == {"code": "plan_limit", "until": UNTIL}
    runtime.limits = Limits(model_calls_per_day=9)
    assert run(runtime)["stopped"]["code"] == "plan_limit" and route.calls == 1


def test_every_try_counts_towards_the_days_cap(tmp_path: Path) -> None:
    route = Route("route_error", "route_error")
    runtime = agent(tmp_path, route)
    assert run(runtime)["status"] == "finished"
    assert route.calls == 3 and runtime.spend.today()["calls"] == 3


def test_a_reached_cap_ends_the_tries(tmp_path: Path) -> None:
    route = Route("route_error", "route_error")
    snapshot = run(agent(tmp_path, route, Limits(model_calls_per_day=2)))
    assert snapshot["status"] == "failed" and snapshot["stopped"]["code"] == "route_error" and route.calls == 2


def test_a_program_can_tell_which_limit_stopped_it(tmp_path: Path) -> None:
    runtime = agent(tmp_path, Route(), Limits(model_calls_per_day=1))
    runtime.spend.add(calls=1)
    snapshot = run(runtime)
    assert snapshot["status"] == "budget_stopped" and snapshot["stopped"]["code"] == "spend_cap"


def test_a_picture_is_sent_again_with_the_second_try(tmp_path: Path) -> None:
    route = Route("route_error")
    picture = {"name": "plan.png", "media_type": "image/png", "data": base64.b64encode(b"not really a picture").decode("ascii")}
    assert run(agent(tmp_path, route), images=[picture])["status"] == "finished"
    assert len(route.pictures) == 2 and len(route.pictures[0]) == 1 and route.pictures[0] == route.pictures[1]


def test_always_allow_does_not_cover_an_action_that_may_already_have_been_done(tmp_path: Path) -> None:
    runtime = agent(tmp_path, ScriptedReasoner([WRITE, FINAL, WRITE, FINAL, WRITE, FINAL]))
    asked = run(runtime)
    runtime.decide(asked["id"], asked["pending"]["id"], asked["pending"]["digest"], "approve", remember=True)
    runtime.wait(asked["id"], 60)
    runtime.send_message(asked["id"], "And again.")
    runtime.wait(asked["id"], 60)
    assert runtime.snapshot(asked["id"])["status"] == "finished"  # It was allowed for this task, so nobody was asked.
    runtime._sessions[asked["id"]]["unsure"] = ["note"]  # As after a restart in the middle of it.
    runtime.send_message(asked["id"], "Once more.")
    runtime.wait(asked["id"], 60)
    waiting = runtime.snapshot(asked["id"])
    assert waiting["status"] == "awaiting_approval" and "already have been done" in waiting["pending"]["warning"]


def test_the_receipt_opens_with_what_both_lines_record(tmp_path: Path) -> None:
    runtime = agent(tmp_path, Route())
    snapshot = run(runtime, permission_mode="plan", schedule={"id": "morning", "name": "Morning"}, delivery={"platform": "telegram", "to": "me"})
    first = runtime.events(snapshot["id"])[0]
    assert first["type"] == "session_created"
    assert {"picked_by", "playbook", "permission_mode", "set_by", "schedule", "delivery"} <= set(first["data"])
    assert first["data"]["permission_mode"] == "plan" and first["data"]["schedule"]["id"] == "morning"


@pytest.mark.parametrize("main, reserve, code, until", [
    (Route("plan_limit", name="a", until=UNTIL), Route("plan_limit", name="b", until="2098-01-01T00:00:00Z"), "plan_limit", "2098-01-01T00:00:00Z"),
    (Route("plan_limit", name="a", until=UNTIL), Route("plan_limit", name="b"), "plan_limit", None),
    (Route("route_error", name="a"), Route("plan_limit", name="b", until=UNTIL), "route_error", None),
    (Route("plan_limit", name="a", until=UNTIL), Route("route_error", name="b"), "route_error", None),
])
def test_a_chain_is_used_up_only_when_every_one_asked_is(main: Route, reserve: Route, code: str, until: str | None) -> None:
    with pytest.raises(ReasonerUnavailable) as stopped:
        ReserveChain(main, [reserve]).complete("", "", timeout=5, cancel=Event())
    assert (stopped.value.code, stopped.value.until) == (code, until)


def test_a_passing_fault_with_a_used_up_reserve_is_not_remembered_as_used_up(tmp_path: Path) -> None:
    main = Route("route_error", kind="api_key", name="own-key")
    runtime = agent(tmp_path, ReserveChain(main, [Route("plan_limit", name="b", until=UNTIL)]))
    assert run(runtime)["status"] == "failed"
    assert run(runtime)["status"] == "finished" and main.calls == 2
