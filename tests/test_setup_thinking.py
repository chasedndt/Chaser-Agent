"""Choosing what Chaser thinks with from its window: any provider's key, checked first, kept encrypted and used at once."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaser_agent import chaser_home, setup_thinking
from chaser_agent import model_providers as providers
from chaser_agent.agent.reasoners import BridgeReasoner, ChaseOSCloudReasoner, OpenAICompatibleReasoner

KEY = "test-key-not-real-0123456789"
windows_only = pytest.mark.skipif(os.name != "nt", reason="the key is kept with Windows' per-user encryption")


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path))
    for provider in providers.CATALOGUE:
        if provider.key_env:
            monkeypatch.delenv(provider.key_env, raising=False)
    return tmp_path


@pytest.fixture
def runtime() -> SimpleNamespace:
    routes = [ChaseOSCloudReasoner(""), BridgeReasoner()]
    return SimpleNamespace(reasoners={r.reasoner_id: r for r in routes}, default_reasoner=None, refresh_routes=lambda: None)


def answers(monkeypatch: pytest.MonkeyPatch, status: int, *models: str) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def listed(address: str, key: str = "", **_: object) -> tuple[int, list[str]]:
        asked.append((address, key))
        return status, list(models)

    monkeypatch.setattr(providers, "list_models", listed)
    return asked


@windows_only
def test_a_key_is_checked_saved_encrypted_and_used_from_the_next_task(runtime, own_home, monkeypatch) -> None:
    asked = answers(monkeypatch, 200, "openrouter/auto", "some/model")
    reply = setup_thinking.choose(runtime, {"provider": "openrouter", "key": f" {KEY} "})
    assert asked == [("https://openrouter.ai/api/v1", KEY)]
    assert reply["chosen"] and reply["live"] and reply["model"] == "openrouter/auto" and KEY not in json.dumps(reply)
    assert runtime.default_reasoner == "openrouter" and isinstance(runtime.reasoners["openrouter"], OpenAICompatibleReasoner) and "bridge" in runtime.reasoners
    assert not any(KEY.encode() in path.read_bytes() for path in own_home.rglob("*") if path.is_file())
    shown = setup_thinking.overview()
    assert shown["chosen"] == "openrouter" and KEY not in json.dumps(shown)
    assert next(row for row in shown["providers"] if row["id"] == "openrouter")["saved"] is True
    # Choosing another leaves only that one, and taking its key away goes back to whatever else is set up.
    setup_thinking.choose(runtime, {"provider": "openai", "key": KEY, "model": "some/model"})
    assert runtime.default_reasoner == "openai" and "openrouter" not in runtime.reasoners
    assert setup_thinking.forget(runtime, "openai") == {"removed": True}
    assert runtime.default_reasoner is None and not chaser_home.load().get("provider") and providers.load_key("openai") == ("", "none")


@windows_only
def test_a_refused_key_saves_nothing(runtime, monkeypatch) -> None:
    for status, words in ((401, "didn't accept"), (0, "couldn't be reached"), (500, "couldn't be checked")):
        answers(monkeypatch, status)
        with pytest.raises(ValueError, match=words):
            setup_thinking.choose(runtime, {"provider": "openrouter", "key": KEY})
        assert providers.load_key("openrouter") == ("", "none") and not chaser_home.load().get("provider") and runtime.default_reasoner is None


@windows_only
def test_a_provider_with_no_usual_model_asks_which(runtime, monkeypatch) -> None:
    answers(monkeypatch, 200, "a", "b")
    first = setup_thinking.choose(runtime, {"provider": "openai", "key": KEY})
    assert first == {"chosen": False, "models": ["a", "b"], "provider": "openai"} and not chaser_home.load().get("provider")
    assert setup_thinking.choose(runtime, {"provider": "openai", "model": "b"})["model"] == "b"  # with the key it just saved


def test_a_model_on_this_computer_needs_no_key_and_says_when_it_is_not_open(runtime, monkeypatch) -> None:
    answers(monkeypatch, 0)
    with pytest.raises(ValueError, match="Ollama isn't answering"):
        setup_thinking.choose(runtime, {"provider": "ollama"})
    answers(monkeypatch, 200, "llama")
    assert setup_thinking.choose(runtime, {"provider": "ollama"})["model"] == "llama"
    assert runtime.reasoners["ollama"].route_kind == "local"


def test_a_key_never_goes_to_an_unsafe_address(runtime, monkeypatch) -> None:
    asked = answers(monkeypatch, 200, "m")
    for address in ("http://example.com/v1", "https://name:secret@example.com/v1", "ftp://example.com"):
        with pytest.raises(ValueError):
            setup_thinking.choose(runtime, {"provider": "custom", "key": KEY, "base_url": address})
    assert asked == []


def test_unknown_words_and_the_bridge_are_refused(runtime) -> None:
    for request in ({"provider": "bridge"}, {"provider": "nobody"}, {}, {"provider": "openai", "extra": "x"}, {"provider": "openai", "key": 5}):
        with pytest.raises(ValueError):
            setup_thinking.choose(runtime, request)
    with pytest.raises(ValueError):
        setup_thinking.forget(runtime, "../settings")


def test_with_reserves_the_change_waits_for_a_restart(runtime, monkeypatch) -> None:
    answers(monkeypatch, 200, "llama")
    runtime.reasoners["chaseos-cloud"].reserves = ()
    before = dict(runtime.reasoners)
    assert setup_thinking.choose(runtime, {"provider": "ollama"})["live"] is False
    assert runtime.reasoners == before and chaser_home.load()["provider"] == "ollama"


def test_the_list_never_waits_for_a_look_round_this_computer(monkeypatch) -> None:
    looked: list[str] = []
    monkeypatch.setattr(setup_thinking, "_here", lambda provider: looked.append(provider.id) or True)
    quick = setup_thinking.overview(look=False)
    assert not looked and len(quick["providers"]) > 5 and {row["here"] for row in quick["providers"]} == {None}
    full = setup_thinking.overview()
    assert looked and [row["id"] for row in full["providers"]] == [row["id"] for row in quick["providers"]] and {row["here"] for row in full["providers"]} == {True}
    page = (Path(setup_thinking.__file__).parent / "console" / "app.js").read_text(encoding="utf-8")
    assert "load('?quick=1')).then(() => load())" in page and "settingsTab === 'key' && (first || !choosing)" in page  # and it never redraws over a key being typed
