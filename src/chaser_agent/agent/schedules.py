"""Schedules: recurring tasks, such as a morning briefing or inbox triage, that start a session at set times.

A schedule is a cron-like time, a message, an optional channel to deliver to, and a permission mode. Each
run is an ordinary session started through the runtime, so every rule of a session still applies:

- the mode is `ask` or `plan`, never `bypass`, because nobody is watching when it starts;
- the hard limits in guards.py stop it, and `scheduled_runs_per_day` caps how many runs start at all;
- a run never overlaps the same schedule's previous run while that one is working or waiting;
- an approval a run needs waits for a named yes, sent to the schedule's channel, unless the person gave the
  schedule a *standing grant* when creating it. A standing grant names tools approved once, by name and date;
  each use is still written to the run's receipt as "automatic (standing grant, set by NAME on DATE)".

Times are this computer's local time. A run missed while the computer was off or asleep starts once when
Chaser comes back, if it was due within the last two hours; older ones are noted as missed, never queued up.

Files, in the private data folder under agent/schedules/:
- schedules.json: what the person set (written by `chaser schedule`);
- state.json: up to when each schedule has been handled (written only by the scheduler);
- history.jsonl: every run, skip and miss, one line each (appended only by the scheduler).

These are Chaser's own schedules. ChaseOS's knowledge ingestion has its own owner and schedule and is not
run from here.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

MODES = ("ask", "plan")
MISSED_GRACE_SECONDS = 2 * 60 * 60
MAX_RUNS_PER_DAY = 288  # one every five minutes; anything tighter is refused when the schedule is made
LOOKBACK_SECONDS = 7 * 24 * 60 * 60
SCHEDULE_ID = re.compile(r"^sch-[0-9a-f]{8}$")
NAMES_DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
NAMES_MONTH = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
ALIASES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
           "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
ACTIVE = frozenset({"queued", "reasoning", "running_tool", "awaiting_human", "awaiting_approval"})


# --- When ---------------------------------------------------------------------------------

class CronError(ValueError):
    pass


def _field(text: str, low: int, high: int, names: dict[str, int] | None = None) -> frozenset[int]:
    values: set[int] = set()
    for part in text.lower().split(","):
        step = 1
        if "/" in part:
            part, _, raw_step = part.partition("/")
            if not raw_step.isdecimal() or int(raw_step) < 1:
                raise CronError(f"bad step in {text!r}")
            step = int(raw_step)
        if part in {"*", ""}:
            start, end = low, high
        else:
            first, dash, last = part.partition("-")
            start = _number(first, names)
            end = _number(last, names) if dash else (high if step > 1 else start)
        if not (low <= start <= high and low <= end <= high) or start > end:
            raise CronError(f"{text!r} is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return frozenset(values)


def _number(text: str, names: dict[str, int] | None) -> int:
    if names and text[:3] in names and not text.isdecimal():
        return names[text[:3]]
    if not text.isdecimal():
        raise CronError(f"{text!r} isn't a number")
    return int(text)


def _clock(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"([01]?\d|2[0-3])(?::([0-5]\d))?\s*(am|pm)?", text.strip().lower())
    if not match:
        raise CronError(f"{text!r} isn't a time like 07:30")
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if match.group(3):
        if not 1 <= hour <= 12:
            raise CronError(f"{text!r} isn't a time like 7:30am")
        hour = hour % 12 + (12 if match.group(3) == "pm" else 0)
    return hour, minute


def to_cron(when: str) -> str:
    """A 5-field cron line from what the person typed.

    Takes cron itself (minute hour day month weekday, with lists, ranges, steps and names), the @daily-style
    aliases, and plain forms: "daily 07:30", "weekdays 8am", "weekends 10:00", "mon,thu 18:00",
    "every 30 minutes", "every 2 hours", "hourly".
    """
    text = " ".join(str(when or "").strip().lower().split())
    if not text:
        raise CronError("a time is required, for example: daily 07:30")
    if text in ALIASES:
        return ALIASES[text]
    if text == "hourly":
        return "0 * * * *"
    every = re.fullmatch(r"every (\d+) ?(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)", text)
    if every:
        count, unit = int(every.group(1)), every.group(2)[0]
        if unit == "m" and 1 <= count <= 59 and 60 % count == 0:
            return f"*/{count} * * * *"
        if unit == "h" and 1 <= count <= 23 and 24 % count == 0:
            return f"0 */{count} * * *"
        raise CronError("every N minutes must divide an hour (5, 10, 15, 20, 30) and every N hours a day (1, 2, 3, 4, 6, 8, 12)")
    words = re.fullmatch(r"(daily|every day|weekdays|weekends|[a-z,\-]+) (?:at )?(.+)", text)
    if words:
        hour, minute = _clock(words.group(2))
        day = {"daily": "*", "every day": "*", "weekdays": "1-5", "weekends": "0,6"}.get(words.group(1))
        if day is None:
            day = words.group(1)
            _field(day, 0, 6, NAMES_DOW)
        return f"{minute} {hour} * * {day}"
    if len(text.split()) == 5:
        CronSpec(text)
        return text
    raise CronError(f"{when!r} isn't a time Chaser understands. Try: daily 07:30, weekdays 8am, every 30 minutes, or cron like 30 7 * * 1-5")


class CronSpec:
    def __init__(self, line: str) -> None:
        parts = line.split()
        if len(parts) != 5:
            raise CronError("cron needs five fields: minute hour day month weekday")
        self.line = line
        self.minutes = _field(parts[0], 0, 59)
        self.hours = _field(parts[1], 0, 23)
        self.days = _field(parts[2], 1, 31)
        self.months = _field(parts[3], 1, 12, NAMES_MONTH)
        self.weekdays = frozenset(day % 7 for day in _field(parts[4], 0, 7, NAMES_DOW))  # 0 and 7 are both Sunday
        self._any_day, self._any_weekday = parts[2] == "*", parts[4] == "*"

    def matches(self, moment: dt.datetime) -> bool:
        if moment.minute not in self.minutes or moment.hour not in self.hours or moment.month not in self.months:
            return False
        day_ok = moment.day in self.days
        weekday_ok = (moment.isoweekday() % 7) in self.weekdays
        if self._any_day or self._any_weekday:  # cron: with both restricted, either one is enough
            return day_ok and weekday_ok
        return day_ok or weekday_ok

    def latest_between(self, after: float, until: float) -> float | None:
        """The latest matching minute in (after, until], as a timestamp, or None. Local time."""
        after = max(after, until - LOOKBACK_SECONDS)
        moment = dt.datetime.fromtimestamp(until).replace(second=0, microsecond=0)
        while moment.timestamp() > after:
            if self.matches(moment):
                return moment.timestamp()
            moment -= dt.timedelta(minutes=1)
        return None

    def next_after(self, after: float, horizon_days: int = 400) -> float | None:
        moment = dt.datetime.fromtimestamp(after).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        end = moment + dt.timedelta(days=horizon_days)
        while moment < end:
            if moment.hour in self.hours and moment.month in self.months and self.matches(moment):
                return moment.timestamp()
            # skip whole hours that can't match
            if moment.hour not in self.hours or moment.month not in self.months:
                moment = moment.replace(minute=0) + dt.timedelta(hours=1)
            else:
                moment += dt.timedelta(minutes=1)
        return None

    def busiest_day(self) -> int:
        """Most runs on any one day of a sample week."""
        start = dt.datetime(2026, 11, 2)  # a Monday
        counts = []
        for day in range(7):
            base = start + dt.timedelta(days=day)
            counts.append(sum(1 for minute in range(1440) if self.matches(base + dt.timedelta(minutes=minute))))
        return max(counts)


# --- What the person set ---------------------------------------------------------------------

def _atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    staging.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    os.replace(staging, path)


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def grant_digest(schedule_id: str, tools: list[str], set_by: str, set_at: str, message: str) -> str:
    """Binds a standing grant to its schedule, its tools and its message: change any of them and it no longer matches."""
    text = json.dumps({"schedule": schedule_id, "tools": sorted(tools), "set_by": set_by, "set_at": set_at, "message": message}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def grant_valid(schedule: dict[str, Any]) -> bool:
    grant = schedule.get("standing_grant")
    if not grant:
        return False
    return grant.get("digest") == grant_digest(schedule["id"], list(grant.get("tools") or []), str(grant.get("set_by")),
                                               str(grant.get("set_at")), str(schedule.get("message")))


class ScheduleStore:
    def __init__(self, data_dir: Path) -> None:
        self.folder = Path(data_dir) / "agent" / "schedules"
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.folder / "schedules.json"

    @property
    def state_path(self) -> Path:
        return self.folder / "state.json"

    @property
    def history_path(self) -> Path:
        return self.folder / "history.jsonl"

    def list(self) -> list[dict[str, Any]]:
        value = _read(self.path, {})
        rows = value.get("schedules") if isinstance(value, dict) else None
        return [row for row in rows or [] if isinstance(row, dict) and SCHEDULE_ID.fullmatch(str(row.get("id")))]

    def get(self, schedule_id: str) -> dict[str, Any]:
        rows = self.list()
        match = [row for row in rows if row["id"] == schedule_id] or [row for row in rows if row["id"].startswith(schedule_id) and len(schedule_id) >= 5]
        if len(match) != 1:
            raise KeyError(schedule_id)
        return match[0]

    def add(self, *, when: str, message: str, name: str = "", channel: dict[str, str] | None = None, mode: str = "ask",
            grant_tools: list[str] | None = None, set_by: str = "", now: float | None = None) -> dict[str, Any]:
        if mode not in MODES:
            raise ValueError("A schedule runs in ask or plan mode only. Bypass is never allowed for work nobody is watching start.")
        message = str(message or "").strip()
        if not message or len(message) > 4000:
            raise ValueError("A message of 1 to 4000 characters is required")
        cron = to_cron(when)
        if CronSpec(cron).busiest_day() > MAX_RUNS_PER_DAY:
            raise ValueError("That runs more often than every five minutes. Choose a wider interval.")
        tools = sorted({str(t).strip() for t in grant_tools or [] if str(t).strip()})
        if tools and mode == "plan":
            raise ValueError("Plan mode runs only read-only tools, so a standing grant would do nothing. Use ask mode with a grant.")
        if any(t.startswith("mcp__") for t in tools):
            raise ValueError("A standing grant can't cover MCP tools: those that act ask before every call, and read-only ones never ask.")
        if tools and not set_by.strip():
            raise ValueError("A standing grant is signed with your name. Set it first: chaser setup name")
        now = time.time() if now is None else now
        schedule_id = f"sch-{secrets.token_hex(4)}"
        row: dict[str, Any] = {
            "id": schedule_id, "name": (name or message.splitlines()[0])[:80], "when": when.strip(), "cron": cron, "message": message,
            "channel": channel or None, "permission_mode": mode, "enabled": True,
            "created_at": dt.datetime.fromtimestamp(now, dt.UTC).isoformat(timespec="seconds"), "created_epoch": now,
            "created_by": set_by.strip() or "local_operator", "standing_grant": None,
        }
        if tools:
            set_at = dt.date.fromtimestamp(now).isoformat()
            row["standing_grant"] = {"tools": tools, "set_by": set_by.strip(), "set_at": set_at,
                                     "digest": grant_digest(schedule_id, tools, set_by.strip(), set_at, message)}
        with self._lock:
            rows = self.list()
            rows.append(row)
            _atomic(self.path, {"schedules": rows})
        return row

    def remove(self, schedule_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.get(schedule_id)
            _atomic(self.path, {"schedules": [r for r in self.list() if r["id"] != row["id"]]})
        return row

    def set_enabled(self, schedule_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            row = self.get(schedule_id)
            rows = [{**r, "enabled": enabled} if r["id"] == row["id"] else r for r in self.list()]
            _atomic(self.path, {"schedules": rows})
        return {**row, "enabled": enabled}

    def history(self, schedule_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        try:
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if schedule_id is None or row.get("schedule") == schedule_id:
                rows.append(row)
        return rows[-limit:][::-1]

    def record(self, row: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(self.history_path, "a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def next_run(self, schedule: dict[str, Any], now: float | None = None) -> float | None:
        if not schedule.get("enabled", True):
            return None
        try:
            return CronSpec(schedule["cron"]).next_after(time.time() if now is None else now)
        except CronError:
            return None


# --- Running them -----------------------------------------------------------------------------

def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.UTC).isoformat(timespec="seconds")


class Scheduler:
    """Starts each schedule's runs through the runtime when they're due. One per service."""

    def __init__(self, runtime: Any, store: ScheduleStore | None = None, clock: Callable[[], float] = time.time) -> None:
        self.runtime = runtime
        self.store = store or ScheduleStore(runtime.data_dir)
        self.clock = clock
        self._lock = threading.Lock()

    def tick(self, now: float | None = None) -> list[dict[str, Any]]:
        """Start what is due. Returns the history rows written."""
        now = self.clock() if now is None else now
        written = []
        with self._lock:
            state = _read(self.store.state_path, {})
            state = state if isinstance(state, dict) else {}
            for schedule in self.store.list():
                if not schedule.get("enabled", True):
                    continue
                handled = float(state.get(schedule["id"], schedule.get("created_epoch") or now))
                try:
                    due = CronSpec(schedule["cron"]).latest_between(handled, now)
                except CronError:
                    continue
                state[schedule["id"]] = now
                if due is None:
                    continue
                if now - due > MISSED_GRACE_SECONDS:
                    written.append(self.store.record({"at": _iso(now), "schedule": schedule["id"], "name": schedule["name"], "trigger": "scheduled",
                                                      "status": "missed", "due": _iso(due), "session": None,
                                                      "reason": "Chaser wasn't running when this was due, and it's more than two hours late."}))
                    continue
                written.append(self._run(schedule, trigger="scheduled", due=due, now=now))
            known = {s["id"] for s in self.store.list()}
            _atomic(self.store.state_path, {k: v for k, v in state.items() if k in known})
        return written

    def run_now(self, schedule_id: str) -> dict[str, Any]:
        schedule = self.store.get(schedule_id)
        with self._lock:
            return self._run(schedule, trigger="run-now", due=self.clock(), now=self.clock())

    def _previous_still_going(self, schedule_id: str) -> str | None:
        for row in self.store.history(schedule_id, limit=5):
            if row.get("session"):
                try:
                    status = self.runtime.snapshot(row["session"])["status"]
                except Exception:  # noqa: BLE001 - a missing session is simply not going
                    return None
                return row["session"] if status in ACTIVE else None
        return None

    def _run(self, schedule: dict[str, Any], *, trigger: str, due: float, now: float) -> dict[str, Any]:
        from chaser_agent.agent.guards import schedule_stop

        row = {"at": _iso(now), "schedule": schedule["id"], "name": schedule["name"], "trigger": trigger, "due": _iso(due), "session": None}
        going = self._previous_still_going(schedule["id"])
        if going:
            return self.store.record({**row, "status": "skipped", "reason": f"The previous run ({going}) is still working or waiting for you."})
        capped = schedule_stop(self.runtime.limits, self.runtime.spend)
        if capped:
            return self.store.record({**row, "status": "skipped", "reason": capped})
        grant = schedule.get("standing_grant")
        if grant and not grant_valid(schedule):
            grant = None  # edited by hand: it no longer matches what was signed, so every approval asks again
            row["grant_refused"] = "The standing grant doesn't match what was signed, so approvals will ask."
        try:
            snap = self.runtime.create_session(
                schedule["message"], title=f"{schedule['name']} (scheduled)", permission_mode=schedule.get("permission_mode", "ask"),
                set_by=f"schedule {schedule['id']} set by {schedule.get('created_by') or 'local_operator'}",
                schedule={"id": schedule["id"], "name": schedule["name"], "trigger": trigger, "due": _iso(due)},
                delivery=schedule.get("channel") or None, standing_grant=grant, asked_by=schedule.get("created_by"),
            )
        except Exception as exc:  # noqa: BLE001 - a bad schedule must not stop the others
            return self.store.record({**row, "status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:300]})
        self.runtime.spend.add(scheduled=1)
        return self.store.record({**row, "status": "started", "session": snap["id"]})

    def start(self, every: float = 20.0) -> threading.Thread:
        def loop() -> None:
            while True:
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the scheduler must outlive one bad schedule
                    pass
                time.sleep(every)

        thread = threading.Thread(target=loop, daemon=True, name="chaser-scheduler")
        thread.start()
        return thread
