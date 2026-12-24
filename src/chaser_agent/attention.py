"""What needs you, across every agent on this computer: one list, whoever is asking.

Chaser's own questions and approvals come from its sessions. Other agents report theirs by leaving a
small file in the person's own Chaser folder, usually through a hook (`chaser attention hook`), so it
works even when Chaser's service isn't running. A pack can add a source of its own with `add_source`.

Three rules keep it honest:
- A report is words from another program. It is shown as text, marked with who sent it, and never
  given to a model or treated as an instruction.
- Chaser can't approve another agent's request. The list says where to go; the yes is given there.
- A report goes stale by itself, because the agent that sent it may be gone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import weakref
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from chaser_agent import chaser_home

FOLDER = "attention"
NEEDS_YOU = {"approval", "question"}
ENDED = {"finished": "Finished", "failed": "Couldn't finish", "budget_stopped": "Stopped at its limit"}
NEWS_FOR = 180  # seconds


def asked_for(pending: dict[str, Any]) -> str:
    """What a waiting approval is for, as a person would say it."""
    return str(pending.get("words") or pending.get("description") or pending.get("tool") or "")


# How long a report of each kind stands before it's dropped, in seconds.
STANDS_FOR = {"approval": 30 * 60, "question": 4 * 60 * 60, "working": 30 * 60, "finished": 20 * 60}
LONGEST = 7 * 24 * 60 * 60
MAX_FILES, MAX_BYTES, MAX_ITEMS = 300, 8000, 60
SOURCE = re.compile(r"[a-z0-9]([a-z0-9]|-(?!-)){0,39}")
KEY = re.compile(r"[a-z0-9]([a-z0-9]|-(?!-)){0,39}--[0-9a-f]{20}")
LINK = re.compile(r"https://[^\s\"'<>\\]{3,400}|http://127\.0\.0\.1(:\d{1,5})?(/[^\s\"'<>\\]{0,400})?")
LABELS = {"chaser": "Chaser", "claude-code": "Claude Code", "codex": "Codex", "chaseos": "ChaseOS", "hermes": "Hermes", "gemini": "Gemini", "copilot": "Copilot"}
SOURCE_EVERY = 30  # seconds between readings of a pack's source


def clean(text: Any, limit: int) -> str:
    """One line of plain text: no control, format or direction characters another program could hide things with."""
    kept = "".join(" " if unicodedata.category(c)[0] == "C" or unicodedata.category(c) in {"Zl", "Zp"} else c for c in str(text or ""))
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[: limit - 1].rstrip() + "…"


def label(source: str) -> str:
    return LABELS.get(source) or source.replace("-", " ").capitalize()


def folder() -> Path:
    return chaser_home.home() / FOLDER


def _file(source: str, item_id: str) -> Path:
    return folder() / f"{source}--{hashlib.sha256(item_id.encode('utf-8')).hexdigest()[:20]}.json"


def report(source: str, item_id: str, kind: str, title: str, *, detail: str = "", link: str = "", stands_for: float | None = None,
           now: float | None = None) -> dict[str, Any]:
    """Leave or replace one report. The same source and id is the same item."""
    if not SOURCE.fullmatch(source or "") or source == "chaser":
        raise ValueError('Name the agent in lowercase letters, numbers and dashes, for example codex. "chaser" is Chaser\'s own.')
    if kind not in STANDS_FOR:
        raise ValueError(f"The kind is one of: {', '.join(STANDS_FOR)}.")
    title = clean(title, 140)
    if not title:
        raise ValueError("Say in a few words what it is, with --title.")
    if link and not LINK.fullmatch(link):
        raise ValueError("A link is https, or a page on this computer at http://127.0.0.1.")
    now = time.time() if now is None else now
    item = {"source": source, "id": clean(item_id, 200) or "main", "kind": kind, "title": title, "detail": clean(detail, 300), "link": link,
            "at": now, "until": now + min(LONGEST, max(1.0, stands_for or STANDS_FOR[kind]))}
    target = _file(source, item["id"])
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".new-", dir=target.parent)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(item, stream, ensure_ascii=False)
    os.replace(temporary, target)
    return item


def clear(source: str, item_id: str | None = None) -> int:
    """Drop one report, or everything an agent has said. Returns how many went."""
    if not SOURCE.fullmatch(source or ""):
        raise ValueError("Name the agent, for example codex.")
    gone = 0
    for path in [_file(source, clean(item_id, 200) or "main")] if item_id else list(folder().glob(f"{source}--*.json")):
        try:
            path.unlink()
            gone += 1
        except FileNotFoundError:
            pass
    return gone


def _read(path: Path, now: float) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        source, kind, at, until = value["source"], value["kind"], float(value["at"]), float(value["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    # A file is only believed if report() could have written it.
    if not isinstance(source, str) or source == "chaser" or kind not in STANDS_FOR or not KEY.fullmatch(path.stem) or path.stem.split("--")[0] != source:
        return None
    if at > now + 120 or until > at + LONGEST:
        return None
    if until <= now:
        path.unlink(missing_ok=True)
        return None
    link = value.get("link") if isinstance(value.get("link"), str) else ""
    return {"key": path.stem, "source": source, "kind": kind, "title": clean(value.get("title"), 140) or kind, "detail": clean(value.get("detail"), 300),
            "link": link if LINK.fullmatch(link) else "", "at": at, "can_dismiss": True}


def reported(now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    try:
        paths = sorted(folder().glob("*--*.json"))[:MAX_FILES]
    except OSError:
        return []
    return [item for item in (_read(path, now) for path in paths) if item]


def dismiss(key: str) -> bool:
    """Take one report off the list. It says nothing to the agent that sent it."""
    if not KEY.fullmatch(key or ""):
        return False
    try:
        (folder() / f"{key}.json").unlink()
        return True
    except OSError:
        return False


# --- A pack's own source ---------------------------------------------------------------------------

class _Source:
    """Something a pack knows how to ask, such as a shared task board. Read in the background, so a slow one never holds the list up."""

    def __init__(self, name: str, read: Callable[[], list[dict[str, Any]]]) -> None:
        self.name, self.read = name, read
        self.items: list[dict[str, Any]] = []
        self.read_at: float | None = None
        self.error = ""
        self.busy = threading.Lock()

    def current(self) -> list[dict[str, Any]]:
        due = self.read_at is None or time.monotonic() - self.read_at > SOURCE_EVERY
        if due and self.busy.acquire(blocking=False):
            threading.Thread(target=self._refresh, daemon=True).start()
        return self.items

    def _row(self, row: dict[str, Any]) -> dict[str, Any]:
        link = str(row.get("link") or "")
        return {"key": f"{self.name}:{clean(row.get('id'), 80)}", "source": self.name, "kind": row["kind"], "title": clean(row.get("title"), 140) or row["kind"],
                "detail": clean(row.get("detail"), 300), "link": link if LINK.fullmatch(link) else "", "at": float(row.get("at") or time.time()), "can_dismiss": False}

    def _refresh(self) -> None:
        try:
            self.items = [self._row(row) for row in list(self.read() or [])[:MAX_ITEMS] if row.get("kind") in STANDS_FOR]
            self.error = ""
        except Exception as exc:  # noqa: BLE001 - a pack's fault must not take the list down with it
            self.error = clean(f"{type(exc).__name__}: {exc}", 160)
        finally:
            self.read_at = time.monotonic()
            self.busy.release()


_SOURCES: "weakref.WeakKeyDictionary[Any, dict[str, _Source]]" = weakref.WeakKeyDictionary()


def add_source(runtime: Any, name: str, read: Callable[[], list[dict[str, Any]]]) -> None:
    """For packs: `read` returns rows of {id, kind, title, detail?, link?, at?}. It's called at most every 30 seconds."""
    if not SOURCE.fullmatch(name) or name == "chaser":
        raise ValueError("Name the source in lowercase letters, numbers and dashes.")
    _SOURCES.setdefault(runtime, {})[name] = _Source(name, read)


# --- The list ----------------------------------------------------------------------------------------

def _stamp(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def _own(runtime: Any) -> list[dict[str, Any]]:
    status = runtime.status()
    rows = []
    for session_id in status["waiting_for_operator"] + status["active_sessions"]:
        try:
            session = runtime.snapshot(session_id)
        except LookupError:
            continue
        pending = session["pending"]
        kind = "working" if not pending else "question" if pending.get("kind") == "question" else "approval"
        detail = (pending.get("question") if kind == "question" else asked_for(pending)) if pending else ""
        rows.append({"key": session_id, "source": "chaser", "kind": kind, "title": clean(session["title"], 140), "detail": clean(detail, 300), "link": "",
                     "at": _stamp(session["updated_at"]), "session": session_id, "can_dismiss": False})
    return rows


def _just_ended(runtime: Any) -> list[dict[str, str]]:
    """Chaser's own tasks that ended in the last few minutes, so a window that's out of sight can say so once. A task you stopped isn't news."""
    now = time.time()
    return [{"key": f"{row['id']}@{row['updated_at']}", "words": ENDED[row["status"]], "title": clean(row["title"], 140)}
            for row in runtime.list_sessions() if row["status"] in ENDED and now - _stamp(row["updated_at"]) < NEWS_FOR]


def overview(runtime: Any) -> dict[str, Any]:
    """Everything waiting or working. The longest wait comes first, since that agent has been stuck longest."""
    sources = _SOURCES.get(runtime, {})
    rows = _own(runtime) + reported() + [row for source in sources.values() for row in source.current()]
    order = {"approval": 0, "question": 0, "working": 1, "finished": 2}
    rows.sort(key=lambda row: (order[row["kind"]], row["at"] if row["kind"] in NEEDS_YOU else -row["at"]))
    return {"waiting": sum(row["kind"] in NEEDS_YOU for row in rows), "working": sum(row["kind"] == "working" for row in rows),
            "items": rows[:MAX_ITEMS], "more": max(0, len(rows) - MAX_ITEMS), "labels": {name: label(name) for name in sorted({row["source"] for row in rows} | {"chaser"})},
            "just_ended": _just_ended(runtime), "unreadable": sorted(source.name for source in sources.values() if source.error)}


# --- Hooks: other agents' own events, turned into reports --------------------------------------------

def from_hook(agent: str, event: dict[str, Any]) -> dict[str, Any] | None:
    """One event from an agent's own hook. Only that it's waiting, working or done is kept, never what was said.

    Claude Code sends hook events on standard input; Codex passes one to its `notify` program.
    """
    where = clean(re.split(r"[\\/]", str(event.get("cwd") or "").rstrip("\\/"))[-1], 60)
    place = f" in {where}" if where else ""
    if agent == "claude-code":
        name, item_id = event.get("hook_event_name"), str(event.get("session_id") or "main")
        if name == "Notification":
            kind = {"permission_prompt": "approval", "idle_prompt": "question", "elicitation_dialog": "question"}.get(str(event.get("notification_type") or ""))
            if kind is None:
                return None
            return report(agent, item_id, kind, f"Needs your yes{place}" if kind == "approval" else f"Waiting for your reply{place}")
        if name in {"UserPromptSubmit", "PostToolUse"}:
            return report(agent, item_id, "working", f"Working{place}")
        if name == "Stop":
            return report(agent, item_id, "finished", f"Finished its turn{place}")
        if name == "SessionEnd":
            clear(agent, item_id)
        return None
    if agent == "codex":
        kind, item_id = event.get("type"), str(event.get("thread-id") or event.get("cwd") or "main")
        if kind == "agent-turn-complete":
            return report(agent, item_id, "finished", f"Finished its turn{place}")
        if kind == "approval-requested":
            return report(agent, item_id, "approval", f"Needs your yes{place}")
        return None
    raise ValueError("Hooks are understood from claude-code and codex. Any other agent can use: chaser attention report")


def hook_setup(agent: str, command: str = "chaser") -> str:
    """What to add to an agent's own settings. Shown, never written: they're that agent's settings, and the person's choice."""
    if agent == "claude-code":
        run = {"hooks": [{"type": "command", "command": f"{command} attention hook claude-code", "async": True}]}
        return json.dumps({"hooks": {name: [run] for name in ("Notification", "UserPromptSubmit", "Stop", "SessionEnd")}}, indent=2)
    if agent == "codex":
        return f'notify = [{json.dumps(command)}, "attention", "hook", "codex"]'
    raise ValueError("There's a ready-made setup for claude-code and codex. Any other agent can use: chaser attention report")
