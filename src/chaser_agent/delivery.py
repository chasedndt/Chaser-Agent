"""The record behind the messaging channels: what came in, what must go out, and what proves it arrived.

A message is written here before Chaser acts on it, and a reply is written here before it is sent, so a crash,
a restart or a lost connection can't drop either one.

- In: each message is kept once, under the id its own app gave it. Reading it again after a crash changes nothing.
- Out: a reply waits here until the app confirms it with a message id. "sent" always has that proof beside it.
  If the connection broke before an answer came back, nobody can know whether it arrived. It is sent again and says so.
- The words are wiped once a message is dealt with or a reply is confirmed. The ids and times stay.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RETRY = (5.0, 15.0, 60.0, 300.0, 900.0)  # seconds before the next try; the last one repeats
REFUSED_TRIES = 3                        # the app itself said no: trying for days won't change that
GIVE_UP_AFTER = 3 * 86400.0              # no answer at all for this long
KEEP = 30 * 86400.0                      # how long ids and times stay, so an old message is still recognised
AGAIN = "(Sent again: I couldn't tell whether this reached you.)\n"

SCHEMA = """
CREATE TABLE IF NOT EXISTS came_in (
    n INTEGER PRIMARY KEY, platform TEXT NOT NULL, key TEXT NOT NULL, chat TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting',
    tries INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, acting TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', at REAL NOT NULL,
    UNIQUE (platform, key));
CREATE TABLE IF NOT EXISTS going_out (
    n INTEGER PRIMARY KEY, platform TEXT NOT NULL, key TEXT NOT NULL, chat TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting',
    tries INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, proof TEXT NOT NULL DEFAULT '', sent_at REAL, note TEXT NOT NULL DEFAULT '', at REAL NOT NULL,
    UNIQUE (platform, key));
"""


@dataclass(frozen=True)
class Proof:
    """What the app said when it took a message: its id for it, and when, by the app's own clock."""

    id: str
    at: float | None = None


class NotSent(Exception):
    """`unsure`: the connection broke before an answer, so it may have arrived. `refused`: the app said no."""

    def __init__(self, why: str, *, unsure: bool = False, refused: bool = False) -> None:
        super().__init__(why)
        self.unsure, self.refused = unsure, refused


class ServiceDown(Exception):
    """Chaser itself isn't answering. The message waits; it isn't lost and isn't acted on."""


class Delivery:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path, self.clock, self._lock = Path(path), clock, threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            db.executescript(SCHEMA)
            # Cut off while sending: whether it arrived is unknown, so it goes again and says so.
            db.execute("UPDATE going_out SET state = 'unsure', next_at = 0 WHERE state = 'sending'")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = sqlite3.connect(self.path, timeout=15)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    # --- in --------------------------------------------------------------------------

    def take(self, platform: str, key: str, chat: str, body: dict[str, Any]) -> bool:
        """Keep a message before anything is done about it. False when it is already here."""
        now = self.clock()
        with self._open() as db:
            return db.execute("INSERT OR IGNORE INTO came_in (platform, key, chat, body, at) VALUES (?, ?, ?, ?, ?)",
                              (platform, key, chat, json.dumps(body, ensure_ascii=False), now)).rowcount == 1

    def to_do(self, platform: str) -> list[dict[str, Any]]:
        """Messages ready to act on, oldest first. One that has to wait holds back the later ones from the same chat."""
        return self._ready("came_in", platform, ("waiting",))

    def acting(self, n: int, on: str) -> None:
        """Say what is about to be decided, so a crash halfway is never followed by deciding it a second time."""
        with self._open() as db:
            db.execute("UPDATE came_in SET acting = ? WHERE n = ?", (on, n))

    def done(self, n: int, note: str = "") -> None:
        with self._open() as db:
            db.execute("UPDATE came_in SET state = 'done', body = '', note = ? WHERE n = ?", (note[:300], n))

    def later(self, n: int, why: str) -> int:
        return self._again("came_in", n, "waiting", why)

    # --- out -------------------------------------------------------------------------

    def say(self, platform: str, key: str, chat: str, text: str, buttons: list[tuple[str, str]] | None = None) -> bool:
        """Keep a reply until it is delivered. The same key is only ever kept once."""
        body = json.dumps({"text": text, "buttons": buttons or None}, ensure_ascii=False)
        with self._open() as db:
            return db.execute("INSERT OR IGNORE INTO going_out (platform, key, chat, body, at) VALUES (?, ?, ?, ?, ?)",
                              (platform, key, chat, body, self.clock())).rowcount == 1

    def sent(self, platform: str, key: str) -> dict[str, Any] | None:
        """The confirmed delivery of one reply, or None while there isn't one."""
        with self._open() as db:
            row = db.execute("SELECT * FROM going_out WHERE platform = ? AND key = ? AND state = 'sent'", (platform, key)).fetchone()
        return dict(row) if row else None

    def send_waiting(self, platform: str, send: Callable[..., Proof | None], log: Callable[[str], None] = lambda _line: None) -> int:
        """Send what is due, oldest first in each chat. Returns how many the app confirmed."""
        confirmed = 0
        for row in self._ready("going_out", platform, ("waiting", "unsure")):
            body, unsure = row["body"], row["state"] == "unsure"
            with self._open() as db:
                db.execute("UPDATE going_out SET state = 'sending' WHERE n = ?", (row["n"],))
            try:
                buttons = [tuple(pair) for pair in body["buttons"]] if body.get("buttons") else None
                proof = send(row["chat"], (AGAIN if unsure else "") + body["text"], buttons=buttons, once=row["key"])
            except NotSent as problem:
                self._not_sent(row, problem, unsure, log)
                continue
            except Exception as problem:  # noqa: BLE001 - an app's own library failed; it can't be known whether it arrived
                self._not_sent(row, NotSent(f"{type(problem).__name__}: {problem}", unsure=True), unsure, log)
                continue
            now = self.clock()
            with self._open() as db:
                db.execute("UPDATE going_out SET state = 'sent', body = '', note = '', proof = ?, sent_at = ? WHERE n = ?",
                           (proof.id if proof else "", (proof.at if proof and proof.at else now), row["n"]))
            confirmed += 1
        return confirmed

    def _not_sent(self, row: dict[str, Any], problem: NotSent, unsure: bool, log: Callable[[str], None]) -> None:
        over = (problem.refused and row["tries"] + 1 >= REFUSED_TRIES) or self.clock() - row["at"] > GIVE_UP_AFTER
        if over:
            with self._open() as db:
                db.execute("UPDATE going_out SET state = 'gave_up', tries = tries + 1, note = ? WHERE n = ?", (str(problem)[:300], row["n"]))
            log(f"a reply never arrived and won't be tried again: {problem}")
            return
        self._again("going_out", row["n"], "unsure" if problem.unsure or unsure else "waiting", str(problem))
        if row["tries"] == 0:
            log(f"a reply didn't go through, so it's kept and will be tried again: {problem}")

    # --- both ------------------------------------------------------------------------

    def _ready(self, table: str, platform: str, states: tuple[str, ...]) -> list[dict[str, Any]]:
        now, held, ready = self.clock(), set(), []
        with self._open() as db:
            rows = db.execute(f"SELECT * FROM {table} WHERE platform = ? AND state IN ({','.join('?' * len(states))}) ORDER BY n",  # noqa: S608 - fixed names
                              (platform, *states)).fetchall()
        for row in rows:
            if row["chat"] in held:
                continue
            if row["next_at"] > now:
                held.add(row["chat"])
                continue
            ready.append({**dict(row), "body": json.loads(row["body"])})
        return ready

    def _again(self, table: str, n: int, state: str, why: str) -> int:
        with self._open() as db:
            tries = db.execute(f"SELECT tries FROM {table} WHERE n = ?", (n,)).fetchone()["tries"]  # noqa: S608 - fixed names
            db.execute(f"UPDATE {table} SET state = ?, tries = ?, next_at = ?, note = ? WHERE n = ?",  # noqa: S608 - fixed names
                       (state, tries + 1, self.clock() + RETRY[min(tries, len(RETRY) - 1)], why[:300], n))
        return tries + 1

    def tidy(self) -> None:
        old = self.clock() - KEEP
        with self._open() as db:
            db.execute("DELETE FROM came_in WHERE state = 'done' AND at < ?", (old,))
            db.execute("DELETE FROM going_out WHERE state IN ('sent', 'gave_up') AND at < ?", (old,))

    def counts(self) -> dict[str, dict[str, int]]:
        """For each app: messages waiting to be acted on, replies waiting to go, and replies that never arrived."""
        out: dict[str, dict[str, int]] = {}
        with self._open() as db:
            for table, name, states in (("came_in", "to_do", ("waiting",)), ("going_out", "to_send", ("waiting", "unsure", "sending")), ("going_out", "never_arrived", ("gave_up",))):
                for row in db.execute(f"SELECT platform, COUNT(*) AS many FROM {table} WHERE state IN ({','.join('?' * len(states))}) GROUP BY platform", states):  # noqa: S608
                    out.setdefault(row["platform"], {"to_do": 0, "to_send": 0, "never_arrived": 0})[name] = row["many"]
        return out
