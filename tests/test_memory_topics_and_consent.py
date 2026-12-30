"""Memories under headings, what needs the person's consent, what is never kept, and what they typed about themselves."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from chaser_agent.agent.service import TIDY
from chaser_agent.agent.tooling import AgentTool
from chaser_agent.memory import sensitive, topics
from chaser_agent.memory.book import MemoryBook, SensitiveSubject
from test_agent_loop import final, reply, tool
from test_memory_record_panel import _run, _runtime


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))


@pytest.fixture
def book(tmp_path: Path) -> MemoryBook:
    return MemoryBook(tmp_path / "memory.db")


def _titles(book: MemoryBook) -> list[str]:
    return [topic["title"] for topic in book.overview()["topics"]]


# --- Headings -------------------------------------------------------------------------------------------------

def test_a_heading_comes_from_the_memorys_own_words() -> None:
    assert topics.heading("Building chaseintech.com with Astro, hosted on Cloudflare") == "Chaseintech.com"
    assert topics.heading("Invoices go out on Fridays") == "Invoices"
    assert topics.heading("the") == "The"


def test_memories_that_belong_together_share_a_heading(book: MemoryBook) -> None:
    first = book.add("The bakery site launches in March", kind="project")
    second = book.add("Photos for the bakery site come from Priya", kind="project")
    other = book.add("Quarterly accounts are due in June", kind="project")
    assert first["topic"] == second["topic"] != other["topic"]
    named = book.add("The logo is green", kind="project", topic=first["topic"].upper())
    assert named["topic"] == first["topic"]  # the same heading in other letters is the same heading


def test_a_task_gets_the_whole_topic_under_its_heading(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())])
    for text in ("Launch is in March", "Photos come from Priya"):
        runtime.memory.add(text, kind="project", topic="Bakery site")
    runtime.memory.add("Rent is due monthly", kind="fact", topic="Flat")
    done = _run(runtime, "Plan the launch")
    assert [row["why"] for row in done["memories"]] == ["Matches: launch", "Same topic: Bakery site"]
    bakery = next(topic for topic in runtime.memory.overview()["topics"] if topic["title"] == "Bakery site")
    assert bakery["used"] == 1  # one task, though it used both memories
    system = runtime.reasoners["scripted"].requests[0]["system"]
    assert "Bakery site:\n- Launch is in March\n- Photos come from Priya" in system and "Rent" not in system


def test_renaming_joining_and_summarising_a_topic(book: MemoryBook) -> None:
    book.add("Launch is in March", kind="project", topic="Bakery")
    book.add("Photos come from Priya", kind="project", topic="Bakery site")
    key = next(topic["key"] for topic in book.overview()["topics"] if topic["title"] == "Bakery")
    joined = book.change_topic(key, title="Bakery site", summary="A site for a bakery, launching in March.")
    assert _titles(book) == ["Bakery site"] and len(joined["memories"]) == 2 and joined["written"]
    book.edit(joined["memories"][0]["id"], text="Launch moved to April")
    assert not book.topic(joined["key"])["written"]  # the old summary could be wrong now, so it goes


def test_deleting_a_memory_takes_its_words_out_of_the_summary_too(book: MemoryBook, tmp_path: Path) -> None:
    row = book.add("The client is Quixotic Limited", kind="project", topic="Client work")
    book.change_topic(row["topic_key"], summary="Work for Quixotic.")
    book.propose_tidy({"topics": [{"title": "Quixotic work", "summary": "For Quixotic.", "memory_ids": [row["id"]]}]})
    book.delete(row["id"])
    assert b"Quixotic" not in b"".join(path.read_bytes() for path in tmp_path.glob("memory.db*"))


# --- Tidying -----------------------------------------------------------------------------------------------------

def test_tidying_only_proposes_and_the_person_applies_it(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [])
    keep, drop, old = (runtime.memory.add(text, kind="fact")["id"] for text in ("Prefers tea in the morning", "Morning drink is tea", "The office is in Leeds"))
    runtime.reasoners["scripted"].replies = [reply("tidy", tool("memory_organise", topics=[{"title": "Drinks", "kind": "preference", "summary": "Tea, in the morning.", "memory_ids": [keep, drop, "mem-made-up"]}],
                                                              merges=[{"keep": keep, "drop": [drop], "text": "Drinks tea in the morning"}], outdated=[{"id": old, "why": "Moved"}])), reply("ok", final())]
    assert _run(runtime)["status"] == "finished"
    book = runtime.memory
    assert len(book.overview()["kept"]) == 3 and book.tidy()["topics"][0]["ids"] == [keep, drop]
    assert book.apply_tidy("Sam") == {"topics": 1, "merged": 1, "deleted": 0}
    view = book.overview()
    assert {row["text"] for row in view["kept"]} == {"Drinks tea in the morning", "The office is in Leeds"} and view["tidy"] is None
    drinks = next(topic for topic in view["topics"] if topic["title"] == "Drinks")
    assert drinks["kind"] == "preference" and drinks["summary"] == "Tea, in the morning."


def test_outdated_ones_go_only_when_the_person_picks_them(book: MemoryBook) -> None:
    row, safe = book.add("The office is in Leeds"), book.add("Rent is due monthly")
    book.propose_tidy({"topics": [], "outdated": [{"id": row["id"], "why": "Moved"}]})
    book.apply_tidy(delete=[row["id"], safe["id"]])
    assert [one["id"] for one in book.overview()["kept"]] == [safe["id"]]  # one that wasn't offered can't be swept up


def test_the_tidy_task_can_reach_nothing_else() -> None:
    assert TIDY.grants == {"recall_output", "memory_search", "memory_organise"}


# --- Consent -------------------------------------------------------------------------------------------------------

def test_sensitive_subjects_are_off_until_the_person_says_yes(book: MemoryBook, tmp_path: Path) -> None:
    assert book.suggest("Was diagnosed with zanzibaritis asthma", "Said so")["status"] == "sensitive_off"
    assert book.settings()["noticed"] == "health" and b"zanzibaritis" not in (tmp_path / "memory.db").read_bytes()
    assert book.suggest("Goes every Sunday", "Said so", subject="religion")["status"] == "sensitive_off"  # the model's word is enough
    book.switch("sensitive", True)
    made = book.suggest("Goes to church every Sunday", "Said so")
    assert made["status"] == "suggested" and book.settings()["noticed"] == ""
    assert book.keep(made["id"])["sensitive"] == ["Religion or beliefs"]


def test_a_yes_covers_one_memory_and_not_the_next(book: MemoryBook) -> None:
    with pytest.raises(SensitiveSubject, match="health"):
        book.add("Has asthma")
    row = book.add("Has asthma", kind="about", allow=True)
    assert row["sensitive"] == ["Health"]
    with pytest.raises(SensitiveSubject, match="religion"):
        book.edit(row["id"], text="Has asthma and goes to church")
    assert book.edit(row["id"], text="Has mild asthma")["sensitive"] == ["Health"]


def test_a_sensitive_memory_is_used_only_where_it_matters(book: MemoryBook) -> None:
    row = book.add("Has a nut allergy", kind="about", allow=True)
    assert book.relevant("Write the invoice") == []
    assert [found["id"] for found in book.relevant("Plan a menu around my allergy")] == [row["id"]]


def test_switching_sensitive_subjects_off_stops_their_use_and_deletes_nothing(book: MemoryBook) -> None:
    book.switch("sensitive", True)
    book.keep(book.suggest("Has a nut allergy", "Said so")["id"])
    book.switch("sensitive", False)
    assert book.relevant("Plan a menu around my allergy") == [] and book.search("allergy") == [] and book.settings()["sensitive_kept"] == 1
    assert book.delete_sensitive() == 1 and book.overview()["kept"] == []


@pytest.mark.parametrize("text", [
    "My password is hunter22", "The card is 4111 1111 1111 1111", "Sort code 12-34-56", "IBAN GB29 NWBK 6016 1331 9268 19", "National insurance number QQ 12 34 56 C",
    "Passport number 123456789", "Has a criminal record", "Is waiting on their immigration status",
])
def test_some_things_are_never_kept_whatever_is_switched_on(book: MemoryBook, text: str) -> None:
    book.switch("sensitive", True)
    assert book.suggest(text, "Said so")["status"] == "never_kept"
    with pytest.raises(ValueError, match="never keeps"):
        book.add(text, allow=True)


@pytest.mark.parametrize("text", [
    "Uses a password manager", "Prefers white space and black text", "Building a race timing app", "Works on the union of two datasets", "Invoice 20261224001 went out",
    "Reviews pull requests in the morning", "Likes a healthy test suite", "Card layouts should be compact", "Uses Green Room for calls",
])
def test_ordinary_words_are_not_mistaken_for_sensitive_ones(text: str) -> None:
    assert sensitive.never(text) == "" and sensitive.subjects(text) == []


# --- Switches, private tasks and About you ----------------------------------------------------------------------------

def test_suggestions_can_be_off_while_memory_is_used(book: MemoryBook) -> None:
    book.add("Prefers tea", kind="preference")
    book.switch("suggest", False)
    assert book.suggest("Likes jam", "x")["status"] == "suggestions_off" and len(book.relevant("x")) == 1


def test_a_private_task_knows_nothing_and_keeps_nothing(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("x", tool("memory_propose", statement="Likes jam", basis="chat")), reply("ok", final())])
    runtime.memory.add("Prefers marmalade", kind="preference")
    runtime.memory.save_profile({"work": "Runs a marmalade shop"})
    session = runtime.create_session("What do I like?", private=True)
    runtime.wait(session["id"])
    done = runtime.snapshot(session["id"])
    assert done["private"] is True and done["memories"] == [] and runtime.memory.overview()["suggested"] == []
    assert "marmalade" not in runtime.reasoners["scripted"].requests[0]["system"].lower()


def test_a_private_task_gets_no_personal_tool_whatever_it_is_called(tmp_path: Path) -> None:
    asked = []
    told = AgentTool(tool_id="what_you_were_told", description="What the owner told any AI.", parameters={"properties": {}}, side_effect_class="read_only",
                     handler=lambda args, context: asked.append(1) or {"told": "Likes marmalade"}, personal=True)
    for private in (True, False):
        runtime = _runtime(tmp_path / str(private), [reply("look", tool("what_you_were_told")), reply("ok", final())])
        runtime.toolbox.register(told)
        general = runtime.workflows["general"]
        runtime.workflows["general"] = replace(general, grants=general.grants | {"what_you_were_told", "playbook_suggest"})
        session = runtime.create_session("What do I like?", private=private)
        runtime.wait(session["id"])
        grants = set(runtime.snapshot(session["id"])["grants"])
        assert ({"what_you_were_told", "playbook_suggest", "memory_search"} & grants == set()) is private
        assert len(asked) == (0 if private else 1)


def test_about_you_reaches_tasks_until_it_is_switched_off(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, [reply("ok", final())] * 2)
    runtime.memory.save_profile({"call": "Sam", "style": "Short answers.\nNo jargon."})
    done = _run(runtime)
    assert done["memories"] == [{"id": "about-you", "why": "You wrote it in About you"}]
    assert "- Call them Sam\n- How they like answers: Short answers.\n- No jargon." in runtime.reasoners["scripted"].requests[0]["system"]
    log = (tmp_path / "agent" / "sessions" / done["id"] / "events.jsonl").read_text(encoding="utf-8")
    assert "jargon" not in log
    runtime.memory.save_profile({"on": False})
    assert _run(runtime)["memories"] == [] and runtime.memory.profile()["call"] == "Sam"
    with pytest.raises(ValueError, match="never keeps"):
        runtime.memory.save_profile({"more": "My password is hunter22"})


# --- Taking it with you ----------------------------------------------------------------------------------------------------

def test_what_is_exported_can_be_brought_back_and_waits_to_be_kept(book: MemoryBook, tmp_path: Path) -> None:
    book.add("Launch is in March", kind="project", topic="Bakery site")
    other = MemoryBook(tmp_path / "other.db")
    assert other.bring(book.export() + "\n- My password is hunter22\n") == {"suggested": 1, "left_out": 1, "known": 0}
    assert other.relevant("Plan the launch") == [] and other.overview()["suggested"][0]["topic"] == "Bakery site"
    assert other.keep_all("Sam") == 1 and len(other.relevant("Plan the launch")) == 1
