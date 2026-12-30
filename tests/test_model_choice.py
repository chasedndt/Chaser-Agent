"""Choosing which model answers, when a pack lets the person choose: the web routes and `provider` command."""
from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from chaser_agent import agent_cli, agent_http

PROVIDERS = [{"id": "first", "label": "First plan"}, {"id": "second", "label": "Second plan"}]


class Choices:
    def __init__(self):
        self.chosen, self.logins = {"provider": "first", "model": "one"}, 0

    def read(self):
        return dict(self.chosen)

    def describe(self):
        return {"providers": PROVIDERS, "selected": self.read()}

    def models(self, provider):
        if provider not in {"first", "second"}:
            raise ValueError("Choose one of: first, second")
        return {"state": "ready", "models": [{"id": provider + "-model", "label": "A model"}], "selected": None}

    def save(self, value):
        if set(value) != {"provider", "model"}:
            raise ValueError("Choose a model name")
        self.chosen = dict(value)
        return self.describe()

    def login(self):
        self.logins += 1
        return {"detail": "Finish signing in"}


class Handler:
    def __init__(self, path, runtime):
        self.path, self.server, self.sent = path, SimpleNamespace(agent=runtime, agent_runtime=runtime), None

    def _reply(self, status, value):
        self.sent = (status, json.loads(json.dumps(value)))

    def _error(self, status, code, message):
        self.sent = (status, {"error": {"code": code, "message": message}})


@pytest.fixture
def ask(monkeypatch):
    choices = Choices()
    runtime = SimpleNamespace(provider_choices=choices, mind=None)
    monkeypatch.setattr(agent_http, "_runtime", lambda handler: runtime)

    def send(method, path, body=None):
        handler = Handler(path, runtime)
        agent_http.handle_get(handler) if method == "GET" else agent_http.handle_post(handler, body)
        return handler.sent

    send.choices, send.runtime = choices, runtime
    return send


def test_the_choice_can_be_read_listed_and_changed(ask):
    assert ask("GET", "/v1/agent/provider")[1]["selected"] == {"provider": "first", "model": "one"}
    assert ask("GET", "/v1/agent/models")[1]["models"][0]["id"] == "first-model"
    assert ask("GET", "/v1/agent/models?provider=second")[1]["models"][0]["id"] == "second-model"
    assert ask("GET", "/v1/agent/models?provider=other")[0] == 400
    assert ask("POST", "/v1/agent/provider", {"provider": "second", "model": "two"})[1]["selected"]["model"] == "two"
    assert ask("POST", "/v1/agent/provider", {"provider": "second"})[0] == 400 and ask.choices.chosen["model"] == "two"
    assert ask("POST", "/v1/agent/provider/login", {})[1]["detail"] == "Finish signing in" and ask.choices.logins == 1


def test_a_service_with_no_choices_says_so(ask):
    del ask.runtime.provider_choices
    assert ask("GET", "/v1/agent/provider") == (200, {"available": False})
    assert ask("GET", "/v1/agent/models")[0] == 503
    assert ask("POST", "/v1/agent/provider", {"provider": "first", "model": "one"})[0] == 400


def test_the_changes_are_requests_the_service_accepts():
    assert agent_http.is_agent_post("/v1/agent/provider") and agent_http.is_agent_post("/v1/agent/provider/login")
    assert not agent_http.is_agent_post("/v1/agent/models")


def test_the_command_shows_lists_and_changes(ask, monkeypatch, capsys):
    monkeypatch.setattr(agent_cli, "_call", lambda args, method, path, body=None: ask(method, path, body))
    parser = argparse.ArgumentParser()
    agent_cli.add_agent_commands(parser.add_subparsers())

    def run(*words):
        args = parser.parse_args(["provider", "--data-dir", "x", *words])
        return args.func(args), capsys.readouterr().out

    code, said = run()
    assert code == 0 and "Selected: one (First plan)" in said and "first-model" in said
    assert run("--provider", "nobody") == (2, "Selected: one (First plan)\nChoose one of: first, second\n")
    assert run("--provider", "second", "--model", "two") == (0, "Selected: two (Second plan)\n")
    with pytest.raises(SystemExit):
        run("--model", "two")
