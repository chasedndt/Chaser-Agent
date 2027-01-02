"""Quiet peer-to-peer Chaser awareness & ChaseOS Multi-Sync advisor.

Gives Chaser Agent genuine awareness of peer Chaser instances on other computers
(online, idle, or offline — quietly, with zero offline spam), surfaces ChaseOS
Multi-Sync and Knowledge Graph consolidation opportunities directly inside Chaser's
HUD, and relays safe autonomous orchestration actions to Personal Command while
strictly keeping all hard human approval gates intact.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from chaser_agent import __version__, attention

PREFIX = "/v1/agent/fleet"
ACT = f"{PREFIX}/act"
POSTS = frozenset({ACT})
PEER_STALE_MINUTES = 12.0
PC_PORTS = (4320, 4327)
FRESH_FOR = 10.0  # seconds one reading is shown before the next is made, behind it
HELPERS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "hermes": "Hermes", "chaser": "Chaser"}  # who can be given a job on another computer


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _this_host() -> str:
    return (os.environ.get("COMPUTERNAME") or socket.gethostname() or "THIS-COMPUTER").strip().upper()[:40]


def _exchange_root() -> Path | None:
    env = os.environ.get("CHASEOS_EXCHANGE", "").strip()
    candidates = [Path(env)] if env else []
    candidates.extend([
        Path.home() / "Documents" / "ChaseOS Exchange",
        Path("D:/ChaseOS/exchange"),
    ])
    existing = [p for p in candidates if p.is_dir()]
    return next((p for p in existing if (p / "bus").is_dir() or (p / "shared-records").is_dir()), existing[0] if existing else None)


def _http_json(url: str, timeout: float = 0.8, headers: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any] | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers = {"Accept": "application/json", "User-Agent": f"ChaserAgent/{__version__}"}
        if data is not None:
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, headers=req_headers, method="POST" if data is not None else "GET")
        with opener.open(req, timeout=timeout) as resp:
            if 200 <= getattr(resp, "status", 200) < 300:
                parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
                return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
    return None


def _personal_command_session() -> tuple[int | None, str]:
    for port in PC_PORTS:
        boot = _http_json(f"http://127.0.0.1:{port}/api/bootstrap", timeout=0.9)
        if boot and boot.get("token"):
            return port, str(boot["token"])
    return None, ""


def write_local_beacon(runtime: Any = None, port: int | None = None, *, state: str = "online") -> Path | None:
    """Write this host's Chaser peer beacon to shared-records/<HOST>/chaser-peer.json (quiet, atomic)."""
    ex = _exchange_root()
    if not ex:
        return None
    host = _this_host()
    dest = ex / "shared-records" / host / "chaser-peer.json"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        active_sessions = 0
        if runtime is not None:
            try:
                active_sessions = len(runtime.list_sessions())
            except Exception:
                active_sessions = 0
        payload = {
            "schema": "chaseos.chaser-peer.v1",
            "host": host,
            "at": _now_iso(),
            "state": state,
            "word": "Online" if state == "online" else "Switched off",
            "version": __version__,
            "port": port,
            "tier": "Chaser 24/7 Orchestrator",
            "quiet_offline_awareness": True,
            "sessions_count": active_sessions,
        }
        fd, tmp = tempfile.mkstemp(prefix=".chaser-peer-", suffix=".tmp", dir=dest.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, dest)
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise
        return dest
    except OSError:
        return None


def _read_exchange_peers(host: str) -> list[dict[str, Any]]:
    ex = _exchange_root()
    if not ex:
        return []
    sr = ex / "shared-records"
    if not sr.is_dir():
        return []
    now = _now_utc()
    out: list[dict[str, Any]] = []
    for folder in sorted(sr.iterdir()):
        if not folder.is_dir():
            continue
        peer_host = folder.name.upper()
        if peer_host == host:
            continue
        peer_data: dict[str, Any] = {}
        bp = folder / "chaser-peer.json"
        if bp.is_file():
            try:
                raw = json.loads(bp.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    peer_data.update(raw)
            except (OSError, ValueError):
                pass
        now_file = folder / "now.json"
        if now_file.is_file():
            try:
                outer = json.loads(now_file.read_text(encoding="utf-8-sig"))
                inner = json.loads(outer["text"]) if isinstance(outer.get("text"), str) else outer
                at_str = inner.get("at") or peer_data.get("at")
                body = inner.get("body") if isinstance(inner.get("body"), dict) else {}
                ch_peer = body.get("chaser_peer") if isinstance(body.get("chaser_peer"), dict) else {}
                agents = body.get("agents") or []
                ch_agent = next((a for a in agents if isinstance(a, dict) and a.get("id") == "chaser"), None)
                if at_str and (not peer_data.get("at") or str(at_str) > str(peer_data["at"])):
                    peer_data["at"] = at_str
                if ch_peer:
                    peer_data.setdefault("version", ch_peer.get("version") or "")
                    peer_data.setdefault("tier", ch_peer.get("tier") or "")
                    peer_data.setdefault("orchestrator_mode", ch_peer.get("orchestrator_mode") or "autonomous_safe")
                if ch_agent and not peer_data.get("state"):
                    peer_data["state"] = ch_agent.get("state") or "offline"
                peer_data["sessions_count"] = len(body.get("sessions") or [])
                peer_data["kg"] = body.get("kg") if isinstance(body.get("kg"), dict) else None
            except (OSError, ValueError):
                pass
        at_dt = _parse_iso(peer_data.get("at"))
        age_min = round(max(0.0, (now - at_dt).total_seconds() / 60.0), 1) if at_dt else None
        stale = age_min is None or age_min > PEER_STALE_MINUTES
        told = str(peer_data.get("state") or "online")
        state = "offline" if stale or told == "off" else told
        word = "Chaser is switched off" if told == "off" and not stale else "Offline (quiet)" if state == "offline" else ("Online" if state == "online" else "Idle")
        out.append({
            "host": peer_host,
            "this": False,
            "state": state,
            "word": word,
            "version": str(peer_data.get("version") or ""),
            "age_minutes": age_min,
            "last_heard": peer_data.get("at") or "",
            "sessions_count": int(peer_data.get("sessions_count") or 0),
            "kg": peer_data.get("kg"),
        })
    return out


def fleet_snapshot(runtime: Any = None, port: int | None = None) -> dict[str, Any]:
    """Return Chaser Agent's live Multi-Sync fleet view (backed by Personal Command when live, else Exchange beacons)."""
    write_local_beacon(runtime, port=port)
    pc_port, pc_tok = _personal_command_session()
    if pc_port and pc_tok:
        pc_fleet = _http_json(
            f"http://127.0.0.1:{pc_port}/api/chaser/fleet",
            timeout=2.5,
            headers={"X-ChaseInTech-Token": pc_tok},
        )
        if pc_fleet and isinstance(pc_fleet.get("peers"), list):
            return {
                **pc_fleet,
                "chaseos_connected": True,
                "chaseos_port": pc_port,
                "local_chaser_version": __version__,
            }

    return _standalone(runtime)


def _standalone(runtime: Any = None) -> dict[str, Any]:
    """With Personal Command closed or not there: read straight from the synced folder. It asks nothing over the network."""
    host = _this_host()
    peers = [
        {
            "host": host,
            "this": True,
            "state": "online",
            "word": "Online",
            "version": __version__,
            "age_minutes": 0.0,
            "last_heard": _now_iso(),
            "sessions_count": len(runtime.list_sessions()) if runtime is not None else 0,
        },
        *_read_exchange_peers(host),
    ]
    advisories: list[dict[str, Any]] = []
    ex = _exchange_root()
    if ex:
        inbox = ex / "kg-inbox"
        pending = sum(
            len([f for f in d.glob("*.json") if not f.name.endswith(".receipt.json")])
            for d in inbox.iterdir()
            if d.is_dir() and not d.name.startswith("_")
        ) if inbox.is_dir() else 0
        if pending > 0:
            advisories.append({
                "id": "kg-drain-inbox",
                "severity": "action",
                "title": f"{pending} peer Knowledge Graph capture{'s' if pending != 1 else ''} waiting in kg-inbox",
                "detail": "Open Personal Command or run a Master KG sync to ingest them into the unified Knowledge Graph.",
                "action": "drain_kg_inbox",
            })
        for p in peers:
            kg = p.get("kg")
            if isinstance(kg, dict) and kg.get("separate_local_db"):
                advisories.append({
                    "id": f"kg-merge-{p['host'].lower()}",
                    "severity": "attention",
                    "title": f"Separate Knowledge Graph found on {p['host']} — merge into unified Master KG",
                    "detail": "Consolidate peer deltas through kg-inbox so all computers share one Master Knowledge Graph.",
                    "action": "drain_kg_inbox",
                })
    offline_peers = [p for p in peers if not p.get("this") and p.get("state") == "offline"]
    if offline_peers:
        names = ", ".join(p["host"] for p in offline_peers)
        advisories.append({
            "id": "peer-offline-quiet",
            "severity": "quiet",
            "title": f"Quiet awareness: {names} offline right now",
            "detail": "No offline alert spam. Multi-sync resumes automatically once it checks back in.",
            "action": "none",
        })
    return {
        "schema": "chaseos.chaser-fleet.v1",
        "at": _now_iso(),
        "host": host,
        "chaseos_connected": False,
        "chaseos_port": None,
        "local_chaser_version": __version__,
        "summary": {
            "total_computers": len(peers),
            "online_computers": sum(1 for p in peers if p.get("state") == "online"),
            "offline_computers": len(offline_peers),
            "shared_sessions": sum(int(p.get("sessions_count") or 0) for p in peers),
            "advisory_count": sum(1 for a in advisories if a.get("severity") != "quiet"),
            "quiet_offline_awareness": True,
            "hard_gates_enforced": True,
        },
        "peers": peers,
        "timeline": [],
        "advisories": advisories,
    }


class _Reading:
    """The last reading, given at once. The next is made behind it: asking Personal Command can take seconds on a busy computer,
    and the page used to wait for it every time it looked."""

    def __init__(self) -> None:
        self.found: dict[str, Any] | None = None
        self.at = 0.0
        self.busy = threading.Lock()

    def current(self, runtime: Any, port: int | None) -> dict[str, Any]:
        if (self.found is None or time.monotonic() - self.at > FRESH_FOR) and self.busy.acquire(blocking=False):
            threading.Thread(target=self._again, args=(runtime, port), daemon=True, name="chaser-multi-sync").start()
        found = self.found
        return found if found is not None else {**_standalone(runtime), "checking": True}

    def _again(self, runtime: Any, port: int | None) -> None:
        try:
            self.found = fleet_snapshot(runtime, port=port)
        except Exception:  # noqa: BLE001 - one bad reading leaves the last one standing
            pass
        finally:
            self.at = time.monotonic()
            self.busy.release()

    def forget(self) -> None:
        self.at = 0.0


reading = _Reading()


def _send(port: int, token: str, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Ask Personal Command to do something, and pass on its own reason when it says no."""
    asked = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                   headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"ChaserAgent/{__version__}", "X-ChaseInTech-Token": token})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=timeout) as reply:
            found = json.loads(reply.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as refused:
        try:
            why = json.loads(refused.read(4000).decode("utf-8", errors="replace")).get("error")
        except (OSError, ValueError, AttributeError):
            why = None
        raise ValueError(attention.clean(why, 300) if isinstance(why, str) and why.strip() else "Personal Command didn't take it.") from refused
    except (OSError, ValueError) as problem:
        raise ValueError("Personal Command took too long to answer, so look there before trying again.") from problem
    if not isinstance(found, dict):
        raise ValueError("Personal Command could not complete that fleet action.")
    return found


def give(request: dict[str, Any]) -> dict[str, Any]:
    """A job for an agent on one of your computers, by your press. It goes on the Agent Board, where approvals stay what they were."""
    words, where, who = " ".join(str(request.get("goal") or "").split()), str(request.get("target_host") or "").strip().upper(), str(request.get("harness") or "claude")
    if not words:
        raise ValueError("Say what needs doing.")
    if len(words) > 3000:
        raise ValueError("That's too long to send. Put the detail in a file and name it.")
    if not attention.COMPUTER.fullmatch(where):
        raise ValueError("Choose the computer.")
    if who not in HELPERS:
        raise ValueError("Choose which AI should do it.")
    port, token = _personal_command_session()
    if not port or not token:
        raise ValueError("Open Personal Command on this computer first. It carries jobs between your computers.")
    title = attention.clean(request.get("title"), 90) or (words if len(words) <= 90 else words[:89].rsplit(" ", 1)[0] + "…")
    found = _send(port, token, "/api/chaser/orchestrator/dispatch", {"title": title, "goal": words, "harness": who, "target_host": where}, 20.0)
    sent = found.get("bus")
    there = where == _this_host() or (isinstance(sent, dict) and sent.get("sent") is True)
    return {**found, "words": f"{title} is on the Agent Board for {HELPERS[who]}" + (f" on {where}." if there else f", but word of it couldn't be sent to {where}. It will see it when its board next syncs.")
            + " Posting, spending and signing in still need your yes."}


def act(request: dict[str, Any]) -> dict[str, Any]:
    """Relay a safe fleet orchestration action to Personal Command (never bypasses hard approval gates)."""
    action = str(request.get("action") or "tick").strip()
    if action == "dispatch":
        return give(request)
    port, token = _personal_command_session()
    if not port or not token:
        raise ValueError("Personal Command is not running on this computer; open it to run fleet actions.")
    return _send(port, token, "/api/chaser/orchestrator/tick", {"action": action}, 25.0)


def handle_get(handler: Any, runtime: Any) -> bool:
    path = handler.path.split("?", 1)[0]
    if path != PREFIX:
        return False
    port = getattr(handler.server, "server_port", None)
    handler._reply(200, reading.current(runtime, port))
    return True


def handle_post(handler: Any, request: dict[str, Any]) -> bool:
    path = handler.path.split("?", 1)[0]
    if path != ACT:
        return False
    try:
        done = act(request)
        reading.forget()
        handler._reply(200, done)
    except ValueError as err:
        handler._error(400, "fleet_action_failed", str(err))
    return True
