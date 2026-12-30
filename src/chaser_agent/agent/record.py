"""Everything Chaser has done on this computer, in one list a person can read.

Built from the sessions' own hash-chained receipts each time it's asked for, so there is no second copy to
drift from them. It answers: where did it go, what did it do, who said yes, what was refused, what did it
remember, and what did the thinking.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from chaser_agent.agent import acting
from chaser_agent.agent.events import verify_chain
from chaser_agent.browser.rules import site_of

GROUPS = {"site": "Websites", "file": "Files made", "action": "Actions", "read": "Reading", "decision": "Your decisions", "refused": "Refused", "memory": "Memory", "task": "Tasks"}
WORDS = {
    "web_fetch": "Read a public page", "workspace_write": "Saved a working file", "workspace_read": "Opened a working file", "workspace_list": "Listed working files",
    "recall_output": "Read an earlier result again", "update_plan": "Updated its plan", "memory_search": "Looked through your memories", "memory_propose": "Suggested a memory", "watch_add": "Kept a reminder, watch or goal", "watch_list": "Looked at what you asked it to keep", "watch_remove": "Removed a reminder, watch or goal",
}
QUIET = frozenset({"update_plan"})  # the plan is shown on the task itself
MAKES_FILES = frozenset({"workspace_write"})
VISITS = frozenset({"browser_open", "web_fetch"})
MODEL_NAMES = {"codex-plan": "Your ChatGPT plan", "claude-cli": "Your Claude plan", "own-api-key": "Your API key", "chaseos-cloud": "ChaseOS Cloud", "bridge": "Another program",
               "owner-selected": "Your model picker", "hermes-text": "Hermes", "scripted": "Test replies"}


def tool_words(runtime: Any, tool_id: str) -> str:
    tool = runtime.toolbox.get(tool_id)
    if tool is not None and tool.label:
        return tool.label
    if tool_id in WORDS:
        return WORDS[tool_id]
    if tool_id.startswith("mcp__"):
        _, server, name = (tool_id.split("__", 2) + ["", ""])[:3]
        return f"Used {name.replace('_', ' ')} from {server.replace('_', ' ')}"
    return "Used " + tool_id.replace("_", " ")


def _site(data: dict[str, Any]) -> str:
    """The website a call was about, whether it opened in the browser or was read without one."""
    if data.get("site"):
        return str(data["site"])
    if data.get("tool") != "web_fetch":
        return ""
    try:
        return site_of(str((data.get("args") or {}).get("url") or ""))
    except ValueError:
        return ""


def _detail(args: dict[str, Any]) -> str:
    for name in ("query", "q", "url", "reference", "path", "document_path", "name", "title", "subject", "statement"):
        value = args.get(name)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:240]
    return ""


def went(target: dict[str, Any] | None) -> str:
    """Where an action went and as whom: "dana@example.com, as chase@example.com"."""
    if not target:
        return ""
    return ", ".join(target.get("to") or []) + (f", as {target['account']}" if target.get("account") else "")


def _model(data: dict[str, Any]) -> str:
    name = MODEL_NAMES.get(str(data.get("reasoner")), str(data.get("reasoner") or "Unknown").replace("-", " "))
    return f"{name}, {data['model']}" if data.get("model") else name


def session_rows(runtime: Any, session: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One task's receipt as rows for a person. A call and how it ended are one row."""
    rows: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}
    asked: dict[str, dict[str, Any]] = {}
    unsure: dict[str, dict[str, Any]] = {}

    def not_sure(call_id: str, check: str) -> None:
        row = calls.get(call_id)
        if row is not None:
            row.update(status="unknown", words=f"{acting.UNSURE}: {row['words']}", warning=check)
            unsure[call_id] = row

    def add(event: dict[str, Any], group: str, words: str, **more: Any) -> dict[str, Any]:
        row = {"at": event["at"], "seq": event["seq"], "session": session["id"], "title": session["title"], "group": group, "words": words, "detail": "", "status": "", "by": "", "site": "", **more}
        rows.append(row)
        return row

    for event in events:
        kind, data = event["type"], event["data"]
        if kind == "session_created":
            schedule = (data.get("schedule") or {}).get("name")
            add(event, "task", "Started by a schedule" if schedule else "You asked", detail=str(data.get("goal") or "")[:400], by=str(schedule or ""))
        elif kind == "message":
            add(event, "task", "You asked", detail=str(data.get("text") or "")[:400])
        elif kind == "route_chosen":
            add(event, "task", "Thinking on", detail=_model(data))
        elif kind == "route_fallback":
            add(event, "task", "Moved to another model", detail=_model(data))
        elif kind == "tool_started" and data.get("tool") not in QUIET:
            tool_id = str(data.get("tool"))
            site = _site(data)
            group = "site" if site or tool_id == "web_fetch" else "file" if tool_id in MAKES_FILES else "memory" if tool_id.startswith("memory_") else "read" if data.get("side_effect") == "read_only" else "action"
            words = data.get("words") or tool_words(runtime, tool_id)
            calls[str(data.get("call_id"))] = add(event, group, words, detail="" if data.get("words") else _detail(data.get("args") or {}), status="running", site=site,
                                                  by=str(data.get("covered_by") or ""), tool=tool_id, call_id=data.get("call_id"), args=data.get("args") or {}, to=went(data.get("target")),
                                                  **({"file": str((data.get("args") or {}).get("name") or "")} if group == "file" else {}))
        elif kind == "tool_finished":
            row = calls.get(str(data.get("call_id")))
            if row is not None:
                row.update(status=str(data.get("status")), seconds=data.get("seconds"))
                if data.get("status") == "unknown":
                    not_sure(str(data.get("call_id")), str(data.get("check") or ""))
                if data.get("injection_signals"):
                    row["warning"] = "What came back tried to give Chaser instructions. They were treated as data and not followed."
        elif kind == "interrupted":
            for call in data.get("unfinished") or []:
                if call.get("side_effect") != "read_only" and call.get("status") not in ("ok", "denied") and str(call.get("call_id")) not in unsure:
                    began = next((e["data"] for e in events if e["type"] == "tool_started" and e["data"].get("call_id") == call.get("call_id")), {})
                    not_sure(str(call.get("call_id")), acting.to_check(began.get("target")))
        elif kind in ("outcome_checked", "outcome_settled"):
            row = unsure.pop(str(data.get("call_id")), None)
            arrived = bool(data.get("arrived"))
            if row is not None:
                row.update(status="ok" if arrived else "error", warning="")
            add(event, "action" if kind == "outcome_checked" else "decision", "Found out it did arrive" if arrived else "Found out it didn't arrive",
                detail=tool_words(runtime, str(data.get("tool"))), status="ok" if arrived else "error", by=str(data.get("decided_by") or "Chaser, by checking"))
        elif kind == "approval_outdated":
            add(event, "refused", "Stopped just before acting, because it had changed", detail=". ".join(map(acting.change_words, data.get("changed") or [])), status="refused")
        elif kind == "approval_not_taken":
            add(event, "refused", "A yes that didn't count", detail=str(data.get("reason") or ""), status="refused", by=str(data.get("decided_by") or ""))
        elif kind == "approval_requested":
            asked[str(data.get("approval_id"))] = data
        elif kind == "approval_decided":
            request = asked.get(str(data.get("approval_id"))) or {}
            yes = data.get("decision") == "approve"
            automatic = bool(data.get("automatic")) or str(data.get("decided_by") or "").startswith("automatic")
            tool = str(request.get("tool") or "")
            add(event, "decision", ("Yes" if yes else "No") + (" (automatic)" if automatic else ""), detail=request.get("words") or (tool_words(runtime, tool) if tool else ""),
                status="yes" if yes else "no", by=str(data.get("decided_by") or ""), site=str(request.get("site") or ""), args=request.get("args") or {}, digest=data.get("digest"), automatic=automatic,
                asked_by=acting.asker_words(data["asked_by"]) if data.get("asked_by") else "", to=went(request.get("target")))
        elif kind == "rule_saved":
            add(event, "decision", "Rule saved", detail=str(data.get("rule") or ""), status="yes", by=str(data.get("decided_by") or ""))
        elif kind == "permission_mode_changed":
            add(event, "decision", {"bypass": "Switched to acting without asking", "plan": "Switched to reading and planning only"}.get(str(data.get("mode")), "Switched to asking first"), by=str(data.get("set_by") or ""))
        elif kind == "tool_denied":
            add(event, "refused", "Refused", detail=f"{tool_words(runtime, str(data.get('tool')))}: {data.get('message')}", status="refused")
        elif kind == "route_refused":
            add(event, "refused", "No model was allowed to take this", detail=str(data.get("message") or ""), status="refused")
        elif kind == "memories_used":
            count = len(data.get("memories") or [])
            if count:
                add(event, "memory", f"Used {count} {'memory' if count == 1 else 'memories'}", memories=data["memories"])
        elif kind == "turn_finished":
            words = {"finished": "Finished", "cancelled": "Stopped", "failed": "Couldn't finish", "budget_stopped": "Reached its limit"}.get(str(data.get("status")), "Ended")
            add(event, "task", words, detail=str(data.get("answer") or data.get("error") or "")[:400], status=str(data.get("status") or ""))
        elif kind == "cancelled":
            add(event, "task", "Stopped", status="cancelled")
    return rows


def entries(runtime: Any, *, group: str = "", query: str = "", site: str = "", session_id: str = "", before: str = "", limit: int = 100) -> dict[str, Any]:
    """Newest first. `before` is the time of the last row already shown."""
    if group and group not in GROUPS:
        raise ValueError(f"The group is one of: {', '.join(GROUPS)}")
    limit = max(1, min(limit, 500))
    words = query.casefold().split()
    found: list[dict[str, Any]] = []
    for session, events in runtime.receipts(session_id):
        # Sessions come newest first, so once there are enough rows, one last touched before them all can't add any.
        if len(found) > limit and session["updated_at"] < sorted((row["at"] for row in found), reverse=True)[limit]:
            break
        for row in session_rows(runtime, session, events):
            if (group and row["group"] != group) or (site and row["site"] != site) or (before and row["at"] >= before):
                continue
            if words:
                text = f"{row['title']} {row['words']} {row['detail']} {row['by']} {row['site']}".casefold()
                if not all(word in text for word in words):
                    continue
            found.append(row)
    found.sort(key=lambda row: (row["at"], row["seq"]), reverse=True)
    return {"rows": found[:limit], "more": len(found) > limit, "groups": GROUPS}


def summary(runtime: Any) -> dict[str, Any]:
    """What it's been used with, and how the asks went, over everything on record."""
    models: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    sites: dict[str, dict[str, Any]] = {}
    counts: Counter[str] = Counter()
    first = ""
    for session, events in runtime.receipts():
        counts["tasks"] += 1
        first = min(first or session["created_at"], session["created_at"])
        for event in events:
            kind, data = event["type"], event["data"]
            if kind in {"route_chosen", "route_fallback"}:
                models[_model(data)] += 1
            elif kind == "tool_started":
                tools[tool_words(runtime, str(data.get("tool")))] += 1
                if site := _site(data):
                    row = sites.setdefault(site, {"visits": 0, "last": ""})
                    row["visits"] += data.get("tool") in VISITS
                    row["last"] = max(row["last"], event["at"])
            elif kind == "approval_decided":
                automatic = str(data.get("decided_by") or "").startswith("automatic")
                counts["automatic" if automatic else "yes" if data.get("decision") == "approve" else "no"] += 1
            elif kind == "tool_denied":
                counts["refused"] += 1
    return {
        "since": first or None, **{name: counts[name] for name in ("tasks", "yes", "no", "automatic", "refused")},
        "models": [{"name": name, "times": times} for name, times in models.most_common(8)],
        "tools": [{"name": name, "times": times} for name, times in tools.most_common(12)],
        "sites": [{"site": site, **row} for site, row in sorted(sites.items(), key=lambda pair: pair[1]["last"], reverse=True)],
    }


def check(runtime: Any) -> dict[str, Any]:
    """Re-read every receipt from disk and re-derive its chain. A changed or missing line shows up here."""
    broken, events, checked = [], 0, 0
    for session, path in runtime.receipt_files():
        checked += 1
        try:
            result = verify_chain(path)
        except (OSError, ValueError, KeyError):
            result = {"verified": False, "events": 0}
        events += result["events"]
        if not result["verified"]:
            broken.append({"session": session["id"], "title": session["title"], "failed_at": result.get("failed_at")})
    return {"checked": checked, "events": events, "broken": broken, "ok": not broken}
