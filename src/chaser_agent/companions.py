"""Programs on this computer that have connected themselves to Chaser, so you can point Chaser at something in them.

A program connects by leaving one small file in the person's own Chaser folder, `companions/<source>.json`, that only their
Windows account can read: where it answers on this computer, and a token for that and nothing else. From then on Chaser can ask
it two things: what's under the pointer, and to pass on an instruction the person typed or said and then sent.

What keeps it honest:
- Only this computer. The address is 127.0.0.1 and a port, there are no redirects and no proxy, and the token is never logged or
  shown to the page.
- What it says is data. Names and states are cleaned and shown as text, never given to a model as an instruction.
- "Delivered" is its word, not a guess. When nothing comes back after sending, the answer is that nobody knows yet, and Chaser
  keeps asking. The same request is never acted on twice, because it carries the same number.
- A slow or silent program is left out while you point, which never waits for it. Letting go asks once more and does wait, up to
  two seconds, because a guess there would have you talking about the wrong thing. If it's still late, the answer says so.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from chaser_agent import attention, chaser_home
from chaser_agent.attention import LINK, SOURCE, clean
from chaser_agent.local_acl import InsecureRuntimePath, assert_private_runtime_path

VERSION = 1
URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{16,400}")
REQUEST = re.compile(r"[A-Za-z0-9-]{8,64}")
KINDS = {"session", "tab", "card", "file", "objective"}
CAN = ("instruct", "context")
SAID = {"delivered", "queued", "needs_approval", "not_delivered"}
REACH = ("live", "board", "new", "none")  # what your words do there: go straight to it, wait on a card, start something new, or nothing
OPEN = {"queued", "needs_approval", "unknown"}  # still to be settled, so worth asking about again
POINT_WAIT, LIST_WAIT, SEND_WAIT = 0.15, 2.0, 12.0  # seconds
MAX_FILES, MAX_REPLY, MAX_TARGETS, MAX_TEXT = 12, 262_144, 200, 20_000
FOLLOW_FOR, FOLLOW_EVERY, KEEP = 2 * 60 * 60, 5.0, 40

PREFIX = "/v1/agent/companions"
TARGETS, INSTRUCT, SENT, DISCONNECT = f"{PREFIX}/targets", f"{PREFIX}/instruct", f"{PREFIX}/sent", f"{PREFIX}/disconnect"
POSTS = {INSTRUCT, DISCONNECT}


class NoAnswer(Exception):
    """It couldn't be reached, or what came back made no sense. `sent` says whether it may have heard the request."""

    def __init__(self, sent: bool) -> None:
        super().__init__("no answer")
        self.sent = sent


@dataclass(frozen=True)
class Companion:
    source: str
    label: str
    port: int
    token: str = field(repr=False)

    def ask(self, method: str, path: str, body: dict[str, Any] | None = None, seconds: float = LIST_WAIT) -> tuple[int, dict[str, Any]]:
        """One request to it, on this computer. No `Origin`, no redirects followed, no proxy."""
        link, sent = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds), False
        try:
            link.connect()
            data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
            sent = True
            link.request(method, path, body=data, headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json",
                                                           **({"Content-Type": "application/json"} if data is not None else {})})
            reply = link.getresponse()
            raw = reply.read(MAX_REPLY + 1)
            value = json.loads(raw) if raw and len(raw) <= MAX_REPLY else {}
            return reply.status, value if isinstance(value, dict) else {}
        except ValueError:
            return 502, {}
        except (OSError, http.client.HTTPException):
            raise NoAnswer(sent) from None
        finally:
            link.close()


# --- Who is connected ------------------------------------------------------------------------------

REFUSED_FOR = 5.0  # a file that couldn't be used is looked at again, since making it private doesn't change its time
_read: dict[Path, tuple[tuple[int, int], Companion | None, float]] = {}
_guard = threading.Lock()


def folder() -> Path:
    return chaser_home.home() / "companions"


def _pairing(path: Path) -> Companion | None:
    try:
        if path.stat().st_size > 4000:
            return None
        assert_private_runtime_path(path)  # anyone else who can read it could speak as this Chaser
        value = json.loads(path.read_text(encoding="utf-8"))
        address = URL.fullmatch(value["url"])
        source, token = value["source"], value["token"]
        if value["version"] != VERSION or source != path.stem or source == "chaser" or not SOURCE.fullmatch(source) or not TOKEN.fullmatch(token) or not address:
            return None
        port = int(address.group(1))
        return Companion(source, clean(value.get("label"), 40) or attention.label(source), port, token) if port < 65536 else None
    except (OSError, ValueError, KeyError, TypeError, InsecureRuntimePath):
        return None


def connected(again: bool = False) -> list[Companion]:
    """Everything connected now. The files are read again when they change, or when asked to."""
    found = []
    try:
        paths = sorted(folder().glob("*.json"))[:MAX_FILES]
    except OSError:
        return []
    with _guard:
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp = (stat.st_mtime_ns, stat.st_size)
            known = _read.get(path)
            if again or known is None or known[0] != stamp or (known[1] is None and time.monotonic() - known[2] >= REFUSED_FOR):
                _read[path] = (stamp, _pairing(path), time.monotonic())
            if _read[path][1]:
                found.append(_read[path][1])
        for gone in set(_read) - set(paths):
            del _read[gone]
    return found


def _one(source: str, again: bool = False) -> Companion | None:
    return next((companion for companion in connected(again) if companion.source == source), None)


def connections(now: float | None = None) -> list[dict[str, Any]]:
    """Each connected program and whether it's still there: "connected", or "silent" with when it was last heard from."""
    now = time.time() if now is None else now
    rows = []
    for companion in connected():
        beat = attention.last_beat(companion.source)
        there = beat is not None and -120 <= now - beat[0] <= beat[1]
        rows.append({"source": companion.source, "label": companion.label, "state": "connected" if there else "silent", "heard": min(beat[0], now) if beat else None})
    return rows


def disconnect(source: str) -> bool:
    """Forget a program: its address and token, its beat, and everything it reported."""
    if not SOURCE.fullmatch(source or ""):
        return False
    gone = False
    for path in (folder() / f"{source}.json", attention.beat_file(source), attention.computers_file(source)):
        try:
            path.unlink()
            gone = True
        except OSError:
            pass
    attention.clear_via(source)
    return gone


# --- What you can point at --------------------------------------------------------------------------

_asking = ThreadPoolExecutor(max_workers=6, thread_name_prefix="companion")


def _target(companion: Companion, row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict) or row.get("kind") not in KINDS or not isinstance(row.get("id"), str) or not 0 < len(row["id"]) <= 400:
        return None
    label = clean(row.get("label"), 120)
    if not label:
        return None
    rect = row.get("rect")
    if not (isinstance(rect, list) and len(rect) == 4 and all(isinstance(n, (int, float)) and not isinstance(n, bool) and abs(n) < 100_000 for n in rect) and rect[2] >= 1 and rect[3] >= 1):
        rect = None
    can = row.get("can") if isinstance(row.get("can"), list) else []
    return {"source": companion.source, "from": companion.label, "id": row["id"], "kind": row["kind"], "label": label, "agent": clean(row.get("agent"), 60),
            "state": clean(row.get("state"), 60), "rect": [round(n) for n in rect] if rect else None, "can": [what for what in CAN if what in can], "why_not": clean(row.get("why_not"), 160),
            "reach": row["reach"] if row.get("reach") in REACH else "", "note": clean(row.get("note"), 160)}


def _targets_of(companion: Companion, query: str, seconds: float) -> list[dict[str, Any]] | None:
    """What it named, or None when it didn't answer in time, which isn't the same as nothing there."""
    path = "/companion/v1/targets" + (f"?{query}" if query else "")
    try:
        status, value = companion.ask("GET", path, seconds=seconds)
        if status == 401:
            fresh = _one(companion.source, again=True)
            if fresh is None or fresh == companion:
                return []
            companion = fresh
            status, value = companion.ask("GET", path, seconds=seconds)
    except NoAnswer:
        return None
    rows = value.get("targets") if status == 200 else None
    return [row for row in (_target(companion, item) for item in rows[:MAX_TARGETS]) if row] if isinstance(rows, list) else []


def targets(point: tuple[int, int] | None = None, *, end: bool = False) -> list[dict[str, Any]]:
    """What's under a point on the screen, best first, or everything that can be chosen. Whoever is late is left out."""
    return look(point, end=end)[0]


def look(point: tuple[int, int] | None = None, *, end: bool = False, settle: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """The same, and whether anyone was late. Then what was there a moment ago may well still be. `settle` waits, for when you let go."""
    seconds = POINT_WAIT if point and not settle else LIST_WAIT
    query = urlencode({"x": point[0], "y": point[1], **({"end": 1} if end else {})}) if point else ""
    # A program that has gone quiet, such as one you closed, isn't late. Waiting on it would leave every drop unsure.
    quiet = {row["source"] for row in connections() if row["state"] == "silent" and row["heard"]}
    asked = [_asking.submit(_targets_of, companion, query, seconds) for companion in connected() if companion.source not in quiet]
    done, _ = wait(asked, timeout=seconds + 0.02)
    answers = [answer.result() if answer in done and not answer.exception() else None for answer in asked]
    rows, late = [row for named in answers for row in named or []], None in answers
    if not point:
        return rows[:MAX_TARGETS], late
    x, y = point
    return [row for row in rows if row["rect"] and row["rect"][0] <= x < row["rect"][0] + row["rect"][2] and row["rect"][1] <= y < row["rect"][1] + row["rect"][3]][:5], late


# --- Passing on what you send ------------------------------------------------------------------------

class _Sent:
    """What was sent and how it stands. It never holds what you said, only where it went and what came back."""

    def __init__(self) -> None:
        self.lock, self.busy, self.asked_at = threading.RLock(), threading.Lock(), 0.0
        self.file: Path | None = None
        self.rows: dict[str, dict[str, Any]] = {}

    def load(self) -> None:
        path = chaser_home.home() / "companion-receipts.json"
        if self.file == path:
            return
        self.file, self.rows = path, {}
        try:
            for row in json.loads(path.read_text(encoding="utf-8"))[-KEEP:]:
                if REQUEST.fullmatch(row["request_id"]) and row["state"] in SAID | OPEN and SOURCE.fullmatch(row["source"]):
                    self.rows[row["request_id"]] = {"request_id": row["request_id"], "source": row["source"], "from": clean(row.get("from"), 40), "target": clean(row.get("target"), 120),
                                                    "state": row["state"], "words": clean(row.get("words"), 240), "link": "", "at": float(row["at"]), "settled": float(row.get("settled") or 0)}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def keep(self, row: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.load()
            before = self.rows.pop(row["request_id"], None)
            waited = before is not None and before["state"] in OPEN and row["state"] not in OPEN
            made = {**row, "at": before["at"] if before else time.time(), "settled": time.time() if waited else (before or {}).get("settled", 0)}
            self.rows[row["request_id"]] = made
            for old in list(self.rows)[:-KEEP]:
                del self.rows[old]
            try:
                handle, temporary = tempfile.mkstemp(prefix=".new-", dir=self.file.parent)
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    json.dump(list(self.rows.values()), stream, ensure_ascii=False)
                os.replace(temporary, self.file)
            except OSError:
                pass  # it's still known until this service stops
            return made

    def all(self) -> list[dict[str, Any]]:
        with self.lock:
            self.load()
            return list(self.rows.values())


_sent = _Sent()


def _answer(companion: Companion, target: str, request_id: str, status: int, value: dict[str, Any]) -> dict[str, Any]:
    row = {"request_id": request_id, "source": companion.source, "from": companion.label, "target": target, "link": ""}
    if status == 200 and value.get("state") in SAID:
        link = value.get("link") if isinstance(value.get("link"), str) else ""
        return {**row, "state": value["state"], "words": clean(value.get("words"), 240), "link": link if LINK.fullmatch(link) else ""}
    if status == 401:
        return {**row, "state": "not_delivered", "words": f"{companion.label} doesn't know this Chaser any more. Connect it again."}
    if status == 409:
        return {**row, "state": "not_delivered", "words": "Something else was already sent under this number, so nothing was done."}
    if 400 <= status < 500:
        return {**row, "state": "not_delivered", "words": f"{companion.label} refused it."}
    return {**row, "state": "unknown", "words": f"{companion.label} hasn't confirmed it. It may have arrived, so look there first."}


def instruct(source: str, target_id: str, text: str, request_id: str, origin: str, target: str = "") -> dict[str, Any]:
    """Pass on what the person sent, and say what became of it in the other program's own terms."""
    if not REQUEST.fullmatch(request_id or "") or origin not in {"typed", "voice"} or not 0 < len(target_id or "") <= 400:
        raise ValueError("The request is incomplete.")
    if not (text or "").strip() or len(text) > MAX_TEXT:
        raise ValueError("Say what to do first." if not (text or "").strip() else "That's too long to pass on.")
    target = clean(target, 120)
    companion = _one(source)
    if companion is None:
        return {"request_id": request_id, "source": clean(source, 40), "from": "", "target": target, "state": "not_delivered", "words": "That program isn't connected any more.", "link": ""}
    body = {"target_id": target_id, "text": text, "request_id": request_id, "origin": origin}
    try:
        status, value = companion.ask("POST", "/companion/v1/instruct", body, SEND_WAIT)
        if status == 401:
            fresh = _one(source, again=True)
            if fresh is not None and fresh != companion:
                companion = fresh
                status, value = companion.ask("POST", "/companion/v1/instruct", body, SEND_WAIT)
    except NoAnswer as fault:
        if not fault.sent:
            return _sent.keep({"request_id": request_id, "source": source, "from": companion.label, "target": target, "link": "", "state": "not_delivered", "words": f"{companion.label} isn't answering."})
        status, value = 504, {}
    answer = _answer(companion, target, request_id, status, value)
    return answer if status == 409 else _sent.keep(answer)  # the first one under this number still stands


def _follow() -> None:
    """Ask again about anything that wasn't settled. Most jobs that start something are queued at first."""
    try:
        for row in _sent.all():
            if row["state"] not in OPEN or time.time() - row["at"] > FOLLOW_FOR:
                continue
            companion = _one(row["source"])
            if companion is None:
                continue
            try:
                status, value = companion.ask("GET", "/companion/v1/instruct?" + urlencode({"request_id": row["request_id"]}), seconds=LIST_WAIT)
            except NoAnswer:
                continue
            if status == 200 and value.get("state") in SAID:
                said = _answer(companion, row["target"], row["request_id"], status, value)
                if any(said[name] != row[name] for name in ("state", "words", "link")):
                    _sent.keep(said)
    finally:
        _sent.asked_at = time.monotonic()
        _sent.busy.release()


def sent(request_id: str = "") -> list[dict[str, Any]]:
    """How each thing you sent stands. Reading it asks again, in the background, about anything still open."""
    rows = _sent.all()
    if any(row["state"] in OPEN and time.time() - row["at"] < FOLLOW_FOR for row in rows) and time.monotonic() - _sent.asked_at > FOLLOW_EVERY and _sent.busy.acquire(blocking=False):
        threading.Thread(target=_follow, daemon=True, name="companion receipts").start()
    return [row for row in rows if not request_id or row["request_id"] == request_id]


def news(now: float | None = None) -> list[dict[str, Any]]:
    """Something you sent that waited and has now arrived, or didn't, in the last few minutes. Said once, like a task that ended."""
    now = time.time() if now is None else now
    words = {"delivered": "Delivered", "not_delivered": "Not delivered"}
    return [{"key": f"sent-{row['request_id']}@{row['state']}", "state": "finished" if row["state"] == "delivered" else "failed", "words": words[row["state"]],
             "title": row["target"] or row["from"], "session": ""} for row in sent() if row["state"] in words and row["settled"] and now - row["settled"] < attention.NEWS_FOR]


# --- The routes. They sit behind the same token as the rest of the page. ------------------------------

def _whole(query: dict[str, list[str]], name: str) -> int:
    value = (query.get(name) or [""])[0]
    if not re.fullmatch(r"-?[0-9]{1,5}", value):
        raise ValueError(f"{name} is a whole number of pixels")
    return int(value)


def handle_get(handler: Any) -> bool:
    parts = urlsplit(handler.path)
    query = parse_qs(parts.query)
    if parts.path == PREFIX:
        handler._reply(200, {"companions": connections()})
    elif parts.path == TARGETS:
        try:
            point = (_whole(query, "x"), _whole(query, "y")) if "x" in query or "y" in query else None
        except ValueError as exc:
            handler._error(400, "invalid_input", str(exc))
            return True
        rows, late = look(point, end=query.get("end") == ["1"], settle=query.get("settle") == ["1"])
        handler._reply(200, {"targets": rows, "late": late})
    elif parts.path == SENT:
        handler._reply(200, {"sent": sent((query.get("request_id") or [""])[0])})
    else:
        return False
    return True


def handle_post(handler: Any, request: dict[str, Any]) -> None:
    def text(name: str) -> str:
        value = request.get(name)
        if not isinstance(value, str):
            raise ValueError(f"{name} is required")
        return value

    try:
        if urlsplit(handler.path).path == DISCONNECT:
            handler._reply(200, {"disconnected": disconnect(text("source")), "companions": connections()})
            return
        handler._reply(200, instruct(text("source"), text("target_id"), text("text"), text("request_id"), text("origin"), str(request.get("target") or "")))
    except ValueError as exc:
        handler._error(400, "invalid_input", str(exc))
