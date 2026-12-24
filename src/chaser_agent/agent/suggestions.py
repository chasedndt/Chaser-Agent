"""What Chaser could do next, drawn from the person's own work and memories.

Plain rules on this computer: no model runs in the background, nothing starts by itself, and every suggestion
says what it's based on. Pressing one only fills in the request, or opens the task or the schedule form.
"""

from __future__ import annotations

import hashlib
import statistics
from datetime import datetime, timedelta
from typing import Any

from chaser_agent.memory.book import words

UNFINISHED = {"budget_stopped": "It reached its limit before it was done.", "interrupted": "It was cut off when Chaser restarted.", "failed": "It couldn't finish."}
REPEATS = 3
ALIKE = 0.6
LOOK_BACK = timedelta(days=30)
RECENT = timedelta(days=3)
MOST = 4


def _key(kind: str, text: str) -> str:
    return f"{kind}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:20]}"


def _when(times: list[datetime]) -> tuple[str, str]:
    """The usual time of day, to five minutes, and whether it's a weekday habit. Written the way `chaser schedule` reads it."""
    minutes = int(statistics.median(moment.hour * 60 + moment.minute for moment in times)) // 5 * 5
    clock = f"{minutes // 60:02d}:{minutes % 60:02d}"
    days = {moment.weekday() for moment in times}
    if len(days) == 1:
        name = times[0].strftime("%a").lower()
        return f"{name} {clock}", f"every {times[0].strftime('%A')} at {clock}"
    return (f"weekdays {clock}", f"on weekdays at {clock}") if max(days) < 5 else (f"daily {clock}", f"every day at {clock}")


def _habits(sessions: list[dict[str, Any]], scheduled: list[set[str]], now: datetime) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for session in sorted(sessions, key=lambda row: row["created_at"], reverse=True):
        at = datetime.fromisoformat(session["created_at"]).astimezone()
        bag = words(session["first_ask"])
        if session.get("schedule") or now - at > LOOK_BACK or len(bag) < 2:
            continue
        home = next((group for group in groups if len(bag & group["bag"]) / len(bag | group["bag"]) >= ALIKE), None)
        if home is None:
            groups.append({"bag": bag, "message": session["first_ask"], "times": [at]})
        else:
            home["times"].append(at)
    found = []
    for group in groups:
        days = {moment.date() for moment in group["times"]}
        if len(group["times"]) < REPEATS or len(days) < 2 or any(len(group["bag"] & bag) / len(group["bag"] | bag) >= ALIKE for bag in scheduled if bag):
            continue
        when, plain = _when(group["times"])
        found.append({"key": _key("habit", " ".join(sorted(group["bag"]))), "kind": "schedule", "title": f"Run this {plain}?", "text": group["message"][:300],
                      "why": f"You've asked for it {len(group['times'])} times in the last month.", "message": group["message"], "when": when, "weight": len(group["times"])})
    return sorted(found, key=lambda row: -row["weight"])


def suggestions(runtime: Any, now: datetime | None = None) -> list[dict[str, Any]]:
    now = (now or datetime.now()).astimezone()
    sessions = runtime.asks()
    scheduled = []
    if runtime.scheduler is not None:
        scheduled = [words(row["message"]) for row in runtime.scheduler.store.list()]
    found: list[dict[str, Any]] = []
    for session in sorted(sessions, key=lambda row: row["updated_at"], reverse=True):
        if session["status"] in UNFINISHED and now - datetime.fromisoformat(session["updated_at"]).astimezone() < RECENT:
            found.append({"key": _key("unfinished", session["id"] + session["updated_at"]), "kind": "open", "title": "Pick this up again?", "text": session["title"],
                          "why": UNFINISHED[session["status"]], "session": session["id"]})
        if len(found) == 2:
            break
    found += _habits(sessions, scheduled, now)[:2]
    if runtime.memory is not None and not runtime.memory.paused():
        projects = [topic for topic in runtime.memory.overview()["topics"] if topic["kind"] == "project" and not topic["sensitive"]]
        projects.sort(key=lambda topic: (topic["last_used"] or "", topic["changed_at"] or ""), reverse=True)
        for topic in projects[:2]:
            known = len(topic["memories"])
            found.append({"key": _key("project", topic["key"]), "kind": "ask", "title": f"What's next for {topic['title']}?", "text": topic["summary"],
                          "why": f"From {known} memories." if known > 1 else "From your memory.",
                          "message": f"What's the most useful next step on {topic['title']}? Use what you remember about it, and tell me why.", "memory": topic["memories"][0]["id"]})
        hidden = runtime.memory.hidden()
        found = [row for row in found if f"idea:{row['key']}" not in hidden]
    return [{name: value for name, value in row.items() if name != "weight"} for row in found[:MOST]]
