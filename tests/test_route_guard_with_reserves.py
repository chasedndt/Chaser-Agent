"""The policy guard and the reserve providers together: a reserve never takes a job its main route would be refused."""

from __future__ import annotations

import json
from threading import Event
from types import SimpleNamespace

import pytest

from chaser_agent import chaser_home, setup_http
from chaser_agent.agent import AgentRuntime, Toolbox, WorkflowSpec, routes
from chaser_agent.agent.guards import Limits
from chaser_agent.agent.reasoners import ChaseOSCloudReasoner, OpenAICompatibleReasoner, ReasonerReply, ReasonerUnavailable, ReserveChain

FINAL = json.dumps({"thought": "done", "actions": [{"type": "final", "answer": "Done."}]})
CLIENT, OWN_HEADLESS = routes.Job("client", True), routes.Job("owner", False)


class Route:
    def __init__(self, rid: str, kind: str, provider: str, *, fail: str | None = None, credits: int | None = None) -> None:
        self.reasoner_id = self.label = rid
        self.route_kind, self.provider, self.fail, self.credits = kind, provider, fail, credits
        self.model, self.calls = f"{rid}-model", 0

    def status(self) -> dict:
        return {"id": self.reasoner_id, "label": self.label, "available": True, "reason": None}

    def complete(self, system: str, transcript: str, *, timeout: float, cancel: Event) -> ReasonerReply:
        self.calls += 1
        if self.fail:
            raise ReasonerUnavailable(self.fail, f"{self.label} stopped")
        return ReasonerReply(FINAL, self.reasoner_id, self.model, 0.01, self.credits, {"prompt_tokens": 100, "completion_tokens": 10})


def claude() -> Route:
    return Route("claude-cli", "plan", "anthropic")


def groq(**kwargs) -> Route:
    return Route("groq", "api_key", "groq", **kwargs)


def cloud(**kwargs) -> Route:
    return Route("chaseos-cloud", "cloud", "chaseos", **kwargs)


def run(tmp_path, *rows, **kwargs):
    runtime = AgentRuntime(tmp_path, toolbox=Toolbox(), reasoners=list(rows))
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    session = runtime.create_session("Sort this.", **kwargs)
    runtime.wait(session["id"], 20)
    return runtime.snapshot(session["id"]), [e["data"] for e in runtime.events(session["id"]) if e["type"] == "reasoner_reply"]


def test_a_plan_kept_as_a_reserve_never_takes_client_work(tmp_path) -> None:
    plan, key = claude(), groq()
    snapshot, replies = run(tmp_path, ReserveChain(cloud(fail="route_error"), [plan, key]), job={"work_for": "client", "interactive": True})
    assert snapshot["status"] == "finished" and plan.calls == 0 and key.calls == 1
    assert "personal plan" in " ".join(replies[0]["fallbacks"])


def test_client_work_stops_when_the_only_reserve_is_a_plan(tmp_path) -> None:
    plan = claude()
    snapshot, _ = run(tmp_path, ReserveChain(cloud(fail="route_error"), [plan]), job={"work_for": "client"})
    assert snapshot["status"] == "failed" and plan.calls == 0


def test_a_refused_main_route_hands_over_to_an_allowed_reserve() -> None:
    main, key = claude(), groq()
    chain = ReserveChain(main, [key])
    choice = routes.choose({"claude-cli": chain}, OWN_HEADLESS, preferred="claude-cli")
    assert choice.reasoner is key and choice.route.kind == "api_key"
    assert choice.passed_over[0]["reason"] == "claude_plan_interactive_only"


def test_a_refused_reserve_does_not_make_the_chain_look_ready() -> None:
    main = cloud()
    main.status = lambda: {"id": "chaseos-cloud", "available": False, "reason": "no key"}
    with pytest.raises(routes.NoRoute):
        routes.choose({"chaseos-cloud": ReserveChain(main, [claude()])}, CLIENT)


def test_the_receipt_and_the_cost_follow_the_reserve_that_answered(tmp_path) -> None:
    snapshot, replies = run(tmp_path, ReserveChain(cloud(fail="out_of_credits"), [groq()]))
    assert (replies[0]["route"], replies[0]["route_kind"], replies[0]["provider"], replies[0]["guard_reason"]) == ("groq", "api_key", "groq", "own_api_key")
    assert replies[0]["cost"]["basis"] == "provider_tokens" and snapshot["cost"]["bases"] == ["provider_tokens"]


def test_the_claim_verifier_meets_the_guard_and_the_spend_caps(tmp_path) -> None:
    plan, key = claude(), groq(credits=5)
    runtime = AgentRuntime(tmp_path, toolbox=Toolbox(), reasoners=[ReserveChain(cloud(fail="route_error"), [plan, key])])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    made = runtime.create_session("Sort this.", job={"work_for": "client"})
    runtime.wait(made["id"], 20)
    session = runtime._sessions[made["id"]]
    before = runtime.spend.today()
    assert runtime._verifier_completion(session)("s", "p") == FINAL
    after = runtime.spend.today()
    assert plan.calls == 0 and after["calls"] == before["calls"] + 1 and after["credits"] == before["credits"] + 5
    runtime.limits = Limits(model_calls_per_day=1)
    with pytest.raises(RuntimeError, match="cap"):
        runtime._verifier_completion(session)("s", "p")


def test_the_session_cap_stops_a_job_before_its_next_model_call(tmp_path) -> None:
    route = cloud(credits=5)
    runtime = AgentRuntime(tmp_path, toolbox=Toolbox(), reasoners=[route])
    runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset()))
    runtime.limits = Limits(credits_per_session=5)
    made = runtime.create_session("First.")
    runtime.wait(made["id"], 20)
    runtime.send_message(made["id"], "Second.")
    runtime.wait(made["id"], 20)
    assert runtime.snapshot(made["id"])["status"] == "budget_stopped" and route.calls == 1


def test_a_chosen_provider_leads_and_names_its_rung(tmp_path, monkeypatch) -> None:
    from chaser_agent.agent.service import build_runtime

    chaser_home.save({"provider": "ollama", "model": "llama3.2"})
    runtime = build_runtime(tmp_path)
    assert runtime.default_reasoner == "ollama"
    assert routes.route_info(runtime.reasoners["ollama"]).kind == "local"
    elsewhere = OpenAICompatibleReasoner("ollama", "Ollama", base_url="https://models.example.net/v1", model="m", needs_key=False)
    assert routes.route_info(elsewhere).kind == "api_key"


def test_a_cloud_key_added_in_settings_reaches_cloud_behind_reserves() -> None:
    main = ChaseOSCloudReasoner("")
    runtime = SimpleNamespace(reasoners={"chaseos-cloud": ReserveChain(main, [groq()])})
    setup_http._cloud(runtime).set_key("k" * 12)
    assert main.status()["available"]
