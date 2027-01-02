"""Sessions and the observe-act loop.

Each step asks the reasoner for one reply, runs what it permits, records what
happened and shows the result back. A step that needs a person ends the thread and
saves state: the question or approval survives a restart, and the answer resumes
the loop from the saved transcript. Nothing about a turn lives only in memory.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import os
import re
import secrets
import threading
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

from chaser_agent.agent import acting
from chaser_agent.agent.activity import ActivityFeed, Listener, clean_starter, describe
from chaser_agent.agent.context import MAX_CONTEXT_CHARS, build_system_prompt, render_transcript
from chaser_agent.agent import objective, outflow, playbooks, routes
from chaser_agent.agent.events import REDACTED, EventLog, HeadLedger, utc_now, verify_chain, with_io_retry
from chaser_agent.agent.guards import Limits, SpendLedger, spend_stop
from chaser_agent.agent.limits import RECHECK_FOR_A_PERSON_SECONDS, RECHECK_SECONDS, RouteLimits
from chaser_agent.agent.protocol import AskHuman, Finish, ReplyRejected, ToolAction, parse_reply
from chaser_agent.agent.reasoners import Reasoner, ReasonerReply, ReasonerUnavailable
from chaser_agent.agent.tooling import AgentTool, Need, OutcomeUnknown, Toolbox, ToolContext, ToolFailure, args_digest, definition_digest
from chaser_agent.agent.workflow import WorkflowSpec
from chaser_agent.tools.quarantine import detect_injection_signals
from chaser_agent.tools.registry import ToolDenied

SESSION_ID = re.compile(r"^as-[0-9]{14}-[0-9a-f]{10}$")
REASONER_TIMEOUT_SECONDS = 600
# Faults that often pass. Asking a model again changes nothing outside this loop; a tool is never run again by itself.
RETRY_CODES = frozenset({"route_error", "codex_unavailable", "empty_reply", "bad_output", "timeout", "rate_limited"})
RETRY_WAITS = (5.0, 20.0)
# A fault gets a second try however long the first one took. A third is only worth it while nobody has waited long for the answer.
THIRD_TRY_WITHIN_SECONDS = 120.0
# Only a person's own plan or computer is asked again here. A route that charges for each reply already retries itself.
RETRY_KINDS = frozenset({routes.PLAN, routes.LOCAL, routes.UNKNOWN})
MAX_INVALID_REPLIES = 3
MAX_MESSAGE_CHARS = 20_000
ACTIVE_STATES = frozenset({"queued", "reasoning", "running_tool"})
RESUMABLE_STATES = frozenset({"finished", "failed", "cancelled", "budget_stopped", "interrupted"})
NO_BYPASS_FOR_AGENTS = "Work another agent asked for never runs in bypass mode"
MAYBE_DONE = "This may already have been done: the service stopped while the same action was running in this task. Check before you say yes."
RESTARTED, NO_ANSWER = "restarted", "no_answer"
WORDS_ONLY = ("\n\nThis task is words only. It has no tools and can't be given any, whatever is said above. Answer from the message alone, "
              "and say plainly what you couldn't check.")
# How much a session may act without asking. "ask" is the default; "plan" runs only read-only tools;
# "bypass" says yes to every approval itself, and each of those is still written to the receipt as automatic.
# Neither bypass, "always allow" nor a schedule's standing grant covers an external_effect tool: each of those
# calls waits for a person.
PERMISSION_MODES = ("ask", "plan", "bypass")
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
MAX_IMAGES_PER_MESSAGE = 4
MAX_IMAGE_BYTES = 3 * 1024 * 1024
IMAGES_SENT_TO_MODEL = 4
# Which approved 3D motion shows for each state. These illustrate state; they are not evidence of work.
MOTION_BY_STATE = {
    "queued": "tracking",
    "reasoning": "compiling",
    "running_tool": "tracking",
    "awaiting_human": "awaiting-approval",
    "awaiting_approval": "awaiting-approval",
    "finished": "complete",
    "failed": "blocked",
    "budget_stopped": "blocked",
    "cancelled": "dormant",
    "interrupted": "uncertain",
}
MOODS = frozenset({"approved", "blocked", "contradiction", "correction", "uncertain"})


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


def _atomic_json(path: Path, value: Any) -> None:
    staging = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    text = json.dumps(value, ensure_ascii=False, indent=1)
    with_io_retry(lambda: staging.write_text(text, encoding="utf-8", newline="\n"))
    with_io_retry(lambda: os.replace(staging, path))


def _write_text(path: Path, text: str) -> None:
    with_io_retry(lambda: path.write_text(text, encoding="utf-8"))


def _read_text(path: Path) -> str:
    return with_io_retry(lambda: path.read_text(encoding="utf-8"))


def _agent_name(name: str | None) -> str | None:
    """A short plain name, fit to show a person and to put in the model's text."""
    clean = re.sub(r"[^\w .:/-]+", "", str(name or "")).strip()[:60]
    if name and not clean:
        raise ValueError("from_agent must be the agent's name")
    return clean or None


def _named_by(started_by: dict[str, str] | None) -> str | None:
    """The agent a task's label says started it. The label can only make a task ask more, never less."""
    if not started_by or started_by["kind"] != "agent":
        return None
    return re.sub(r"[^\w .:/-]+", "", started_by.get("name", "")).strip()[:60] or "Another agent"


class AgentRuntime:
    def __init__(self, data_dir: Path, *, toolbox: Toolbox | None = None, reasoners: list[Reasoner] | None = None) -> None:
        self.root = data_dir / "agent" / "sessions"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.data_dir = data_dir
        self.toolbox = toolbox or Toolbox()
        self.reasoners: dict[str, Reasoner] = {r.reasoner_id: r for r in reasoners or []}
        self.workflows: dict[str, WorkflowSpec] = {}
        self.playbooks = playbooks.Playbooks(data_dir / "agent")
        self._session_playbooks: dict[str, playbooks.Playbook] = {}
        self.default_workflow = "general"
        self.parent_link: dict[str, str] | None = None
        # How long the service has run and when it was last cut off (service_record.py), when a service is what's running this.
        self.service_summary: Callable[[], dict[str, Any]] | None = None
        # Workspace folders a pack's own tools keep records in. workspace_write can't touch them.
        self.read_only_workspace_folders: tuple[str, ...] = ()
        # Hard limits the service enforces (agent/guards.py); the service sets them from the person's settings.
        self.limits = Limits()
        self.spend = SpendLedger(data_dir / "agent" / "spend")
        self.scheduler: Any = None  # agent/schedules.py, set by the service
        self.mind: Any = None  # watch.py, set by the service
        self.journal: Any = None  # catch_up.py, set by the service
        self.memory: Any = None  # memory/book.py, set by the service: what the person chose to have remembered
        self.browser: Any = None  # browser/, set by the service
        # Told when a session starts waiting, hears back, finishes or is stopped: (session_id, status). Used to hand a web page back.
        self.watchers: list[Any] = []
        # The owner's preferred route, tried first when a session asks for "auto". A pack may set it; the guard still applies.
        self.default_reasoner: str | None = None
        # Whether a plan that runs out may hand its job to a route that costs money. An owner who wants to be asked first turns it off.
        self.paid_fallback = True
        # Whether a yes has to come from another name than the one that asked. Names only: see acting.NAMES_ONLY. Off for one person.
        self.separate_approver = False
        self.retry_waits: tuple[float, ...] = RETRY_WAITS
        self.used_up_plans = RouteLimits(data_dir / "agent" / "route-limits.json")
        # Where this service runs. A plan sign-in only answers on the person's own computer, never on a hosted machine.
        self.host_machine = os.environ.get("CHASER_AGENT_MACHINE", "own")
        if self.host_machine not in routes.MACHINES:
            raise ValueError("CHASER_AGENT_MACHINE must be own or hosted")
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._logs: dict[str, EventLog] = {}
        self._damaged: dict[str, str] = {}
        self._heads = HeadLedger(data_dir / "agent" / "session-heads.jsonl")
        self.activity = ActivityFeed()
        self._threads: dict[str, threading.Thread] = {}
        self._cancels: dict[str, Event] = {}
        self._active_routes: dict[str, routes.Choice] = {}  # the guarded route each running session is on
        self._status_cache: dict[str, Any] = {"checked_at": None, "routes": []}
        self._status_refreshing = False
        self._load_existing()

    # --- setup ---------------------------------------------------------------

    def add_reasoner(self, reasoner: Reasoner) -> None:
        self.reasoners[reasoner.reasoner_id] = reasoner

    def add_workflow(self, workflow: WorkflowSpec) -> None:
        self.workflows[workflow.workflow_id] = workflow

    def _load_existing(self) -> None:
        for folder in sorted(self.root.iterdir()):
            path = folder / "session.json"
            if not SESSION_ID.fullmatch(folder.name) or not path.is_file():
                continue
            # One damaged session is set aside with its reason. It must not stop the service or the other sessions.
            try:
                session = json.loads(_read_text(path))
                if session["id"] != folder.name:
                    raise ValueError("wrong session id")
            except (ValueError, KeyError, TypeError):
                self._damaged[folder.name] = "session.json can't be read"
                continue
            self._sessions[session["id"]] = session
            self._logs[session["id"]] = self._open_log(session["id"])
            check = verify_chain(folder / "events.jsonl", self._heads.anchor(session["id"]))
            if check["verified"] and self._grants_changed(session):
                check = {"verified": False, "reason": "its saved tool grants differ from the ones it was created with"}
            if check["verified"] and self._created(session).get("playbook") != session.get("playbook"):
                check = {"verified": False, "reason": "its saved playbook differs from the one it was created with"}
            if not check["verified"]:
                self._damaged[session["id"]] = check["reason"]
                if session["status"] in ACTIVE_STATES or session["pending"]:
                    session.update(status="interrupted", pending=None, error=f"This session's receipts don't check out: {check['reason']}.")
                    self._save(session)
                continue
            if session["status"] in ACTIVE_STATES or self._already_answered(session):
                self._cut_off(session)
            elif self._heads.anchor(session["id"]) is None:
                self._heads.note(session["id"], self._logs[session["id"]])  # From before heads were kept: covered from now on.

    def _already_answered(self, session: dict[str, Any]) -> bool:
        """The receipt has an answer to the request this saved copy still shows as waiting: the service stopped between writing the two.
        That answer is used up, so the request can't be answered a second time."""
        pending = session["pending"] or {}
        return pending.get("kind") == "approval" and any(row["type"] == "approval_decided" and row["data"].get("approval_id") == pending["id"]
                                                         for row in self._logs[session["id"]].after(0, 100_000))

    def _never_started(self, session_id: str) -> dict[str, Any] | None:
        """The last request that was approved, if the service stopped before anything came of it."""
        asked: dict[str, dict[str, Any]] = {}
        waiting = None
        for row in self._logs[session_id].after(0, 100_000):
            data = row["data"]
            if row["type"] == "approval_requested":
                asked[data["approval_id"]] = data
            elif row["type"] == "approval_decided":
                waiting = asked.get(data["approval_id"]) if data["decision"] == "approve" else None
            elif row["type"] in ("tool_started", "tool_denied", "approval_outdated", "turn_finished", "message", "interrupted"):
                waiting = None
        return waiting

    def _cut_off(self, session: dict[str, Any]) -> None:
        """The service stopped during a step. Nothing is run again by itself, and a call with no result is never taken for one that didn't happen."""
        shown = {row["call_id"] for row in session["transcript"] if row["role"] == "observation"}
        lost = [call for call in self._turn_calls(session["id"]) if call["call_id"] not in shown]
        unsure, lines = [], []
        for call in lost:
            if call["side_effect"] == "read_only":
                advice = "It only reads, so ask for it again if you still need it."
            elif call["status"] == "ok":
                advice = "It was done. Don't do it again."
            elif call["status"] == "denied":
                advice = "It was refused, so nothing happened."
            else:
                advice = "It may already have been done. Check before asking for it again, and ask the operator if you can't check."
                unsure.append(call["tool"])
                self._note_unsure(session, call, RESTARTED)
            lines.append(f"- {call['tool']} ({call['call_id']}): {advice}")
        never = self._never_started(session["id"])
        if never:
            lines.append(f"- {never['tool']} ({never['call_id']}): The operator said yes, but it never started. Ask for it again if it's still needed.")
        if lines or session["transcript"][-1]["role"] == "assistant":
            session["transcript"].append({"role": "note", "text": "\n".join([
                "The service stopped during this step.", *lines, "Any other call in your last reply with no result here never started."])})
        session.pop("acting", None)
        session.update(status="interrupted", pending=None, error="The service stopped during this step." + (
            f" This may already have been done, so check before asking for it again: {', '.join(unsure)}." if unsure else "") + (
            f" You said yes to “{self._plain(never)}”, but it hadn't started, so it didn't happen." if never else ""))
        self._logs[session["id"]].append("interrupted", reason="the service restarted during this step", error=session["error"], tool=unsure[0] if unsure else None,
                                         unfinished=[{key: call[key] for key in ("call_id", "tool", "side_effect", "status")} for call in lost])
        self._save(session)

    def _plain(self, call: dict[str, Any]) -> str:
        """A call in the words a person was asked with."""
        tool = self.toolbox.get(call["tool"])
        return call.get("words") or call.get("asked_as") or (tool.ask_label if tool else "") or f"Use {call['tool']}"

    @staticmethod
    def _said_as(tool: AgentTool) -> dict[str, str]:
        """A tool's own words for a person, kept in the receipt: after a restart it's read before the tools that came from elsewhere are back."""
        return {**({"asked_as": tool.ask_label} if tool.ask_label else {}), **({"check": tool.to_check} if tool.to_check else {})}

    # --- an action that may have happened -----------------------------------

    def _note_unsure(self, session: dict[str, Any], call: dict[str, Any], why: str) -> dict[str, Any]:
        """Remember a call nobody can be sure of, until someone finds out. The exact arguments stay in this file and are shown to nobody."""
        tool = self.toolbox.get(call["tool"])
        kept = session.get("acting") or {}
        args = kept["args"] if kept.get("call_id") == call["call_id"] else call["args"]
        row = {"call_id": call["call_id"], "tool": call["tool"], "words": self._plain(call),
               # A connected server is named as the person knows it. Its address stays in the receipt and in what was approved.
               "to": [tool.toolset[4:]] if tool and tool.toolset.startswith("mcp:") else list((call.get("target") or {}).get("to") or []),
               "check": acting.to_check(call.get("target"), call.get("check") or (tool.to_check if tool else "")), "state": "unsure", "why": why, "at": utc_now(),
               "args": args, "keys": sorted({acting.action_key(call["tool"], args, call.get("target")), acting.action_key(call["tool"], args, None)})}
        session.setdefault("unsure_calls", []).append(row)
        return row

    def _may_have_happened(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], target: dict[str, Any] | None) -> tuple[dict[str, Any] | None, bool]:
        """The earlier call this one could be repeating, and whether it's the very same action rather than another by the same tool."""
        keys = {acting.action_key(tool.tool_id, args, target), acting.action_key(tool.tool_id, args, None)}
        with self._lock:
            open_rows = [(row, other["id"] == session["id"]) for other in self._sessions.values() for row in other.get("unsure_calls") or ()
                         if row["state"] == "unsure" and row["tool"] == tool.tool_id]
        same = next(({**row, "here": here} for row, here in open_rows if keys & set(row["keys"])), None)
        if same:
            return same, True
        alike = next(({**row, "here": True} for row, here in open_rows
                      if here and (tool.need is None or row["to"])), None)  # Pressing things on a page is many different actions. Only one a person was asked about counts.
        if alike is None and tool.tool_id in session.get("unsure", ()):  # Noted by a version that kept only the tool's name.
            alike = {"why": RESTARTED, "to": [], "check": "", "here": True}
        return alike, False

    @staticmethod
    def _repeat_warning(earlier: dict[str, Any]) -> str:
        to = f" to {', '.join(earlier['to'])}" if earlier["to"] else ""
        if earlier["why"] == RESTARTED and earlier["here"]:
            return MAYBE_DONE + (f" It may already have gone{to}. {earlier['check']}" if to else "")
        where = "in this task" if earlier["here"] else "in another task"
        return f"This may already have gone{to}: the same action was started {where}, and Chaser never heard whether it worked. {earlier['check']} Check before you say yes."

    def _find_out(self, session: dict[str, Any]) -> None:
        """Ask each service that can say whether an earlier action arrived. This only looks; it never does the action again."""
        for row in [row for row in session.get("unsure_calls") or () if row["state"] == "unsure"]:
            tool = self.toolbox.get(row["tool"])
            if tool is None or tool.arrived is None:
                continue
            found = self._ask_whether_it_arrived(tool, row["args"], self._context(session, row["call_id"]))
            if found is None:
                continue
            with self._lock:
                self._logs[session["id"]].append("outcome_checked", call_id=row["call_id"], tool=row["tool"], arrived=found)
                self._settle(session, row, found, "Chaser checked with the service")

    @staticmethod
    def _ask_whether_it_arrived(tool: AgentTool, args: dict[str, Any], context: ToolContext) -> bool | None:
        try:
            found = tool.arrived(args, context) if tool.arrived else None
        except Exception:  # noqa: BLE001 - a check that breaks has found nothing out
            return None
        return found if isinstance(found, bool) else None

    def _settle(self, session: dict[str, Any], row: dict[str, Any], arrived: bool, who: str) -> None:
        row["state"] = "arrived" if arrived else "not_arrived"
        session["transcript"].append({"role": "note", "text": f"{who} about {row['tool']} ({row['call_id']}). " + (
            "It did arrive. Don't do it again." if arrived else "It didn't arrive. Ask for it again if it's still wanted.")})
        self._save(session)

    def settle_outcome(self, session_id: str, call_id: str, arrived: bool, decided_by: str = acting.UNNAMED, *, authenticated_as: str = "in_process") -> dict[str, Any]:
        """A person looked, and says whether an action nobody was sure of arrived. This never runs anything."""
        if not isinstance(arrived, bool):
            raise ValueError("arrived must be true or false")
        with self._lock:
            session = self._get(session_id)
            self._refuse_damaged(session_id)
            row = next((row for row in reversed(session.get("unsure_calls") or []) if row["call_id"] == call_id), None)
            if row is None:
                raise NotFound(call_id)
            if row["state"] != "unsure":
                raise Conflict("That one is already settled")
            self._logs[session_id].append("outcome_settled", call_id=call_id, tool=row["tool"], arrived=arrived, decided_by=decided_by[:120],
                                          authenticated_as=authenticated_as)
            self._settle(session, row, arrived, "The operator checked")
        return self.snapshot(session_id)

    # --- who asked ------------------------------------------------------------

    @staticmethod
    def _askers(session: dict[str, Any]) -> list[dict[str, str]]:
        """Everyone whose words this task is working from. A task from before this was kept says only what it knows."""
        if session.get("askers"):
            return [dict(one) for one in session["askers"]]
        if session.get("from_agent"):
            return [{"kind": "agent", "name": session["from_agent"]}]
        if session.get("schedule"):
            return [{"kind": "schedule", "name": str(session["schedule"].get("name") or "")}]
        return [{"kind": "person", "name": ""}]

    def _grants_changed(self, session: dict[str, Any]) -> bool:
        """Grants are fixed when a session is created, and that event is in the chain, so the saved copy must match it."""
        return self._created(session).get("grants") != session["grants"]

    def _created(self, session: dict[str, Any]) -> dict[str, Any]:
        """What the session's first event says it was created with, or the saved copy when its log doesn't start with one."""
        first = self._logs[session["id"]].after(0, 1)
        return first[0]["data"] if first and first[0]["type"] == "session_created" else session

    # --- session paths and state --------------------------------------------

    def _folder(self, session_id: str) -> Path:
        return self.root / session_id

    def _save(self, session: dict[str, Any]) -> None:
        session["updated_at"] = utc_now()
        _atomic_json(self._folder(session["id"]) / "session.json", session)
        # Whenever a session comes to rest, note how long its log is and its last hash.
        if session["status"] not in ACTIVE_STATES and session["id"] not in self._damaged:
            self._heads.note(session["id"], self._logs[session["id"]])

    def _refuse_damaged(self, session_id: str) -> None:
        if session_id in self._damaged:
            raise Conflict(f"This session's receipts don't check out ({self._damaged[session_id]}), so it can't continue. Start a new one.")

    def verify_receipts(self) -> dict[str, Any]:
        """Check every session's log on disk against its own chain and the separate record of its length and last hash."""
        with self._lock:
            sessions = {}
            for session_id in self._sessions:
                row = verify_chain(self._folder(session_id) / "events.jsonl", self._heads.anchor(session_id))
                if session_id in self._damaged and row["verified"]:
                    row = {**row, "verified": False, "reason": self._damaged[session_id]}
                sessions[session_id] = row
            for session_id, reason in self._damaged.items():
                sessions.setdefault(session_id, {"verified": False, "events": 0, "anchored": False, "reason": reason})
            return {
                "ledger": self._heads.verify(),
                "damaged": sorted(session_id for session_id, row in sessions.items() if not row["verified"]),
                "missing": [session_id for session_id in self._heads.sessions() if session_id not in sessions],
                "sessions": sessions,
            }

    def _get(self, session_id: str) -> dict[str, Any]:
        session = self._sessions.get(session_id)
        if session is None:
            raise NotFound(session_id)
        return session

    def _workflow(self, session: dict[str, Any]) -> WorkflowSpec:
        playbook = self._playbook(session)
        return playbook.narrow(self.workflows[session["workflow_id"]]) if playbook else self.workflows[session["workflow_id"]]

    def _playbook(self, session: dict[str, Any]) -> playbooks.Playbook | None:
        """The playbook as it was when this task began. Changing or removing it later doesn't change a task that started with it."""
        started_with = session.get("playbook")
        if not started_with:
            return None
        playbook = self._session_playbooks.get(session["id"])
        if playbook is None:
            playbook = playbooks.parse(_read_text(self._folder(session["id"]) / "playbook.md"))
            if playbook.sha256 != started_with["sha256"]:
                raise Conflict("This task's copy of its playbook was changed, so it can't continue. Start a new one")
            self._session_playbooks[session["id"]] = playbook
        return playbook

    def _choose_playbook(self, name: str | None, message: str, workflow: WorkflowSpec, grants: frozenset[str]) -> tuple[playbooks.Playbook | None, dict[str, Any]]:
        """The one playbook for a task and why. A named one that can't be used here is refused, not quietly dropped."""
        if name is None:
            playbook, words, others = self.playbooks.pick(message, workflow.workflow_id, grants)
            return playbook, {"picked_by": words, "also_fitted": others}
        playbook = self.playbooks.get(name)
        if playbook is None:
            raise NotFound(f"playbook {name}")
        if playbook.workflow not in ("", workflow.workflow_id):
            raise Conflict(f"The playbook {name} is for the workflow {playbook.workflow}, not {workflow.workflow_id}")
        missing = playbook.missing_tools(grants)
        if missing:
            raise Conflict(f"The playbook {name} needs tools this task doesn't have: {', '.join(missing)}")
        return playbook, {"picked_by": None, "also_fitted": []}

    # --- what others may see -------------------------------------------------

    def _open_log(self, session_id: str) -> EventLog:
        return EventLog(self._folder(session_id) / "events.jsonl", lambda row: self._tell_activity(session_id, row))

    def _tell_activity(self, session_id: str, row: dict[str, Any]) -> None:
        """Pass a recorded event to whoever is watching. Watching never changes a task, so nothing here may raise."""
        if self.activity:
            try:
                self.activity.tell(self._describe(session_id, row))
            except Exception:  # noqa: BLE001
                pass

    def _describe(self, session_id: str, row: dict[str, Any]) -> dict[str, Any] | None:
        session, data = self._sessions[session_id], row.get("data") or {}
        workflow, args = self.workflows.get(session["workflow_id"]), data.get("args")
        if row["type"] == "tool_finished":  # What it was working on is in the event that started it, a few lines back.
            args = next((earlier["data"].get("args") for earlier in reversed(self._logs[session_id].after(max(0, row["seq"] - 16), 16))
                         if earlier["type"] == "tool_started" and earlier["data"].get("call_id") == data.get("call_id")), None)
        return describe(session, row, max_steps=self._max_steps(session, workflow),
                        tool=self.toolbox.get(str(data.get("tool") or "")), args=args if isinstance(args, dict) else None)

    @staticmethod
    def _max_steps(session: dict[str, Any], workflow: WorkflowSpec | None) -> int | None:
        return (session.get("playbook") or {}).get("max_steps") or (workflow.max_steps if workflow else None)

    def watch(self, listener: Listener, name: str = "listener") -> None:
        """Tell `listener` about every task from now on, starting with those already running, waiting or cut short by a restart."""
        self.activity.listen(listener, name)
        for activity in self.activity_now(cut_short=True):
            self.activity.tell(activity)

    def activity_now(self, *, cut_short: bool = False) -> list[dict[str, Any]]:
        """The latest thing each running or waiting task did. No prompt, output or answer is in it (agent/activity.py)."""
        shown = ACTIVE_STATES | {"awaiting_human", "awaiting_approval"} | ({"interrupted"} if cut_short else set())
        with self._lock:
            rows = []
            for session_id, session in self._sessions.items():
                if session["status"] in shown and session_id not in self._damaged:
                    log = self._logs[session_id]
                    latest = (self._describe(session_id, row) for row in reversed(log.after(max(0, len(log) - 16), 16)))
                    rows.append(next((activity for activity in latest if activity is not None), None))
            return sorted((row for row in rows if row is not None), key=lambda row: row["at"])

    def route_workflow(self, message: str) -> WorkflowSpec:
        for workflow in self.workflows.values():
            if workflow.matches(message):
                return workflow
        return self.workflows[self.default_workflow]

    # --- public operations ---------------------------------------------------

    def create_session(
        self,
        message: str,
        *,
        workflow_id: str | None = None,
        reasoner_id: str = "auto",
        title: str | None = None,
        withhold_tools: frozenset[str] = frozenset(),
        start: bool = True,
        images: list[dict[str, Any]] | None = None,
        permission_mode: str = "ask",
        set_by: str = "local_operator",
        schedule: dict[str, Any] | None = None,
        delivery: dict[str, Any] | None = None,
        standing_grant: dict[str, Any] | None = None,
        route_text: str | None = None,
        job: dict[str, Any] | None = None,
        private: bool = False,
        playbook: str | None = None,
        message_key: str | None = None,
        from_agent: str | None = None,
        started_by: dict[str, Any] | None = None,
        words_only: bool = False,
        may_pay: bool = True,
        asked_by: str | None = None,
    ) -> dict[str, Any]:
        """Start a task. A private one uses no memory, suggests none, and doesn't know what's typed in About you.

        `from_agent` names another agent that wrote the message. Its words are outside text: they never count as the
        person's, and nothing runs in bypass mode on their account.

        `message_key` is the caller's own id for this message. The same one again returns the task it already started.

        `asked_by` is the name of the person who asked, as typed. It goes on the receipt beside whoever says yes.
        """
        if message_key and (known := self._with_key(message_key)):
            return self.snapshot(known)
        message = self._clean_message(message)
        if private:
            withhold_tools = withhold_tools | {tool for tool in self.toolbox.ids() if tool.startswith("memory_") or self.toolbox.get(tool).personal}
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"permission_mode must be one of {', '.join(PERMISSION_MODES)}")
        if schedule and permission_mode == "bypass":
            raise ValueError("A scheduled run never runs in bypass mode")
        started_by = clean_starter(started_by)
        from_agent = _agent_name(from_agent) or _named_by(started_by)
        asker = self._asker(asked_by or set_by, from_agent) if not schedule else {
            "kind": "schedule", "name": str(schedule.get("name") or ""), **({"set_by": asked_by[:120]} if asked_by else {})}
        if from_agent and permission_mode == "bypass":
            raise ValueError(NO_BYPASS_FOR_AGENTS)
        if from_agent and isinstance(job, dict):
            job = {**job, "interactive": False}  # another agent isn't a person at the keyboard
        if standing_grant and not schedule:
            raise ValueError("Only a schedule's run carries a standing grant")
        # A caller that attaches context can route on the person's own words only, so a phrase
        # inside an attached record doesn't pick the workflow.
        if playbook and not workflow_id and (named := self.playbooks.get(playbook)) and named.workflow:
            workflow_id = named.workflow
        workflow = self.workflows.get(workflow_id or "") or self.route_workflow(route_text or message)
        picked_by = None if workflow_id else workflow.trigger_in(route_text or message)
        if workflow_id and workflow.workflow_id != workflow_id:
            raise NotFound(f"workflow {workflow_id}")
        if reasoner_id != "auto" and reasoner_id not in self.reasoners:
            raise NotFound(f"reasoner {reasoner_id}")
        # Who the work is for. A workflow that does client or sold work can raise it; a caller can't lower it.
        job_record = routes.Job.from_request(job, machine=self.host_machine, workflow_work_for=workflow.work_for, may_pay=may_pay).as_record()
        if started_by is None and schedule:
            started_by = {"kind": "schedule", "name": schedule.get("name"), "id": schedule.get("id")}
        elif started_by is None and from_agent:
            started_by = {"kind": "agent", "name": from_agent}
        elif started_by is None and job_record["interactive"]:
            started_by = {"kind": "person"}
        started_by = clean_starter(started_by)
        # A words-only task gets no tool at all, whatever its workflow grants, and a later message can't add one.
        allowed = frozenset() if words_only else (workflow.grants & frozenset(self.toolbox.ids())) - withhold_tools
        chosen, why = self._choose_playbook(playbook, route_text or message, workflow, allowed)
        playbook_record = {**chosen.as_record(), "max_steps": chosen.narrow(workflow).max_steps, **why} if chosen else None
        stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
        session_id = f"as-{stamp}-{secrets.token_hex(5)}"
        folder = self._folder(session_id)
        for child in ("outputs", "reasoner", "workspace"):
            (folder / child).mkdir(parents=True, exist_ok=True, mode=0o700)
        grants = sorted(chosen.grants(allowed) if chosen else allowed)
        if chosen:
            _write_text(folder / "playbook.md", chosen.text)
        session: dict[str, Any] = {
            "id": session_id,
            "title": (title or message)[:120],
            "workflow_id": workflow.workflow_id,
            "workflow_title": workflow.title,
            "picked_by": picked_by,
            "playbook": playbook_record,
            "reasoner_id": reasoner_id,
            "reasoner_used": None,
            "job": job_record,
            "route": None,
            "cost": None,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "status": "queued",
            "mood": None,
            "goal": message,
            "grants": grants,
            "transcript": [{"role": "user", "text": message, **({"from_agent": from_agent} if from_agent else {})}],
            "from_agent": from_agent,
            "askers": [asker],
            "words_only": words_only,
            "permission_mode": permission_mode,
            "private": private,
            "always_allow": [],
            "turn": 1,
            "steps_used": 0,
            "steps_total": 0,
            "active_seconds": 0.0,
            "tool_counts": {},
            "invalid_replies": 0,
            "refused_in_a_row": 0,
            "denied_calls": 0,
            "tool_failures": 0,
            "elided_observations": 0,
            "pending": None,
            "answers": [],
            "plan": [],
            "final_answer": None,
            "error": None,
            "stopped": None,
            "schedule": dict(schedule) if schedule else None,
            "delivery": {"platform": str(delivery.get("platform") or ""), "to": str(delivery.get("to") or "")} if delivery else None,
            "standing_grant": dict(standing_grant) if standing_grant else None,
            "message_keys": [message_key] if message_key else [],
            "started_by": started_by,
        }
        with self._lock:
            self._sessions[session_id] = session
            self._logs[session_id] = self._open_log(session_id)
            self._logs[session_id].append(
                "session_created", workflow=workflow.workflow_id, picked_by=picked_by, reasoner=reasoner_id, grants=grants, goal=message,
                job=job_record, permission_mode=permission_mode, set_by=set_by[:120], playbook=playbook_record, asked_by=[asker],
                **({"from_agent": from_agent} if from_agent else {}),
                **({"playbooks_that_tied": why["also_fitted"]} if not chosen and why["also_fitted"] else {}),
                **({"schedule": session["schedule"], "delivery": session["delivery"]} if schedule else {}),
                **({"started_by": started_by} if started_by else {}),
                **({"words_only": True} if words_only else {}),
            )
            if standing_grant:
                self._logs[session_id].append(
                    "standing_grant", schedule=schedule.get("id"), tools=list(standing_grant.get("tools") or []),
                    set_by=standing_grant.get("set_by"), set_at=standing_grant.get("set_at"), digest=standing_grant.get("digest"),
                )
            if images:
                session["transcript"][-1]["images"] = self._store_images(session, images)
            self._save(session)
            self._cancels[session_id] = Event()
        if start:
            self._start(session_id)
        return self.snapshot(session_id)

    @staticmethod
    def _asker(asked_by: str | None, from_agent: str | None) -> dict[str, str]:
        name = " ".join(str(asked_by or "").split())[:120]
        return {"kind": "agent", "name": from_agent} if from_agent else {"kind": "person", "name": name if acting.plain_name(name) else ""}

    def _store_images(self, session: dict[str, Any], images: list[dict[str, Any]]) -> list[str]:
        """Save attached images in the session's inputs folder and note each one, with its hash, in the receipt."""
        import base64

        if len(images) > MAX_IMAGES_PER_MESSAGE:
            raise ValueError(f"At most {MAX_IMAGES_PER_MESSAGE} images per message")
        folder = self._folder(session["id"]) / "inputs"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        saved = []
        for image in images:
            kind = str(image.get("media_type") or "")
            if kind not in IMAGE_TYPES:
                raise ValueError("Images must be PNG, JPEG, WebP or GIF")
            try:
                data = base64.b64decode(str(image.get("data") or ""), validate=True)
            except ValueError as exc:
                raise ValueError("An image wasn't valid base64") from exc
            if not data or len(data) > MAX_IMAGE_BYTES:
                raise ValueError("Each image must be under 3 MB")
            digest = hashlib.sha256(data).hexdigest()
            name = re.sub(r"[^A-Za-z0-9._-]", "_", str(image.get("name") or "image"))[:60]
            target = folder / f"{digest[:12]}-{Path(name).stem}.{IMAGE_TYPES[kind]}"
            target.write_bytes(data)
            relative = target.relative_to(self._folder(session["id"])).as_posix()
            self._logs[session["id"]].append("image_attached", path=relative, name=name, media_type=kind, bytes=len(data), sha256=digest)
            saved.append(relative)
        return saved

    def _session_images(self, session: dict[str, Any]) -> list[Path]:
        paths = [self._folder(session["id"]) / p for entry in session["transcript"] for p in entry.get("images") or []]
        return [p for p in paths if p.is_file()][-IMAGES_SENT_TO_MODEL:]

    def expire_approvals(self, now: float | None = None) -> list[str]:
        """Turn approvals nobody answered within the timeout into a "no", signed as automatic. Returns the sessions."""
        minutes = self.limits.approval_timeout_minutes
        if not minutes:
            return []
        import datetime as _dt

        now = time.time() if now is None else now
        expired = []
        with self._lock:
            waiting = [(sid, dict(s["pending"])) for sid, s in self._sessions.items()
                       if s.get("pending") and s["pending"].get("kind") == "approval" and s.get("status") == "awaiting_approval"]
        for session_id, pending in waiting:
            try:
                asked = _dt.datetime.fromisoformat(str(pending.get("at")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if now - asked >= minutes * 60:
                try:
                    self.decide(session_id, pending["id"], pending["digest"], "reject", f"automatic (no answer in {minutes} min)")
                    expired.append(session_id)
                except (Conflict, NotFound):
                    continue
        return expired

    def set_permission_mode(self, session_id: str, mode: str, set_by: str = "local_operator") -> dict[str, Any]:
        if mode not in PERMISSION_MODES:
            raise ValueError(f"mode must be one of {', '.join(PERMISSION_MODES)}")
        with self._lock:
            session = self._get(session_id)
            if mode == "bypass" and session.get("schedule"):
                raise ValueError("A scheduled run never runs in bypass mode")
            if mode == "bypass" and session.get("from_agent"):
                raise ValueError(NO_BYPASS_FOR_AGENTS)
            session["permission_mode"] = mode
            self._logs[session_id].append("permission_mode_changed", mode=mode, set_by=set_by[:120])
            self._save(session)
        return self.snapshot(session_id)

    def _with_key(self, message_key: str) -> str | None:
        """The task that already has this message, if any. A caller cut off before it heard back sends the same one again."""
        with self._lock:
            return next((session_id for session_id, session in self._sessions.items() if message_key in session.get("message_keys", ())), None)

    def send_message(self, session_id: str, message: str, *, images: list[dict[str, Any]] | None = None, message_key: str | None = None,
                     from_agent: str | None = None, asked_by: str | None = None) -> dict[str, Any]:
        message, from_agent = self._clean_message(message), _agent_name(from_agent)
        with self._lock:
            session = self._get(session_id)
            self._refuse_damaged(session_id)
            keys = session.setdefault("message_keys", [])
            if message_key and message_key in keys:
                return self.snapshot(session_id)
            if session["status"] not in RESUMABLE_STATES or session["pending"]:
                raise Conflict("This session is busy or waiting for an answer")
            session["transcript"].append({"role": "user", "text": message, **({"from_agent": from_agent} if from_agent else {})})
            asker, askers = self._asker(asked_by, from_agent), self._askers(session)
            session["askers"] = askers if asker in askers else [*askers, asker]
            if from_agent:
                session["from_agent"] = from_agent
                if session["permission_mode"] == "bypass":  # the person allowed that for their own words, not for these
                    session["permission_mode"] = "ask"
                    self._logs[session_id].append("permission_mode_changed", mode="ask", set_by=f"a message from {from_agent}")
            if message_key:
                keys.append(message_key)
                del keys[:-200]
            if images:
                session["transcript"][-1]["images"] = self._store_images(session, images)
            session.update(goal=message, turn=session["turn"] + 1, steps_used=0, active_seconds=0.0, status="queued", final_answer=None, error=None, mood=None,
                           objective=None, objective_retries=0, objective_best=None, refused_in_a_row=0, stopped=None, repeat_counts={}, loop_denials=0)
            self._logs[session_id].append("message", text=message, turn=session["turn"], **({"from_agent": from_agent} if from_agent else {}),
                                          **({"asked_by": [asker]} if asker["name"] else {}))
            self._save(session)
            self._cancels[session_id] = Event()
        self._tell(session_id, "answered")
        self._start(session_id)
        return self.snapshot(session_id)

    def answer(self, session_id: str, question_id: str, text: str) -> dict[str, Any]:
        text = self._clean_message(text)
        with self._lock:
            session = self._get(session_id)
            self._refuse_damaged(session_id)
            pending = session["pending"]
            if not pending or pending["kind"] != "question" or pending["id"] != question_id:
                raise Conflict("That question is no longer waiting for an answer")
            answer_id = f"ans-{secrets.token_hex(6)}"
            row = {"answer_id": answer_id, "question_id": question_id, "question": pending["question"], "text": text, "at": utc_now()}
            session["answers"].append(row)
            session["transcript"].append({"role": "human_answer", "answer_id": answer_id, "question_id": question_id, "text": text})
            session.update(pending=None, status="queued", objective=None, objective_retries=0, objective_best=None)
            self._logs[session_id].append("question_answered", question_id=question_id, answer_id=answer_id, text=text)
            self._save(session)
            self._cancels[session_id] = Event()
        self._tell(session_id, "answered")
        self._start(session_id)
        return self.snapshot(session_id)

    def decide(self, session_id: str, approval_id: str, digest: str, decision: str, decided_by: str = "local_operator", *,
               authenticated_as: str = "in_process", remember: bool = False) -> dict[str, Any]:
        """`decided_by` is what the caller says. `authenticated_as` is how the caller got in, set by the route and never by the request."""
        if decision not in {"approve", "reject"}:
            raise Conflict("Decision must be approve or reject")
        with self._lock:
            session = self._get(session_id)
            self._refuse_damaged(session_id)
            pending = session["pending"]
            if not pending or pending["kind"] != "approval" or pending["id"] != approval_id:
                raise Conflict("That approval is no longer waiting")
            if not hmac.compare_digest(pending["digest"], digest):
                raise Conflict("The approval digest does not match the pending request")
            askers = self._askers(session)
            if decision == "approve" and self.separate_approver and (why := acting.cant_approve(askers, decided_by)):
                self._logs[session_id].append("approval_not_taken", approval_id=approval_id, decided_by=decided_by, authenticated_as=authenticated_as,
                                              asked_by=askers, reason=why)
                raise Conflict(why)
            session.update(pending=None, status="queued")
            self._logs[session_id].append(
                "approval_decided", approval_id=approval_id, digest=digest, decision=decision, decided_by=decided_by,
                authenticated_as=authenticated_as, asked_by=askers, identity="names_only", separate_approver=self.separate_approver,
                **({"after_seconds": round((datetime.now(UTC) - datetime.fromisoformat(pending["at"])).total_seconds(), 1)} if pending.get("at") else {}),
            )
            tool = self.toolbox.get(pending["tool"])
            external = tool is not None and tool.side_effect_class == "external_effect"
            by_rule = external and tool.on_approved is not None and bool(pending.get("remember"))
            if remember and decision == "approve" and external and not by_rule:
                # Each call that reaches beyond this computer needs its own yes; "always allow" is refused and recorded.
                self._logs[session_id].append("tool_always_allow_refused", tool=pending["tool"], decided_by=decided_by,
                                              reason="external_effect tools need a yes on every call")
            elif remember and decision == "approve" and not external and pending["tool"] not in session.setdefault("always_allow", []):
                session["always_allow"].append(pending["tool"])
                self._logs[session_id].append("tool_always_allowed", tool=pending["tool"], decided_by=decided_by)
            self._save(session)
            self._heads.note(session_id, self._logs[session_id])
            # Stop has something to set from this moment, before the approved action has even begun.
            self._cancels[session_id] = Event()
        self._tell(session_id, "working")
        if decision == "approve":
            try:
                tool = self._still_approved(session, pending)
            except ToolDenied as denial:
                self._refuse(session, pending["tool"], pending["call_id"], denial, approval_id=approval_id)
            else:
                session["mood"] = "approved"
                if tool.on_approved is not None:
                    saved = tool.on_approved(pending, session_id, decided_by, remember and by_rule)
                    if saved:
                        self._logs[session_id].append("rule_saved", tool=pending["tool"], rule=saved, decided_by=decided_by)
                # The action is checked once more and runs on the session's own thread, under the same Stop as everything after it.
                self._start(session_id, approved=pending)
                return self.snapshot(session_id)
        else:
            self._observe(
                session, pending["tool"], pending["call_id"], "denied",
                "The operator rejected this exact request. Do not retry it in the same form.",
            )
        with self._lock:  # Said no to, or refused at the last check: the work carries on without it.
            self._save(session)
        self._start(session_id)
        return self.snapshot(session_id)

    def _still_approved(self, session: dict[str, Any], pending: dict[str, Any]) -> AgentTool:
        """A yes covers what was shown when it was asked for. Check that is still what would run, then every gate again."""
        if not hmac.compare_digest(acting.approval_digest(pending["tool"], pending["args"], pending.get("target")), pending["digest"]):
            raise ToolDenied("request_changed", "the waiting request no longer matches what was approved")
        # The call was counted when it was asked for, so the budget isn't charged twice.
        tool = self._authorize(pending["tool"], pending["args"], frozenset(session["grants"]), {})
        if not hmac.compare_digest(definition_digest(tool), str(pending.get("tool_digest") or "")):
            raise ToolDenied("tool_changed", f"{tool.tool_id!r} changed after approval was asked for. Ask again")
        return tool

    def _authorize(self, tool_id: str, args: dict[str, Any], grants: frozenset[str], counts: dict[str, int]) -> AgentTool:
        """The toolbox's gates, and one more: no call may fetch or carry this service's own keys, because the main one can say yes to anything.
        This covers Chaser's own model. Any other program run by the same person can still read the file."""
        tool = self.toolbox.authorize(tool_id, args, grants, counts)
        said = json.dumps(args, ensure_ascii=False)
        if acting.names_own_key(args) or any(key in said for key in self._own_keys()):
            raise ToolDenied("own_key", "that is Chaser's own key, and no tool may use it")
        return tool

    def _own_keys(self) -> list[str]:
        found = []
        for name in acting.KEY_FILES:
            try:
                key = (self.data_dir / name).read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                continue
            if len(key) >= 32:
                found.append(key)
        return found

    def _refuse(self, session: dict[str, Any], tool_id: str, call_id: str, denial: ToolDenied, **more: Any) -> None:
        with self._lock:
            session["denied_calls"] += 1
        self._logs[session["id"]].append("tool_denied", call_id=call_id, tool=tool_id, reason=denial.reason_code, message=denial.message, **more)
        self._observe(session, tool_id, call_id, "denied", f"Refused ({denial.reason_code}): {denial.message}. Nothing ran.", record=False)

    def _target(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], call_id: str) -> dict[str, Any] | None:
        """Where this call would really go if it ran now, or None when neither the tool nor its arguments say. A check that breaks allows nothing."""
        try:
            found = tool.resolve(args, self._context(session, call_id)) if tool.resolve else acting.Target()
            named = {one.what for one in found.carries}
            found = replace(found, carries=(*found.carries, *(one for one in acting.files_named(args) if one.what not in named)))
        except ToolDenied:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolDenied("target_unknown", f"where this would go could not be worked out ({type(exc).__name__})") from exc
        return found.as_record() if found != acting.Target() else None

    def _act_on_yes(self, session: dict[str, Any], pending: dict[str, Any]) -> bool:
        """Every gate again and where the call leads now, compared with what the person saw, right before it runs.
        True when something changed, so it's waiting for a person again."""
        call_id, args = pending["call_id"], pending["args"]
        try:
            tool = self._still_approved(session, pending)
            target = self._target(session, tool, args, call_id)
            changed = acting.differences(pending.get("target"), target)
            need = tool.need(args, session["id"]) if changed and tool.need is not None else None
        except ToolDenied as denial:
            self._refuse(session, pending["tool"], call_id, denial, approval_id=pending["id"])
            return False
        if not changed:
            self._execute(session, tool, args, call_id, target=target, approved=True)
            return False
        self._logs[session["id"]].append("approval_outdated", approval_id=pending["id"], call_id=call_id, tool=tool.tool_id, changed=changed)
        self._ask_person(session, tool, args, call_id, target, need, changed=changed)
        return True

    def _ask_person(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], call_id: str, target: dict[str, Any] | None,
                    need: Need | None = None, *, changed: list[dict[str, str]] | None = None, note: str = "") -> None:
        """Stop and wait for a person's yes on this exact call: its arguments, where they lead and what they carry."""
        session_id, approval_id = session["id"], f"ap-{secrets.token_hex(6)}"
        digest = acting.approval_digest(tool.tool_id, args, target)
        askers = self._askers(session)
        earlier, _ = self._may_have_happened(session, tool, args, target)
        warnings = [self._repeat_warning(earlier)] if earlier else []
        if asker := session.get("from_agent"):
            warnings.append(f"{asker}, another agent, asked for this task. Its words aren't yours.")
        warning = {"warning": " ".join(warnings)} if warnings else {}
        about = {"target": target, "asked_by": askers, "changed": changed or []}
        with self._lock:
            session.update(status="awaiting_approval", pending={
                "kind": "approval", "id": approval_id, "tool": tool.tool_id, "args": args,
                "digest": digest, "tool_digest": definition_digest(tool), "call_id": call_id, "description": tool.description, "at": utc_now(), **warning,
                **({"words": need.words, "reason": need.reason, "site": need.site, "remember": need.remember} if need is not None
                   else {"words": tool.ask_label} if tool.ask_label else {}),
                **about, "notes": self._approval_notes(target, askers, changed or []),
            })
            self._logs[session_id].append("approval_requested", approval_id=approval_id, tool=tool.tool_id, args=args, digest=digest,
                                          tool_digest=definition_digest(tool), call_id=call_id, **warning, **about, **self._said_as(tool),
                                          **({"words": need.words, "site": need.site, "why": need.reason} if need is not None else {}))
            if note:
                session["transcript"].append({"role": "note", "text": note})
            self._save(session)
        self._tell(session_id, "awaiting_approval")

    def _approval_notes(self, target: dict[str, Any] | None, askers: list[dict[str, str]], changed: list[dict[str, str]]) -> list[str]:
        """What a person needs to know before they say yes, a sentence at a time, for every screen that shows a request."""
        notes = []
        if changed:
            notes += ["You said yes, but this changed before it ran, so nothing was done.", *map(acting.change_words, changed)]
        if target:
            notes += [f"Goes to {', '.join(target['to'])}"] if target["to"] else []
            notes += [f"Sent as {target['account']}"] if target["account"] else []
            notes += [f"With {', '.join(one['what'] for one in target['carries'])}"] if target["carries"] else []
        if any(one["name"] for one in askers):
            notes.append(f"Asked by {acting.asker_words(askers)}")
        if self.separate_approver:
            notes.append(f"Someone other than the person who asked has to say yes. {acting.NAMES_ONLY}")
        return notes

    def cancel(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._get(session_id)
            event = self._cancels.get(session_id)
            if event is not None:
                event.set()
            if session["status"] not in ACTIVE_STATES:
                if session["status"] in {"awaiting_human", "awaiting_approval"}:
                    session.update(status="cancelled", pending=None)
                    self._logs[session_id].append("cancelled", reason="operator")
                    self._save(session)
        self._tell(session_id, "cancelled")
        return self.snapshot(session_id)

    def _tell(self, session_id: str, status: str) -> None:
        for watcher in self.watchers:
            try:
                watcher(session_id, status)
            except Exception:  # noqa: BLE001 - a watcher's fault must not hold up a stop or an answer
                pass

    def wait(self, session_id: str, timeout: float = 30.0) -> None:
        thread = self._threads.get(session_id)
        if thread is not None:
            thread.join(timeout)

    # --- reads ---------------------------------------------------------------

    def snapshot(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._get(session_id)
            workflow = self.workflows.get(session["workflow_id"])
            pending = dict(session["pending"]) if session["pending"] else None
            return {
                "id": session["id"],
                "title": session["title"],
                "status": session["status"],
                "motion": self._motion(session),
                "goal": session["goal"],
                "workflow": session["workflow_id"],
                "workflow_title": session["workflow_title"],
                "playbook": session.get("playbook"),
                "reasoner": session["reasoner_used"] or session["reasoner_id"],
                "job": session.get("job"),
                "route": session.get("route"),
                "cost": session.get("cost"),
                "grants": list(session["grants"]),
                "words_only": bool(session.get("words_only")),
                "may_pay": self._job(session).may_pay,
                "turn": session["turn"],
                "steps_used": session["steps_used"],
                "steps_total": session["steps_total"],
                "max_steps": self._max_steps(session, workflow),
                "tool_counts": dict(session["tool_counts"]),
                "invalid_replies": session["invalid_replies"],
                "denied_calls": session["denied_calls"],
                "tool_failures": session["tool_failures"],
                "pending": pending,
                "permission_mode": session.get("permission_mode", "ask"),
                "always_allow": list(session.get("always_allow", [])),
                "plan": list(session["plan"]),
                "final_answer": session["final_answer"],
                "objective": session.get("objective"),
                "error": session["error"],
                "stopped": session.get("stopped"),
                "created_at": session["created_at"],
                "updated_at": session["updated_at"],
                "schedule": session.get("schedule"),
                "delivery": session.get("delivery"),
                "started_by": session.get("started_by"),
                "standing_grant": (session.get("standing_grant") or {}).get("tools"),
                "memories": list(session.get("memories") or []),
                "private": bool(session.get("private")),
                "from_agent": session.get("from_agent"),
                "asked_by": self._askers(session),
                "unsure_calls": [{key: row[key] for key in ("call_id", "tool", "words", "to", "check", "state", "why", "at")}
                                 for row in session.get("unsure_calls") or ()],
                "events": len(self._logs[session_id]),
                "receipts": {"verified": session_id not in self._damaged, "reason": self._damaged.get(session_id)},
            }

    def list_sessions(self, limit: int = 40) -> list[dict[str, Any]]:
        """The newest tasks, then any older one with an action nobody is sure of, so that a long list can't hide it."""
        def unsure(row: dict[str, Any]) -> int:
            return sum(call["state"] == "unsure" for call in row.get("unsure_calls") or ())

        with self._lock:
            rows = sorted(self._sessions.values(), key=lambda row: row["created_at"], reverse=True)
            rows = rows[:limit] + [row for row in rows[limit:] if unsure(row)]
            return [
                {key: row[key] for key in ("id", "title", "status", "workflow_id", "created_at", "updated_at")}
                | {"motion": self._motion(row), "schedule": row.get("schedule"), "delivery": row.get("delivery"), "started_by": row.get("started_by"),
                   "unsure": unsure(row)}
                for row in rows
            ]

    def events(self, session_id: str, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        self._get(session_id)
        return self._logs[session_id].after(max(0, after), max(1, min(limit, 1000)))

    def receipts(self, session_id: str = "") -> Any:
        """(session, its events) for every session, the most recently touched first: for the record (agent/record.py)."""
        with self._lock:
            rows = [self._get(session_id)] if session_id else list(self._sessions.values())
            rows = [{key: row[key] for key in ("id", "title", "created_at", "updated_at")} for row in rows]
        for row in sorted(rows, key=lambda row: row["updated_at"], reverse=True):
            yield row, self._logs[row["id"]].after(0, 100_000)

    def receipt_files(self) -> list[tuple[dict[str, Any], Path]]:
        with self._lock:
            return [({"id": row["id"], "title": row["title"]}, self._logs[row["id"]].path) for row in self._sessions.values()]

    def asks(self) -> list[dict[str, Any]]:
        """What was first asked in each session, for suggestions (agent/suggestions.py)."""
        with self._lock:
            return [{**{key: row.get(key) for key in ("id", "title", "status", "workflow_id", "created_at", "updated_at", "schedule")},
                     "first_ask": row["transcript"][0]["text"]} for row in self._sessions.values() if row.get("transcript")]

    def artifacts(self, session_id: str) -> list[dict[str, Any]]:
        self._get(session_id)
        workspace = self._folder(session_id) / "workspace"
        rows = []
        for path in sorted(workspace.rglob("*")):
            if path.is_file() and not path.is_symlink():
                rows.append({
                    "name": path.relative_to(workspace).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                })
            if len(rows) >= 200:
                break
        return rows

    def artifact_path(self, session_id: str, name: str) -> Path:
        self._get(session_id)
        workspace = (self._folder(session_id) / "workspace").resolve()
        target = (workspace / name).resolve()
        if not target.is_relative_to(workspace) or target.is_symlink() or not target.is_file():
            raise NotFound(name)
        return target

    def output_text(self, session_id: str, call_id: str, limit: int = 40_000) -> dict[str, Any]:
        self._get(session_id)
        if not re.fullmatch(r"c[0-9]{4}-[0-9]+", call_id):
            raise NotFound(call_id)
        path = self._folder(session_id) / "outputs" / f"{call_id}.txt"
        if not path.is_file():
            raise NotFound(call_id)
        text = _read_text(path)
        return {"call_id": call_id, "total_chars": len(text), "text": text[:limit]}

    def compact_session(self, session_id: str, *, max_chars: int = 24_000, keep_recent: int = 6) -> dict[str, Any]:
        """Deterministically compact a session's transcript while keeping directives, hashes and receipts."""
        from chaser_agent.agent.compaction import ContextCompactor

        with self._lock:
            session = self._get(session_id)
            events = [{"role": "goal", "text": session["goal"]}, *list(session["transcript"])]
            compactor = ContextCompactor(max_chars=max_chars, keep_recent=keep_recent)
            snap = compactor.prepare_snapshot(events)
            rendered = compactor.render(snap)
            self._logs[session_id].append(
                "transcript_compacted",
                original_chars=snap.original_chars,
                compacted_chars=snap.compacted_chars,
                ratio=snap.ratio,
                preserved_refs_count=len(snap.preserved_refs),
                keep_recent=keep_recent,
            )
            return {
                "session_id": session_id,
                "original_chars": snap.original_chars,
                "compacted_chars": snap.compacted_chars,
                "ratio": snap.ratio,
                "preserved_refs": snap.preserved_refs,
                "summary": snap.summary,
                "rendered": rendered,
            }

    @property
    def checkpoints_path(self) -> Path:
        return self.data_dir / "checkpoints.sqlite3"

    def list_checkpoints(self, *, status: str | None = None, workflow_id: str | None = None) -> list[dict[str, Any]]:
        from chaser_agent.agent.checkpoints import CheckpointStore

        if not self.checkpoints_path.is_file():
            return []
        with CheckpointStore(self.checkpoints_path) as store:
            return [cp.to_dict() for cp in store.list_runs(status=status, workflow_id=workflow_id)]

    def recheck_checkpoints(self) -> list[dict[str, Any]]:
        from chaser_agent.agent.checkpoints import CheckpointStore

        if not self.checkpoints_path.is_file():
            return []
        with CheckpointStore(self.checkpoints_path) as store:
            return [cp.to_dict() for cp in store.recheck_blockers()]

    def status(self) -> dict[str, Any]:
        self._refresh_reasoner_status()
        with self._lock:
            active = [row["id"] for row in self._sessions.values() if row["status"] in ACTIVE_STATES]
            waiting = [row["id"] for row in self._sessions.values() if row["status"] in {"awaiting_human", "awaiting_approval"}]
            return {
                "tools": [self.toolbox.get(tool_id).catalogue_entry() for tool_id in self.toolbox.ids()],
                "tool_labels": {tool_id: {"done": tool.label, "ask": tool.ask_label} for tool_id in self.toolbox.ids()
                                if (tool := self.toolbox.get(tool_id)).label or tool.ask_label},
                "playbooks": [playbook.as_card() for playbook in self.playbooks.all()],
                "playbook_problems": list(self.playbooks.problems),
                "workflows": [{"id": w.workflow_id, "title": w.title, "max_steps": w.max_steps} for w in self.workflows.values()],
                "examples": [example for w in self.workflows.values() for example in w.examples][:4],
                "reasoners": self._live_routes(),
                "sessions": len(self._sessions),
                "active_sessions": active,
                "waiting_for_operator": waiting,
                "damaged_sessions": sorted(self._damaged),
                "motion": "tracking" if active else ("awaiting-approval" if waiting else "dormant"),
                "parent": self.parent_link,
                "approvals": self.approval_rules(),
                "service": self.service_summary() if self.service_summary else None,
            }

    def approval_rules(self) -> dict[str, Any]:
        """Who may say yes, and how much a name on a yes is worth."""
        return {"separate_approver": self.separate_approver, "identity": "names_only", "words": acting.NAMES_ONLY}

    def refresh_routes(self) -> None:
        """Check every route again on the next status read, as after a key is added or removed."""
        with self._lock:
            self._status_cache = {**self._status_cache, "checked_at": 0}

    def _live_routes(self) -> dict[str, Any]:
        """Other routes are slow to check, so they're cached. The bridge is cheap and changes the moment a program attaches.
        A plan known to be used up says so here, before anyone gives it a task."""
        rows = []
        for row in self._status_cache["routes"]:
            reasoner = self.reasoners.get(row["id"])
            if reasoner is not None and row["id"] == "bridge":
                row = {**row, **reasoner.status()}
            closed = self.used_up_plans.closed(reasoner) if reasoner is not None else None
            rows.append({**row, "available": False, "reason": closed["message"], "until": closed["until"]} if closed else row)
        return {**self._status_cache, "routes": rows}

    def _refresh_reasoner_status(self) -> None:
        with self._lock:
            checked = self._status_cache["checked_at"]
            if self._status_refreshing or (checked and time.time() - checked < 120):
                return
            self._status_refreshing = True

        def refresh() -> None:
            rows = []
            for reasoner in list(self.reasoners.values()):
                # Each route says which rung of the ladder it is, so a status page can show it.
                kind = {"kind": routes.route_info(reasoner).kind, "provider": routes.route_info(reasoner).provider}
                try:
                    rows.append({**reasoner.status(), **kind})
                except Exception as exc:  # A broken route must not stop the status page.
                    rows.append({**kind, "id": reasoner.reasoner_id, "label": reasoner.label, "available": False, "reason": type(exc).__name__})
            with self._lock:
                self._status_cache = {"checked_at": time.time(), "routes": rows}
                self._status_refreshing = False

        threading.Thread(target=refresh, daemon=True).start()

    # --- the loop ------------------------------------------------------------

    @staticmethod
    def _clean_message(message: str) -> str:
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS:
            raise ValueError(f"A message of 1 to {MAX_MESSAGE_CHARS} characters is required")
        return message.strip()

    @staticmethod
    def _motion(session: dict[str, Any]) -> str:
        if session["status"] == "finished" and session.get("mood") in MOODS:
            return session["mood"].replace("_", "-")
        if session["status"] in {"queued", "reasoning", "running_tool"} and session.get("mood") == "approved":
            return "approved"
        return MOTION_BY_STATE.get(session["status"], "dormant")

    def _start(self, session_id: str, approved: dict[str, Any] | None = None) -> None:
        existing = self._threads.get(session_id)
        if existing is not None and existing is not threading.current_thread():
            existing.join(5)  # it has already saved that it's waiting or done, and is only closing down
        with self._lock:
            existing = self._threads.get(session_id)
            if existing is not None and existing.is_alive() and existing is not threading.current_thread():
                raise Conflict("This session is already running")
            self._cancels.setdefault(session_id, Event())
            thread = threading.Thread(target=self._drive_guarded, args=(session_id, approved), daemon=True, name=f"chaser-{session_id}")
            self._threads[session_id] = thread
            thread.start()

    def _drive_guarded(self, session_id: str, approved: dict[str, Any] | None = None) -> None:
        session = self._get(session_id)
        try:
            if approved is not None:
                if not self._cancels[session_id].is_set() and self._act_on_yes(session, approved):
                    with self._lock:
                        if not (self._cancels[session_id].is_set() and session["pending"]):
                            return
                        session["pending"] = None  # Stop was pressed while it was being asked again.
                if self._cancels[session_id].is_set():
                    self._finish(session, "cancelled")
                    return
            self._drive(session)
        except Exception as exc:  # Keep the failure visible rather than dying silently.
            (self._folder(session_id) / "loop-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self._finish(session, "failed", error=f"The agent loop stopped: {type(exc).__name__}. Details are in loop-error.txt.", code="loop_error")

    def _job(self, session: dict[str, Any]) -> routes.Job:
        # A session saved before the guard existed is the owner's own headless work, the strictest default for a plan.
        return routes.Job(**(session.get("job") or {"machine": self.host_machine}))

    def _choose_route(self, session: dict[str, Any]) -> routes.Choice:
        """The route the guard allows for this job, in ladder order. Refused or not ready: the turn stops and says why."""
        requested = session["reasoner_id"]
        try:
            return routes.choose(self.reasoners, self._job(session), requested=requested,
                                 preferred=self.default_reasoner if requested == "auto" else None, may_pay=self.paid_fallback)
        except routes.NoRoute as exc:
            unavailable = ReasonerUnavailable(exc.code, exc.message)
            unavailable.passed_over = exc.passed_over  # type: ignore[attr-defined]
            raise unavailable from None

    @staticmethod
    def _hold_to_free(choice: routes.Choice) -> None:
        """Asked right before every model call of a job that may not pay: a route can turn into a paid one between two tries."""
        if choice.job.may_pay:
            return
        decision = routes.check(choice.job, routes.route_info(choice.reasoner))
        if not decision.allowed:
            raise ReasonerUnavailable(decision.reason, decision.explanation)

    def _resolve_reasoner(self, session: dict[str, Any]) -> Reasoner:
        return self._choose_route(session).reasoner

    def _fall_forward(self, choice: routes.Choice, exc: ReasonerUnavailable) -> routes.Choice | None:
        """A route that ran out of allowance hands the job to the next tier the guard allows, ending at Cloud. Never backwards,
        and never to one that costs money unless the owner allows that."""
        if exc.code not in routes.LIMIT_CODES:
            return None
        barred = {choice.route.reasoner_id}
        if not self.paid_fallback:
            barred |= {r.reasoner_id for r in self.reasoners.values() if routes.route_info(r).kind in routes.PAID}
        try:
            following = routes.choose(self.reasoners, choice.job, after_tier=choice.route.tier, exclude=frozenset(barred))
        except routes.NoRoute:
            return None
        following.fallback_from = {"reasoner": choice.route.reasoner_id, "kind": choice.route.kind, "code": exc.code, "message": exc.message}
        return following

    def _recheck_route(self, session: dict[str, Any], choice: routes.Choice) -> routes.Choice | None:
        """None while the route is still what the guard allowed. If it now says it's something else, the guard decides again:
        still allowed, the receipt notes the change; refused, the job moves to a route the guard allows, or stops."""
        live = routes.route_info(choice.reasoner)
        if (live.kind, live.provider) == (choice.route.kind, choice.route.provider):
            return None
        decision = routes.check(choice.job, live)
        if decision.allowed:
            changed = routes.Choice(choice.reasoner, live, decision, choice.job)
        else:
            try:
                changed = routes.choose(self.reasoners, choice.job, exclude=frozenset({live.reasoner_id}), may_pay=self.paid_fallback)
            except routes.NoRoute as exc:
                with self._lock:
                    self._logs[session["id"]].append("route_refused", code=decision.reason, message=decision.explanation,
                                                     job=choice.job.as_record(), passed_over=exc.passed_over)
                raise ReasonerUnavailable(decision.reason, decision.explanation) from None
            changed.passed_over.insert(0, {"reasoner": live.reasoner_id, "kind": live.kind, "reason": decision.reason})
        changed.fallback_from = {"reasoner": live.reasoner_id, "kind": live.kind, "code": "route_changed",
                                 "message": f"{live.label} changed to {live.kind} ({live.provider}) during the session."}
        with self._lock:
            session["reasoner_used"] = changed.reasoner.reasoner_id
            session["route"] = changed.as_record()
            self._logs[session["id"]].append("route_changed", **changed.as_record())
            self._save(session)
        return changed

    def _finish(self, session: dict[str, Any], status: str, *, answer: str | None = None, error: str | None = None,
                code: str | None = None, until: str | None = None) -> None:
        """End the turn. `code` is why it stopped early, in one word a program can act on; `until` is when a used-up plan comes back."""
        with self._lock:
            session.update(status=status, final_answer=answer, error=error, stopped={"code": code, "until": until} if code else None)
            self._logs[session["id"]].append("turn_finished", status=status, answer=answer, error=error, steps=session["steps_used"],
                                             objective=session.get("objective"), route=session.get("route"), cost=session.get("cost"),
                                             **(session["stopped"] or {}))
            self._save(session)
        self._tell(session["id"], status)

    def _known_used_up(self, session: dict[str, Any], choice: routes.Choice) -> ReasonerUnavailable | None:
        """The plan said it was used up a moment ago, so say so now rather than asking it again. Unattended jobs believe that for longer than a person."""
        person = session["turn"] > 1 or choice.job.interactive
        closed = self.used_up_plans.closed(choice.reasoner, RECHECK_FOR_A_PERSON_SECONDS if person else RECHECK_SECONDS)
        return ReasonerUnavailable("plan_limit", closed["message"], until=closed["until"]) if closed else None

    def _ask(self, session: dict[str, Any], choice: routes.Choice, step: int, system: str, transcript: str, cancel: Event, seconds_left: float,
             images: list[Path] | None = None) -> ReasonerReply:
        """One reply from the route, asking again after a fault that often passes. A failed try doesn't use up a step, but it counts
        towards the day's cap on model calls, and a reached cap ends the tries."""
        reasoner = choice.reasoner
        extra = {"images": images} if images and getattr(reasoner, "sees_images", False) else {}
        began = time.monotonic()
        for attempt in itertools.count(1):
            self._hold_to_free(choice)
            self.spend.add(calls=1)
            try:
                reply = reasoner.complete(system, transcript, timeout=REASONER_TIMEOUT_SECONDS, cancel=cancel, **extra)
                self.used_up_plans.open(reasoner)
                return reply
            except ReasonerUnavailable as exc:
                stopped = exc
            except OSError as exc:  # Its program couldn't be started, or its files couldn't be read.
                stopped = ReasonerUnavailable("route_error", f"its program could not be used ({type(exc).__name__})")
            if stopped.code == "plan_limit":
                self.used_up_plans.close(reasoner, stopped.message, stopped.until)
            spent = time.monotonic() - began
            wait = self._retry_wait(choice, stopped, attempt, spent)
            if wait is None or spent + wait >= seconds_left or spend_stop(self.limits, self.spend, float(session.get("credits_used") or 0)):
                stopped.attempts = attempt  # type: ignore[attr-defined]
                raise stopped
            self._logs[session["id"]].append("route_failed", step=step, route=reasoner.reasoner_id, code=stopped.code, attempt=attempt, retry_in=wait)
            if cancel.wait(wait):
                raise ReasonerUnavailable("cancelled", "the operator cancelled this turn")
        raise AssertionError("unreachable")

    def _retry_wait(self, choice: routes.Choice, stopped: ReasonerUnavailable, attempt: int, spent: float) -> float | None:
        """Seconds before the same route is asked again. None: it isn't worth asking, or another route can take the job now."""
        if stopped.code not in RETRY_CODES or choice.route.kind not in RETRY_KINDS or attempt > len(self.retry_waits):
            return None
        if attempt > 1 and (stopped.code == "timeout" or spent > THIRD_TRY_WITHIN_SECONDS):
            return None
        if self._fall_forward(choice, stopped) is not None:
            return None
        return self.retry_waits[attempt - 1]

    def _move_on(self, session: dict[str, Any], choice: routes.Choice, exc: ReasonerUnavailable, *, step: int, charged: int) -> routes.Choice | None:
        """After a route stopped: the next one the guard allows, or None once the turn has ended with its reason on the receipt."""
        if exc.code == "cancelled":
            self._finish(session, "cancelled")
            return None
        following = self._fall_forward(choice, exc)
        if following is None:
            tries = getattr(exc, "attempts", 1)
            unpaid = " Nothing that costs money took over, because this job may not spend any." if exc.code in routes.LIMIT_CODES and not choice.job.may_pay else ""
            self._finish(session, "failed", code=exc.code, until=exc.until,
                         error=f"{choice.reasoner.label} did not answer{f' after {tries} tries' if tries > 1 else ''}: {exc.message}{unpaid}")
            return None
        # Not silent: the hand-over and its reason go on the receipt, and the step isn't charged to the budget.
        with self._lock:
            session["steps_used"] -= charged
            session["reasoner_used"] = following.reasoner.reasoner_id
            session["route"] = following.as_record()
            self._logs[session["id"]].append("route_fallback", step=step, **following.as_record())
            self._save(session)
        return following

    def _picked_by_a_word(self, session: dict[str, Any], workflow: WorkflowSpec) -> str:
        """Nobody named the workflow, so words in the message picked one whose work isn't the person's own. If the job is then refused, say so."""
        if not session.get("picked_by") or workflow.work_for in (None, "owner"):
            return ""
        return (f' It was taken for "{workflow.title}" because the message says "{session["picked_by"]}".'
                f" If that is wrong, ask again and name the workflow: --workflow {self.default_workflow}.")

    def _drive(self, session: dict[str, Any]) -> None:
        session_id = session["id"]
        workflow = self._workflow(session)
        cancel = self._cancels[session_id]
        try:
            choice = self._choose_route(session)
        except ReasonerUnavailable as exc:
            said = exc.message + self._picked_by_a_word(session, workflow)
            self._logs[session_id].append("route_refused", code=exc.code, message=said, job=session.get("job"),
                                          passed_over=getattr(exc, "passed_over", []))
            self._finish(session, "failed", error=said, code=exc.code)
            return
        with self._lock:
            session["reasoner_used"] = choice.reasoner.reasoner_id
            session["route"] = choice.as_record()
            self._logs[session_id].append("route_chosen", **choice.as_record())
        grants = frozenset(session["grants"])
        memories = self._recall(session)
        system = build_system_prompt(
            catalogue=self.toolbox.catalogue(grants), workflow_title=workflow.title,
            instructions=workflow.instructions + (WORDS_ONLY if session.get("words_only") else ""),
            memories=memories,
        )
        self._find_out(session)
        started = time.monotonic()
        base_seconds = session["active_seconds"]
        while True:
            if cancel.is_set():
                self._finish(session, "cancelled")
                return
            session["active_seconds"] = round(base_seconds + time.monotonic() - started, 3)
            if session["steps_used"] >= workflow.max_steps or session["active_seconds"] >= workflow.max_seconds:
                self._finish(session, "budget_stopped", error="This turn used its step or time budget. Send a message to continue it.", code="budget")
                return
            capped = spend_stop(self.limits, self.spend, float(session.get("credits_used") or 0))
            if capped:
                self._logs[session_id].append("spend_cap_reached", reason=capped, today=self.spend.today())
                self._finish(session, "budget_stopped", error=capped, code="spend_cap")
                return
            if session.get("loop_stopped"):
                self._finish(session, "budget_stopped", error=session.pop("loop_stopped"), code="loop")
                return
            # A route whose provider can change while it runs (an owner's model picker) is checked again before every step.
            try:
                choice = self._recheck_route(session, choice) or choice
            except ReasonerUnavailable as exc:
                self._finish(session, "failed", error=exc.message, code=exc.code)
                return
            used_up = self._known_used_up(session, choice)
            if used_up is not None:
                choice = self._move_on(session, choice, used_up, step=session["steps_total"], charged=0)
                if choice is None:
                    return
                continue
            reasoner = choice.reasoner
            self._active_routes[session_id] = choice
            limit = getattr(reasoner, "max_context_chars", MAX_CONTEXT_CHARS) - len(system)
            transcript, elided = render_transcript(
                session["transcript"], goal=session["goal"], steps_left=workflow.max_steps - session["steps_used"], max_chars=limit,
            )
            with self._lock:
                session.update(status="reasoning", elided_observations=elided)
                session["steps_used"] += 1
                session["steps_total"] += 1
                step = session["steps_total"]
                self._save(session)
            reasoner_folder = self._folder(session_id) / "reasoner"
            _write_text(reasoner_folder / f"{step:04d}.prompt.txt", system + "\n\n=====\n\n" + transcript)
            self._logs[session_id].append(
                "reasoner_request", step=step, route=reasoner.reasoner_id,
                prompt_sha256=hashlib.sha256((system + transcript).encode("utf-8")).hexdigest(), prompt_chars=len(system) + len(transcript), elided_observations=elided,
            )
            images = self._session_images(session)
            try:
                reply = self._ask(session, choice, step, system, transcript, cancel, workflow.max_seconds - session["active_seconds"], images)
            except ReasonerUnavailable as exc:
                choice = self._move_on(session, choice, exc, step=step, charged=1)
                if choice is None:
                    return
                continue
            if reply.credits:
                self.spend.add(credits=reply.credits)
                session["credits_used"] = float(session.get("credits_used") or 0) + float(reply.credits)
            _write_text(reasoner_folder / f"{step:04d}.reply.txt", reply.text)
            # Counted before the reply is parsed: one refused for its format still used the route's allowance.
            # A reserve may have answered, so the receipt and the cost follow the route that really did.
            answered = routes.route_info(reply.answered_by) if getattr(reply, "answered_by", None) is not None else choice.route
            cost = routes.reply_cost(answered, reply)
            with self._lock:
                session["cost"] = routes.add_cost(session.get("cost"), cost)
            reply_sha = hashlib.sha256(reply.text.encode("utf-8")).hexdigest()
            try:
                parsed = parse_reply(reply.text)
            except ReplyRejected as exc:
                self._reject_reply(session, step, reply.text, reply_sha, exc)
                if session["refused_in_a_row"] >= MAX_INVALID_REPLIES:
                    self._finish(session, "failed", error="The reasoner kept replying outside the protocol.", code="protocol")
                    return
                continue
            self._logs[session_id].append(
                "reasoner_reply", step=step, route=reply.route, model=reply.model, seconds=reply.seconds, credits=reply.credits, usage=reply.usage,
                **({"fallbacks": list(reply.fallbacks)} if getattr(reply, "fallbacks", None) else {}),
                route_kind=answered.kind, provider=answered.provider, guard_reason=routes.check(choice.job, answered).reason, cost=cost,
                reply_sha256=reply_sha, thought=parsed.thought, actions=[type(a).__name__ for a in parsed.actions],
            )
            with self._lock:
                session["refused_in_a_row"] = 0  # A long task that slips now and then isn't one that can't follow the format.
                session["transcript"].append({"role": "assistant", "text": reply.text})
                if parsed.set_aside_final:
                    session["transcript"].append({"role": "note", "text": (
                        "Your final answer was set aside because it shared a step with tool calls and was written before "
                        "their results. The tools ran; give the final answer in its own step once you have read them.")})
                    self._logs[session_id].append("final_set_aside", step=step, reply_sha256=reply_sha)
            if self._apply_actions(session, parsed.actions, grants, step):
                return
            with self._lock:
                self._save(session)

    def _given(self, session: dict[str, Any]) -> list[str] | None:
        """The person's own words this task was handed from memory, to notice if a call would send them out."""
        if self.memory is None or not session.get("memories"):
            return []
        try:
            return [str(row["text"]) for row in self.memory.relevant(session["goal"])]
        except Exception:  # noqa: BLE001 - what was handed over can't be read back, so the call asks
            return None

    def _recall(self, session: dict[str, Any]) -> list[dict[str, Any]]:
        """The kept memories that bear on this turn. The receipt says which and why, by id, so deleting one deletes its words."""
        if self.memory is None or session.get("private"):
            return []
        try:
            rows = self.memory.relevant(session["goal"])
        except Exception:  # noqa: BLE001 - a fault in memory must not stop the work
            return []
        used = [{"id": row["id"], "why": row["why"]} for row in rows]
        if used != (session.get("memories") or []):
            with self._lock:
                session["memories"] = used
                self._logs[session["id"]].append("memories_used", memories=used, turn=session["turn"])
                self._save(session)
            self.memory.mark_used(session["id"], used)
        return rows

    def _reject_reply(self, session: dict[str, Any], step: int, text: str, sha: str, exc: ReplyRejected) -> None:
        with self._lock:
            session["invalid_replies"] += 1
            session["refused_in_a_row"] = session.get("refused_in_a_row", 0) + 1
            session["transcript"].append({"role": "assistant", "text": text[:4000]})
            session["transcript"].append({
                "role": "note",
                "text": f"Your last reply was refused ({exc.reason_code}): {exc.message}. Nothing ran. Reply with one JSON object following the protocol.",
            })
            self._logs[session["id"]].append("reply_rejected", step=step, reason=exc.reason_code, reply_sha256=sha)
            self._save(session)

    def _apply_actions(self, session: dict[str, Any], actions: tuple[Any, ...], grants: frozenset[str], step: int) -> bool:
        """Returns True when the thread should stop: finished or waiting for a person."""
        session_id = session["id"]
        for index, action in enumerate(actions):
            if isinstance(action, (Finish, AskHuman)):
                action = self._objective_allows_stop(session, action)
                if action is None:
                    return False
            if isinstance(action, Finish):
                self._finish(session, "finished", answer=action.answer)
                return True
            if isinstance(action, AskHuman):
                question_id = f"q-{secrets.token_hex(6)}"
                with self._lock:
                    session.update(status="awaiting_human", pending={
                        "kind": "question", "id": question_id, "question": action.question,
                        "question_kind": action.kind, "options": list(action.options), "at": utc_now(),
                    })
                    self._logs[session_id].append("question_asked", question_id=question_id, question=action.question, kind=action.kind, options=list(action.options), objective=session.get("objective"))
                    self._save(session)
                self._tell(session_id, "awaiting_human")
                return True
            assert isinstance(action, ToolAction)
            call_id = f"c{step:04d}-{index + 1}"
            try:
                tool = self._authorize(action.tool, action.args, grants, session["tool_counts"])
            except ToolDenied as denial:
                self._refuse(session, action.tool, call_id, denial)
                continue
            limit = self.limits.repeat_limit
            if limit:
                seen = session.setdefault("repeat_counts", {})
                same = f"{tool.tool_id}:{args_digest(tool.tool_id, action.args)}"
                seen[same] = seen.get(same, 0) + 1
                if seen[same] > limit:
                    with self._lock:
                        session["denied_calls"] += 1
                        session["loop_denials"] = int(session.get("loop_denials") or 0) + 1
                    self._logs[session_id].append("tool_denied", call_id=call_id, tool=action.tool, reason="loop_guard",
                                                  message=f"The same call ran {limit} times this turn")
                    self._observe(session, action.tool, call_id, "denied",
                                  f"Refused (loop_guard): this exact call already ran {limit} times this turn. Try something different or finish.", record=False)
                    if session["loop_denials"] >= 2:
                        session["loop_stopped"] = (f"Stopped a loop: {tool.tool_id} kept being called with the same arguments. "
                                                   "Send a message to continue in a different direction.")
                        return False
                    continue
            mode = session.get("permission_mode", "ask")
            if mode == "plan" and tool.side_effect_class != "read_only":
                with self._lock:
                    session["denied_calls"] += 1
                self._logs[session_id].append("tool_denied", call_id=call_id, tool=action.tool, reason="plan_mode",
                                              message="Plan mode: only read-only tools run")
                self._observe(session, action.tool, call_id, "denied",
                              "Refused (plan_mode): this session may only read and plan. Describe what you would do instead.", record=False)
                continue
            need: Need | None = None
            if tool.need is not None:
                try:
                    need = tool.need(action.args, session_id)
                except ToolDenied as denial:
                    self._refuse(session, action.tool, call_id, denial)
                    continue
            carries = outflow.reason(tool.tool_id, action.args, session["transcript"], self._given(session))
            if carries and not (need is not None and need.person):
                # No saved rule covers this: it always goes to the person, and "always" isn't offered.
                need = Need(True, (need.words if need else "") or tool.ask_label or f"Use {tool.tool_id}", carries, need.site if need else "")
            with self._lock:
                session["tool_counts"][tool.tool_id] = session["tool_counts"].get(tool.tool_id, 0) + 1
            granted = self._standing_grant(session, tool.tool_id)
            auto = not carries and not self.separate_approver and (mode == "bypass" or tool.tool_id in session.get("always_allow", []) or granted)
            # An external_effect call always waits for a person: bypass, "always allow" and standing grants don't cover it.
            # Nor does anything automatic repeat a call that may already have been done.
            waits = need.person if need is not None else tool.requires_approval and not (auto and tool.side_effect_class != "external_effect")
            try:
                if not waits and tool.side_effect_class != "read_only" and (tool.requires_approval or need is not None):
                    waits = self._could_repeat(session, tool, action.args, call_id)
                target = self._target(session, tool, action.args, call_id) if waits else None
            except ToolDenied as denial:
                self._refuse(session, action.tool, call_id, denial)
                continue
            if waits:
                dropped = [a.tool for a in actions[index + 1 :] if isinstance(a, ToolAction)]
                self._ask_person(session, tool, action.args, call_id, target, need,
                                 note=f"These calls in the same reply did not run while approval is pending: {dropped}." if dropped else "")
                return True
            if need is None and tool.requires_approval:
                digest = args_digest(tool.tool_id, action.args)
                approval_id = f"ap-{secrets.token_hex(6)}"
                policy = granted or ("bypass mode" if mode == "bypass" else "always allowed this session")
                self._logs[session_id].append("approval_requested", approval_id=approval_id, tool=tool.tool_id, args=action.args, digest=digest, call_id=call_id)
                self._logs[session_id].append("approval_decided", approval_id=approval_id, digest=digest, decision="approve",
                                              decided_by=f"automatic ({policy})", automatic=True, asked_by=self._askers(session))
            self._execute(session, tool, action.args, call_id, need)
        return False

    def _could_repeat(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], call_id: str) -> bool:
        """Whether running this unasked could do again something nobody is sure about."""
        earlier, same = self._may_have_happened(session, tool, args, None)
        if earlier is None and not any(row["state"] == "unsure" and row["tool"] == tool.tool_id
                                       for other in list(self._sessions.values()) for row in other.get("unsure_calls") or ()):
            return False
        if tool.resolve is not None and not same:  # Other words can lead to the same place.
            earlier, same = self._may_have_happened(session, tool, args, self._target(session, tool, args, call_id))
        # A tool with rules of its own, such as pressing something on a page, does many different things. Only the very same one asks.
        return same or (earlier is not None and tool.need is None)

    @staticmethod
    def _standing_grant(session: dict[str, Any], tool_id: str) -> str | None:
        """The receipt's wording when a schedule's standing grant covers this tool, else None.

        It covers only the scheduled turn in ask mode: once the person replies and carries the session on, they're
        there to answer, so approvals ask again.
        """
        grant = session.get("standing_grant") or {}
        if not grant or session.get("turn") != 1 or session.get("permission_mode") != "ask" or tool_id not in (grant.get("tools") or []):
            return None
        return f"standing grant, set by {grant.get('set_by')} on {grant.get('set_at')}"

    def _verifier_completion(self, session: dict[str, Any]) -> Any:
        """A one-shot model call on the session's own reasoner, for a workflow's claim verifier."""
        choice = self._active_routes.get(session["id"])
        cancel = self._cancels.get(session["id"]) or Event()

        def complete(system: str, prompt: str) -> str:
            if choice is None:
                raise RuntimeError("no reasoner for this session")
            # A model call like any other: the caps apply first, the guard still holds, and what it used is counted.
            capped = spend_stop(self.limits, self.spend, float(session.get("credits_used") or 0))
            if capped:
                raise RuntimeError(capped)
            self._hold_to_free(choice)
            self.spend.add(calls=1)
            reply = choice.reasoner.complete(system, prompt, timeout=150, cancel=cancel)
            answered = routes.route_info(reply.answered_by) if getattr(reply, "answered_by", None) is not None else choice.route
            with self._lock:
                if reply.credits:
                    self.spend.add(credits=reply.credits)
                    session["credits_used"] = float(session.get("credits_used") or 0) + float(reply.credits)
                session["cost"] = routes.add_cost(session.get("cost"), routes.reply_cost(answered, reply))
            return reply.text
        return complete

    def _turn_calls(self, session_id: str, *, whole_task: bool = False) -> list[dict[str, Any]]:
        """Tool calls since the person's last message, or in the whole task, with their arguments and how they ended."""
        rows = self._logs[session_id].after(0, 100_000)
        start = 0 if whole_task else max((i for i, row in enumerate(rows) if row["type"] in ("session_created", "message", "question_answered")), default=0)
        calls: dict[str, dict[str, Any]] = {}
        for row in rows[start:]:
            data = row.get("data") or {}
            if row["type"] == "tool_started":
                calls[data.get("call_id")] = {"call_id": data.get("call_id"), "tool": data.get("tool"), "side_effect": data.get("side_effect"),
                                              "args": data.get("args") or {}, "status": None, "target": data.get("target"), "words": data.get("words"),
                                              "asked_as": data.get("asked_as"), "check": data.get("check")}
            elif row["type"] == "tool_finished" and data.get("call_id") in calls:
                calls[data["call_id"]]["status"] = data.get("status")
        return list(calls.values())

    def _objective_allows_stop(self, session: dict[str, Any], action: Any) -> Any:
        """Score the turn before it ends. Too low, with retries and steps left: keep working (None).

        When it does stop, it ends on the best-scoring answer of the turn rather than simply the last,
        as Self-Refine selects its best round (Madaan et al. 2023), so a retry can't make it worse."""
        workflow, playbook = self._workflow(session), self._playbook(session)
        # A playbook's checks are about a finished answer. A question to the person is scored only where the workflow scores turns.
        if not workflow.objective_check and (playbook is None or not isinstance(action, Finish)):
            return action
        transcript = session["transcript"]
        start = max((i for i, row in enumerate(transcript) if row.get("role") in ("user", "human_answer")), default=0)
        ending = "final" if isinstance(action, Finish) else "ask"
        verdict = objective.assess(session["goal"], transcript[start + 1:], ending=ending,
                                   answer=action.answer if ending == "final" else action.question,
                                   calls=self._turn_calls(session["id"]), requires=workflow.objective_requires) if workflow.objective_check else None
        if playbook is not None and ending == "final":
            # What was read earlier in the task still counts, so "make it shorter" doesn't mean reading everything again.
            evidence = playbooks.Evidence.from_task(self._turn_calls(session["id"], whole_task=True), transcript)
            verdict = playbooks.judge(playbook, evidence, action.answer, verdict)
        assert verdict is not None
        if ending == "final" and verdict.met and workflow.objective_verifier is not None:
            findings, error = objective.verify_claims(workflow.objective_verifier, session["goal"], action.answer,
                                                      transcript[start + 1:], self._verifier_completion(session))
            verdict = objective.with_contradictions(verdict, findings, error)
        retries = int(session.get("objective_retries") or 0)
        room = session["steps_used"] < workflow.max_steps - 1
        retry = not verdict.met and retries < objective.MAX_RETRIES and room
        record = verdict.as_record()
        best = session.get("objective_best")
        chosen = action
        with self._lock:
            if ending == "final" and (best is None or verdict.score > best["score"]):
                session["objective_best"] = best = {"score": verdict.score, "answer": action.answer, "record": record}
            if not retry and best is not None and best["score"] > verdict.score:
                chosen, record = Finish(best["answer"]), {**best["record"], "chosen_from_earlier_attempt": True}
            extra = {"chosen_from_earlier_attempt": True} if chosen is not action else {}
            self._logs[session["id"]].append("objective_checked", ending=ending, decision="retry" if retry else "stop",
                                             **verdict.as_record(), **extra)
            if retry:
                session["objective_retries"] = retries + 1
                transcript.append({"role": "note", "text": objective.retry_note(verdict, retries + 1)})
            else:
                session["objective"] = record
            self._save(session)
        return None if retry else chosen

    def _context(self, session: dict[str, Any], call_id: str, target: dict[str, Any] | None = None) -> ToolContext:
        def set_mood(mood: str) -> None:
            if mood in MOODS:
                session["mood"] = mood

        def set_plan(plan: list[dict[str, str]]) -> None:
            session["plan"] = plan

        folder = self._folder(session["id"])
        return ToolContext(
            session_id=session["id"], turn_id=str(session["turn"]), call_id=call_id,
            workspace=folder / "workspace", outputs=folder / "outputs",
            answers=list(session["answers"]), cancel=self._cancels.get(session["id"]) or Event(),
            set_mood=set_mood, set_plan=set_plan, read_only_folders=self.read_only_workspace_folders,
            sources=tuple({"call_id": row["call_id"], "tool": row["tool"], "sha256": row["sha256"], "signals": list(row["signals"])}
                          for row in session["transcript"] if row["role"] == "observation" and row["status"] == "ok"),
            target=target,
        )

    def _execute(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], call_id: str, need: Need | None = None, *,
                 target: dict[str, Any] | None = None, approved: bool = False) -> None:
        """Write down what is about to happen, do it, and write down how it ended. An ending nobody can be sure of is its own answer, never a failure."""
        session_id = session["id"]
        only_reads, outside = tool.side_effect_class == "read_only", tool.side_effect_class == "external_effect"
        with self._lock:
            session["status"] = "running_tool"
            session["acting"] = {"call_id": call_id, "args": args}  # As they are: the receipt leaves out anything that looks like a secret.
            if approved:  # A person said yes knowing it might happen twice, so that earlier one is dealt with.
                keys = {acting.action_key(tool.tool_id, args, target), acting.action_key(tool.tool_id, args, None)}
                for other in list(self._sessions.values()):
                    again = [row for row in other.get("unsure_calls") or () if row["state"] == "unsure" and keys & set(row["keys"])]
                    for row in again:
                        row["state"] = "asked_again"
                    if again and other is not session:
                        _atomic_json(self._folder(other["id"]) / "session.json", other)
            self._save(session)
        self._logs[session_id].append("tool_started", call_id=call_id, tool=tool.tool_id, side_effect=tool.side_effect_class, args=args,
                                      **({"target": target} if target else {}), **({} if tool.side_effect_class == "read_only" else self._said_as(tool)),
                                      **({"words": need.words, "site": need.site, "covered_by": need.reason} if need is not None else {}))
        if approved or outside:
            self._logs[session_id].settle()
        context = self._context(session, call_id, target)
        started, more = time.monotonic(), {}
        try:
            value = tool.handler(args, context)
            status = "ok"
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        except ToolDenied as denial:
            status, text = "denied", f"Refused ({denial.reason_code}): {denial.message}"
            with self._lock:
                session["denied_calls"] += 1
        except ToolFailure as failure:
            status = "unknown" if isinstance(failure, OutcomeUnknown) or acting.broke_off(failure) else "error"
            text = f"Tool failed: {failure}"
        except Exception as exc:  # A tool's internals stay out of the model's context.
            status = "unknown" if outside or acting.broke_off(exc) else "error"
            text = f"Tool failed unexpectedly: {type(exc).__name__}"
        if status == "unknown" and only_reads:
            status = "error"
        if status == "unknown":
            found = self._ask_whether_it_arrived(tool, args, context)
            if found is None:
                with self._lock:
                    row = self._note_unsure(session, {"call_id": call_id, "tool": tool.tool_id, "args": args, "target": target,
                                                      "words": need.words if need else ""}, NO_ANSWER)
                more = {"check": row["check"]}
                text = (f"{acting.UNSURE}. {text}. It may already have been done. Don't do it again. "
                        f"Tell the operator you can't be sure, and what to check: {row['check']} "
                        "Don't suggest trying or sending it again, by you or by them, until they've looked and it isn't there.")
            else:
                more = {"checked": True}
                status = "ok" if found else "error"
                text = (f"No answer came back, so Chaser checked with the service: {'it arrived. Do not do it again' if found else 'it did not arrive'}. "
                        f"First it said: {text}")
        if status in ("error", "unknown"):
            with self._lock:
                session["tool_failures"] += 1
        session.pop("acting", None)
        self._observe(session, tool.tool_id, call_id, status, text, seconds=round(time.monotonic() - started, 3), **more)

    def _observe(self, session: dict[str, Any], tool_id: str, call_id: str, status: str, text: str, *, seconds: float = 0.0, record: bool = True,
                 **more: Any) -> None:
        session_id = session["id"]
        for key in self._own_keys():
            text = text.replace(key, REDACTED)
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        _write_text(self._folder(session_id) / "outputs" / f"{call_id}.txt", text)
        signals = detect_injection_signals(text)
        with self._lock:
            session["transcript"].append({
                "role": "observation", "tool": tool_id, "call_id": call_id, "status": status, "sha256": sha, "text": text, "signals": signals,
            })
        if record:
            self._logs[session_id].append(
                "tool_finished", call_id=call_id, tool=tool_id, status=status, output_sha256=sha,
                output_chars=len(text), seconds=seconds, injection_signals=signals,
                preview=text[:400] if status != "ok" else None, **more,
            )
