"""The agent's routes on the private loopback service.

Mounted on the same handler as the review API, so the loopback, Host, Origin and
bearer checks there apply first. The HUD page and the public mascot motions
load without a token; the HUD reads the token from its URL fragment, which is
never sent to a server, and every data route still requires it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from chaser_agent import attention, panel_http, setup_http
from chaser_agent import __version__
from chaser_agent.agent.events import with_io_retry
from chaser_agent.agent.reasoners import BridgeReasoner
from chaser_agent.agent.runtime import AgentRuntime, Conflict, NotFound

CONSOLE_ROOT = Path(__file__).resolve().parent / "console"
MOTION_ROOT = Path(__file__).resolve().parents[2] / "brand" / "chaser-agent" / "releases" / "motion-v1.1.0"
CONSOLE_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/console/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/console/app.css": ("app.css", "text/css; charset=utf-8"),
    "/console/look.js": ("look.js", "text/javascript; charset=utf-8"),
    "/console/look.css": ("look.css", "text/css; charset=utf-8"),
    "/console/fonts/mona-sans.ttf": ("fonts/mona-sans.ttf", "font/ttf"),
    "/console/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/console/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/console/voice.js": ("voice.js", "text/javascript; charset=utf-8"),
    "/console/fonts/geist.woff2": ("fonts/geist.woff2", "font/woff2"),
    "/console/fonts/geist-mono.woff2": ("fonts/geist-mono.woff2", "font/woff2"),
    "/console/overlay.js": ("overlay.js", "text/javascript; charset=utf-8"),
    "/console/overlay.css": ("overlay.css", "text/css; charset=utf-8"),
}
# Inline styles and blob frames exist only for showing a saved brief in a sandboxed frame.
CONSOLE_CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; media-src 'self' blob:; connect-src 'self'; frame-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
# About: what the HUD's About section shows. Public facts only, so it loads without the token.
ABOUT = {
    "product": "Chaser Agent",
    "version": __version__,
    "licence": "MIT",
    "licence_url": "https://github.com/chasedndt/Chaser-Agent/blob/main/LICENSE",
    "notices_url": "https://github.com/chasedndt/Chaser-Agent/blob/main/THIRD_PARTY_NOTICES.md",
    "links": [
        {"label": "Terms", "url": "https://chaseintech.com/terms/"},
        {"label": "Privacy", "url": "https://chaseintech.com/privacy/"},
        {"label": "AI and agents", "url": "https://chaseintech.com/ai-and-agents/"},
    ],
    "ai_notice": "Answers, drafts and briefs here are written by AI models. Check them before you rely on them.",
}
MOTION_FILE = re.compile(r"^/assets/motion/([a-z-]{3,24})\.(png|mp4)$")
SCHEDULE_RUN = "/v1/agent/schedules/run"
ATTENTION = "/v1/agent/attention"
DISMISS = f"{ATTENTION}/dismiss"
SESSION_ROUTE = re.compile(r"^/v1/agent/sessions/(as-[0-9]{14}-[0-9a-f]{10})(?:/([a-z]+))?(?:/(.+))?$")
ARTIFACT_TYPES = {
    ".html": "text/html; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".jsonl": "text/plain; charset=utf-8",
}


def serve_public(handler: Any) -> bool:
    """HUD page and approved motion assets. Returns True when it answered."""
    path = urlsplit(handler.path).path
    if path == "/console/about.json":
        handler._send_body(200, json.dumps(ABOUT).encode("utf-8"), "application/json; charset=utf-8", extra_headers={"Referrer-Policy": "no-referrer"})
        return True
    entry = CONSOLE_FILES.get(path)
    if entry is not None:
        target = CONSOLE_ROOT / entry[0]
        if not target.is_file():
            handler._error(404, "not_found", "The HUD is not installed")
            return True
        handler._send_body(200, with_io_retry(target.read_bytes), entry[1], extra_headers={"Content-Security-Policy": CONSOLE_CSP, "Referrer-Policy": "no-referrer"})
        return True
    match = MOTION_FILE.fullmatch(path)
    if match:
        target = MOTION_ROOT / f"{match.group(1)}.{match.group(2)}"
        if not target.is_file():
            handler._error(404, "not_found", "Motion not found")
            return True
        handler._send_body(
            200, with_io_retry(target.read_bytes), "image/png" if match.group(2) == "png" else "video/mp4",
            extra_headers={"Accept-Ranges": "none", "Cache-Control": "public, max-age=86400"},
        )
        return True
    return False


def _runtime(handler: Any) -> AgentRuntime | None:
    runtime = handler.server.agent
    if runtime is None:
        handler._error(503, "agent_not_configured", "The agent runtime is not configured on this server")
    return runtime


def handle_get(handler: Any) -> None:
    runtime = _runtime(handler)
    if runtime is None:
        return
    parts = urlsplit(handler.path)
    if parts.path == "/v1/agent/status":
        handler._reply(200, runtime.status())
        return
    if parts.path == "/v1/agent/sessions":
        handler._reply(200, {"sessions": runtime.list_sessions()})
        return
    if parts.path == ATTENTION:
        handler._reply(200, attention.overview(runtime))
        return
    if parts.path == "/v1/agent/schedules":
        handler._reply(200, _schedules(runtime))
        return
    if parts.path == "/v1/agent/checkpoints":
        query = parse_qs(parts.query)
        st = (query.get("status") or [None])[0]
        wf = (query.get("workflow_id") or [None])[0]
        try:
            handler._reply(200, {"checkpoints": runtime.list_checkpoints(status=st, workflow_id=wf)})
        except ValueError as exc:
            handler._error(400, "invalid_input", str(exc))
        return
    if parts.path == "/v1/agent/reasoner/next":
        bridge = runtime.reasoners.get("bridge")
        request = bridge.next_request() if isinstance(bridge, BridgeReasoner) else None
        handler._reply(200, {"request": request})
        return
    if parts.path.startswith(setup_http.PREFIX) and setup_http.handle_get(handler, runtime):
        return
    if panel_http.handle_get(handler, runtime):
        return
    match = SESSION_ROUTE.fullmatch(parts.path)
    if not match:
        handler._error(404, "not_found", "Route not found")
        return
    session_id, section, rest = match.groups()
    try:
        if section is None:
            handler._reply(200, runtime.snapshot(session_id))
        elif section == "events" and rest is None:
            query = parse_qs(parts.query)
            after = int((query.get("after") or ["0"])[0])
            handler._reply(200, {"events": runtime.events(session_id, after)})
        elif section == "artifacts" and rest is None:
            handler._reply(200, {"artifacts": runtime.artifacts(session_id)})
        elif section == "artifacts":
            target = runtime.artifact_path(session_id, unquote(rest))  # resolved and checked after decoding
            kind = ARTIFACT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            handler._send_body(200, target.read_bytes(), kind)
        elif section == "outputs" and rest:
            handler._reply(200, runtime.output_text(session_id, rest))
        else:
            handler._error(404, "not_found", "Route not found")
    except NotFound:
        handler._error(404, "not_found", "Not found")
    except ValueError:
        handler._error(400, "invalid_input", "The request is invalid")


def _schedules(runtime: AgentRuntime) -> dict[str, Any]:
    """What's scheduled, when each runs next, and the latest runs: for the HUD and scripts."""
    from chaser_agent.agent.schedules import ScheduleStore

    store = runtime.scheduler.store if runtime.scheduler is not None else ScheduleStore(runtime.data_dir)
    rows = []
    for schedule in store.list():
        upcoming = store.next_run(schedule)
        rows.append({**{k: schedule.get(k) for k in ("id", "name", "when", "cron", "channel", "permission_mode", "enabled", "created_by")},
                     "standing_grant": (schedule.get("standing_grant") or {}).get("tools"), "next_run_epoch": upcoming})
    return {"running": runtime.scheduler is not None, "schedules": rows, "history": store.history(limit=30)}


def is_agent_post(path: str) -> bool:
    route = urlsplit(path).path
    return route in {"/v1/agent/sessions", "/v1/agent/reasoner/reply", "/v1/agent/checkpoints/recheck", "/v1/agent/bench", SCHEDULE_RUN, DISMISS} or route in setup_http.POSTS or route in panel_http.POSTS or bool(SESSION_ROUTE.fullmatch(route))


def _text(request: dict[str, Any], name: str, *, required: bool = True) -> str | None:
    value = request.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value


def takes_images(path: str) -> bool:
    """Only creating a session, sending it a message (images) and speaking to it (a recording) get the larger body limit."""
    route = urlsplit(path).path
    match = SESSION_ROUTE.fullmatch(route)
    return route in {"/v1/agent/sessions", panel_http.HEAR} or bool(match and match.group(2) == "messages" and not match.group(3))


def _images(request: dict[str, Any]) -> list[dict[str, Any]] | None:
    value = request.get("images")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("images must be a list of {name, media_type, data}")
    return value


def handle_post(handler: Any, request: dict[str, Any]) -> None:
    runtime = _runtime(handler)
    if runtime is None:
        return
    route = urlsplit(handler.path).path
    if route in setup_http.POSTS:
        setup_http.handle_post(handler, runtime, request)
        return
    if route in panel_http.POSTS:
        panel_http.handle_post(handler, runtime, request)
        return
    try:
        if route == "/v1/agent/sessions":
            if set(request) - {"message", "workflow", "reasoner", "title", "withhold_tools", "images", "permission_mode", "set_by", "route_text", "job", "private"}:
                raise ValueError("Unsupported session fields")
            withheld = request.get("withhold_tools", [])
            if not isinstance(withheld, list) or not all(isinstance(item, str) for item in withheld):
                raise ValueError("withhold_tools must be a list of tool ids")
            snapshot = runtime.create_session(
                _text(request, "message") or "",
                workflow_id=_text(request, "workflow", required=False),
                reasoner_id=_text(request, "reasoner", required=False) or "auto",
                title=_text(request, "title", required=False),
                withhold_tools=frozenset(withheld),
                images=_images(request),
                permission_mode=_text(request, "permission_mode", required=False) or "ask",
                set_by=(_text(request, "set_by", required=False) or "local_operator")[:120],
                route_text=_text(request, "route_text", required=False),
                job=request.get("job"),
                private=request.get("private") is True,
            )
            handler._reply(201, snapshot)
            return
        if route == DISMISS:
            handler._reply(200, {"dismissed": attention.dismiss(_text(request, "key") or "")})
            return
        if route == SCHEDULE_RUN:
            if runtime.scheduler is None:
                handler._error(503, "schedules_off", "Schedules aren't running in this service")
                return
            try:
                row = runtime.scheduler.run_now(_text(request, "id") or "")
            except KeyError:
                handler._error(404, "not_found", "No schedule with that id")
                return
            handler._reply(202, row)
            return
        if route == "/v1/agent/checkpoints/recheck":
            resumed = runtime.recheck_checkpoints()
            handler._reply(200, {"resumable": resumed, "resumable_count": len(resumed)})
            return
        if route == "/v1/agent/bench":
            from chaser_agent.evals.adversarial_bench import run_default_comparison

            handler._reply(200, run_default_comparison())
            return
        if route == "/v1/agent/reasoner/reply":
            bridge = runtime.reasoners.get("bridge")
            accepted = isinstance(bridge, BridgeReasoner) and bridge.reply(
                _text(request, "request_id") or "", _text(request, "text") or "", str(request.get("model") or "external")[:80],
            )
            if not accepted:
                handler._error(404, "not_found", "No reasoner request is waiting with that id")
                return
            handler._reply(202, {"accepted": True})
            return
        match = SESSION_ROUTE.fullmatch(route)
        if not match or match.group(3):
            handler._error(404, "not_found", "Route not found")
            return
        session_id, section, _ = match.groups()
        if section == "messages":
            handler._reply(202, runtime.send_message(session_id, _text(request, "message") or "", images=_images(request)))
        elif section == "mode":
            handler._reply(202, runtime.set_permission_mode(session_id, _text(request, "mode") or "", (_text(request, "set_by", required=False) or "local_operator")[:120]))
        elif section == "answers":
            handler._reply(202, runtime.answer(session_id, _text(request, "question_id") or "", _text(request, "answer") or ""))
        elif section == "approvals":
            decided_by = (_text(request, "decided_by", required=False) or "local_operator")[:120]
            handler._reply(202, runtime.decide(session_id, _text(request, "approval_id") or "", _text(request, "digest") or "", _text(request, "decision") or "", decided_by,
                                               remember=request.get("remember") is True))
        elif section == "cancel":
            handler._reply(202, runtime.cancel(session_id))
        elif section == "compact":
            max_chars = int(request.get("max_chars") or 24_000)
            keep_recent = int(request.get("keep_recent") if request.get("keep_recent") is not None else 6)
            handler._reply(200, runtime.compact_session(session_id, max_chars=max_chars, keep_recent=keep_recent))
        else:
            handler._error(404, "not_found", "Route not found")
    except NotFound:
        handler._error(404, "not_found", "Not found")
    except Conflict as exc:
        handler._error(409, "conflict", str(exc))
    except ValueError as exc:
        handler._error(400, "invalid_input", str(exc))
