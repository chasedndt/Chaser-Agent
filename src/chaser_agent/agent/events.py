"""Append-only, hash-chained session events: what actually happened, in order.

Judge an agent by its effects rather than its closing message. A person or a test
reads this log to see every model request, tool call, denial and decision; the
chain makes a silently edited line detectable.

A chain alone can't show that its last lines are missing: what is left is still a
valid chain. `HeadLedger` keeps each session's length and last hash in a second
chained file, so a cut or rewritten log no longer matches. Someone who can edit both
files can still rewrite both; noting the ledger's own head somewhere else covers that.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

GENESIS = "0" * 64
IO_ATTEMPTS = 6
T = TypeVar("T")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def with_io_retry(operation: Callable[[], T]) -> T:
    """Survive brief file errors. Windows can refuse an open while a scanner holds the path."""
    for attempt in range(IO_ATTEMPTS):
        try:
            return operation()
        except OSError:
            if attempt == IO_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * 2**attempt)
    raise AssertionError("unreachable")


# Receipts are meant to be shown to people, so secrets never go into them: values under secret-sounding
# names, and strings shaped like well-known keys and tokens, are replaced before the event is hashed.
SECRET_NAMES = re.compile(r"(pass(word)?|secret|token|api[_-]?key|authorization|auth|credential|private[_-]?key|cookie|session[_-]?key)$", re.I)
SECRET_SHAPES = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"
    r"|Bearer\s+[A-Za-z0-9._~+/-]{16,}=*|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)")
REDACTED = "[redacted]"


def redact(value: Any, name: str = "") -> Any:
    """A copy with secrets replaced; digests and ids keep their names, so only key-like values change."""
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, name) for v in value]
    if isinstance(value, str):
        if name and SECRET_NAMES.search(name) and value and name.lower() not in {"digest", "prompt_sha256", "reply_sha256"}:
            return REDACTED
        return SECRET_SHAPES.sub(REDACTED, value)
    return value


def _digest(row: dict[str, Any]) -> str:
    body = {key: value for key, value in row.items() if key != "hash"}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class DamagedLog(RuntimeError):
    """The file no longer checks out, so nothing more is written to it."""


def _read_rows(text: str) -> tuple[list[dict[str, Any]], str | None]:
    """The rows up to the first one that doesn't check out, and what was wrong with it."""
    rows: list[dict[str, Any]] = []
    previous = GENESIS
    for line in text.split("\n"):
        if not line.strip():
            continue
        number = len(rows) + 1
        try:
            row = json.loads(line)
            sound = row["prev"] == previous and _digest(row) == row["hash"] and row["seq"] == number
        except (ValueError, KeyError, TypeError, AttributeError):
            return rows, f"event {number} can't be read"
        if not sound:
            return rows, f"event {number} was changed, or one before it is missing"
        rows.append(row)
        previous = row["hash"]
    return rows, None


class EventLog:
    def __init__(self, path: Path, on_append: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.path = path
        # Told about each event once it is safely on disk (agent/activity.py).
        self._on_append = on_append
        self._lock = threading.Lock()
        self._rows: list[dict[str, Any]] = []
        self.damage: str | None = None
        if path.exists():
            text = with_io_retry(lambda: path.read_text(encoding="utf-8", errors="replace"))
            # Only "\n" ends an event: document text may hold other Unicode line separators.
            self._rows, self.damage = _read_rows(text)

    def append(self, event_type: str, /, **data: Any) -> dict[str, Any]:
        data = redact(data)
        with self._lock:
            if self.damage:
                raise DamagedLog(self.damage)
            row = {
                "seq": len(self._rows) + 1,
                "at": utc_now(),
                "type": event_type,
                "data": data,
                "prev": self._rows[-1]["hash"] if self._rows else GENESIS,
            }
            row["hash"] = _digest(row)
            line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"

            def write() -> None:
                with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(line)

            with_io_retry(write)
            self._rows.append(row)
        if self._on_append is not None:
            self._on_append(row)
        return row

    def settle(self) -> None:
        """Wait until what was written is on the disk itself, so that a power cut can't lose it. Used before anything that can't be undone."""
        def sync() -> None:
            with self.path.open("r+b") as stream:
                os.fsync(stream.fileno())

        with_io_retry(sync)

    def after(self, seq: int, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            return self._rows[seq : seq + limit]

    def head(self) -> tuple[int, str]:
        with self._lock:
            return len(self._rows), self._rows[-1]["hash"] if self._rows else GENESIS

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)


def verify_chain(path: Path, anchor: tuple[int, str] | None = None) -> dict[str, Any]:
    """Re-derive every hash from disk. Detects drift; it does not make the file immutable.

    With `anchor`, the length and last hash noted earlier, it also detects missing last events and a rewritten chain."""
    anchored = anchor is not None
    if not path.is_file():
        return {"verified": False, "failed_at": 1, "events": 0, "anchored": anchored, "reason": "the event log is missing"}
    rows, damage = _read_rows(with_io_retry(lambda: path.read_text(encoding="utf-8", errors="replace")))
    if damage:
        return {"verified": False, "failed_at": len(rows) + 1, "events": len(rows) + 1, "anchored": anchored, "reason": damage}
    if anchor is not None:
        count, head = anchor
        if len(rows) < count:
            return {"verified": False, "failed_at": len(rows) + 1, "events": len(rows), "anchored": True, "reason": f"{count - len(rows)} recorded events are missing from the end"}
        if count and rows[count - 1]["hash"] != head:
            return {"verified": False, "failed_at": count, "events": len(rows), "anchored": True, "reason": "the events were rewritten after they were recorded"}
    return {"verified": True, "events": len(rows), "head": rows[-1]["hash"] if rows else GENESIS, "anchored": anchored}


class HeadLedger:
    """The length and last hash of every session's log, kept apart from the logs in one chained file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.restarted: str | None = None
        self._lock = threading.Lock()
        self._log = EventLog(path)
        self._heads = {row["data"]["session"]: (row["data"]["events"], row["data"]["head"])
                       for row in self._log.after(0, len(self._log)) if row["type"] == "session_head"}
        for row in self._log.after(0, len(self._log)):
            if row["type"] == "ledger_restarted":
                self.restarted = row["data"]["reason"]
        if self._log.damage:
            self._restart()

    def _restart(self) -> None:
        """Set a damaged ledger aside, keep it, and carry its readable heads over. The restart stays on record."""
        reason, aside = str(self._log.damage), self.path.with_name(f"{self.path.stem}-damaged-{time.strftime('%Y%m%d%H%M%S', time.gmtime())}{self.path.suffix}")
        with_io_retry(lambda: self.path.replace(aside))
        self._log, self.restarted = EventLog(self.path), reason
        self._log.append("ledger_restarted", reason=reason, kept_as=aside.name)
        for session, (events, head) in self._heads.items():
            self._log.append("session_head", session=session, events=events, head=head)

    def note(self, session: str, log: EventLog) -> None:
        with self._lock:
            events, head = log.head()
            if self._heads.get(session) != (events, head):
                self._log.append("session_head", session=session, events=events, head=head)
                self._heads[session] = (events, head)

    def anchor(self, session: str) -> tuple[int, str] | None:
        with self._lock:
            return self._heads.get(session)

    def sessions(self) -> list[str]:
        with self._lock:
            return sorted(self._heads)

    def verify(self) -> dict[str, Any]:
        with self._lock:
            state = verify_chain(self.path) if self.path.exists() else {"verified": True, "events": 0, "head": GENESIS}
            state.pop("anchored", None)
            return {**state, **({"restarted_after": self.restarted} if self.restarted else {})}
