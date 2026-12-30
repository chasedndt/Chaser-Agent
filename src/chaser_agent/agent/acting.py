"""What one exact action would really touch, whether that changed since a person said yes, and who asked.

An approval used to cover the words of a request: the tool and its arguments. The same words can lead somewhere else
by the time they're acted on. A contact's address is edited, a file is saved again, a sign-in is swapped. So a tool
can say where a call would really go (`AgentTool.resolve`), the yes covers that too, and it's worked out again and
compared right before the action runs.

Names here are what people typed. Chaser's service has one key, so it can't prove who is behind a name. Anything that
compares names says so, and nothing here calls that a control.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

UNNAMED = "local_operator"
NAMES_ONLY = "Names are as typed. Chaser has one key for everyone who uses it, so it can't prove who said yes, or that it was a person."
KEY_FILES = ("control-token", "reasoner-token")
MAX_FILES = 20
_WHERE_SIGNED = re.compile(r"\s*\([^()]*\)\s*$")
_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class Carried:
    """One thing an action takes with it: a message, a filled-in field, a file. `shown` is for the person; the hash is what's compared."""

    what: str
    sha256: str
    shown: str = ""


@dataclass(frozen=True)
class Target:
    """Where one exact call would go if it ran now: who or what receives it, as which account, carrying what."""

    to: tuple[str, ...] = ()
    account: str = ""
    carries: tuple[Carried, ...] = ()
    # Set when this says everything the call would do, so another call with other arguments but the same target would do it again.
    whole: bool = False

    def as_record(self) -> dict[str, Any]:
        return {"to": list(self.to), "account": self.account, **({"whole": True} if self.whole else {}),
                "carries": [{"what": one.what, "sha256": one.sha256, **({"shown": one.shown} if one.shown else {})} for one in self.carries]}


def digest_of(content: str | bytes) -> str:
    return hashlib.sha256(content.encode("utf-8") if isinstance(content, str) else content).hexdigest()


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _local_file(text: str) -> Path | None:
    """The file on this computer a string names in full, or None. A network address is never opened: just looking at one signs in to it."""
    if len(text) > 1000 or "\n" in text or text.startswith(("\\\\", "//")):
        return None
    if not (_DRIVE_PATH.match(text) if os.name == "nt" else text.startswith("/")):
        return None
    try:
        found = Path(text).resolve()
        return found if not str(found).startswith("\\\\") and found.is_file() else None
    except (OSError, ValueError):
        return None


def files_named(args: dict[str, Any]) -> tuple[Carried, ...]:
    """Every file on this computer the arguments name in full, with its contents' hash, so a file saved again after a yes is noticed."""
    found: dict[str, Carried] = {}
    for text in _strings(args):
        path = _local_file(text)
        if path is not None and str(path) not in found and len(found) < MAX_FILES:
            with path.open("rb") as stream:
                found[str(path)] = Carried(str(path), hashlib.file_digest(stream, "sha256").hexdigest())
    return tuple(found.values())


def names_own_key(args: dict[str, Any]) -> bool:
    """Whether a call names one of the files that hold this service's own keys. Whoever has the first can say yes to anything."""
    for text in _strings(args):
        folder, slash, name = text.strip().replace("\\", "/").rpartition("/")
        if slash and name.split(":")[0].rstrip(" .").casefold() in KEY_FILES:
            return True
    return False


def approval_digest(tool_id: str, args: dict[str, Any], target: dict[str, Any] | None) -> str:
    """The exact thing a person approves: the tool, its arguments and where they lead. With no target it's the digest used before targets."""
    canonical = {"tool": tool_id, "args": args, **({"target": target} if target else {})}
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def action_key(tool_id: str, args: dict[str, Any], target: dict[str, Any] | None) -> str:
    """The same for two calls that would do the same thing again, whichever account they use."""
    if target and target.get("whole"):
        carried = [[one["what"], one["sha256"]] for one in target["carries"]]
        return digest_of(json.dumps([tool_id, target["to"], carried], ensure_ascii=False))
    return approval_digest(tool_id, args, None)


def differences(before: dict[str, Any] | None, now: dict[str, Any] | None) -> list[dict[str, str]]:
    """What changed between the yes and now, as rows of {what, was, now} for a person."""
    if before == now:
        return []
    if before is None:
        return [{"what": "Where it goes", "was": "not recorded when you were asked", "now": ", ".join((now or {})["to"]) or "recorded now"}]
    now = now or {"to": [], "account": "", "carries": []}
    rows = []
    if before["to"] != now["to"]:
        rows.append({"what": "Goes to", "was": ", ".join(before["to"]) or "nobody", "now": ", ".join(now["to"]) or "nobody"})
    if before["account"] != now["account"]:
        rows.append({"what": "Sent as", "was": before["account"] or "not known", "now": now["account"] or "not known"})
    earlier, later = ({one["what"]: one for one in side["carries"]} for side in (before, now))
    for what in [*earlier, *(name for name in later if name not in earlier)]:
        old, new = earlier.get(what), later.get(what)
        if old and new and old["sha256"] == new["sha256"]:
            continue
        rows.append({"what": what, "was": _carried(old, "as you saw it"), "now": _carried(new, "different contents")})
    return rows or [{"what": "The request", "was": "as you saw it", "now": "different"}]


def _carried(one: dict[str, Any] | None, otherwise: str) -> str:
    return "not there" if one is None else f"“{one['shown']}”" if one.get("shown") else otherwise


def change_words(change: dict[str, str]) -> str:
    return f"{change['what']}: was {change['was']}, now {change['now']}"


# --- An outcome nobody can be sure of --------------------------------------------------------------------------------

UNSURE = "Not sure it went"


def broke_off(problem: BaseException | None) -> bool:
    """Whether an error means the line went dead partway, so the other side may still have done it. A refused connection never got that far."""
    seen: set[int] = set()
    while problem is not None and id(problem) not in seen:
        seen.add(id(problem))
        if isinstance(problem, ConnectionRefusedError):
            return False
        if isinstance(problem, (TimeoutError, ConnectionError)):
            return True
        reason = getattr(problem, "reason", None)  # urllib keeps the real fault here
        problem = reason if isinstance(reason, BaseException) else problem.__cause__
    return False


def to_check(target: dict[str, Any] | None, said: str = "") -> str:
    """What the person should look at, since Chaser can't find out."""
    if said:
        return said
    where = ", ".join((target or {}).get("to") or [])
    return f"Look at {where} to see whether it's there." if where else "Look where it would have ended up to see whether it's there."


# --- Who asked, and who said yes ---------------------------------------------------------------------------------------

def plain_name(name: Any) -> str:
    """A signature without where it was signed: "Chase (HUD)" and "chase (Telegram)" are one name. Empty when nobody is named."""
    text = " ".join(str(name or "").split())
    while (shorter := _WHERE_SIGNED.sub("", text)) != text:
        text = shorter
    return "" if text.casefold() == UNNAMED else text


def asker_words(askers: list[dict[str, str]]) -> str:
    """Who asked, for a person to read."""
    words = {"agent": "{}, another agent", "schedule": "the schedule {}"}
    said = [words.get(one["kind"], "{}").format(one["name"]) + (f", set by {one['set_by']}" if one.get("set_by") else "")
            if one["name"] else "someone who gave no name" for one in askers]
    return " and ".join(dict.fromkeys(said))


def cant_approve(askers: list[dict[str, str]], decided_by: str) -> str | None:
    """Why this name can't say yes when the approver has to be someone else, or None. Going by names alone, which prove nothing."""
    approver = plain_name(decided_by)
    # Whoever set a schedule asked for what it does, so its own name isn't enough.
    names = [plain_name(one.get("set_by") if one["kind"] == "schedule" else one["name"]) for one in askers]
    if not approver:
        return "Someone other than the person who asked has to say yes, and this yes has no name on it. Set your name in Settings first."
    if not names or "" in names:
        return "Someone other than the person who asked has to say yes, and nobody gave their name when they asked, so Chaser can't tell. Say no, and ask again with a name."
    if approver.casefold() in (name.casefold() for name in names):
        return f"{approver} asked for this, so someone else has to say yes to it."
    return None
