"""The person's own view of memory: what Chaser remembers, what it would like to, and what it used and why.

Memories sit under topics. A topic has a title, a short summary and its memories, so a task that touches one gets
the whole of it rather than a stray line. Built on the versioned store beside it, with these rules:

- Chaser only suggests. A suggestion does nothing until the person keeps it, in their words if they like.
- Kept memories reach a task by plain matching on this computer. No model runs to choose them.
- Every task's receipt names the memories it used by id and why, never by their words, so deleting a
  memory takes its words out of the store and the receipts still add up. What a past task was told stays
  in that task's own files.
- Deleting is real: every version goes, SQLite overwrites the space, and a summary that could still hold the
  words goes with it.
- Pausing stops both using and suggesting, and deletes nothing.
- Sensitive subjects need consent, and some things are never kept (memory/sensitive.py).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chaser_agent.memory import sensitive, topics
from chaser_agent.memory.models import MemoryRecord
from chaser_agent.memory.sqlite_store import SQLiteMemoryStore

KINDS = {"about": "About you", "preference": "How you like things", "project": "Projects", "fact": "Good to know"}
KEPT = ("reviewed", "promoted")
MAX_TEXT = 1000
MAX_SUMMARY = 500
MAX_WAITING = 60
MAX_IMPORT = 200
ALWAYS_USED = 6  # of "about you" and "how you like things", newest first
MATCHED = 6
SAME_TOPIC = 4  # more from a topic that matched, so a task sees the whole picture
MAX_CHARS = 3600
PROFILE_ID = "about-you"
PROFILE = {"call": 60, "work": 200, "style": 1000, "more": 1000}
SWITCHES = {"paused": False, "suggest": True, "sensitive": False, "profile_off": False}
MEMORY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
WORD = re.compile(r"[^\W_][\w'-]*", re.UNICODE)
COMMON = frozenset(
    "a an and any are as at be been but by can could did do does for from get give go had has have he help her him his how i if in into is it its just "
    "know let like make me my need new no not now of on one or our out please put see she should so some tell than that the their them then there these "
    "they this to today up us use want was we were what when where which who why will with would you your".split()
)


class SensitiveSubject(ValueError):
    """Held back until the person says yes to this one, or switches sensitive subjects on."""

    def __init__(self, found: list[str]) -> None:
        self.about = sensitive.names(found)
        super().__init__(f"This looks like it's about {self.about}. Chaser keeps that only if you say so.")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def words(text: str) -> set[str]:
    """The words worth matching on, with a plain plural folded in, so "invoices" finds "invoice"."""
    found = set()
    for word in WORD.findall(text.casefold()):
        word = word.strip("'-")
        if len(word) < 2 or word in COMMON:
            continue
        found.add(word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word)
    return found


def fingerprint(text: str) -> str:
    return hashlib.sha256(" ".join(sorted(words(text)) or [text.casefold().strip()]).encode("utf-8")).hexdigest()


def clean(text: Any, limit: int = MAX_TEXT) -> str:
    value = " ".join(str(text or "").split())
    if not value or len(value) > limit:
        raise ValueError(f"A memory is 1 to {limit} characters")
    refused = sensitive.never(value)
    if refused:
        raise ValueError(f"Chaser never keeps this kind of thing: {refused.lower()}")
    return value


def topic_key(kind: str, title: str) -> str:
    return "topic-" + hashlib.sha256(f"{kind}\0{title.casefold()}".encode("utf-8")).hexdigest()[:14]


class MemoryBook:
    def __init__(self, database: Path) -> None:
        self.store = SQLiteMemoryStore(database)
        with self._open() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_uses (
                    memory_id TEXT NOT NULL, session_id TEXT NOT NULL, at TEXT NOT NULL, why TEXT NOT NULL,
                    PRIMARY KEY (memory_id, session_id)
                );
                CREATE TABLE IF NOT EXISTS memory_declined (fingerprint TEXT PRIMARY KEY, at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS memory_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS memory_topics (key TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, at TEXT NOT NULL);
                """
            )

    def _open(self) -> Any:
        connection = sqlite3.connect(self.store.database_path, timeout=20, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA secure_delete = ON")
        return closing(connection)

    # --- Settings --------------------------------------------------------------------------------

    def _get(self, name: str) -> str:
        with self._open() as db:
            row = db.execute("SELECT value FROM memory_settings WHERE name = ?", (name,)).fetchone()
        return row["value"] if row else ""

    def _set(self, name: str, value: str) -> None:
        with self._open() as db:
            if value:
                db.execute("INSERT OR REPLACE INTO memory_settings VALUES (?, ?)", (name, value))
            else:
                db.execute("DELETE FROM memory_settings WHERE name = ?", (name,))

    def switched(self, name: str) -> bool:
        value = self._get(name)
        return value == "1" if value else SWITCHES[name]

    def switch(self, name: str, on: bool) -> bool:
        if name not in SWITCHES:
            raise ValueError(f"There is no switch called {name}")
        self._set(name, "1" if on else "0")
        if name == "sensitive":
            self._set("sensitive_noticed", "")
        return on

    def paused(self) -> bool:
        return self.switched("paused")

    def pause(self, paused: bool) -> bool:
        return self.switch("paused", paused)

    def settings(self) -> dict[str, Any]:
        noticed = [name for name in self._get("sensitive_noticed").split(",") if name in sensitive.SUBJECTS]
        return {
            "use": not self.paused(), "suggest": self.switched("suggest"), "sensitive": self.switched("sensitive"),
            "subjects": list(sensitive.SUBJECTS.values()), "never": list(sensitive.NEVER.values()),
            "noticed": sensitive.names(noticed), "sensitive_kept": sum(bool(record.metadata_json.get("sensitive")) for record in self._records(KEPT)),
        }

    def seen_notice(self) -> None:
        """The person has read that something sensitive was left out, and left the switch as it was."""
        self._set("sensitive_noticed", "")

    # --- About you: what the person typed about themselves -----------------------------------------

    def profile(self) -> dict[str, Any]:
        try:
            saved = json.loads(self._get("profile") or "{}")
        except ValueError:
            saved = {}
        return {**{name: str(saved.get(name) or "") for name in PROFILE}, "on": not self.switched("profile_off")}

    def save_profile(self, changes: dict[str, Any]) -> dict[str, Any]:
        value = {name: text for name, text in self.profile().items() if name != "on"}
        for name, limit in PROFILE.items():
            if name not in changes:
                continue
            text = "\n".join(" ".join(line.split()) for line in str(changes[name] or "").strip().splitlines())
            if len(text) > limit:
                raise ValueError(f"Keep that under {limit} characters")
            refused = sensitive.never(text)
            if refused:
                raise ValueError(f"Chaser never keeps this kind of thing: {refused.lower()}")
            value[name] = text
        self._set("profile", json.dumps(value, ensure_ascii=False) if any(value.values()) else "")
        if "on" in changes:
            self.switch("profile_off", not changes["on"])
        return self.profile()

    def _about_you(self) -> dict[str, str] | None:
        mine = self.profile()
        lines = [words_ + " " + mine[name] for name, words_ in (("call", "Call them"), ("work", "What they do:"), ("style", "How they like answers:"), ("more", "Also:")) if mine[name]]
        if not lines or not mine["on"]:
            return None
        return {"id": PROFILE_ID, "text": "\n".join(lines), "why": "You wrote it in About you", "topic": "Written by the operator about themselves"}

    # --- What's there ----------------------------------------------------------------------------

    def _records(self, statuses: tuple[str, ...]) -> list[MemoryRecord]:
        return self.store.retrieve(statuses=statuses, limit=5000)  # type: ignore[arg-type]

    @staticmethod
    def _kind(record: MemoryRecord) -> str:
        return record.memory_type if record.memory_type in KINDS else "fact"

    def _title(self, record: MemoryRecord) -> str:
        return str(record.metadata_json.get("topic") or "") or topics.place(self._kind(record), words(record.content), record.content, ())

    def _row(self, record: MemoryRecord, uses: dict[str, tuple[int, str]]) -> dict[str, Any]:
        count, last = uses.get(record.memory_id, (0, ""))
        kind = self._kind(record)
        title = self._title(record)
        return {
            "id": record.memory_id, "text": record.content, "kind": kind, "kind_label": KINDS[kind], "topic": title, "topic_key": topic_key(kind, title),
            "sensitive": [sensitive.SUBJECTS[name] for name in record.metadata_json.get("sensitive") or [] if name in sensitive.SUBJECTS],
            "why": str(record.metadata_json.get("basis") or ""), "from_session": record.run_id if record.run_id.startswith("as-") else None,
            "added_by": str(record.metadata_json.get("added_by") or ""), "at": record.created_at, "changed_at": record.reviewed_at,
            "used": count, "last_used": last or None,
        }

    def _topics(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tasks: dict[str, set[str]] = {}  # a task that used three memories from one topic used the topic once
        with self._open() as db:
            for use in db.execute("SELECT memory_id, session_id FROM memory_uses"):
                tasks.setdefault(use["memory_id"], set()).add(use["session_id"])
        with self._open() as db:
            written = {row["key"]: row["summary"] for row in db.execute("SELECT key, summary FROM memory_topics")}
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            topic = found.setdefault(row["topic_key"], {"key": row["topic_key"], "kind": row["kind"], "kind_label": row["kind_label"], "title": row["topic"], "memories": []})
            topic["memories"].append(row)
        for topic in found.values():
            inside = topic["memories"]
            topic["summary"] = written.get(topic["key"], "")
            topic["written"] = bool(topic["summary"])
            topic["summary"] = topic["summary"] or self._plain_summary([row["text"] for row in inside])
            topic["used"] = len(set().union(*(tasks.get(row["id"], set()) for row in inside)))
            topic["last_used"] = max((row["last_used"] or "" for row in inside), default="") or None
            topic["changed_at"] = max((row["changed_at"] or row["at"] for row in inside), default="")
            topic["sensitive"] = sorted({name for row in inside for name in row["sensitive"]})
        order = list(KINDS)
        return sorted(sorted(found.values(), key=lambda topic: topic["changed_at"], reverse=True), key=lambda topic: order.index(topic["kind"]))

    @staticmethod
    def _plain_summary(texts: list[str]) -> str:
        """The first things under a heading, for when nobody has written a summary."""
        line = ". ".join(text.rstrip(". ") for text in texts[:2])
        line = line if len(line) <= 180 else line[:180].rsplit(" ", 1)[0] + "…"
        return line + ("." if not line.endswith("…") else "") + (f" And {len(texts) - 2} more." if len(texts) > 2 else "")

    def overview(self) -> dict[str, Any]:
        with self._open() as db:
            uses = {row["memory_id"]: (row["n"], row["last"]) for row in
                    db.execute("SELECT memory_id, COUNT(*) AS n, MAX(at) AS last FROM memory_uses GROUP BY memory_id")}
        kept = [self._row(record, uses) for record in self._records(KEPT)]
        return {
            "paused": self.paused(), "kinds": KINDS, "kept": kept, "topics": self._topics(kept), "settings": self.settings(), "tidy": self.tidy(),
            "suggested": [self._row(record, uses) for record in self._records(("candidate",))],
        }

    def get(self, memory_id: str) -> dict[str, Any]:
        record = self._need(memory_id)
        with self._open() as db:
            rows = db.execute("SELECT session_id, at, why FROM memory_uses WHERE memory_id = ? ORDER BY at DESC LIMIT 30", (memory_id,)).fetchall()
            count = db.execute("SELECT COUNT(*) AS n FROM memory_uses WHERE memory_id = ?", (memory_id,)).fetchone()["n"]
        versions: list[dict[str, Any]] = []
        for earlier in self.store.history(memory_id):
            if not versions or versions[-1]["text"] != earlier.content:
                versions.append({"text": earlier.content, "at": earlier.reviewed_at or earlier.created_at})
        return {**self._row(record, {memory_id: (count, rows[0]["at"] if rows else "")}), "status": record.status,
                "earlier": versions[:-1], "used_in": [dict(row) for row in rows]}

    def _need(self, memory_id: str) -> MemoryRecord:
        record = self.store.get(memory_id) if MEMORY_ID.fullmatch(memory_id or "") else None
        if record is None or record.status not in (*KEPT, "candidate"):
            raise KeyError(memory_id)
        return record

    def _same(self, text: str) -> MemoryRecord | None:
        mark = fingerprint(text)
        return next((record for record in self._records((*KEPT, "candidate")) if fingerprint(record.content) == mark), None)

    def _file_under(self, text: str, kind: str, title: str = "") -> str:
        """The heading for this memory: the one given, matched to one already there, or worked out from its words."""
        known: dict[str, tuple[str, set[str], set[str]]] = {}
        for record in self._records((*KEPT, "candidate")):
            if self._kind(record) == kind:
                name = self._title(record)
                known.setdefault(name, (name, words(name), set()))[2].update(words(record.content))
        title = topics.tidy_title(title)
        if title and not sensitive.never(title):
            return next((name for name, bag, _ in known.values() if bag == words(title) or name.casefold() == title.casefold()), title)
        return topics.place(kind, words(text), text, known.values())

    # --- Suggesting and deciding -----------------------------------------------------------------

    def _create(self, text: str, kind: str, *, basis: str, run_id: str, added_by: str, title: str = "", subjects: list[str] | None = None,
                read_before: list[dict[str, Any]] | None = None) -> MemoryRecord:
        at = _now()
        kind = kind if kind in KINDS else "fact"
        memory_id = "mem-" + hashlib.sha256(f"{at}\0{run_id}\0{text}".encode("utf-8")).hexdigest()[:16]
        about = {"basis": " ".join(basis.split())[:MAX_TEXT], "added_by": added_by, "topic": self._file_under(text, kind, title)}
        if subjects:
            about["sensitive"] = subjects
        if read_before:
            about["read_before"] = [{"tool": row["tool"], "sha256": row["sha256"]} for row in read_before[-20:]]
            about["injection_signals"] = sorted({signal for row in read_before for signal in row["signals"]})
        record = MemoryRecord(
            memory_id=memory_id, memory_type=kind, content=text, status="candidate", scope="operator",
            privacy_class="private", stability="stable", confidence="operator_stated" if added_by == "you" else "agent_proposed",
            source_refs=(run_id,), claim_refs=(), run_id=run_id, created_at=at, metadata_json=about,
        )
        self.store.create(record)
        return record

    def suggest(self, text: str, basis: str, *, kind: str = "fact", session_id: str = "", topic: str = "", subject: str = "", added_by: str = "chaser", limit: int = MAX_WAITING,
                read_before: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Chaser would like to remember something. Says what became of it; nothing is used until the person keeps it."""
        refused = sensitive.never(f"{text} {basis}")
        if refused:
            return {"status": "never_kept", "note": f"Chaser never keeps {refused.lower()}, even if asked."}
        text = clean(text)
        if self.paused():
            return {"status": "memory_paused", "note": "The operator has paused memory, so nothing was suggested."}
        if added_by == "chaser" and not self.switched("suggest"):
            return {"status": "suggestions_off", "note": "The operator has switched suggestions off, so nothing was suggested."}
        found = sensitive.subjects(text, subject)
        if found and not self.switched("sensitive"):
            noticed = [name for name in self._get("sensitive_noticed").split(",") if name]
            self._set("sensitive_noticed", ",".join(dict.fromkeys([*noticed, *found])))  # the subject only, never the words
            return {"status": "sensitive_off", "note": f"This is about {sensitive.names(found)}. The operator hasn't switched sensitive subjects on, so it was not kept. Don't suggest it again."}
        same = self._same(text)
        if same is not None:
            return {"status": "already_remembered" if same.status in KEPT else "already_suggested", "id": same.memory_id}
        with self._open() as db:
            declined = db.execute("SELECT 1 FROM memory_declined WHERE fingerprint = ?", (fingerprint(text),)).fetchone()
        if declined:
            return {"status": "declined_before", "note": "The operator said no to this before. Don't suggest it again."}
        if len(self._records(("candidate",))) >= limit:
            return {"status": "too_many_waiting", "note": "Too many suggestions are waiting for the operator already."}
        record = self._create(text, kind, basis=basis, run_id=session_id or "operator", added_by=added_by, title=topic, subjects=found, read_before=read_before)
        return {"status": "suggested", "id": record.memory_id, "topic": record.metadata_json["topic"], "note": "A person decides whether to keep this. It will not be used until then."}

    def _review(self, record: MemoryRecord, by: str, text: str | None = None, kind: str | None = None, topic: str | None = None, allow: bool = False) -> MemoryRecord:
        text = text or record.content
        new_kind = kind if kind in KINDS else self._kind(record)
        about = dict(record.metadata_json)
        if text != record.content or allow:
            found = sensitive.subjects(text)
            # Words the person changed are looked at afresh. A yes they gave before doesn't cover a new subject.
            if found and not allow and not self.switched("sensitive") and not set(found) <= set(about.get("sensitive") or []):
                raise SensitiveSubject(found)
            about["sensitive"] = found or (about.get("sensitive") or [] if text == record.content else [])
        if allow and about.get("sensitive"):
            about["allowed"] = True
        before = (self._kind(record), self._title(record))
        if topic is not None or new_kind != before[0] or not about.get("topic"):
            about["topic"] = self._file_under(text, new_kind, topic or "")
        changed = replace(record, status="reviewed", reviewed_at=_now(), reviewer_id=by or "local_operator", content=text, memory_type=new_kind, promoted_at=None, metadata_json=about)
        self.store.revise(changed)
        if text != record.content or (new_kind, about["topic"]) != before:
            self._drop_summary(*before)
            if record.status in KEPT:
                self._set("tidy", "")
        return changed

    def add(self, text: str, *, kind: str = "fact", by: str = "", topic: str = "", allow: bool = False) -> dict[str, Any]:
        text = clean(text)
        found = sensitive.subjects(text)
        if found and not allow and not self.switched("sensitive"):
            raise SensitiveSubject(found)
        same = self._same(text)
        record = same or self._create(text, kind, basis="", run_id="operator", added_by="you", title=topic, subjects=found)
        return self.get(self._review(record, by, text, kind, topic or None, allow).memory_id)

    def keep(self, memory_id: str, *, text: str | None = None, kind: str | None = None, topic: str | None = None, by: str = "", allow: bool = False) -> dict[str, Any]:
        return self.get(self._review(self._need(memory_id), by, clean(text) if text is not None else None, kind, topic, allow).memory_id)

    edit = keep  # changing a kept memory is keeping it in new words; the earlier words stay until it's deleted

    def keep_all(self, by: str = "") -> int:
        waiting = self._records(("candidate",))
        for record in reversed(waiting):
            self._review(record, by)
        return len(waiting)

    def decline(self, memory_id: str) -> None:
        """No to a suggestion. Its words go; a one-way mark stays so it isn't suggested again."""
        record = self._need(memory_id)
        if record.status != "candidate":
            raise ValueError("That one is already kept. Delete it instead.")
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO memory_declined VALUES (?, ?)", (fingerprint(record.content), _now()))
        self.delete(memory_id)

    def delete(self, memory_id: str) -> None:
        record = self._need(memory_id)
        self.store.delete(memory_id)
        self._drop_summary(self._kind(record), self._title(record))
        with self._open() as db:
            db.execute("DELETE FROM memory_uses WHERE memory_id = ?", (memory_id,))
            db.execute("DELETE FROM memory_settings WHERE name = 'tidy'")

    def delete_all(self) -> int:
        """Every memory, suggestion, summary and mark. What's typed in About you has its own button."""
        records = self._records((*KEPT, "candidate"))
        for record in records:
            self.store.delete(record.memory_id)
        with self._open() as db:
            for table in ("memory_uses", "memory_declined", "memory_topics"):
                db.execute(f"DELETE FROM {table}")  # noqa: S608 - three fixed names
            db.execute("DELETE FROM memory_settings WHERE name IN ('tidy', 'sensitive_noticed')")
        return len(records)

    def delete_sensitive(self) -> int:
        found = [record for record in self._records((*KEPT, "candidate")) if record.metadata_json.get("sensitive")]
        for record in found:
            self.delete(record.memory_id)
        return len(found)

    # --- Topics ------------------------------------------------------------------------------------

    def _drop_summary(self, kind: str, title: str) -> None:
        """A written summary can still hold the words of a memory that changed or went, so it goes too."""
        with self._open() as db:
            db.execute("DELETE FROM memory_topics WHERE key = ?", (topic_key(kind, title),))

    def _write_summary(self, kind: str, title: str, summary: str) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO memory_topics VALUES (?, ?, ?, ?, ?)", (topic_key(kind, title), kind, title, summary, _now()))

    def _inside(self, key: str) -> list[MemoryRecord]:
        found = [record for record in self._records(KEPT) if topic_key(self._kind(record), self._title(record)) == key]
        if not found:
            raise KeyError(key)
        return found

    def topic(self, key: str) -> dict[str, Any]:
        found = next((row for row in self.overview()["topics"] if row["key"] == key), None)
        if found is None:
            raise KeyError(key)
        return found

    def change_topic(self, key: str, *, title: str | None = None, summary: str | None = None, by: str = "") -> dict[str, Any]:
        """The person's own title or summary for a topic. A title already in use joins the two."""
        inside = self._inside(key)
        kind, old = self._kind(inside[0]), self._title(inside[0])
        written = next((row["summary"] for row in self.overview()["topics"] if row["key"] == key and row["written"]), "")
        name = clean(topics.tidy_title(title), topics.MAX_TITLE) if title is not None else old
        if name != old:
            for record in reversed(inside):
                self._review(record, by, topic=name)
            self._drop_summary(kind, old)
            name = self._title(self._need(inside[0].memory_id))
        words_ = clean(summary, MAX_SUMMARY) if summary else ("" if summary is not None else written)
        if words_:
            self._write_summary(kind, name, words_)
        elif summary is not None:
            self._drop_summary(kind, name)
        return self.topic(topic_key(kind, name))

    def delete_topic(self, key: str) -> int:
        inside = self._inside(key)
        for record in inside:
            self.delete(record.memory_id)
        return len(inside)

    # --- Tidying: Chaser proposes headings, summaries and merges, and the person applies them ----------

    def propose_tidy(self, value: dict[str, Any], session_id: str = "") -> dict[str, Any]:
        kept = {record.memory_id: record for record in self._records(KEPT)}
        placed: set[str] = set()
        merges = []
        for row in value.get("merges") or []:
            keep, drop = str(row.get("keep") or ""), [one for one in dict.fromkeys(row.get("drop") or []) if one in kept and one != row.get("keep")]
            if keep in kept and drop and not placed & {keep, *drop}:
                placed |= {keep, *drop}
                merges.append({"keep": keep, "drop": drop, "text": clean(row.get("text") or kept[keep].content), "why": str(row.get("why") or "")[:200],
                               "from": [kept[one].content for one in (keep, *drop)]})
        filed: set[str] = set()
        groups = []
        for row in value.get("topics") or []:
            ids = [one for one in dict.fromkeys(row.get("memory_ids") or []) if one in kept and one not in filed]
            title = topics.tidy_title(row.get("title"))
            if not ids or not title or sensitive.never(title):
                continue
            filed |= set(ids)
            summary = " ".join(str(row.get("summary") or "").split())[:MAX_SUMMARY]
            groups.append({"title": title, "kind": row.get("kind") if row.get("kind") in KINDS else self._kind(kept[ids[0]]), "summary": "" if sensitive.never(summary) else summary, "ids": ids})
        old = [{"id": row["id"], "text": kept[row["id"]].content, "why": str(row.get("why") or "")[:200]} for row in value.get("outdated") or [] if row.get("id") in kept and row["id"] not in placed]
        if not groups and not merges and not old:
            return {"status": "nothing_to_tidy", "note": "None of that matched a kept memory."}
        self._set("tidy", json.dumps({"topics": groups, "merges": merges, "outdated": old, "at": _now(), "session": session_id}, ensure_ascii=False))
        return {"status": "waiting_for_the_operator", "topics": len(groups), "merges": len(merges), "outdated": len(old), "note": "They'll see each change and decide. Nothing has changed yet."}

    def tidy(self) -> dict[str, Any] | None:
        try:
            return json.loads(self._get("tidy") or "null")
        except ValueError:
            return None

    def apply_tidy(self, by: str = "", delete: list[str] | None = None) -> dict[str, int]:
        plan = self.tidy()
        if plan is None:
            raise ValueError("There's nothing waiting to be tidied")
        kept = {record.memory_id for record in self._records(KEPT)}
        gone: set[str] = set()
        for row in plan["merges"]:
            if row["keep"] in kept and set(row["drop"]) <= kept:
                self._review(self._need(row["keep"]), by, row["text"], allow=bool(self._need(row["keep"]).metadata_json.get("allowed")))
                for one in row["drop"]:
                    self.delete(one)
                gone |= set(row["drop"])
        offered = {row["id"] for row in plan["outdated"]}
        for one in delete or []:
            if one in offered & kept - gone:
                self.delete(one)
                gone.add(one)
        for group in plan["topics"]:
            ids = [one for one in group["ids"] if one in kept - gone]
            for one in ids:
                record = self._need(one)
                if (self._kind(record), self._title(record)) != (group["kind"], group["title"]):
                    self._review(record, by, kind=group["kind"], topic=group["title"])
            if ids and group["summary"]:
                self._write_summary(group["kind"], self._title(self._need(ids[0])), group["summary"])
        self._set("tidy", "")
        return {"topics": len(plan["topics"]), "merged": len(gone - offered), "deleted": len(gone & offered)}

    def drop_tidy(self) -> None:
        self._set("tidy", "")

    # --- Taking it with you --------------------------------------------------------------------------

    def export(self) -> str:
        """Everything kept, as Markdown a person can read and any other assistant can take."""
        lines = ["# What Chaser remembers", ""]
        mine = self.profile()
        said = [(name, mine[key]) for key, name in (("call", "Call me"), ("work", "What I do"), ("style", "How I like answers"), ("more", "Also")) if mine[key]]
        if said:
            lines += ["## About me", "", *[f"- {name}: {' '.join(text.split())}" for name, text in said], ""]
        for topic in self.overview()["topics"]:
            lines += [f"## {topic['title']}", ""] + ([topic["summary"], ""] if topic["written"] else []) + [f"- {row['text']}" for row in topic["memories"]] + [""]
        return "\n".join(lines)

    def bring(self, text: str) -> dict[str, int]:
        """Memories from another assistant, or an earlier export. Each waits as a suggestion, and none is used until it's kept."""
        title, found = "", {"suggested": 0, "left_out": 0, "known": 0}
        for line in str(text).splitlines():
            head = re.match(r"^\s*#{1,6}\s+(.+)$", line)
            if head:
                title = topics.tidy_title(head.group(1))
                continue
            body = re.sub(r"^\s*(?:[-*•]|\d{1,3}[.)])\s+", "", line).strip()
            if len(body) < 4 or (body == line.strip() and len(body.split()) < 3):
                continue
            result = self.suggest(body[:MAX_TEXT], "You brought this in", topic=title, added_by="import", limit=MAX_IMPORT)["status"]
            found["suggested" if result == "suggested" else "known" if result.startswith("already") else "left_out"] += 1
        return found

    # --- Using -------------------------------------------------------------------------------------

    def _usable(self) -> list[MemoryRecord]:
        """Kept, and allowed: a sensitive one needs the switch, or the yes the person gave to that one."""
        on = self.switched("sensitive")
        return [record for record in self._records(KEPT) if on or not record.metadata_json.get("sensitive") or record.metadata_json.get("allowed")]

    def relevant(self, goal: str) -> list[dict[str, Any]]:
        """The kept memories for one task, each with the reason it was picked and the topic it sits under."""
        mine = self._about_you()
        rows: list[dict[str, Any]] = [mine] if mine else []
        if self.paused():
            return rows
        records = self._usable()
        picked = [(record, "Always used: " + KINDS[record.memory_type].lower()) for record in records
                  if record.memory_type in {"about", "preference"} and not record.metadata_json.get("sensitive")][:ALWAYS_USED]
        chosen = {record.memory_id for record, _ in picked}
        wanted = words(goal)
        titles = {record.memory_id: self._title(record) for record in records}
        bags = {record.memory_id: words(f"{record.content} {titles[record.memory_id]} {' '.join(record.tags)}") for record in records}
        spread = {word: sum(word in bag for bag in bags.values()) for word in wanted}
        scored = []
        for record in records:
            if record.memory_id in chosen:
                continue
            shared = wanted & bags[record.memory_id]
            # A word in most memories says little; one in few says a lot (inverse document frequency).
            score = sum(math.log(1 + len(records) / spread[word]) * (1.0 if len(word) > 3 else 0.5) for word in shared)
            if score >= 0.6:
                scored.append((score, record, shared))
        scored.sort(key=lambda row: (-row[0], row[1].memory_id))
        matched = scored[:MATCHED]
        for _, record, shared in matched:
            picked.append((record, "Matches: " + ", ".join(sorted(shared, key=lambda word: (spread[word], word))[:3])))
            chosen.add(record.memory_id)
        # The rest of a topic that matched, so the task sees the whole of it. Sensitive ones only ever come in by matching.
        for title in dict.fromkeys((record.memory_type, titles[record.memory_id]) for _, record, _ in matched):
            rest = [record for record in records if (record.memory_type, titles[record.memory_id]) == title and record.memory_id not in chosen and not record.metadata_json.get("sensitive")]
            for record in rest[:SAME_TOPIC]:
                picked.append((record, f"Same topic: {title[1]}"))
                chosen.add(record.memory_id)
        used = 0
        for at, (record, why) in enumerate(picked):
            used += len(record.content)
            if at and used > MAX_CHARS:
                break
            rows.append({"id": record.memory_id, "text": record.content, "why": why, "topic": titles[record.memory_id]})
        return rows

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Kept memories sharing any word with the query, best first; the newest ones when nothing is asked."""
        if self.paused():
            return []
        wanted = words(query)
        records = self._usable()
        if wanted:
            scored = [(len(wanted & words(f"{record.content} {self._title(record)} {' '.join(record.tags)}")), record) for record in records]
            records = [record for score, record in sorted(scored, key=lambda row: -row[0]) if score]
        return [self._row(record, {}) for record in records[:limit]]

    def mark_used(self, session_id: str, used: list[dict[str, str]]) -> None:
        at = _now()
        with self._open() as db:
            db.executemany("INSERT OR REPLACE INTO memory_uses VALUES (?, ?, ?, ?)", [(row["id"], session_id, at, row["why"]) for row in used])

    # --- Suggestions the person waved away (agent/suggestions.py) ----------------------------------

    def hidden(self) -> set[str]:
        with self._open() as db:
            return {row["fingerprint"] for row in db.execute("SELECT fingerprint FROM memory_declined WHERE fingerprint LIKE 'idea:%'")}

    def hide(self, key: str) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO memory_declined VALUES (?, ?)", (f"idea:{key[:120]}", _now()))
