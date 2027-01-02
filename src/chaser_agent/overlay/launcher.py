"""Starting the overlay and sending it commands. The token never appears on a command line.

The overlay program asks for the connection itself (`connect`), over a pipe only it reads. Commands go
the other way, over a named pipe only this Windows account can open; they move the window and nothing else.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from chaser_agent import chaser_home, gateway_service, setup_checks
from chaser_agent.agent.events import with_io_retry
from chaser_agent.local_acl import read_private_control_token
from chaser_agent.overlay import build as builder

APP_FOLDER = "overlay-app"
EXE_ENV = "CHASER_OVERLAY_EXE"
LEVELS = ("rest", "mini", "icon", "side", "bar", "panel", "full")
START_WAIT = 180  # a busy computer can take over a minute to start the service, and the window says so meanwhile


def program() -> Path:
    return Path(os.environ[EXE_ENV]) if os.environ.get(EXE_ENV) else chaser_home.home() / APP_FOLDER / builder.EXE


def channel(home: Path | None = None) -> str:
    """One overlay per settings folder. The program works this name out the same way (Options.Channel)."""
    folder = os.path.abspath(str(home or chaser_home.home())).rstrip("\\/")
    return "chaser-overlay-" + hashlib.sha256(folder.lower().encode("utf-8")).hexdigest()[:16]


def send(command: dict[str, Any], *, wait: float = 0) -> dict[str, Any] | None:
    """One command to the running overlay, or None if there isn't one."""
    if os.name != "nt":
        return None
    deadline = time.monotonic() + wait
    while True:
        try:
            with open(rf"\\.\pipe\{channel()}", "r+b", buffering=0) as pipe:
                pipe.write(json.dumps(command).encode("utf-8") + b"\n")
                reply = b""
                while not reply.endswith(b"\n") and (part := pipe.read(4096)):
                    reply += part
                value = json.loads(reply.decode("utf-8"))
                return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.2)


def held_keys() -> dict[str, str]:
    """The shortcuts the running overlay is holding, by name."""
    keys = (send({"do": "status"}) or {}).get("keys") or {}
    return {name: row["chord"] for name, row in keys.items() if isinstance(row, dict) and row.get("held")}


def start(level: str | None = None, *, wait: float = 30) -> tuple[bool, str, dict[str, Any] | None]:
    """Start the overlay, building it first if it hasn't been. One already running is shown instead."""
    running = send({"do": "show", "activate": True, **({"level": level} if level else {})})
    if running:
        return True, "Chaser is on your screen.", running
    exe = program()
    if not exe.is_file():
        try:
            builder.build(exe.parent)
        except (builder.CannotBuild, OSError) as exc:
            return False, str(exc), None
    command = [str(exe), "--home", str(chaser_home.home()), "--python", sys.executable, "--path", str(gateway_service.source_root())]
    if level:
        command += ["--level", level]
    quiet = {"cwd": str(exe.parent), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    try:
        try:  # out of the terminal's job, so closing the terminal doesn't close the overlay
            subprocess.Popen(command, creationflags=gateway_service.FLAGS | gateway_service.BREAKAWAY, **quiet)
        except PermissionError:
            subprocess.Popen(command, creationflags=gateway_service.FLAGS, **quiet)
    except OSError as exc:
        return False, f"Windows didn't let the overlay start: {exc.strerror or exc}", None
    reply = send({"do": "status"}, wait=wait)
    if reply is None:
        return False, "The overlay started but isn't answering yet. Look for Chaser by the clock.", None
    return True, "Chaser is on your screen.", reply


def connect(*, may_start: bool, may_revive: bool = False) -> dict[str, Any]:
    """Where the service is and how to reach it, for the overlay program. Starts the service only if allowed.

    `may_revive` is for a window that lost it: Chaser comes back by itself when nobody meant it to be off. One you
    stopped stays stopped.
    """
    settings = chaser_home.load()
    port = int(settings["port"])
    health = setup_checks.on_port(port)
    if may_start and _left_over(health) and gateway_service.stop(settings)[0]:
        health = None  # it was running the version before an update, which can't serve this one's pages
    if not (health and health.get("service") == "chaser-agent"):
        reviving = not may_start and may_revive and gateway_service.may_revive(settings)
        if not may_start and not reviving:
            return {"chaser_overlay": 1, "ok": False, "message": "Chaser isn't running."}
        try:
            ok, message = (gateway_service.revive if reviving else gateway_service.start_detached)(settings, wait=START_WAIT)
        except (OSError, subprocess.SubprocessError) as exc:  # the window is the only place this can be said
            slow = isinstance(exc, subprocess.TimeoutExpired)
            ok, message = False, "Chaser took too long to start. This computer is very busy. Try again in a minute." if slow else f"Chaser couldn't start: {exc}"
        if not ok:
            return {"chaser_overlay": 1, "ok": False, "message": message}
    try:
        token = with_io_retry(lambda: read_private_control_token(Path(settings["data_dir"])))
    except (OSError, ValueError, RuntimeError) as exc:
        return {"chaser_overlay": 1, "ok": False, "message": f"Chaser's private folder couldn't be read: {exc}"}
    if not _answers_to(port, token):
        return {"chaser_overlay": 1, "ok": False, "message": f"Another Chaser is already using port {port}, so this one can't start. Close that one first."}
    return {"chaser_overlay": 1, "ok": True, "port": port, "token": token, "shortcuts": settings["shortcuts"]}


def _left_over(health: dict[str, Any] | None) -> bool:
    """Whether Chaser's service started from other code than this installed copy has now."""
    if not (health and health.get("service") == "chaser-agent" and chaser_home.private_copy()):
        return False
    return health.get("build") != chaser_home.code_stamp()


def _answers_to(port: int, token: str) -> bool:
    """Whether the service on this port is ours: it takes our token. Slow or older is still ours; only a refusal isn't."""
    asked = urllib.request.Request(f"http://127.0.0.1:{port}/v1/agent/attention", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=8):
            return True
    except urllib.error.HTTPError as refused:
        return refused.code not in {401, 403}
    except OSError:
        return True
