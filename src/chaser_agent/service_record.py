"""One service per data folder, and a short record of when it started, stopped or was cut off.

A service that is killed can't say so. Each one keeps a note of itself while it runs, and the next to start reads it: a note
that never said "stopped" belongs to a service that was cut off, and shows when it was last alive. The record holds times and
process numbers, never what a task was about.

    <data>/service.lock           held while a service runs. The system lets go of it when the process ends, however it ends.
    <data>/service.json           the latest service: pid, port, state (starting, ready, stopped), started_at, ready_at, last_seen
    <data>/service-history.jsonl  one line per start, ready, stop and cut-off, the newest few hundred kept
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HEARTBEAT_SECONDS = 60.0
PORT_WAIT_SECONDS = 20.0
KEEP_LINES = 400
STARTED_BY_ENV = "CHASER_START_ASKED_AT"  # Seconds since 1970, set by whatever launches the service, so a slow start can be explained.


class AlreadyRunning(RuntimeError):
    def __init__(self, now: dict[str, Any]) -> None:
        self.now = now
        state = "still starting" if now.get("state") == "starting" else "already running"
        super().__init__(f"Chaser Agent is {state} with this data folder (process {now.get('pid', 'unknown')}, since {now.get('started_at', 'an unknown time')}).")


class ServiceRecord:
    def __init__(self, data_dir: Path, port: int) -> None:
        self.folder, self.port = data_dir, port
        self._lock_file: Any = None
        self._now: dict[str, Any] = {}
        self._writing = threading.Lock()
        self._done = threading.Event()
        self._begun = time.monotonic()
        self._marks: dict[str, float] = {}

    # --- its life ------------------------------------------------------------

    def claim(self) -> dict[str, Any] | None:
        """Take the data folder for this process, or raise AlreadyRunning. Returns the last service's note if it was cut off."""
        self.folder.mkdir(parents=True, exist_ok=True)
        handle = (self.folder / "service.lock").open("a+b")
        if not _lock(handle):
            handle.close()
            raise AlreadyRunning(read(self.folder)[0])
        self._lock_file = handle  # Held until this process ends.
        before = read(self.folder)[0]
        cut_off = before if before.get("state") in {"starting", "ready"} else None
        if cut_off:
            booted, seen = _booted_at(), _seconds(cut_off.get("last_seen"))
            self._add("cut_off", pid=cut_off.get("pid"), was=cut_off["state"], started_at=cut_off.get("started_at"), last_seen=cut_off.get("last_seen"),
                      computer_restarted=bool(booted and seen and booted > seen))
        waited = _asked_seconds_ago()
        self._now = {"pid": os.getpid(), "port": self.port, "state": "starting", "started_at": _utc(), "ready_at": None, "last_seen": _utc()}
        self._note()
        self._add("starting", pid=os.getpid(), port=self.port, **({"asked_seconds_ago": waited} if waited is not None else {}))
        threading.Thread(target=self._beat, daemon=True, name="chaser-service-record").start()
        return cut_off

    def mark(self, step: str) -> None:
        """A part of starting up has finished. How long each took is written down once the service is ready."""
        self._marks[step] = round(time.monotonic() - self._begun - sum(self._marks.values()), 1)

    def ready(self) -> None:
        self._now.update(state="ready", ready_at=_utc(), last_seen=_utc())
        self._note()
        self._add("ready", pid=os.getpid(), seconds=round(time.monotonic() - self._begun, 1), steps=self._marks)

    def stopped(self, why: str) -> None:
        self._done.set()
        if self._now:  # Nothing to say if the folder was never this service's.
            self._now.update(state="stopped", last_seen=_utc())
            self._note()
            self._add("stopped", pid=self._now.get("pid"), why=why)

    # --- writing -------------------------------------------------------------

    def _beat(self) -> None:
        while not self._done.wait(HEARTBEAT_SECONDS):
            self._now["last_seen"] = _utc()
            self._note()

    def _note(self) -> None:
        """Losing one of these to a busy disk is fine; stopping the service over it isn't."""
        with self._writing:
            part = self.folder / "service.json.part"
            try:
                part.write_text(json.dumps(self._now), encoding="utf-8", newline="\n")
                os.replace(part, self.folder / "service.json")
            except OSError:
                pass

    def _add(self, event: str, **data: Any) -> None:
        with self._writing:
            path = self.folder / "service-history.jsonl"
            try:
                lines = path.read_text(encoding="utf-8").splitlines()[-(KEEP_LINES - 1):] if path.is_file() else []
                lines.append(json.dumps({"at": _utc(), "event": event, **data}))
                part = path.with_suffix(".part")
                part.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
                os.replace(part, path)
            except (OSError, UnicodeError):
                pass


def read(data_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The latest service's note and the history, oldest first. Anything damaged is left out."""
    def rows(name: str) -> list[dict[str, Any]]:
        try:
            lines = (data_dir / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        found = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                found.append(value)
        return found
    return (rows("service.json") or [{}])[-1], [row for row in rows("service-history.jsonl") if isinstance(row.get("event"), str)]


def ended_by(data_dir: Path, why: str) -> None:
    """For a program that ended the service on purpose, once it has gone, so the next start doesn't take it for being cut off."""
    record = ServiceRecord(data_dir, 0)
    record._now = read(data_dir)[0]
    if record._now.get("state") in {"starting", "ready"}:
        record.stopped(why)


def summary(data_dir: Path, *, hours: float = 24.0) -> dict[str, Any]:
    """What a status page needs: how long it has run, how long it took to start, and how often it was cut off lately."""
    now, history = read(data_dir)
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cut = [row for row in history if row.get("event") == "cut_off" and str(row.get("at")) >= since]
    ready = next((row for row in reversed(history) if row.get("event") == "ready" and row.get("pid") == now.get("pid")), {})
    return {"state": now.get("state"), "pid": now.get("pid"), "started_at": now.get("started_at"), "ready_at": now.get("ready_at"), "last_seen": now.get("last_seen"),
            "start_seconds": ready.get("seconds"), "start_steps": ready.get("steps"), "cut_off": len(cut),
            "last_cut_off": {key: cut[-1].get(key) for key in ("last_seen", "computer_restarted")} if cut else None}


def off_between(data_dir: Path, since: float, until: float, *, at_least: float = 0.0) -> list[dict[str, Any]]:
    """The times no service ran with this folder, between two moments: from, to, and why it had ended."""
    found, ended, why = [], None, ""
    for row in read(data_dir)[1]:
        at = _seconds(row.get("at"))
        if row["event"] == "stopped":
            ended, why = at, "closed"
        elif row["event"] == "cut_off":  # written by the next to start, so when it was last alive is the time that counts
            ended, why = _seconds(row.get("last_seen")), "restarted" if row.get("computer_restarted") else "cut off"
        elif row["event"] == "starting" and ended and at:
            if at - ended >= at_least and at > since and ended < until:
                found.append({"from": max(ended, since), "to": min(at, until), "why": why})
            ended = None
    return found


def wait_for_port(host: str, port: int, *, seconds: float = PORT_WAIT_SECONDS) -> bool:
    """Whether this process can have the port to itself. Connections from a service that just stopped can hold it for a few seconds."""
    deadline = time.monotonic() + seconds
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            keep_to_itself(probe)
            try:
                probe.bind((host, port))
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    return False
        time.sleep(0.5)


def keep_to_itself(listener: socket.socket) -> None:
    """On Windows two programs can listen on one port, each getting some of the requests, unless the first one says otherwise."""
    if os.name == "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # Here this only skips the wait after a restart.


def _lock(handle: Any) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _asked_seconds_ago() -> float | None:
    try:
        waited = time.time() - float(os.environ.pop(STARTED_BY_ENV))
    except (KeyError, ValueError):
        return None
    return round(waited, 1) if 0 <= waited < 86_400 else None


def _booted_at() -> float | None:
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        return time.time() - kernel32.GetTickCount64() / 1000
    try:
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return None


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seconds(value: object) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
