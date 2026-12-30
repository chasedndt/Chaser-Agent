"""What Chaser could do next, drawn from the person's own work and memories.

Plain rules on this computer: no model runs in the background, nothing starts by itself, and every suggestion
says what it's based on. Pressing one only fills in the request, or opens the task or the schedule form.
"""

from __future__ import annotations

import hashlib
import statistics
from datetime import datetime, timedelta
from typing import Any

from chaser_agent import nearby
from chaser_agent.memory.book import words

UNFINISHED = {"budget_stopped": "It reached its limit before it was done.", "interrupted": "It was cut off when Chaser restarted.", "failed": "It couldn't finish."}
REPEATS = 3
ALIKE = 0.6
LOOK_BACK = timedelta(days=30)
RECENT = timedelta(days=3)
MOST = 5
DAY = 86_400
NEARLY = 0.8
DRAFTS = "Use what you remember about me, and ask me what you don't know. Drafts only: don't post or send anything."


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


def _days(count: int) -> str:
    return f"{count} day{'s' if count != 1 else ''}"


def _projects(now: float) -> list[dict[str, Any]]:
    """What the dates in your own projects say: what has had your attention, who might want to know, and what has gone quiet."""
    found = []
    rows = [{**row, "week": sum(day >= datetime.fromtimestamp(now - 6 * DAY).strftime("%Y-%m-%d") for day in row["days"])} for row in nearby.projects()]
    busy = sorted((row for row in rows if row["week"] >= 2), key=lambda row: (-row["week"], -row["last"]))
    if busy:
        first = busy[0]
        why = f"You've worked on it on {first['week']} of the last 7 days."
        found.append({"key": _key("reach", first["id"] + datetime.fromtimestamp(now).strftime("%G-%V")), "kind": "ask", "title": f"Who should hear about {first['title']}?", "text": "Which platforms suit it, who it's for, and a first post for each.", "why": why,
                      "message": f"I've worked on {first['title']} on {first['week']} of the last 7 days. Suggest which platforms suit it and which don't, who it's for on each, what to show them, and a first post for each. {DRAFTS}"})
    if len(busy) > 1:
        names = ", ".join(f"{row['title']} ({_days(row['week'])})" for row in busy[:6])
        found.append({"key": _key("week", datetime.fromtimestamp(now).strftime("%G-%V")), "kind": "ask", "title": "Look over your week?", "text": f"{len(busy)} projects had your time: {', '.join(row['title'] for row in busy[:3])}{' and more' if len(busy) > 3 else ''}.", "why": "From the dates you worked on each.",
                      "message": f"This is where my time went in the last 7 days: {names}. Tell me what that says about my priorities, what looks close to paying off, what to pause, and the three most useful things to do next. {DRAFTS}"})
    quiet = sorted((row for row in rows if len(row["days"]) >= 4 and 7 * DAY <= now - row["last"] <= 30 * DAY), key=lambda row: -len(row["days"]))
    if quiet:
        row = quiet[0]
        found.append({"key": _key("quiet", row["id"] + str(int(row["last"]))), "kind": "ask", "title": f"{row['title']}: carry on, or park it?", "text": f"You worked on it on {_days(len(row['days']))}, then nothing for {_days(int((now - row['last']) // DAY))}.", "why": "From the dates you worked on it.",
                      "message": f"I worked on {row['title']} on {len(row['days'])} days, and haven't touched it for {_days(int((now - row['last']) // DAY))}. Help me decide whether to finish it, park it or drop it: what to check first, and the smallest step that would make it useful. {DRAFTS}"})
    return found


def _work(runtime: Any, now: float) -> list[dict[str, Any]]:
    """What connected programs counted: something nearly done, and something that's stuck."""
    if runtime.mind is None:
        return []
    nodes = [node for node in runtime.mind.work(now)[0].values() if node["kind"] != "record" and now - node["changed"] <= 14 * DAY]
    found = []
    nearly = sorted((node for node in nodes if node["total"] and node["state"] != "finished" and NEARLY <= node["done"] / node["total"] < 1), key=lambda node: (-node["done"] / node["total"], -node["changed"]))
    if nearly:
        node = nearly[0]
        share, left = int(100 * node["done"] / node["total"]), node["total"] - node["done"]
        found.append({"key": _key("nearly", f"{node['id']}{node['done']}"), "kind": "ask", "title": f"Finish {node['title']}?", "text": f"{node['done']:g} of {node['total']:g} done, {share}%.", "why": f"Counted by {node['source']}.",
                      "message": f"{node['title']} is {share}% done, with {left:g} left. Give me the shortest way to finish it, in order, and what to do with it once it's done. {DRAFTS}"})
    stuck = sorted((node for node in nodes if node["state"] in {"blocked", "failed"}), key=lambda node: -node["changed"])
    if stuck:
        node = stuck[0]
        found.append({"key": _key("stuck", f"{node['id']}{node['changed']}"), "kind": "ask", "title": f"Get {node['title']} moving?", "text": "It's stuck." if node["state"] == "blocked" else "It failed.", "why": f"Reported by {node['source']}.",
                      "message": f"{node['title']} is {'stuck' if node['state'] == 'blocked' else 'marked as failed'}. Help me work out why and what to try first. Ask me for anything you can't see."})
    return found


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
    found += _work(runtime, now.timestamp()) + _projects(now.timestamp()) + _habits(sessions, scheduled, now)[:2]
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
