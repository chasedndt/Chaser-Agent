"""Is there a newer Chaser? Asked of the public release page once a day, unless the person turns it off.

The question carries nothing about the person or this computer, not even which version is here. Nothing is downloaded or
installed: Chaser says a new version is out and links to it, and the person does the rest.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from chaser_agent import __version__, attention, chaser_home

ASK = "https://api.github.com/repos/chasedndt/Chaser-Agent/releases/latest"
PAGE = "https://github.com/chasedndt/Chaser-Agent/releases/tag/v"
PREFIX = "/v1/agent/updates"
EVERY, AGAIN = 24 * 60 * 60, 60 * 60  # seconds: between questions, and after one that got no answer
VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
MAX_REPLY = 1_000_000
_lock, _busy = threading.RLock(), threading.Lock()


def on() -> bool:
    return chaser_home.load().get("updates") is not False


def switch(wanted: bool) -> bool:
    chaser_home.save({"updates": wanted})
    return wanted


def _numbers(version: Any) -> tuple[int, ...]:
    found = VERSION.fullmatch(version) if isinstance(version, str) else None
    return tuple(int(part) for part in found.groups()) if found else ()


def _file():
    return chaser_home.home() / "updates.json"


def _kept() -> dict[str, Any]:
    try:
        value = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _keep(value: dict[str, Any]) -> None:
    target = _file()
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".new-", dir=target.parent)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream)
    os.replace(temporary, target)


def _fetch() -> str:
    """The newest public version, such as 0.2.1. Only its number is believed, so the link is always one Chaser made."""
    request = urllib.request.Request(ASK, headers={"User-Agent": "Chaser", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=20) as reply:
        value = json.loads(reply.read(MAX_REPLY))
    numbers = _numbers(value.get("tag_name")) if isinstance(value, dict) else ()
    if not numbers:
        raise ValueError("no version")
    return ".".join(map(str, numbers))


def ask(now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    try:
        latest, fault = _fetch(), ""
    except (OSError, ValueError, urllib.error.URLError):
        latest, fault = "", "The release page didn't answer"
    with _lock:
        kept = _kept()
        kept.update(tried=now, fault=fault, **({"latest": latest, "asked": now} if latest else {}))
        _keep(kept)
    return view()


def _due(kept: dict[str, Any], now: float) -> bool:
    tried = kept.get("tried")
    return not isinstance(tried, (int, float)) or not 0 <= now - tried < (AGAIN if kept.get("fault") else EVERY)


def _ask_quietly() -> None:
    try:
        ask()
    except OSError:
        pass  # it couldn't be kept, so it's asked again later
    finally:
        _busy.release()


def view() -> dict[str, Any]:
    kept = _kept()
    latest = kept.get("latest") if _numbers(kept.get("latest")) else ""
    newer = bool(latest) and _numbers(latest) > _numbers(__version__)
    return {"on": on(), "version": __version__, "latest": latest, "newer": newer, "link": PAGE + latest if newer else "", "asked": kept.get("asked") or 0, "fault": kept.get("fault") or ""}


def news(now: float | None = None) -> list[dict[str, str]]:
    """Says a new version is out, once for each version. Reading it asks again in the background when a day has passed, but
    never before setup is finished."""
    now = time.time() if now is None else now
    if not on():
        return []
    if chaser_home.load().get("onboarded_at") and _due(_kept(), now) and _busy.acquire(blocking=False):
        threading.Thread(target=_ask_quietly, daemon=True, name="updates").start()
    found = view()
    if not found["newer"]:
        return []
    with _lock:
        kept = _kept()
        if kept.get("told") != found["latest"]:
            kept.update(told=found["latest"], told_at=now)
            _keep(kept)
    if not 0 <= now - kept.get("told_at", 0) < attention.NEWS_FOR:
        return []
    return [{"key": f"update-{found['latest']}", "state": "finished", "words": "New version", "title": f"Chaser {found['latest']} is out. Get it from Settings, About", "session": ""}]


def handle_get(handler: Any) -> bool:
    if urlsplit(handler.path).path != PREFIX:
        return False
    handler._reply(200, view())
    return True


def handle_post(handler: Any, request: dict[str, Any]) -> None:
    """{on} turns the daily question on or off. {now: true} asks straight away, because the person pressed it."""
    if isinstance(request.get("on"), bool):
        switch(request["on"])
        handler._reply(200, view())
    elif request.get("now") is True:
        handler._reply(200, ask())
    else:
        handler._error(400, "invalid_input", "on or now is required")
