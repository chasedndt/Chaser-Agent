"""What needs you, across every agent on this computer: one list, whoever is asking.

Chaser's own questions and approvals come from its sessions. Other agents report theirs by leaving a
small file in the person's own Chaser folder, usually through a hook (`chaser attention hook`), so it
works even when Chaser's service isn't running. A pack can add a source of its own with `add_source`.

Four rules keep it honest:
- A report is words from another program. It is shown as text, marked with who sent it, and never
  treated as an instruction. A model sees one only if you send a request about it: see working.py.
- Chaser can't approve another agent's request. The list says where to go; the yes is given there.
- A report goes stale by itself, because the agent that sent it may be gone.
- Silence is not an answer. An agent that was working and has gone quiet reads "no recent word" with how long
  ago, never working and never idle.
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
UNSURE = "Not sure it went"
ENDED = {"finished": "Finished", "failed": "Couldn't finish", "budget_stopped": "Stopped at its limit"}
NEWS_FOR = 180  # seconds


def asked_for(pending: dict[str, Any]) -> str:
    """What a waiting approval is for, as a person would say it."""
    return str(pending.get("words") or pending.get("description") or pending.get("tool") or "")


# How long a report of each kind stands before it's dropped, in seconds.
STANDS_FOR = {"approval": 30 * 60, "question": 4 * 60 * 60, "working": 4 * 60 * 60, "finished": 20 * 60, "failed": 4 * 60 * 60}
LONGEST = 7 * 24 * 60 * 60
# How long before something that should be talking counts as quiet, in seconds. An agent can promise a report every so often
# (`every`), and a connected program keeps a beat going for all of its reports (`via`): see companions.py.
QUIET_AFTER = 10 * 60
MISSES = 4.5  # promised reports missed in a row
MAX_FILES, MAX_BYTES, MAX_ITEMS = 300, 8000, 60
SOURCE = re.compile(r"[a-z0-9]([a-z0-9]|-(?!-)){0,39}")
KEY = re.compile(r"[a-z0-9]([a-z0-9]|-(?!-)){0,39}--[0-9a-f]{20}")
LINK = re.compile(r"https://[^\s\"'<>\\]{3,400}|http://127\.0\.0\.1(:\d{1,5})?(/[^\s\"'<>\\]{0,400})?")
LABELS = {"chaser": "Chaser", "chaser-agent": "Chaser Agent", "claude-code": "Claude Code", "codex": "Codex", "chaseos": "ChaseOS", "hermes": "Hermes", "gemini": "Gemini",
          "copilot": "Copilot", "openclaw": "OpenClaw", "opencode": "OpenCode", "openrouter": "OpenRouter", "cursor": "Cursor", "windsurf": "Windsurf", "antigravity": "Antigravity",
          "aider": "Aider", "goose": "Goose", "ollama": "Ollama", "lm-studio": "LM Studio", "grok": "Grok", "qwen": "Qwen", "kimi": "Kimi"}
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


def beat_file(source: str) -> Path:
    """Where a connected program says it's still there. It sits beside its pairing file, so one folder holds all of a connection."""
    return chaser_home.home() / "companions" / f"{source}.beat"


def last_beat(source: str) -> tuple[float, float] | None:
    """When a program last said it's there, and how long after that it counts as quiet. None if it never has."""
    if not SOURCE.fullmatch(source or ""):
        return None
    path = beat_file(source)
    try:
        if path.stat().st_size > 1000:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        at, every = float(value["at"]), float(value.get("every") or 10)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return at, MISSES * min(600.0, max(2.0, every))


# --- Your other computers, when a connected program knows them ---------------------------------------

COMPUTER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}")
COMPUTER_OLD = 5 * 60  # not heard from for this long, what it last said isn't shown as going on


def computers_file(source: str) -> Path:
    return chaser_home.home() / "companions" / f"{source}.computers"


def elsewhere(now: float | None = None) -> list[dict[str, Any]]:
    """The other computers a connected program has word from, and when each was last heard. One it still names but hasn't
    heard from is `old`, and so is every one of them when the program itself has gone quiet."""
    now, found = time.time() if now is None else now, {}
    try:
        paths = sorted((chaser_home.home() / "companions").glob("*.computers"))[:12]
    except OSError:
        return []
    for path in paths:
        try:
            value = json.loads(path.read_text(encoding="utf-8")) if path.stat().st_size <= MAX_BYTES else {}
            rows, beat = value["computers"][:20], last_beat(path.stem)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        there = beat is not None and -120 <= now - beat[0] <= beat[1]
        for row in rows if isinstance(rows, list) else []:
            name, heard = (row.get("name"), row.get("heard")) if isinstance(row, dict) else (None, None)
            if not isinstance(name, str) or not COMPUTER.fullmatch(name) or not isinstance(heard, (int, float)) or isinstance(heard, bool) or not 0 < heard <= now + 120:
                continue
            one = {"name": name, "heard": min(float(heard), now), "old": not there or now - heard > COMPUTER_OLD}
            if name.casefold() not in found or found[name.casefold()]["heard"] < one["heard"]:
                found[name.casefold()] = one
    return sorted(found.values(), key=lambda one: one["name"])


def quiet_since(value: dict[str, Any], kind: str, at: float, now: float) -> float | None:
    """When this report's sender was last heard from, if it has gone quiet. None while its word still stands.

    Finished and failed are things that happened, so they stand by themselves. Working, and waiting for you, are only true
    while somebody is there to say so.
    """
    def number(name: str) -> float:
        found = value.get(name)
        return float(found) if isinstance(found, (int, float)) and not isinstance(found, bool) and found == found and 0 <= found <= now + 120 else 0.0

    heard, via = max(at, number("seen")), value.get("via")
    if isinstance(via, str) and via:
        beat = last_beat(via)  # it speaks for every report it left, whatever each of them says
        if beat is None:
            return heard
        return None if -120 <= now - beat[0] <= beat[1] else min(beat[0], now)
    every = number("every")
    if kind not in {"working", *NEEDS_YOU} or (not every and kind != "working"):
        return None
    return heard if now - heard > (MISSES * every if every else QUIET_AFTER) else None


def report(source: str, item_id: str, kind: str, title: str, *, detail: str = "", link: str = "", stands_for: float | None = None,
           every: float | None = None, via: str = "", computer: str = "", now: float | None = None) -> dict[str, Any]:
    """Leave or replace one report. The same source and id is the same item.

    `every` is a promise to report again within that many seconds. Miss it and the item reads "no recent word".
    """
    if not SOURCE.fullmatch(source or "") or source == "chaser":
        raise ValueError('Name the agent in lowercase letters, numbers and dashes, for example codex. "chaser" is Chaser\'s own.')
    if kind not in STANDS_FOR:
        raise ValueError(f"The kind is one of: {', '.join(STANDS_FOR)}.")
    title = clean(title, 140)
    if not title:
        raise ValueError("Say in a few words what it is, with --title.")
    if link and not LINK.fullmatch(link):
        raise ValueError("A link is https, or a page on this computer at http://127.0.0.1.")
    if via and not SOURCE.fullmatch(via):
        raise ValueError("Name the program that carries it in lowercase letters, numbers and dashes.")
    if computer and not COMPUTER.fullmatch(computer):
        raise ValueError("Name the computer in letters, numbers and dashes.")
    now = time.time() if now is None else now
    item = {"source": source, "id": clean(item_id, 200) or "main", "kind": kind, "title": title, "detail": clean(detail, 300), "link": link,
            "at": now, "until": now + min(LONGEST, max(1.0, stands_for or STANDS_FOR[kind]))}
    if every:
        item["every"] = min(3600.0, max(5.0, float(every)))
    if via:
        item.update(via=via, seen=now)
    if computer:
        item["computer"] = computer
    target = _file(source, item["id"])
    item["since"] = _since(target, kind, now)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".new-", dir=target.parent)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(item, stream, ensure_ascii=False)
    os.replace(temporary, target)
    return item


def _since(path: Path, kind: str, now: float) -> float:
    """When it became this. A task that says it's still working has been working since the first time it said so."""
    try:
        before = json.loads(path.read_text(encoding="utf-8")) if path.stat().st_size <= MAX_BYTES else {}
        if before["kind"] == kind and float(before["until"]) > now:
            return min(now, float(before.get("since") or before["at"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return now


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


def clear_via(program: str) -> int:
    """Drop everything a connected program left, whichever agent it was about."""
    gone = 0
    for path in list(folder().glob("*--*.json"))[:MAX_FILES]:
        try:
            if path.stat().st_size <= MAX_BYTES and json.loads(path.read_text(encoding="utf-8")).get("via") == program:
                path.unlink()
                gone += 1
        except (OSError, ValueError, AttributeError):
            continue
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
    quiet = quiet_since(value, kind, at, now)
    since, via = value.get("since"), value.get("via")
    since = float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) and 0 < since <= at else at
    return {"key": path.stem, "source": source, "kind": kind, "state": state_of(kind, quiet), "title": clean(value.get("title"), 140) or kind,
            "detail": clean(value.get("detail"), 300), "link": link if LINK.fullmatch(link) else "", "at": at, "since": since,
            "heard": quiet or at, "via": via if isinstance(via, str) and SOURCE.fullmatch(via) else "", "can_dismiss": True,
            "computer": value["computer"] if isinstance(value.get("computer"), str) and COMPUTER.fullmatch(value["computer"]) else ""}


def state_of(kind: str, quiet: float | None = None) -> str:
    """One of the words shown at every size: needs, working, finished, failed or silent."""
    return "silent" if quiet is not None else "needs" if kind in NEEDS_YOU else kind


def reported(now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    try:
        paths = sorted(folder().glob("*--*.json"))[:MAX_FILES]
    except OSError:
        return []
    items = [item for item in (_read(path, now) for path in paths) if item]
    if any(item["computer"] for item in items):
        old = {one["name"].casefold(): one["heard"] for one in elsewhere(now) if one["old"]}
        for item in items:  # a computer that has gone quiet can't vouch for what it said was going on
            heard = old.get(item["computer"].casefold())
            if heard is not None and item["state"] in {"working", "needs"}:
                item.update(state="silent", heard=heard)
    return items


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
        at = float(row.get("at") or time.time())
        return {"key": f"{self.name}:{clean(row.get('id'), 80)}", "source": self.name, "kind": row["kind"], "state": state_of(row["kind"]), "title": clean(row.get("title"), 140) or row["kind"],
                "detail": clean(row.get("detail"), 300), "link": link if LINK.fullmatch(link) else "", "at": at, "since": at, "heard": at, "can_dismiss": False}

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
        at = _stamp(session["updated_at"])
        rows.append({"key": session_id, "source": "chaser", "kind": kind, "state": state_of(kind), "title": clean(session["title"], 140), "detail": clean(detail, 300), "link": "",
                     "at": at, "since": at, "heard": at, "session": session_id, "can_dismiss": False})
    return rows


def _just_ended(runtime: Any) -> list[dict[str, str]]:
    """Chaser's own tasks that ended in the last few minutes, so a window that's out of sight can say so once. A task you stopped isn't news."""
    now = time.time()
    rows = []
    for row in runtime.list_sessions():
        if row["status"] not in ENDED or now - _stamp(row["updated_at"]) >= NEWS_FOR:
            continue
        try:
            doubt = next((call for call in runtime.snapshot(row["id"]).get("unsure_calls") or () if call.get("state") == "unsure"), None)
        except LookupError:
            continue
        news = {"key": f"{row['id']}@{row['updated_at']}", "state": "finished" if row["status"] == "finished" else "failed", "words": ENDED[row["status"]],
                "title": clean(row["title"], 140), "session": row["id"]}
        if doubt:  # nobody can say whether it happened, so however the task ended it's neither done nor failed
            news |= {"state": "unknown", "words": UNSURE, "title": clean(f"{str(doubt.get('words') or row['title']).rstrip('.')}. {doubt.get('check') or ''}", 200)}
        rows.append(news)
    return rows


ORDER = {"needs": 0, "failed": 1, "working": 2, "silent": 3, "finished": 4}


def rows(runtime: Any) -> list[dict[str, Any]]:
    """Everything waiting, failed or working. The longest wait comes first, since that agent has been stuck longest."""
    from chaser_agent import sessions  # it reads this module's rules, so it can't be asked for at the top

    told = reported()
    found = _own(runtime) + told + sessions.current(told) + [row for source in _SOURCES.get(runtime, {}).values() for row in source.current()]
    return sorted(found, key=lambda row: (ORDER[row["state"]], row["at"] if row["state"] == "needs" else -row["at"]))


def overview(runtime: Any, following: Callable[[list[dict[str, Any]]], list[dict[str, str]]] | None = None) -> dict[str, Any]:
    """The first of them, and the counts. `following` says which tasks you asked about have ended: see working.py."""
    everything = rows(runtime)
    counts = {state: sum(row["state"] == state for row in everything) for state in ORDER}
    return {"waiting": counts["needs"], "working": counts["working"], "failed": counts["failed"], "silent": counts["silent"],
            "items": everything[:MAX_ITEMS], "more": max(0, len(everything) - MAX_ITEMS), "labels": {name: label(name) for name in sorted({row["source"] for row in everything} | {"chaser"})},
            "just_ended": _just_ended(runtime) + (following(everything) if following else []), "unreadable": sorted(source.name for source in _SOURCES.get(runtime, {}).values() if source.error)}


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
        if name == "StopFailure":
            return report(agent, item_id, "failed", f"Stopped on an error{place}")
        if name == "SessionEnd":
            clear(agent, item_id)
        return None
    if agent == "gemini":
        name, item_id = event.get("hook_event_name"), str(event.get("session_id") or "main")
        if name == "BeforeAgent":
            return report(agent, item_id, "working", f"Working{place}")
        if name == "Notification" and event.get("notification_type") == "ToolPermission":
            return report(agent, item_id, "approval", f"Needs your yes{place}")
        if name == "AfterAgent":
            return report(agent, item_id, "finished", f"Finished its turn{place}")
        if name == "SessionEnd":
            clear(agent, item_id)
        return None
    if agent == "opencode":
        name, item_id = event.get("type"), str(event.get("session") or "main")
        kind = {"working": "working", "session.idle": "finished", "session.error": "failed", "permission.asked": "approval", "permission.updated": "approval"}.get(str(name))
        if kind is None:
            if name == "session.deleted":
                clear(agent, item_id)
            return None
        return report(agent, item_id, kind, {"working": "Working", "finished": "Finished its turn", "failed": "Stopped on an error", "approval": "Needs your yes"}[kind] + place)
    if agent == "codex":
        kind, item_id = event.get("type"), str(event.get("thread-id") or event.get("cwd") or "main")
        if kind == "agent-turn-complete":
            return report(agent, item_id, "finished", f"Finished its turn{place}")
        if kind == "approval-requested":
            return report(agent, item_id, "approval", f"Needs your yes{place}")
        return None
    raise ValueError("Hooks are understood from claude-code, codex, gemini and opencode. Any other agent can use: chaser attention report")


# OpenCode runs a small file of its own instead of a command. It says which task and what happened, never what was written.
OPENCODE = """import { spawn } from "node:child_process"

const tell = (event) => {
  try {
    const run = spawn(CHASER, ["attention", "hook", "opencode"], { stdio: ["pipe", "ignore", "ignore"], windowsHide: true })
    run.on("error", () => {})
    run.stdin.on("error", () => {})
    run.stdin.end(JSON.stringify(event))
  } catch {}
}

export const Chaser = async ({ directory }) => ({
  event: async ({ event }) => {
    const about = event.properties ?? {}
    const session = about.sessionID ?? about.info?.id
    const busy = event.type === "session.status" && about.status?.type === "busy"
    const said = ["session.idle", "session.error", "session.deleted", "permission.asked", "permission.updated"]
    if (session && (busy || said.includes(event.type))) tell({ type: busy ? "working" : event.type, session, cwd: directory })
  },
})
"""
HOOK_PLACES = {"claude-code": "~/.claude/settings.json", "codex": "~/.codex/config.toml", "gemini": "~/.gemini/settings.json", "opencode": "~/.config/opencode/plugins/chaser.js"}


def hook_setup(agent: str, command: str = "chaser") -> str:
    """What to add to an agent's own settings. Shown, never written: they're that agent's settings, and the person's choice."""
    if agent == "claude-code":
        run = {"hooks": [{"type": "command", "command": f"{command} attention hook claude-code", "async": True}]}
        return json.dumps({"hooks": {name: [run] for name in ("Notification", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd")}}, indent=2)
    if agent == "codex":
        return f'notify = [{json.dumps(command)}, "attention", "hook", "codex"]'
    if agent == "gemini":
        run = {"hooks": [{"type": "command", "command": f"{command} attention hook gemini", "timeout": 5000}]}
        return json.dumps({"hooks": {name: [run] for name in ("BeforeAgent", "AfterAgent", "Notification", "SessionEnd")}}, indent=2)
    if agent == "opencode":
        return OPENCODE.replace("CHASER", json.dumps(command))
    raise ValueError("There's a ready-made setup for claude-code, codex, gemini and opencode. Any other agent can use: chaser attention report")
