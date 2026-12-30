"""The sessions other agents have open on this computer, read from the files they already keep, so nothing has to be connected.

Claude Code and Codex write each session to its own file as it goes. The end of that file says what the session is called and
whether its turn is over. That's all that's taken: never what was asked or answered. It's off until you turn it on.

What holds:
- Only the end of a file is read, and only when it has changed. Some grow to hundreds of megabytes.
- Nothing is copied or kept. The list is worked out again from the files each time.
- An agent's own report wins. A file can't say that a session is waiting for your yes, and a hook can.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from chaser_agent import attention, chaser_home

READ_EVERY = 20  # seconds
LISTED_FOR = 4 * 60 * 60  # a session that went quiet without finishing
DONE_FOR = 20 * 60
FAILED_FOR = 5 * 60  # nobody clears a session's error from here, so an old one mustn't keep Chaser red while the others work
MOST = 150
TAILS = (64 * 1024, 1024 * 1024)
OVER = {"stop_hook_summary", "turn_duration", "away_summary"}


def on() -> bool:
    return bool((chaser_home.load().get("sessions") or {}).get("on"))


def switch(turn_on: bool) -> bool:
    chaser_home.save({"sessions": {"on": turn_on}})
    with _state:
        _kept.clear()
        _read["at"], _read["rows"] = None, []
    return turn_on


# --- Reading the end of one file -----------------------------------------------------------------------

def _tail(path: Path, most: int) -> list[dict[str, Any]]:
    with open(path, "rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - most))
        lines = stream.read(most).split(b"\n")
    found = []
    for line in lines[1:] if size > most else lines:  # the first is cut unless this is the whole file
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def _place(cwd: Any) -> str:
    return re.split(r"[\\/]", cwd.rstrip("\\/"))[-1] if isinstance(cwd, str) else ""


def _claude(lines: list[dict[str, Any]]) -> tuple[str, str]:
    """What it's called and where it stands: working, finished, failed, or nothing if these lines don't say."""
    title = next((str(line[key]) for key in ("customTitle", "aiTitle", "agentName") for line in reversed(lines) if line.get(key)), "")
    title = title or next((_place(line["cwd"]) for line in reversed(lines) if line.get("cwd")), "")
    for line in reversed(lines):
        kind, message = line.get("type"), line.get("message") if isinstance(line.get("message"), dict) else {}
        if kind == "system" and line.get("subtype") in OVER:
            return title, "finished"
        if kind == "assistant":
            return title, "failed" if line.get("isApiErrorMessage") else "finished" if message.get("stop_reason") in {"end_turn", "stop_sequence"} else "working"
        if kind == "user":
            content = message.get("content")
            first = content[0] if isinstance(content, list) and content and isinstance(content[0], dict) else {"text": content}
            return title, "finished" if str(first.get("text") or "").startswith("[Request interrupted") else "working"
    return title, ""


def _codex(lines: list[dict[str, Any]]) -> tuple[str, str]:
    payloads = [(line.get("type"), line["payload"]) for line in lines if isinstance(line.get("payload"), dict)]
    title = next((_place(payload["cwd"]) for _, payload in reversed(payloads) if payload.get("cwd")), "")
    for kind, payload in reversed(payloads):
        if kind == "event_msg" and payload.get("type") in {"task_complete", "turn_aborted"}:
            return title, "finished"
        if kind == "event_msg" and payload.get("type") == "error":
            return title, "failed"
        if kind == "response_item" or kind == "event_msg" and payload.get("type") == "task_started":
            return title, "working"
    return title, ""


# --- Finding the files -----------------------------------------------------------------------------------

def _files(folder: Path, since: float) -> list[tuple[float, int, Path]]:
    try:
        with os.scandir(folder) as entries:
            return [(seen.st_mtime, seen.st_size, Path(entry.path)) for entry in entries if entry.name.endswith(".jsonl") and (seen := entry.stat()).st_mtime >= since]
    except OSError:
        return []


def _claude_files(home: Path, since: float) -> list[tuple[float, int, Path]]:
    try:
        with os.scandir(home / ".claude" / "projects") as entries:
            folders = [Path(entry.path) for entry in entries if entry.is_dir()]
    except OSError:
        return []
    return [found for folder in folders for found in _files(folder, since)]


def _codex_files(home: Path, since: float) -> list[tuple[float, int, Path]]:
    """Codex files a session under the day it began, so one that has run since last week is still found."""
    now = time.time()
    return [found for back in range(8) for found in _files(home / ".codex" / "sessions" / time.strftime("%Y/%m/%d", time.localtime(now - back * 86_400)), since)]


def _codex_names(home: Path) -> dict[str, str]:
    try:
        return {str(line["id"]): str(line["thread_name"]) for line in _tail(home / ".codex" / "session_index.jsonl", TAILS[1]) if line.get("id") and line.get("thread_name")}
    except OSError:
        return {}


AGENTS: tuple[tuple[str, Callable[[Path, float], list[tuple[float, int, Path]]], Callable[[list[dict[str, Any]]], tuple[str, str]]], ...] = (
    ("claude-code", _claude_files, _claude), ("codex", _codex_files, _codex))
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

_state, _busy = threading.RLock(), threading.Lock()
_kept: dict[Path, dict[str, Any]] = {}  # what each file said, until it changes
_read: dict[str, Any] = {"at": None, "rows": []}


def _said(path: Path, size: int, at: float, say: Callable[[list[dict[str, Any]]], tuple[str, str]]) -> dict[str, Any]:
    before = _kept.get(path)
    if before and before["size"] == size and before["at"] == at:
        return before
    title = kind = ""
    for most in TAILS:
        name, stands = say(_tail(path, most))
        title, kind = title or name, kind or stands
        if (title or before) and kind or size <= most:
            break
    title, kind = title or (before["title"] if before else ""), kind or "working"
    return {"size": size, "at": at, "title": title, "kind": kind, "since": before["since"] if before and before["kind"] == kind else at}


def look(home: Path | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """One row for each session that's going, has just finished, or went quiet part way."""
    home, now = home or Path.home(), time.time() if now is None else now
    rows, there = [], {}
    for source, files, say in AGENTS:
        names = _codex_names(home) if source == "codex" else {}
        for at, size, path in sorted(files(home, now - LISTED_FOR), reverse=True)[:MOST]:
            try:
                one = _said(path, size, at, say)
            except OSError:
                continue
            there[path] = one
            if now - at > {"finished": DONE_FOR, "failed": FAILED_FOR}.get(one["kind"], LISTED_FOR):
                continue
            found = UUID.search(path.stem)
            own = found.group() if found else path.stem
            quiet = at if one["kind"] == "working" and now - at > attention.QUIET_AFTER else None
            rows.append({"key": f"{source}--{hashlib.sha256(own.encode('utf-8')).hexdigest()[:20]}", "source": source, "kind": one["kind"], "state": attention.state_of(one["kind"], quiet),
                         "title": attention.clean(names.get(own) or one["title"], 140) or "A session", "detail": "", "link": "", "at": at, "since": min(at, one["since"]), "heard": at, "via": "", "can_dismiss": False})
    with _state:
        _kept.clear()
        _kept.update(there)
    return rows


def _refresh() -> None:
    try:
        rows = look()
        with _state:
            _read["rows"] = rows
    finally:
        with _state:
            _read["at"] = time.monotonic()
        _busy.release()


def current(reported: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last reading, less any session its own agent has reported. A new reading is made in the background, so the list never waits."""
    if not on():
        return []
    with _state:
        due, rows = _read["at"] is None or time.monotonic() - _read["at"] > READ_EVERY, list(_read["rows"])
    if due and _busy.acquire(blocking=False):
        threading.Thread(target=_refresh, daemon=True).start()
    keys, carried = {row["key"] for row in reported}, {row["source"] for row in reported if row.get("via")}
    return [row for row in rows if row["key"] not in keys and row["source"] not in carried]
