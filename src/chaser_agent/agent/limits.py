"""A used-up plan: recognising one, reading when it comes back, and remembering it.

A plan's own program can take minutes to say its allowance is gone, and every task used to
find that out for itself. Now the first one is remembered on disk, and the next is told the
reason and the time at once. The route is still asked again every so often, in case the
person added credits or the provider brought it back early.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from chaser_agent.agent.events import with_io_retry

# How the plan programs say an allowance is used up, or that they were asked too fast. Matched to classify the stop, never stored or shown.
_USED_UP = re.compile(r"usage limit|limit reached|quota|out of credits|hit your limit", re.IGNORECASE)
_TOO_FAST = re.compile(r"rate limit|too many requests|\b429\b", re.IGNORECASE)

# And when it comes back: "try again at Dec 27th, 2026 1:33 AM", "try again at 3:45 PM", "resets 3pm",
# "try again in 2 days 4 hours", "usage limit reached|1764000000".
_CLOCK = re.compile(
    r"(?:try again at|resets?(?: at)?)\s+(?:(?P<month>[a-z]{3,9})\.? (?P<day>\d{1,2})(?:st|nd|rd|th)?,? (?:(?P<year>\d{4}),? )?(?:at )?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap])\.?m", re.IGNORECASE)
_WAIT = re.compile(r"try again in ((?:\d+\s*(?:day|hour|minute|second)s?(?:,? and |, | )?)+)", re.IGNORECASE)
_EPOCH = re.compile(r"limit reached\|(\d{10})\b", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

# How long a remembered stop is believed before the route is asked again. Sooner when a person is there: they may just have added credits.
RECHECK_SECONDS = 900
RECHECK_FOR_A_PERSON_SECONDS = 120


def says_limit(text: str) -> bool:
    return bool(_USED_UP.search(text or "") or _TOO_FAST.search(text or ""))


def says_used_up(text: str) -> bool:
    return bool(_USED_UP.search(text or ""))


def own_words(output: str, sent: str) -> str:
    """What a program said itself: its output without the lines it was sent, which some versions print back.

    Otherwise a task about usage limits would look like a plan that has run out."""
    ours = {line.strip() for line in sent.splitlines()}
    return "\n".join(line for line in output.splitlines() if line.strip() not in ours)


def limit_until(text: str, now: datetime | None = None) -> str | None:
    """When a used-up allowance comes back, in UTC, from the provider's own words. A time without a zone is this computer's."""
    here = (now or datetime.now(timezone.utc)).astimezone()
    try:
        if match := _EPOCH.search(text or ""):
            back = datetime.fromtimestamp(int(match[1]), timezone.utc)
        elif match := _WAIT.search(text or ""):
            parts = {f"{unit.lower()}s": int(count) for count, unit in re.findall(r"(\d+)\s*(day|hour|minute|second)", match[1], re.IGNORECASE)}
            back = here + timedelta(**parts)
        elif match := _CLOCK.search(text or ""):
            hour = int(match["hour"]) % 12 + (12 if match["half"].lower() == "p" else 0)
            # Built from the calendar and then given this computer's zone, so a clock change in between is counted.
            local = datetime(here.year, here.month, here.day, hour, int(match["minute"] or 0))
            if match["month"]:
                month = _MONTHS.index(match["month"][:3].lower()) + 1
                local = local.replace(year=int(match["year"] or here.year), month=month, day=int(match["day"]))
                if not match["year"] and local.astimezone() < here - timedelta(days=1):
                    local = local.replace(year=local.year + 1)
            elif local.astimezone() <= here:
                local += timedelta(days=1)
            back = local.astimezone()
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    # Anything already past or more than a year off was misread, so say nothing rather than something wrong.
    if not here < back < here + timedelta(days=366):
        return None
    return back.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def used_up(plan: str, until: str | None) -> str:
    """The stop as a person should hear it, with the time on their own clock."""
    if until is None:
        return f"The {plan} is used up, and it didn't say when it comes back. Try again later, or choose another model."
    local = datetime.fromisoformat(until.replace("Z", "+00:00")).astimezone()
    return f"The {plan} is used up until {local.day} {local.strftime('%B at %H:%M')}. Try again then, or choose another model."


class RouteLimits:
    """Which plans are used up, and until when. Kept on disk, so a restart doesn't forget."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self._path, self._clock, self._lock = path, clock, threading.Lock()
        try:
            rows = json.loads(with_io_retry(lambda: path.read_text(encoding="utf-8"))) if path.is_file() else {}
            self._rows: dict[str, dict[str, Any]] = {
                key: {"message": str(row["message"]), "until": str(row["until"]) if row.get("until") else None, "tried_at": float(row["tried_at"])}
                for key, row in rows.items()}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self._rows = {}  # A help, not a need: with nothing remembered, the route is simply asked.

    @staticmethod
    def key(reasoner: Any) -> str:
        """What the allowance belongs to. A route that can switch provider or model says so itself."""
        named = getattr(reasoner, "limit_key", None)
        try:
            return str((named() if callable(named) else named) or reasoner.reasoner_id)
        except Exception:  # noqa: BLE001 - a route that can't say falls back to its id
            return str(reasoner.reasoner_id)

    def closed(self, reasoner: Any, within: float = RECHECK_SECONDS) -> dict[str, Any] | None:
        """The remembered stop while it's worth believing. None means ask the route."""
        with self._lock:
            row = self._rows.get(self.key(reasoner))
        now = self._clock()
        if row is None or not 0 <= now - row["tried_at"] < within:
            return None
        try:
            over = row["until"] is not None and datetime.fromisoformat(row["until"].replace("Z", "+00:00")).timestamp() <= now
        except ValueError:
            over = True
        return None if over else dict(row)

    def close(self, reasoner: Any, message: str, until: str | None) -> None:
        with self._lock:
            self._rows[self.key(reasoner)] = {"message": message, "until": until, "tried_at": self._clock()}
            self._save()

    def open(self, reasoner: Any) -> None:
        with self._lock:
            if self._rows.pop(self.key(reasoner), None) is not None:
                self._save()

    def _save(self) -> None:
        staging = self._path.with_suffix(".tmp")
        try:
            with_io_retry(lambda: staging.write_text(json.dumps(self._rows, sort_keys=True), encoding="utf-8", newline="\n"))
            with_io_retry(lambda: staging.replace(self._path))
        except OSError:
            pass
