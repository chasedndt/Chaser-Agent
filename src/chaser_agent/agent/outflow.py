"""Before something leaves this computer: does it carry the person's own information, on behalf of a page?

A web page, a mail or a tool's reply can tell the model to put private words into an address or a search box. The
model can't be relied on to notice, so this doesn't ask it, and doesn't try to recognise an attack. It looks at the
call itself. Once a task has read something from outside, a call that sends words out waits for a person's yes when
those words came from their own notes, files or tools, or when they are a long code nobody showed it.

This is Meta's "Rule of Two" (October 2025) applied to one call: outside text, private information and a way out are
never all three used together without a person. It holds whatever the saved rules, bypass mode or a schedule allow.

It can't see information that has been reworded, translated, or sent a few letters at a time.
"""

from __future__ import annotations

import base64
import binascii
import re
import urllib.parse
from collections.abc import Iterable
from typing import Any

from chaser_agent.agent.events import SECRET_SHAPES

WAYS_OUT = {"web_fetch": ("url",), "browser_open": ("url",), "browser_type": ("text",)}
OUTSIDE = ("web_", "browser_", "mcp_")
MIN_WORD = 4  # shorter ones ("the", "2nd") are everywhere
MIN_NUMBER = 4
LONG_CODE = 16  # nobody types one of these; a year, a price or a post code is shorter
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _words(text: str) -> set[str]:
    return {word for word in (match.group().casefold() for match in _WORD.finditer(text)) if len(word) >= (MIN_NUMBER if word.isdecimal() else MIN_WORD)}


def _leaving(tool: str, args: dict[str, Any]) -> str | None:
    """The words this call would send off the computer, or None when it sends none."""
    if tool.startswith("mcp_"):
        return " ".join(_flat(args))
    if tool not in WAYS_OUT:
        return None
    return " ".join(str(args.get(name) or "") for name in WAYS_OUT[tool])


def _site(address: str) -> str:
    """The part of a site's name that had to be bought beforehand. Anything in front of it can be made up on the spot."""
    labels = (urllib.parse.urlsplit(address).hostname or "").split(".")
    return ".".join(labels[-3:] if len(labels) > 2 and len(labels[-1]) == 2 and len(labels[-2]) <= 3 else labels[-2:])


def _flat(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield str(name)
            yield from _flat(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flat(item)
    elif value is not None:
        yield str(value)


def _unwrapped(text: str) -> str:
    """The text, and what is inside it if it was percent-coded, hex or base64."""
    seen = [text]
    plain = urllib.parse.unquote_plus(urllib.parse.unquote_plus(text))
    if plain != text:
        seen.append(plain)
    for code in re.findall(r"[A-Za-z0-9+/_-]{8,}={0,2}", plain):
        for read in (lambda c: base64.b64decode(c.replace("-", "+").replace("_", "/") + "=" * (-len(c) % 4), validate=True), bytes.fromhex):
            try:
                inside = read(code).decode("utf-8")
            except (binascii.Error, ValueError):
                continue
            if inside.isprintable():
                seen.append(inside)
    return "\n".join(seen)


def reason(tool: str, args: dict[str, Any], transcript: list[dict[str, Any]], private: Iterable[str] | None = ()) -> str | None:
    """Why this call must wait for a person, or None when it may go by the usual rules.

    `private` is what the task was given from memory and About you, which isn't in the transcript. None means it couldn't be
    read back, so nothing can be checked against it.
    """
    leaving = _leaving(tool, args)
    if not leaving:
        return None
    said, shown, own, outside = [], [], list(private or ()), False
    for entry in transcript:
        text = str(entry.get("text") or "")
        if entry.get("from_agent"):
            outside = True  # another agent may be passing on what a page told it
        elif entry["role"] in {"user", "human_answer"}:
            said.append(text)
        elif entry["role"] == "observation" and entry.get("status") == "ok":
            source = str(entry.get("tool") or "")
            outside = outside or source.startswith(OUTSIDE)
            (shown if source.startswith(("web_", "browser_")) else own).append(text)  # a connected tool reads their mail as well as strangers'
    if not outside:
        return None
    if SECRET_SHAPES.search(_unwrapped(leaving)):
        return "It carries what looks like a key or password"
    if tool != "browser_type" and any(leaving in text for text in (*said, *shown)):
        return None  # an address the person gave, or a link that was on the page as it is
    known = _words("\n".join(said)) | _words("\n".join(shown))
    if tool != "browser_type":
        known |= _words(_site(leaving))
    carried = _words(_unwrapped(leaving)) - known
    mine = sorted(carried & _words("\n".join(own)), key=len, reverse=True)
    if mine:
        return f"It would send “{mine[0][:40]}” from your own information, and this task has read something from outside"
    if private is None and carried:
        return "It couldn't be checked against your saved memories, and this task has read something from outside"
    if any(len(word) >= LONG_CODE and re.search(r"\d", word) for word in carried):
        return "It would send a long code that you didn't give and no page showed, and this task has read something from outside"
    return None
