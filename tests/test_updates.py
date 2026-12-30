"""Saying a newer version is out: once, only when it's true, and only if the person hasn't turned it off."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from chaser_agent import attention, chaser_home, updates

NOW = 1_900_000_000.0


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "chaser"))
    monkeypatch.setattr(updates, "__version__", "0.2.1")


def _answers(monkeypatch: pytest.MonkeyPatch, tag: object) -> list:
    asked: list = []
    monkeypatch.setattr(updates.urllib.request, "urlopen", lambda request, timeout: asked.append(request) or io.BytesIO(json.dumps({"tag_name": tag, "html_url": "https://elsewhere.example/"}).encode()))
    return asked


@pytest.mark.parametrize("tag, newer", [("v0.2.2", True), ("v0.10.0", True), ("v0.2.1", False), ("v0.1.9", False)])
def test_only_a_higher_version_is_newer_and_the_link_is_ours(monkeypatch: pytest.MonkeyPatch, tag: str, newer: bool) -> None:
    _answers(monkeypatch, tag)
    found = updates.ask(NOW)
    assert found["newer"] is newer and found["link"] == (updates.PAGE + tag[1:] if newer else "")


@pytest.mark.parametrize("tag", ["latest", "v1", None, 7, "v1.2.3; run"])
def test_an_answer_that_makes_no_sense_is_no_version(monkeypatch: pytest.MonkeyPatch, tag: object) -> None:
    _answers(monkeypatch, tag)
    assert updates.ask(NOW)["latest"] == "" and updates.view()["fault"]


def test_the_question_says_nothing_about_the_person_or_the_version(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answers(monkeypatch, "v0.2.2")
    updates.ask(NOW)
    assert asked[0].full_url == updates.ASK and asked[0].data is None and dict(asked[0].headers) == {"User-agent": "Chaser", "Accept": "application/vnd.github+json"}


def test_it_is_said_once_for_each_version_and_not_when_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, "v0.2.2")
    updates.ask(NOW)
    assert [row["key"] for row in updates.news(NOW)] == ["update-0.2.2"]
    assert updates.news(NOW + attention.NEWS_FOR + 1) == []
    monkeypatch.setattr(updates.threading, "Thread", lambda **_: pytest.fail("it asked before setup was finished"))
    updates.news(NOW + 10 * updates.EVERY)
    chaser_home.save({"onboarded_at": "2026-12-30T00:00:00+00:00"})
    updates.switch(False)
    monkeypatch.setattr(updates.threading, "Thread", lambda **_: pytest.fail("it asked although it's off"))
    assert updates.news(NOW + 10 * updates.EVERY) == [] and updates.view()["on"] is False


def test_it_asks_once_a_day_and_sooner_after_no_answer() -> None:
    assert updates._due({}, NOW) and not updates._due({"tried": NOW - 100}, NOW) and updates._due({"tried": NOW - updates.EVERY}, NOW)
    assert updates._due({"tried": NOW - updates.AGAIN, "fault": "x"}, NOW)
