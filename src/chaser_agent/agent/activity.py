"""What each task is doing right now, in a few plain fields another program can show.

A listener gets one small dictionary each time something happens: the task, the step, the
tool, the file or page it names, what the task is waiting for, and when. It never gets a
prompt, a reply, a tool's other arguments or its output, a question's text or an answer.
A tool shows only its name unless whoever registered it said which one argument may be
shown (`AgentTool.shows`). Work for a client shows its workflow's name in place of the
request, and never a file or page, or the name of what started it.

Listeners only watch. Each has its own thread behind a bounded queue, so one that is slow,
full or broken can't delay, change or stop a task.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

Listener = Callable[[dict[str, Any]], None]
MAX_QUEUED = 2_000
MAX_TARGET_CHARS = 300

# What the task is doing once each event has happened. An event that isn't here is never passed on.
STATE_AFTER = {
    "session_created": "queued",
    "message": "queued",
    "approval_decided": "queued",
    "question_answered": "queued",
    "reasoner_request": "thinking",
    "reasoner_reply": "thinking",
    "reply_rejected": "thinking",
    "route_failed": "retrying",
    "route_fallback": "thinking",
    "tool_started": "working",
    "tool_finished": "thinking",
    "tool_denied": "thinking",
    "approval_outdated": "thinking",
    "approval_requested": "waiting",
    "question_asked": "waiting",
    "turn_finished": "finished",
    "cancelled": "stopped",
    "interrupted": "failed",
}
ENDED = {"finished": "finished", "failed": "failed", "cancelled": "stopped", "budget_stopped": "stopped"}
WAITING_FOR = {"reasoner_request": "model", "route_failed": "model", "approval_requested": "approval", "question_asked": "answer"}
OUTCOMES = {"ok": "ok", "denied": "refused", "error": "failed", "unknown": "unsure"}
# What a task can come from: someone typing, another agent's session, a task on a board, a schedule, a chat app, or another program.
STARTERS = ("person", "agent", "task", "schedule", "channel", "program")
_STARTER_ID = re.compile(r"[\w.:#/-]{1,120}")


def clean_starter(value: Any) -> dict[str, str] | None:
    """What a caller says started its task: {"kind": one of STARTERS, "name": what a person calls it, "id": what a program looks it up by}.

    It's a label for whoever watches, and it opens nothing. One that says "agent" makes the task ask more: see from_agent in create_session."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"kind", "name", "id"} or value.get("kind") not in STARTERS:
        raise ValueError(f"started_by takes a kind ({', '.join(STARTERS)}), a name and an id")
    name, found = value.get("name") or "", value.get("id") or ""
    if not isinstance(name, str) or not isinstance(found, str) or (found and not _STARTER_ID.fullmatch(found)):
        raise ValueError("started_by's name and id must be text, and the id can't have spaces")
    return {key: text for key, text in (("kind", value["kind"]), ("name", " ".join(name.split())[:120]), ("id", found)) if text}


def _own_words(text: str) -> str:
    """The person's own words. Context a caller attaches after "---" can be private, and a short request would run on into it."""
    return text.split("\n\n---\n", 1)[0][:120]


def shown_target(shows: tuple[str, str] | None, args: dict[str, Any]) -> dict[str, str] | None:
    """The one argument a tool lets others see. A web address loses everything after its path, since that can hold private values."""
    if not shows:
        return None
    kind, name = shows
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if kind in ("page", "site"):
        try:
            parts = urlsplit(text)
        except ValueError:
            return None
        if not parts.hostname:
            return None
        text, kind = parts.hostname + (parts.path.rstrip("/") if kind == "page" else ""), "page"
    return {"kind": kind, "name": text[:MAX_TARGET_CHARS]}


def describe(session: dict[str, Any], row: dict[str, Any], *, max_steps: int | None, tool: Any = None,
             args: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """One event as the few fields a watcher may have. None for an event that isn't shown."""
    event, data = row["type"], row.get("data") or {}
    state = STATE_AFTER.get(event)
    if state is None:
        return None
    waiting_for, until, reason = WAITING_FOR.get(event), None, data.get("reason")
    outcome = None
    if event == "turn_finished":
        state = ENDED.get(str(data.get("status")), "failed")
        outcome, reason, until = {"finished": "ok", "failed": "failed"}.get(state, "stopped"), data.get("code"), data.get("until")
        waiting_for = "allowance" if until else None
    elif event == "route_failed":
        outcome, reason, until = "failed", data.get("code"), data.get("until")
        if not data.get("retry_in"):
            state, waiting_for = "thinking", None
    elif event == "tool_finished":
        outcome = OUTCOMES.get(str(data.get("status")), "failed")
    elif event == "tool_denied":
        outcome = "refused"
    elif event == "approval_decided":
        outcome = "ok" if data.get("decision") == "approve" else "refused"
    elif event == "reply_rejected":
        outcome = "failed"
    elif event == "interrupted":
        outcome, reason = "failed", "service_restarted"
    # Only a short code is passed on, never a sentence: an error message can quote what the task was reading.
    if not isinstance(reason, str) or not reason.replace("_", "").isalnum():
        reason = None
    for_client = ((session.get("job") or {}).get("work_for") or "owner") != "owner"
    title, starter = _own_words(session["title"]), session.get("started_by")
    request = title if session["turn"] <= 1 else _own_words(str(session["goal"]))
    if for_client:
        title = request = session["workflow_title"]
        starter = {"kind": starter["kind"]} if starter else None
    tool_id = data.get("tool") if isinstance(data.get("tool"), str) else None
    return {
        "session": session["id"], "seq": row["seq"], "at": row["at"], "event": event, "state": state,
        "title": title, "started_by": starter, "task": request, "for_client": for_client,
        "workflow": session["workflow_id"], "turn": session["turn"], "step": session["steps_used"], "of": max_steps,
        "tool": tool_id, "side_effect": getattr(tool, "side_effect_class", None) if tool_id else None,
        "label": getattr(tool, "label", "") or None if tool_id else None,
        "ask_label": getattr(tool, "ask_label", "") or None if tool_id else None,
        "on": None if for_client or not tool_id else shown_target(getattr(tool, "shows", None), args or {}),
        "waiting_for": waiting_for, "until": until, "outcome": outcome, "reason": reason,
        "retry_in": data.get("retry_in"), "route": data.get("route") or session.get("reasoner_used"),
        "model": data.get("model"), "decided_by": data.get("decided_by"), "decision": data.get("decision"), "receipt": row.get("hash"),
    }


class _Watcher:
    """One listener, its queue and its thread. The thread starts with the first thing to pass on."""

    def __init__(self, listener: Listener, name: str, limit: int) -> None:
        self.listener, self.name = listener, name
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue(limit)
        self.delivered = self.dropped = self.failed = 0
        self.last_error: str | None = None
        self._thread: threading.Thread | None = None

    def offer(self, activity: dict[str, Any]) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name=f"activity-{self.name}")
            self._thread.start()
        try:
            self.queue.put_nowait(activity)
        except queue.Full:
            self.dropped += 1

    def _run(self) -> None:
        while True:
            activity = self.queue.get()
            try:
                self.listener(activity)
                self.delivered += 1
            except Exception as exc:  # noqa: BLE001 - watching must never change what the agent does
                self.failed += 1
                self.last_error = type(exc).__name__
            finally:
                self.queue.task_done()


class ActivityFeed:
    def __init__(self, limit: int = MAX_QUEUED) -> None:
        self._limit = limit
        self._watchers: list[_Watcher] = []

    def listen(self, listener: Listener, name: str = "listener") -> None:
        self._watchers.append(_Watcher(listener, name, self._limit))

    def __bool__(self) -> bool:
        return bool(self._watchers)

    def tell(self, activity: dict[str, Any] | None) -> None:
        if activity is not None:
            for watcher in self._watchers:
                watcher.offer(dict(activity))

    def settle(self, timeout: float = 5.0) -> bool:
        """Wait for everything offered so far to be handled. For a tidy stop and for tests, never on the loop's path."""
        deadline = time.monotonic() + timeout
        while any(watcher.queue.unfinished_tasks for watcher in self._watchers):
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def status(self) -> list[dict[str, Any]]:
        return [{"listener": w.name, "delivered": w.delivered, "waiting": w.queue.qsize(), "dropped": w.dropped, "failed": w.failed,
                 "last_error": w.last_error} for w in self._watchers]
