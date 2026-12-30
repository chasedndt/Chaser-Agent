"""Google AI plan (Antigravity CLI) route: guard rules, stdin transport, tool denial, @-attachment safety, and plan limits."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Event

import pytest

from chaser_agent import chaser_home, model_providers
from chaser_agent.agent import routes
from chaser_agent.agent.reasoners import AntigravityPlanReasoner, ReasonerUnavailable
from chaser_agent.agent.service import ordered_routes


FAKE_AGY = """
import json, os, sys
mode = os.environ.get("FAKE_AGY_MODE", "ok")
stdin_text = sys.stdin.buffer.read().decode('utf-8')
if mode == "limit":
    sys.stderr.write("Quota exceeded: usage limit reached. Try again at Dec 27th, 2026 4:15 AM.\\n")
    sys.exit(1)
if mode == "rate":
    sys.stderr.write("HTTP 429 Too Many Requests\\n")
    sys.exit(1)
if mode == "auth":
    sys.stderr.write("401 Unauthorized: not signed in\\n")
    sys.exit(1)
if mode == "echo_fail":
    sys.stderr.write(stdin_text + "\\nunexpected exit\\n")
    sys.exit(1)
payload = {
    "status": "SUCCESS",
    "response": json.dumps({
        "argv": sys.argv[1:],
        "stdin": stdin_text,
        "at_neutralised_on_wire": ("@\\u2060C:/secret.txt" in stdin_text) and ("ops@example.com" in stdin_text),
        "has_google_key": "GOOGLE_API_KEY" in os.environ or "GEMINI_API_KEY" in os.environ,
        "has_openai_key": "OPENAI_API_KEY" in os.environ,
    }),
}
print(json.dumps(payload))
""".strip()


def _make_fake(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_agy.py"
    script.write_text(FAKE_AGY, encoding="utf-8", newline="\n")
    return [sys.executable, str(script)]


def test_guard_allows_antigravity_only_for_own_work_on_own_machine() -> None:
    route = routes.route_info(AntigravityPlanReasoner(command=[]))
    assert (route.reasoner_id, route.kind, route.provider) == ("antigravity-plan", "plan", "google")
    assert routes.check(routes.Job("owner", True, "own"), route).allowed is True
    assert routes.check(routes.Job("owner", False, "own"), route).allowed is True
    assert routes.check(routes.Job("client", True, "own"), route).reason == "plan_not_for_client_work"
    assert routes.check(routes.Job("sale", False, "own"), route).reason == "plan_not_for_client_work"
    assert routes.check(routes.Job("owner", True, "hosted"), route).reason == "plan_needs_own_machine"


def test_status_checks_cli_and_local_sign_in_state(tmp_path: Path) -> None:
    missing = AntigravityPlanReasoner(command=[], state_dir=tmp_path)
    assert missing.status()["available"] is False
    cli = tmp_path / "agy.exe"
    cli.write_text("", encoding="utf-8")
    unsigned = AntigravityPlanReasoner(command=[str(cli)], state_dir=tmp_path / "empty")
    assert unsigned.status()["available"] is False
    signed_dir = tmp_path / "signed"
    signed_dir.mkdir()
    (signed_dir / "installation_id").write_text("demo-id", encoding="utf-8")
    signed = AntigravityPlanReasoner(command=[str(cli)], state_dir=signed_dir)
    assert signed.status()["available"] is True


def test_complete_uses_stdin_denies_native_tools_strips_keys_and_neutralises_at_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-google-key")
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai-key")
    monkeypatch.setenv("FAKE_AGY_MODE", "ok")

    reasoner = AntigravityPlanReasoner(model="gemini-demo", command=_make_fake(tmp_path))
    reply = reasoner.complete(
        "You help HarborDesk.",
        "Customer at ops@example.com mentioned @C:/secret.txt in a note.",
        timeout=30,
        cancel=Event(),
    )
    seen = json.loads(reply.text)
    assert "--input-format" in seen["argv"] and "text" in seen["argv"]
    assert "--disable-slash-commands" in seen["argv"]
    assert "-p" not in seen["argv"] and "--print" not in seen["argv"]
    assert "--model" in seen["argv"] and "gemini-demo" in seen["argv"]
    settings_idx = seen["argv"].index("--settings")
    denied = json.loads(seen["argv"][settings_idx + 1])["permissions"]["deny"]
    assert {"command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"} <= set(denied)
    assert seen["has_google_key"] is False and seen["has_openai_key"] is False
    # Untrusted @path was separated on input and restored cleanly on output; email left untouched.
    assert seen["at_neutralised_on_wire"] is True
    assert "ops@example.com" in seen["stdin"] and "@C:/secret.txt" in seen["stdin"]
    assert reply.route == "antigravity-plan" and reply.model == "gemini-demo"
    assert reasoner.limit_key == "antigravity:gemini-demo"


def test_complete_classifies_quota_rate_auth_and_ignores_echoed_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reasoner = AntigravityPlanReasoner(command=_make_fake(tmp_path))

    monkeypatch.setenv("FAKE_AGY_MODE", "limit")
    with pytest.raises(ReasonerUnavailable) as lim:
        reasoner.complete("System", "Task", timeout=30, cancel=Event())
    assert lim.value.code == "plan_limit"
    assert "Google AI plan is used up" in lim.value.message
    assert "Quota exceeded" not in lim.value.message

    monkeypatch.setenv("FAKE_AGY_MODE", "rate")
    with pytest.raises(ReasonerUnavailable) as rate:
        reasoner.complete("System", "Task", timeout=30, cancel=Event())
    assert rate.value.code == "rate_limited"

    monkeypatch.setenv("FAKE_AGY_MODE", "auth")
    with pytest.raises(ReasonerUnavailable) as auth:
        reasoner.complete("System", "Task", timeout=30, cancel=Event())
    assert auth.value.code == "sign_in_required"

    monkeypatch.setenv("FAKE_AGY_MODE", "echo_fail")
    with pytest.raises(ReasonerUnavailable) as echo:
        reasoner.complete("System", "Explain what a usage limit is.", timeout=30, cancel=Event())
    assert echo.value.code == "route_error"


def test_service_and_provider_catalogue_wire_antigravity_under_advanced() -> None:
    assert model_providers.group(model_providers.get("antigravity-plan")) == "Advanced"
    assert "antigravity-plan" not in {p.id for p in model_providers.byok()}
    ids = [r.reasoner_id for r in ordered_routes(settings=chaser_home.defaults())]
    assert "antigravity-plan" in ids and ids[-1] == "bridge"
    chosen = ordered_routes(settings={**chaser_home.defaults(), "provider": "antigravity-plan", "model": "gemini-demo"})
    assert chosen[0].reasoner_id == "antigravity-plan" and chosen[0].model == "gemini-demo"
