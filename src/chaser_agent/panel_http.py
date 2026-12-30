"""Routes for the person's own view of Chaser: memory, the record, permissions, suggestions, schedules and voice.

Mounted behind the same loopback, origin and token checks as every agent route. Everything that changes
something here is the person's own press; the agent loop has no way to call any of it.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from chaser_agent import chaser_home, nearby, voice
from chaser_agent.agent import record, suggestions
from chaser_agent.memory.book import SensitiveSubject

MEMORY, RECORD, PERMISSIONS = "/v1/agent/memory", "/v1/agent/record", "/v1/agent/permissions"
SUGGESTIONS, SCHEDULES, VOICE, BROWSER = "/v1/agent/suggestions", "/v1/agent/schedules", "/v1/agent/voice", "/v1/agent/browser"
HEAR = f"{VOICE}/hear"
PROJECTS = "/v1/agent/projects"
POSTS = frozenset(
    [f"{MEMORY}/{name}" for name in ("add", "keep", "keep-all", "decline", "delete", "delete-all", "pause", "switch", "profile", "topic", "delete-topic", "delete-sensitive", "noticed", "tidy", "bring", "take")]
    + [f"{PERMISSIONS}/{name}" for name in ("site", "tool", "browser")]
    + [f"{SUGGESTIONS}/hide", f"{SCHEDULES}/add", f"{SCHEDULES}/remove", f"{SCHEDULES}/enable", HEAR, f"{VOICE}/say", f"{VOICE}/speak", f"{BROWSER}/show", f"{PROJECTS}/look"]
)
ONE_MEMORY = re.compile(rf"^{MEMORY}/([A-Za-z0-9][A-Za-z0-9._:-]{{0,79}})$")
EFFECTS = {"read_only": "Reads only", "local_write": "Writes on this computer", "external_effect": "Can act outside this computer"}


def signer() -> str:
    name = str(chaser_home.load().get("reviewer") or "").strip()
    return f"{name} (HUD)" if name else "local_operator"


def permissions(runtime: Any) -> dict[str, Any]:
    """What Chaser may do, may do after asking, and may not do."""
    settings = chaser_home.load()
    web = runtime.browser
    granted = {tool for workflow in runtime.workflows.values() for tool in workflow.grants}
    tools = []
    for tool_id in runtime.toolbox.ids():
        tool = runtime.toolbox.get(tool_id)
        off = tool_id in runtime.toolbox.blocked
        asks = "by_site" if tool.need is not None else "always" if tool.side_effect_class == "external_effect" else "first" if tool.requires_approval else "never"
        tools.append({"id": tool_id, "words": record.tool_words(runtime, tool_id), "effect": EFFECTS[tool.side_effect_class], "asks": asks, "off": off, "used": tool_id in granted})
    mode = (settings.get("browser") or {}).get("mode") or "own"
    return {
        "tools": tools, "sites": web.rules.list() if web is not None else [], "visited": record.summary(runtime)["sites"],
        "browser": {**(web.status() if web is not None else {"mode": "off", "browser": None, "connected": False, "tabs": 0}), "chosen": mode, "restart": mode != (web.mode if web is not None else "off")},
        "limits": {name: getattr(runtime.limits, name) for name in ("approval_timeout_minutes", "repeat_limit") if hasattr(runtime.limits, name)},
        "always_asks": ["Sending a message, email or form", "Buying or paying", "Posting or sharing", "Deleting or cancelling",
                        "Anything from another program that isn't marked read-only",
                        *([f"Someone other than whoever asked, on every yes. {runtime.approval_rules()['words']}"] if runtime.approval_rules()["separate_approver"] else [])],
        "never": ["Type a password, a code or a card number", "Download a file or hand one over", "Approve anything by voice", "Solve a check that you're human", "Open a site you've blocked", "Say yes for you", "Change its own permissions"],
    }


def handle_get(handler: Any, runtime: Any) -> bool:
    parts = urlsplit(handler.path)
    query = {name: values[0] for name, values in parse_qs(parts.query).items()}
    try:
        if parts.path == MEMORY and runtime.memory is not None:
            handler._reply(200, runtime.memory.overview())
        elif parts.path == f"{MEMORY}/profile" and runtime.memory is not None:
            handler._reply(200, runtime.memory.profile())
        elif parts.path == f"{MEMORY}/found":
            handler._reply(200, {"found": nearby.memories()})
        elif parts.path == PROJECTS:
            handler._reply(200, nearby.status())
        elif parts.path == f"{MEMORY}/export" and runtime.memory is not None:
            handler._reply(200, {"text": runtime.memory.export()})
        elif parts.path == RECORD:
            handler._reply(200, record.entries(runtime, group=query.get("group", ""), query=query.get("q", "")[:200], site=query.get("site", ""), session_id=query.get("session", ""),
                                               before=query.get("before", ""), limit=int(query.get("limit", "100"))))
        elif parts.path == f"{RECORD}/summary":
            handler._reply(200, record.summary(runtime))
        elif parts.path == f"{RECORD}/check":
            handler._reply(200, record.check(runtime))
        elif parts.path == PERMISSIONS:
            handler._reply(200, permissions(runtime))
        elif parts.path == SUGGESTIONS:
            handler._reply(200, {"suggestions": suggestions.suggestions(runtime)})
        elif parts.path == VOICE:
            handler._reply(200, voice.status(chaser_home.load()))
        elif (match := ONE_MEMORY.fullmatch(parts.path)) and runtime.memory is not None:
            found = runtime.memory.get(match.group(1))
            titles = {row["id"]: row["title"] for row in runtime.asks()}
            handler._reply(200, {**found, "used_in": [{**use, "title": titles.get(use["session_id"], "")} for use in found["used_in"]]})
        else:
            return False
    except KeyError:
        handler._error(404, "not_found", "Not found")
    except ValueError as exc:
        handler._error(400, "invalid_input", str(exc))
    return True


def _word(request: dict[str, Any], name: str, limit: int = 4000) -> str:
    value = request.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{name} is required")
    return value.strip()


def _some(request: dict[str, Any], name: str) -> str | None:
    """A field that may be left out."""
    return request[name][:4000] if isinstance(request.get(name), str) else None


def _flag(request: dict[str, Any], name: str) -> bool:
    if not isinstance(request.get(name), bool):
        raise ValueError(f"{name} must be true or false")
    return request[name]


def _memory(handler: Any, runtime: Any, action: str, request: dict[str, Any]) -> None:
    book = runtime.memory
    if book is None:
        handler._error(503, "memory_off", "Memory isn't available in this service")
        return
    if action == "add":
        handler._reply(201, book.add(_word(request, "text"), kind=str(request.get("kind") or "fact"), by=signer(), topic=_some(request, "topic") or "", allow=request.get("allow") is True))
    elif action == "keep":
        text = _word(request, "text") if request.get("text") is not None else None
        handler._reply(200, book.keep(_word(request, "id"), text=text, kind=_some(request, "kind"), topic=_some(request, "topic"), by=signer(), allow=request.get("allow") is True))
    elif action == "keep-all":
        handler._reply(200, {"kept": book.keep_all(signer())})
    elif action == "decline":
        book.decline(_word(request, "id"))
        handler._reply(200, {"declined": True})
    elif action == "delete":
        book.delete(_word(request, "id"))
        handler._reply(200, {"deleted": True})
    elif action == "delete-all":
        if request.get("confirm") is not True:
            raise ValueError("Deleting every memory needs confirm")
        handler._reply(200, {"deleted": book.delete_all()})
    elif action == "switch":
        book.switch({"use": "paused"}.get(name := _word(request, "name", 40), name), _flag(request, "on") != (name == "use"))
        handler._reply(200, book.settings())
    elif action == "profile":
        if set(request) - {"call", "work", "style", "more", "on"}:
            raise ValueError("Unsupported fields")
        handler._reply(200, book.save_profile(request))
    elif action == "topic":
        handler._reply(200, book.change_topic(_word(request, "key", 40), title=_some(request, "title"), summary=_some(request, "summary"), by=signer()))
    elif action == "delete-topic":
        handler._reply(200, {"deleted": book.delete_topic(_word(request, "key", 40))})
    elif action == "delete-sensitive":
        if request.get("confirm") is not True:
            raise ValueError("Deleting them needs confirm")
        handler._reply(200, {"deleted": book.delete_sensitive()})
    elif action == "noticed":
        book.seen_notice()
        handler._reply(200, book.settings())
    elif action == "tidy":
        if _flag(request, "apply"):
            handler._reply(200, book.apply_tidy(signer(), [str(one) for one in request.get("delete") or []]))
        else:
            book.drop_tidy()
            handler._reply(200, {"dropped": True})
    elif action == "bring":
        handler._reply(200, book.bring(_word(request, "text", 200_000)))
    else:
        handler._reply(200, {"paused": book.pause(_flag(request, "paused"))})


def _permission(handler: Any, runtime: Any, action: str, request: dict[str, Any]) -> None:
    if action == "site":
        if runtime.browser is None:
            raise ValueError("Web pages are off, so there are no sites to set rules for")
        handler._reply(200, runtime.browser.rules.set(_word(request, "site", 300), _word(request, "rule"), signer()))
        return
    settings = chaser_home.load()
    if action == "tool":
        tool, on = _word(request, "tool", 200), _flag(request, "on")
        if runtime.toolbox.get(tool) is None:
            raise KeyError(tool)
        (runtime.toolbox.blocked.discard if on else runtime.toolbox.blocked.add)(tool)
        saved = set(settings.get("blocked_tools") or [])
        chaser_home.save({"blocked_tools": sorted(saved - {tool} if on else saved | {tool})})
    else:
        mode = _word(request, "mode")
        if mode not in {"own", "mine", "off"}:
            raise ValueError("The browser is one of: own, mine, off")
        chaser_home.save({"browser": {**(settings.get("browser") or {}), "mode": mode}})
    handler._reply(200, permissions(runtime))


def _schedule(handler: Any, runtime: Any, action: str, request: dict[str, Any]) -> None:
    if runtime.scheduler is None:
        handler._error(503, "schedules_off", "Schedules aren't running in this service")
        return
    store = runtime.scheduler.store
    if action == "add":
        # Standing grants are made in the terminal, where the tools they cover are spelled out. One made here always asks.
        row = store.add(when=_word(request, "when", 100), message=_word(request, "message"), name=str(request.get("name") or "")[:80], set_by=signer())
        handler._reply(201, {**row, "next_run_epoch": store.next_run(row)})
    elif action == "remove":
        handler._reply(200, {"removed": store.remove(_word(request, "id", 40))["id"]})
    else:
        handler._reply(200, store.set_enabled(_word(request, "id", 40), _flag(request, "on")))


def handle_post(handler: Any, runtime: Any, request: dict[str, Any]) -> None:
    route = urlsplit(handler.path).path
    area, _, action = route.rpartition("/")
    try:
        if route == f"{MEMORY}/take" and runtime.memory is not None:
            names = request.get("from")
            handler._reply(200, nearby.take(runtime.memory, names if isinstance(names, list) and all(isinstance(name, str) for name in names) else []))
        elif area == PROJECTS:
            chosen = request.get("folders")
            handler._reply(200, nearby.switch(_flag(request, "on"), chosen if isinstance(chosen, list) else None))
        elif area == MEMORY:
            _memory(handler, runtime, action, request)
        elif area == PERMISSIONS:
            _permission(handler, runtime, action, request)
        elif area == SCHEDULES:
            _schedule(handler, runtime, action, request)
        elif area == SUGGESTIONS:
            if runtime.memory is not None:
                runtime.memory.hide(_word(request, "key", 120))
            handler._reply(200, {"hidden": True})
        elif area == BROWSER:
            handler._reply(200, {"shown": runtime.browser is not None and runtime.browser.browser.show(_word(request, "session", 60))})
        elif route == HEAR:
            try:
                sound = base64.b64decode(_word(request, "sound", 8_000_000), validate=True)
            except binascii.Error as exc:
                raise ValueError("The recording wasn't readable") from exc
            handler._reply(200, voice.hear(sound, chaser_home.load()))
        elif action == "speak":
            speak = _word(request, "when")
            if speak not in voice.WHEN:
                raise ValueError(f"Speaking is one of: {', '.join(voice.WHEN)}")
            settings = chaser_home.load()
            chaser_home.save({"voice": {**(settings.get("voice") or {}), "speak": speak}})
            handler._reply(200, voice.status(chaser_home.load()))
        else:
            handler._send_body(200, voice.say(_word(request, "text", 20_000), chaser_home.load()), "audio/wav")
    except KeyError:
        handler._error(404, "not_found", "Not found")
    except SensitiveSubject as exc:
        handler._error(409, "sensitive", str(exc))
    except voice.VoiceProblem as exc:
        handler._error(422, "voice", str(exc))
    except (ValueError, OSError) as exc:
        handler._error(400, "invalid_input", str(exc))
