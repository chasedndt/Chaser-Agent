"""Sessions and the observe-act loop.

Each step asks the reasoner for one reply, runs what it permits, records what
happened and shows the result back. A step that needs a person ends the thread and
saves state: the question or approval survives a restart, and the answer resumes
the loop from the saved transcript. Nothing about a turn lives only in memory.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import traceback
from pathlib import Path
from threading import Event
from typing import Any

from chaser_agent.agent.context import MAX_CONTEXT_CHARS, build_system_prompt, render_transcript
from chaser_agent.agent import objective, routes
from chaser_agent.agent.events import EventLog, utc_now, with_io_retry
from chaser_agent.agent.guards import Limits, SpendLedger, spend_stop
from chaser_agent.agent.protocol import AskHuman, Finish, ReplyRejected, ToolAction, parse_reply
from chaser_agent.agent.reasoners import Reasoner, ReasonerUnavailable
from chaser_agent.agent.tooling import AgentTool, Need, Toolbox, ToolContext, ToolFailure, args_digest
from chaser_agent.agent.workflow import WorkflowSpec
from chaser_agent.tools.quarantine import detect_injection_signals
from chaser_agent.tools.registry import ToolDenied

SESSION_ID = re.compile(r"^as-[0-9]{14}-[0-9a-f]{10}$")
REASONER_TIMEOUT_SECONDS = 600
MAX_INVALID_REPLIES = 3
MAX_MESSAGE_CHARS = 20_000
ACTIVE_STATES = frozenset({"queued", "reasoning", "running_tool"})
RESUMABLE_STATES = frozenset({"finished", "failed", "cancelled", "budget_stopped", "interrupted"})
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


class AgentRuntime:
    def __init__(self, data_dir: Path, *, toolbox: Toolbox | None = None, reasoners: list[Reasoner] | None = None) -> None:
        self.root = data_dir / "agent" / "sessions"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.data_dir = data_dir
        self.toolbox = toolbox or Toolbox()
        self.reasoners: dict[str, Reasoner] = {r.reasoner_id: r for r in reasoners or []}
        self.workflows: dict[str, WorkflowSpec] = {}
        self.default_workflow = "general"
        self.parent_link: dict[str, str] | None = None
        # Workspace folders a pack's own tools keep records in. workspace_write can't touch them.
        self.read_only_workspace_folders: tuple[str, ...] = ()
        # Hard limits the service enforces (agent/guards.py); the service sets them from the person's settings.
        self.limits = Limits()
        self.spend = SpendLedger(data_dir / "agent" / "spend")
        self.scheduler: Any = None  # agent/schedules.py, set by the service
        self.memory: Any = None  # memory/book.py, set by the service: what the person chose to have remembered
        self.browser: Any = None  # browser/, set by the service
        # Told when a session starts waiting, hears back, finishes or is stopped: (session_id, status). Used to hand a web page back.
        self.watchers: list[Any] = []
        # The owner's preferred route, tried first when a session asks for "auto". A pack may set it; the guard still applies.
        self.default_reasoner: str | None = None
        # Where this service runs. A plan sign-in only answers on the person's own computer, never on a hosted machine.
        self.host_machine = os.environ.get("CHASER_AGENT_MACHINE", "own")
        if self.host_machine not in routes.MACHINES:
            raise ValueError("CHASER_AGENT_MACHINE must be own or hosted")
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._logs: dict[str, EventLog] = {}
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
            session = json.loads(_read_text(path))
            self._sessions[session["id"]] = session
            self._logs[session["id"]] = EventLog(folder / "events.jsonl")
            if session["status"] in ACTIVE_STATES:
                session["status"] = "interrupted"
                self._logs[session["id"]].append("interrupted", reason="the service restarted during this step")
                self._save(session)

    # --- session paths and state --------------------------------------------

    def _folder(self, session_id: str) -> Path:
        return self.root / session_id

    def _save(self, session: dict[str, Any]) -> None:
        session["updated_at"] = utc_now()
        _atomic_json(self._folder(session["id"]) / "session.json", session)

    def _get(self, session_id: str) -> dict[str, Any]:
        session = self._sessions.get(session_id)
        if session is None:
            raise NotFound(session_id)
        return session

    def _workflow(self, session: dict[str, Any]) -> WorkflowSpec:
        return self.workflows[session["workflow_id"]]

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
    ) -> dict[str, Any]:
        """Start a task. A private one uses no memory, suggests none, and doesn't know what's typed in About you."""
        message = self._clean_message(message)
        if private:
            withhold_tools = withhold_tools | {tool for tool in self.toolbox.ids() if tool.startswith("memory_")}
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"permission_mode must be one of {', '.join(PERMISSION_MODES)}")
        if schedule and permission_mode == "bypass":
            raise ValueError("A scheduled run never runs in bypass mode")
        if standing_grant and not schedule:
            raise ValueError("Only a schedule's run carries a standing grant")
        # A caller that attaches context can route on the person's own words only, so a phrase
        # inside an attached record doesn't pick the workflow.
        workflow = self.workflows.get(workflow_id or "") or self.route_workflow(route_text or message)
        if workflow_id and workflow.workflow_id != workflow_id:
            raise NotFound(f"workflow {workflow_id}")
        if reasoner_id != "auto" and reasoner_id not in self.reasoners:
            raise NotFound(f"reasoner {reasoner_id}")
        # Who the work is for. A workflow that does client or sold work can raise it; a caller can't lower it.
        job_record = routes.Job.from_request(job, machine=self.host_machine, workflow_work_for=workflow.work_for).as_record()
        stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
        session_id = f"as-{stamp}-{secrets.token_hex(5)}"
        folder = self._folder(session_id)
        for child in ("outputs", "reasoner", "workspace"):
            (folder / child).mkdir(parents=True, exist_ok=True, mode=0o700)
        grants = sorted((workflow.grants & frozenset(self.toolbox.ids())) - withhold_tools)
        session: dict[str, Any] = {
            "id": session_id,
            "title": (title or message)[:120],
            "workflow_id": workflow.workflow_id,
            "workflow_title": workflow.title,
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
            "transcript": [{"role": "user", "text": message}],
            "permission_mode": permission_mode,
            "private": private,
            "always_allow": [],
            "turn": 1,
            "steps_used": 0,
            "steps_total": 0,
            "active_seconds": 0.0,
            "tool_counts": {},
            "invalid_replies": 0,
            "denied_calls": 0,
            "tool_failures": 0,
            "elided_observations": 0,
            "pending": None,
            "answers": [],
            "plan": [],
            "final_answer": None,
            "error": None,
            "schedule": dict(schedule) if schedule else None,
            "delivery": {"platform": str(delivery.get("platform") or ""), "to": str(delivery.get("to") or "")} if delivery else None,
            "standing_grant": dict(standing_grant) if standing_grant else None,
        }
        with self._lock:
            self._sessions[session_id] = session
            self._logs[session_id] = EventLog(folder / "events.jsonl")
            self._logs[session_id].append(
                "session_created", workflow=workflow.workflow_id, reasoner=reasoner_id, grants=grants, goal=message,
                job=job_record, permission_mode=permission_mode, set_by=set_by[:120],
                **({"schedule": session["schedule"], "delivery": session["delivery"]} if schedule else {}),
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
            session["permission_mode"] = mode
            self._logs[session_id].append("permission_mode_changed", mode=mode, set_by=set_by[:120])
            self._save(session)
        return self.snapshot(session_id)

    def send_message(self, session_id: str, message: str, *, images: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        message = self._clean_message(message)
        with self._lock:
            session = self._get(session_id)
            if session["status"] not in RESUMABLE_STATES or session["pending"]:
                raise Conflict("This session is busy or waiting for an answer")
            session["transcript"].append({"role": "user", "text": message})
            if images:
                session["transcript"][-1]["images"] = self._store_images(session, images)
            session.update(goal=message, turn=session["turn"] + 1, steps_used=0, active_seconds=0.0, status="queued", final_answer=None, error=None, mood=None,
                           repeat_counts={}, loop_denials=0, objective=None, objective_retries=0, objective_best=None)
            self._logs[session_id].append("message", text=message, turn=session["turn"])
            self._save(session)
            self._cancels[session_id] = Event()
        self._tell(session_id, "answered")
        self._start(session_id)
        return self.snapshot(session_id)

    def answer(self, session_id: str, question_id: str, text: str) -> dict[str, Any]:
        text = self._clean_message(text)
        with self._lock:
            session = self._get(session_id)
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

    def decide(self, session_id: str, approval_id: str, digest: str, decision: str, decided_by: str = "local_operator",
               *, remember: bool = False) -> dict[str, Any]:
        if decision not in {"approve", "reject"}:
            raise Conflict("Decision must be approve or reject")
        with self._lock:
            session = self._get(session_id)
            pending = session["pending"]
            if not pending or pending["kind"] != "approval" or pending["id"] != approval_id:
                raise Conflict("That approval is no longer waiting")
            if not hmac.compare_digest(pending["digest"], digest):
                raise Conflict("The approval digest does not match the pending request")
            session.update(pending=None, status="queued")
            self._logs[session_id].append(
                "approval_decided", approval_id=approval_id, digest=digest, decision=decision, decided_by=decided_by,
            )
            tool = self.toolbox.get(pending["tool"])
            approved = decision == "approve" and tool is not None
            external = tool is not None and tool.side_effect_class == "external_effect"
            by_rule = external and tool.on_approved is not None and bool(pending.get("remember"))
            if remember and decision == "approve" and external and not by_rule:
                # Each call that reaches beyond this computer needs its own yes; "always allow" is refused and recorded.
                self._logs[session_id].append("tool_always_allow_refused", tool=pending["tool"], decided_by=decided_by,
                                              reason="external_effect tools need a yes on every call")
            elif remember and decision == "approve" and not external and pending["tool"] not in session.setdefault("always_allow", []):
                session["always_allow"].append(pending["tool"])
                self._logs[session_id].append("tool_always_allowed", tool=pending["tool"], decided_by=decided_by)
            if approved:
                session["mood"] = "approved"
            self._save(session)
            # Stop has something to set from this moment, before the approved action has even begun.
            self._cancels[session_id] = Event()
        self._tell(session_id, "working")
        if approved:
            if tool.on_approved is not None:
                saved = tool.on_approved(pending, session_id, decided_by, remember and by_rule)
                if saved:
                    self._logs[session_id].append("rule_saved", tool=pending["tool"], rule=saved, decided_by=decided_by)
            # The action runs on the session's own thread, under the same Stop as everything after it.
            self._start(session_id, approved=(tool, pending["args"], pending["call_id"]))
        else:
            self._observe(
                session, pending["tool"], pending["call_id"], "denied",
                "The operator rejected this exact request. Do not retry it in the same form.",
            )
            with self._lock:
                self._save(session)
            self._start(session_id)
        return self.snapshot(session_id)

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
                "reasoner": session["reasoner_used"] or session["reasoner_id"],
                "job": session.get("job"),
                "route": session.get("route"),
                "cost": session.get("cost"),
                "grants": list(session["grants"]),
                "turn": session["turn"],
                "steps_used": session["steps_used"],
                "steps_total": session["steps_total"],
                "max_steps": workflow.max_steps if workflow else None,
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
                "created_at": session["created_at"],
                "updated_at": session["updated_at"],
                "schedule": session.get("schedule"),
                "delivery": session.get("delivery"),
                "standing_grant": (session.get("standing_grant") or {}).get("tools"),
                "memories": list(session.get("memories") or []),
                "private": bool(session.get("private")),
                "events": len(self._logs[session_id]),
            }

    def list_sessions(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            rows = sorted(self._sessions.values(), key=lambda row: row["created_at"], reverse=True)[:limit]
            return [
                {key: row[key] for key in ("id", "title", "status", "workflow_id", "created_at", "updated_at")}
                | {"motion": self._motion(row), "schedule": row.get("schedule"), "delivery": row.get("delivery")}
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
                "workflows": [{"id": w.workflow_id, "title": w.title, "max_steps": w.max_steps} for w in self.workflows.values()],
                "examples": [example for w in self.workflows.values() for example in w.examples][:4],
                "reasoners": self._live_routes(),
                "sessions": len(self._sessions),
                "active_sessions": active,
                "waiting_for_operator": waiting,
                "motion": "tracking" if active else ("awaiting-approval" if waiting else "dormant"),
                "parent": self.parent_link,
            }

    def refresh_routes(self) -> None:
        """Check every route again on the next status read, as after a key is added or removed."""
        with self._lock:
            self._status_cache = {**self._status_cache, "checked_at": 0}

    def _live_routes(self) -> dict[str, Any]:
        """Other routes are slow to check, so they're cached. The bridge is cheap and changes the moment a program attaches."""
        bridge = self.reasoners.get("bridge")
        rows = [{**row, **bridge.status()} if bridge is not None and row["id"] == "bridge" else row for row in self._status_cache["routes"]]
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

    def _start(self, session_id: str, approved: tuple[AgentTool, dict[str, Any], str] | None = None) -> None:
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

    def _drive_guarded(self, session_id: str, approved: tuple[AgentTool, dict[str, Any], str] | None = None) -> None:
        session = self._get(session_id)
        try:
            if approved is not None:
                if not self._cancels[session_id].is_set():
                    self._execute(session, *approved)
                if self._cancels[session_id].is_set():
                    self._finish(session, "cancelled")
                    return
            self._drive(session)
        except Exception as exc:  # Keep the failure visible rather than dying silently.
            (self._folder(session_id) / "loop-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self._finish(session, "failed", error=f"The agent loop stopped: {type(exc).__name__}. Details are in loop-error.txt.")

    def _job(self, session: dict[str, Any]) -> routes.Job:
        # A session saved before the guard existed is the owner's own headless work, the strictest default for a plan.
        return routes.Job(**(session.get("job") or {"machine": self.host_machine}))

    def _choose_route(self, session: dict[str, Any]) -> routes.Choice:
        """The route the guard allows for this job, in ladder order. Refused or not ready: the turn stops and says why."""
        requested = session["reasoner_id"]
        try:
            return routes.choose(self.reasoners, self._job(session), requested=requested,
                                 preferred=self.default_reasoner if requested == "auto" else None)
        except routes.NoRoute as exc:
            unavailable = ReasonerUnavailable(exc.code, exc.message)
            unavailable.passed_over = exc.passed_over  # type: ignore[attr-defined]
            raise unavailable from None

    def _resolve_reasoner(self, session: dict[str, Any]) -> Reasoner:
        return self._choose_route(session).reasoner

    def _fall_forward(self, choice: routes.Choice, exc: ReasonerUnavailable) -> routes.Choice | None:
        """A route that ran out of allowance hands the job to the next tier the guard allows, ending at Cloud. Never backwards."""
        if exc.code not in routes.LIMIT_CODES:
            return None
        try:
            following = routes.choose(self.reasoners, choice.job, after_tier=choice.route.tier, exclude=frozenset({choice.route.reasoner_id}))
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
                changed = routes.choose(self.reasoners, choice.job, exclude=frozenset({live.reasoner_id}))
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

    def _finish(self, session: dict[str, Any], status: str, *, answer: str | None = None, error: str | None = None) -> None:
        with self._lock:
            session.update(status=status, final_answer=answer, error=error)
            self._logs[session["id"]].append("turn_finished", status=status, answer=answer, error=error, steps=session["steps_used"],
                                             objective=session.get("objective"), route=session.get("route"), cost=session.get("cost"))
            self._save(session)
        self._tell(session["id"], status)

    def _drive(self, session: dict[str, Any]) -> None:
        session_id = session["id"]
        workflow = self._workflow(session)
        cancel = self._cancels[session_id]
        try:
            choice = self._choose_route(session)
        except ReasonerUnavailable as exc:
            self._logs[session_id].append("route_refused", code=exc.code, message=exc.message, job=session.get("job"),
                                          passed_over=getattr(exc, "passed_over", []))
            self._finish(session, "failed", error=exc.message)
            return
        reasoner = choice.reasoner
        self._active_routes[session_id] = choice
        with self._lock:
            session["reasoner_used"] = reasoner.reasoner_id
            session["route"] = choice.as_record()
            self._logs[session_id].append("route_chosen", **choice.as_record())
        grants = frozenset(session["grants"])
        memories = self._recall(session)
        system = build_system_prompt(
            catalogue=self.toolbox.catalogue(grants), workflow_title=workflow.title, instructions=workflow.instructions,
            memories=memories,
        )
        limit = getattr(reasoner, "max_context_chars", MAX_CONTEXT_CHARS) - len(system)
        started = time.monotonic()
        base_seconds = session["active_seconds"]
        while True:
            if cancel.is_set():
                self._finish(session, "cancelled")
                return
            session["active_seconds"] = round(base_seconds + time.monotonic() - started, 3)
            if session["steps_used"] >= workflow.max_steps or session["active_seconds"] >= workflow.max_seconds:
                self._finish(session, "budget_stopped", error="This turn used its step or time budget. Send a message to continue it.")
                return
            capped = spend_stop(self.limits, self.spend, float(session.get("credits_used") or 0))
            if capped:
                self._logs[session_id].append("spend_cap_reached", reason=capped, today=self.spend.today())
                self._finish(session, "budget_stopped", error=capped)
                return
            if session.get("loop_stopped"):
                self._finish(session, "budget_stopped", error=session.pop("loop_stopped"))
                return
            # A route whose provider can change while it runs (an owner's model picker) is checked again before every step.
            try:
                changed = self._recheck_route(session, choice)
            except ReasonerUnavailable as exc:
                self._finish(session, "failed", error=exc.message)
                return
            if changed is not None:
                choice, reasoner = changed, changed.reasoner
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
            extra = {"images": images} if images and getattr(reasoner, "sees_images", False) else {}
            self.spend.add(calls=1)
            try:
                reply = reasoner.complete(system, transcript, timeout=REASONER_TIMEOUT_SECONDS, cancel=cancel, **extra)
            except ReasonerUnavailable as exc:
                if exc.code == "cancelled":
                    self._finish(session, "cancelled")
                    return
                following = self._fall_forward(choice, exc)
                if following is None:
                    self._finish(session, "failed", error=f"{reasoner.label} did not answer: {exc.message}")
                    return
                # Not silent: the hand-over and its reason go on the receipt, and the step isn't charged to the budget.
                choice, reasoner = following, following.reasoner
                self._active_routes[session_id] = choice
                limit = getattr(reasoner, "max_context_chars", MAX_CONTEXT_CHARS) - len(system)
                with self._lock:
                    session["steps_used"] -= 1
                    session["reasoner_used"] = reasoner.reasoner_id
                    session["route"] = choice.as_record()
                    self._logs[session_id].append("route_fallback", step=step, **choice.as_record())
                    self._save(session)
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
                if session["invalid_replies"] >= MAX_INVALID_REPLIES:
                    self._finish(session, "failed", error="The reasoner kept replying outside the protocol.")
                    return
                continue
            self._logs[session_id].append(
                "reasoner_reply", step=step, route=reply.route, model=reply.model, seconds=reply.seconds, credits=reply.credits, usage=reply.usage,
                **({"fallbacks": list(reply.fallbacks)} if getattr(reply, "fallbacks", None) else {}),
                route_kind=answered.kind, provider=answered.provider, guard_reason=routes.check(choice.job, answered).reason, cost=cost,
                reply_sha256=reply_sha, thought=parsed.thought, actions=[type(a).__name__ for a in parsed.actions],
            )
            with self._lock:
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
                tool = self.toolbox.authorize(action.tool, action.args, grants, session["tool_counts"])
            except ToolDenied as denial:
                with self._lock:
                    session["denied_calls"] += 1
                self._logs[session_id].append("tool_denied", call_id=call_id, tool=action.tool, reason=denial.reason_code, message=denial.message)
                self._observe(session, action.tool, call_id, "denied", f"Refused ({denial.reason_code}): {denial.message}. Nothing ran.", record=False)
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
                    with self._lock:
                        session["denied_calls"] += 1
                    self._logs[session_id].append("tool_denied", call_id=call_id, tool=action.tool, reason=denial.reason_code, message=denial.message)
                    self._observe(session, action.tool, call_id, "denied", f"Refused ({denial.reason_code}): {denial.message}. Nothing ran.", record=False)
                    continue
            with self._lock:
                session["tool_counts"][tool.tool_id] = session["tool_counts"].get(tool.tool_id, 0) + 1
            if need is not None and not need.person:
                self._execute(session, tool, action.args, call_id, need)
                continue
            granted = self._standing_grant(session, tool.tool_id)
            auto = mode == "bypass" or tool.tool_id in session.get("always_allow", []) or granted
            # An external_effect call always waits for a person: bypass, "always allow" and standing grants don't cover it.
            if tool.requires_approval and auto and tool.side_effect_class != "external_effect":
                digest = args_digest(tool.tool_id, action.args)
                approval_id = f"ap-{secrets.token_hex(6)}"
                policy = granted or ("bypass mode" if mode == "bypass" else "always allowed this session")
                self._logs[session_id].append("approval_requested", approval_id=approval_id, tool=tool.tool_id, args=action.args, digest=digest, call_id=call_id)
                self._logs[session_id].append("approval_decided", approval_id=approval_id, digest=digest, decision="approve",
                                              decided_by=f"automatic ({policy})", automatic=True)
                self._execute(session, tool, action.args, call_id)
                continue
            if tool.requires_approval or need is not None:
                digest = args_digest(tool.tool_id, action.args)
                approval_id = f"ap-{secrets.token_hex(6)}"
                with self._lock:
                    session.update(status="awaiting_approval", pending={
                        "kind": "approval", "id": approval_id, "tool": tool.tool_id, "args": action.args,
                        "digest": digest, "call_id": call_id, "description": tool.description, "at": utc_now(),
                        **({"words": need.words, "reason": need.reason, "site": need.site, "remember": need.remember} if need is not None
                           else {"words": tool.ask_label} if tool.ask_label else {}),
                    })
                    self._logs[session_id].append("approval_requested", approval_id=approval_id, tool=tool.tool_id, args=action.args, digest=digest, call_id=call_id,
                                                  **({"words": need.words, "site": need.site, "why": need.reason} if need is not None else {}))
                    dropped = [a.tool for a in actions[index + 1 :] if isinstance(a, ToolAction)]
                    if dropped:
                        session["transcript"].append({"role": "note", "text": f"These calls in the same reply did not run while approval is pending: {dropped}."})
                    self._save(session)
                self._tell(session_id, "awaiting_approval")
                return True
            self._execute(session, tool, action.args, call_id)
        return False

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

    def _turn_calls(self, session_id: str) -> list[dict[str, Any]]:
        """Tool calls since the person's last message, with their arguments and how they ended."""
        rows = self._logs[session_id].after(0, 100_000)
        start = max((i for i, row in enumerate(rows) if row["type"] in ("session_created", "message", "question_answered")), default=0)
        calls: dict[str, dict[str, Any]] = {}
        for row in rows[start:]:
            data = row.get("data") or {}
            if row["type"] == "tool_started":
                calls[data.get("call_id")] = {"tool": data.get("tool"), "args": data.get("args") or {}, "status": None}
            elif row["type"] == "tool_finished" and data.get("call_id") in calls:
                calls[data["call_id"]]["status"] = data.get("status")
        return list(calls.values())

    def _objective_allows_stop(self, session: dict[str, Any], action: Any) -> Any:
        """Score the turn before it ends. Too low, with retries and steps left: keep working (None).

        When it does stop, it ends on the best-scoring answer of the turn rather than simply the last,
        as Self-Refine selects its best round (Madaan et al. 2023), so a retry can't make it worse."""
        workflow = self._workflow(session)
        if not workflow.objective_check:
            return action
        transcript = session["transcript"]
        start = max((i for i, row in enumerate(transcript) if row.get("role") in ("user", "human_answer")), default=0)
        ending = "final" if isinstance(action, Finish) else "ask"
        verdict = objective.assess(session["goal"], transcript[start + 1:], ending=ending,
                                   answer=action.answer if ending == "final" else action.question,
                                   calls=self._turn_calls(session["id"]), requires=workflow.objective_requires)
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

    def _execute(self, session: dict[str, Any], tool: AgentTool, args: dict[str, Any], call_id: str, need: Need | None = None) -> None:
        session_id = session["id"]
        with self._lock:
            session["status"] = "running_tool"
            self._save(session)
        self._logs[session_id].append("tool_started", call_id=call_id, tool=tool.tool_id, side_effect=tool.side_effect_class, args=args,
                                      **({"words": need.words, "site": need.site, "covered_by": need.reason} if need is not None else {}))

        def set_mood(mood: str) -> None:
            if mood in MOODS:
                session["mood"] = mood

        def set_plan(plan: list[dict[str, str]]) -> None:
            session["plan"] = plan

        context = ToolContext(
            session_id=session_id, turn_id=str(session["turn"]), call_id=call_id,
            workspace=self._folder(session_id) / "workspace", outputs=self._folder(session_id) / "outputs",
            answers=list(session["answers"]), cancel=self._cancels.get(session_id) or Event(),
            set_mood=set_mood, set_plan=set_plan, read_only_folders=self.read_only_workspace_folders,
        )
        started = time.monotonic()
        try:
            value = tool.handler(args, context)
            status = "ok"
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        except ToolDenied as denial:
            status, text = "denied", f"Refused ({denial.reason_code}): {denial.message}"
            with self._lock:
                session["denied_calls"] += 1
        except ToolFailure as failure:
            status, text = "error", f"Tool failed: {failure}"
            with self._lock:
                session["tool_failures"] += 1
        except Exception as exc:  # A tool's internals stay out of the model's context.
            status, text = "error", f"Tool failed unexpectedly: {type(exc).__name__}"
            with self._lock:
                session["tool_failures"] += 1
        self._observe(session, tool.tool_id, call_id, status, text, seconds=round(time.monotonic() - started, 3))

    def _observe(self, session: dict[str, Any], tool_id: str, call_id: str, status: str, text: str, *, seconds: float = 0.0, record: bool = True) -> None:
        session_id = session["id"]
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
                preview=text[:400] if status != "ok" else None,
            )
