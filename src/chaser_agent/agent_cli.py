"""Talk to the running service from a terminal or another harness.

These commands read the private token themselves, so a caller never handles it and
it never appears in a command line or transcript.
"""

from __future__ import annotations

import argparse
import difflib
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chaser_agent.agent.acting import change_words
from chaser_agent.agent.activity import clean_starter
from chaser_agent.agent.events import with_io_retry
from chaser_agent.agent.visible import visible_text
from chaser_agent.local_acl import read_private_control_token, read_private_reasoner_token

DEFAULT_DATA_DIR_ENV = "CHASER_AGENT_DATA_DIR"
DEFAULT_PORT = 8765
TERMINAL = {"finished", "failed", "cancelled", "budget_stopped", "interrupted", "awaiting_human", "awaiting_approval"}
CARRY_ON = 'What it had done is saved. To carry on, ask again with --session {id} "Carry on"'
WHAT_NEXT = {
    "awaiting_human": 'It is waiting for your answer. Ask again with --session {id} "your answer"',
    "awaiting_approval": "It is waiting for your yes or no. See exactly what it wants to do with: decide {id}",
    "failed": CARRY_ON, "budget_stopped": CARRY_ON, "interrupted": CARRY_ON,
}
# Who the work is for was refused, and it would be again in the same task. The reason already says what to do.
REFUSED = {"plan_not_for_client_work", "plan_needs_own_machine", "claude_plan_interactive_only", "bridge_owner_only"}
GIVE_UP_SECONDS = 60.0  # How long a service that stopped answering has to come back before the terminal stops waiting for it.
_TOKENS: dict[str, str] = {}


class CantAsk(RuntimeError):
    """The service can't be reached from here. The message is one plain sentence that says what to do."""


def _saved_settings() -> dict[str, Any]:
    """Where this person's Chaser Agent lives, as saved when it was set up: {"data_dir": …, "port": …}. Empty when nothing was saved."""
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    home = os.environ.get("CHASER_AGENT_HOME") or (Path(local) / "ChaserAgent" if local else Path.home() / ".chaser-agent")
    try:
        saved = json.loads((Path(home) / "settings.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return {key: saved[key] for key, kind in (("data_dir", str), ("port", int)) if isinstance(saved.get(key), kind)} if isinstance(saved, dict) else {}


def _data_dir(args: argparse.Namespace) -> Path:
    value = args.data_dir or os.environ.get(DEFAULT_DATA_DIR_ENV) or _saved_settings().get("data_dir")
    if not value:
        raise CantAsk(f"Chaser Agent's private folder isn't known here. Add --data-dir <folder>, or set {DEFAULT_DATA_DIR_ENV}.")
    return Path(value)


def _port(args: argparse.Namespace) -> int:
    """The port asked for, or the one saved for this folder. A test copy's folder never gets the everyday one's port."""
    saved = _saved_settings()
    same = "data_dir" in saved and Path(saved["data_dir"]) == _data_dir(args)
    return args.port or (saved.get("port") if same else None) or DEFAULT_PORT


def _token(args: argparse.Namespace, *, as_model: bool = False) -> str:
    """Check the private folder once per process: each check starts PowerShell twice."""
    folder = str(_data_dir(args))
    key = f"{folder}|{'reasoner' if as_model else 'control'}"
    if key not in _TOKENS:
        try:
            if not (Path(folder) / ("reasoner-token" if as_model else "control-token")).is_file():
                raise CantAsk(f"Chaser Agent hasn't been started with {folder} yet. Start it, then try again.")
            _TOKENS[key] = with_io_retry(lambda: read_private_reasoner_token(Path(folder)) if as_model else read_private_control_token(Path(folder)))
        except (OSError, ValueError) as exc:
            raise CantAsk(f"Chaser Agent's key in {folder} can't be read: {exc}") from None
    return _TOKENS[key]


def _call(args: argparse.Namespace, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    # Answering as the model uses its own token, which opens nothing else.
    token, port = _token(args, as_model=path.startswith("/v1/agent/reasoner/")), _port(args)
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError):
        return 503, {"error": {"code": "service_unreachable", "message": f"Nothing answered on port {port}"}}
    except ValueError:
        return 503, {"error": {"code": "service_unreachable", "message": f"Another program answered on port {port}"}}


def _why(value: Any) -> str:
    """What went wrong in the service's own words, or what it sent if it gave none."""
    error = value.get("error") if isinstance(value, dict) else None
    if isinstance(error, dict) and error.get("code") == "service_unreachable":
        return f"Chaser Agent isn't running ({error['message'][0].lower()}{error['message'][1:]}). Start it, then ask again."
    return str(error["message"]) if isinstance(error, dict) and error.get("message") else json.dumps(value, ensure_ascii=False)


def _plainly(run: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """A problem reaching the service is one plain line, not a page of program internals."""
    def command(args: argparse.Namespace) -> int:
        try:
            return run(args)
        except CantAsk as exc:
            print(exc, file=sys.stderr)
            return 2
    return command


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-dir", help=f"Private runtime directory (or {DEFAULT_DATA_DIR_ENV}, or the one saved when it was set up).")
    parser.add_argument("--port", type=int, help=f"The service's port (default: the saved one, or {DEFAULT_PORT}).")


def _describe(event: dict[str, Any]) -> str | None:
    """One event as terminal text. Model and tool text can't move the cursor, hide itself or start a line of its own."""
    line = _event_line(event)
    if line is None or event["type"] == "turn_finished":
        return None if line is None else visible_text(line)
    return visible_text(line).replace("\n", "\n    ")


def _event_line(event: dict[str, Any]) -> str | None:
    data = event["data"]
    kind = event["type"]
    if kind == "route_chosen":
        return f"[route] {data.get('reasoner')} · {data.get('kind')} · {data.get('provider')} · {data.get('reason')}"
    if kind == "route_fallback":
        moved = data.get("fallback_from") or {}
        return f"[route] {moved.get('reasoner')} stopped ({moved.get('code')}), so {data.get('reasoner')} took over · {data.get('reason')}"
    if kind == "route_failed":
        return f"[route] {data.get('route')} didn't answer ({data.get('code')}). Trying again in {data.get('retry_in', 0):g} s"
    if kind == "route_refused":
        return f"[route refused] {data.get('code')}: {data.get('message')}"
    if kind == "session_created" and data.get("playbook"):
        playbook = data["playbook"]
        why = f", because you said \"{playbook['picked_by']}\"" if playbook.get("picked_by") else ""
        return f"[playbook] {playbook['title']} (version {playbook['version']}){why}"
    if kind == "objective_checked" and data.get("checks") is not None:
        missed = [row["missing"] for row in data["checks"] if not row["passed"]]
        done = f"{len(data['checks']) - len(missed)} of {len(data['checks'])} checks passed"
        return f"[checks] {done}" + (f". {'Going back to do' if data.get('decision') == 'retry' else 'Not done'}: {'; '.join(missed)}" if missed else "")
    if kind == "reasoner_reply":
        return f"[thinking] {data.get('thought')}"
    if kind == "tool_started":
        return f"[tool] {data.get('tool')}"
    if kind == "tool_finished" and data.get("status") == "unknown":
        return f"[not sure it went] {data.get('tool')}: {data.get('check')}"
    if kind == "approval_outdated":
        return f"[stopped just before acting] {data.get('tool')}: " + "; ".join(map(change_words, data.get("changed") or []))
    if kind == "outcome_checked":
        return f"[checked] {data.get('tool')}: {'it did arrive' if data.get('arrived') else 'it did not arrive'}"
    if kind == "tool_denied":
        return f"[denied] {data.get('tool')}: {data.get('reason')}"
    if kind == "question_asked":
        return f"[question {data.get('question_id')}] {data.get('question')}"
    if kind == "approval_requested":
        text = json.dumps(data.get("args"), ensure_ascii=False)
        cut = f" … {len(text) - 400} more characters not shown. Run decide with only the session id to read it all" if len(text) > 400 else ""
        warning = f"\n{data['warning']}" if data.get("warning") else ""
        return f"[approval {data.get('approval_id')}] {data.get('tool')} {text[:400]}{cut}{warning}"
    if kind in ("turn_finished", "interrupted"):
        return f"[{data.get('status') or kind}] {data.get('answer') or data.get('error') or ''}"
    return None


def _say_more(args: argparse.Namespace, message: str) -> tuple[int, Any]:
    """The next message in a task: the answer to its question if it asked one. A waiting approval is only ever answered with `decide`."""
    status, session = _call(args, "GET", f"/v1/agent/sessions/{args.session}")
    pending = (session.get("pending") if status == 200 else None) or {}
    starter = _started_by()
    asker = args.from_agent or ((starter.get("name") or "Another agent") if starter and starter["kind"] == "agent" else None)
    other = {"from_agent": asker} if asker else {}
    if pending.get("kind") == "question":
        if other:
            return 409, {"error": {"message": "This task is waiting for the person's own answer, which another agent can't give"}}
        return _call(args, "POST", f"/v1/agent/sessions/{args.session}/answers", {"question_id": pending["id"], "answer": message})
    return _call(args, "POST", f"/v1/agent/sessions/{args.session}/messages", {"message": message, **(other or _asked_by())})


def _asked_by() -> dict[str, str]:
    """The name saved in Settings, so the receipt says who asked. Nothing when none was saved."""
    from chaser_agent import chaser_home

    name = str(chaser_home.load().get("reviewer") or "").strip()
    return {"asked_by": f"{name} (terminal)"} if name else {}


def _started_by() -> dict[str, str] | None:
    """What ran this command, when it says so in CHASER_STARTED_BY: another agent's session, or a task on a board."""
    try:
        return clean_starter(json.loads(os.environ.get("CHASER_STARTED_BY") or "null"))
    except ValueError:  # Only a label. One that can't be read is left out, and the task still runs.
        return None


def run_ask(args: argparse.Namespace) -> int:
    message = " ".join(args.message)
    if args.session and args.words_only:
        print("--words-only is chosen when a task starts, so it can't be added to this one. Start a new task with it.", file=sys.stderr)
        return 2
    if args.session:
        status, session = _say_more(args, message)
    else:
        # A person typing a task is interactive unless they say otherwise, and another agent running this isn't a person at the
        # keyboard. The guard reads this, never the model.
        starter = _started_by()
        attended = not args.headless and (starter is None or starter["kind"] == "person")
        body: dict[str, Any] = {"message": message, "reasoner": args.reasoner, "job": {"work_for": args.work_for, "interactive": attended}}
        if args.workflow:
            body["workflow"] = args.workflow
        if args.playbook:
            body["playbook"] = args.playbook
        if args.withhold:
            body["withhold_tools"] = args.withhold
        if args.from_agent:
            body["from_agent"] = args.from_agent
        if args.words_only:
            body["words_only"] = True
        if starter:
            body["started_by"] = starter
        if not args.from_agent and (starter is None or starter["kind"] == "person"):
            body.update(_asked_by())
        status, session = _call(args, "POST", "/v1/agent/sessions", body)
        if status == 400 and [body.pop(label) for label in ("started_by", "asked_by") if label in body]:
            # Nothing was started. A service from before these labels refuses them, so ask without them.
            status, session = _call(args, "POST", "/v1/agent/sessions", body)
    if status not in {201, 202}:
        print(_why(session), file=sys.stderr)
        return 2
    print(f"session {session['id']} · workflow {session['workflow']}", flush=True)
    return _follow(args, session["id"], session["events"] - 1 if args.session else 0)


def _follow(args: argparse.Namespace, session_id: str, seen: int) -> int:
    """Print what happens until the task ends or needs someone, then say what to do next."""
    silent_since = None
    while True:
        # Its state first, then its events: a task that ends between the two is still read to its last line.
        found, snapshot = _call(args, "GET", f"/v1/agent/sessions/{session_id}")
        read, page = _call(args, "GET", f"/v1/agent/sessions/{session_id}/events?after={seen}")
        if found != 200 or read != 200:  # Busy, or being restarted.
            silent_since = silent_since or time.monotonic()
            if time.monotonic() - silent_since >= GIVE_UP_SECONDS:
                print(f"Chaser Agent stopped answering. {CARRY_ON.format(id=session_id)} once it is running.", file=sys.stderr)
                return 2
            time.sleep(1.5)
            continue
        silent_since = None
        for event in page["events"]:
            seen = event["seq"]
            line = _describe(event)
            if line:
                print(line, flush=True)
        ended = snapshot["status"] in TERMINAL
        if ended and not page["events"]:
            if snapshot["status"] in WHAT_NEXT and (snapshot.get("stopped") or {}).get("code") not in REFUSED:
                print(WHAT_NEXT[snapshot["status"]].format(id=session_id))
            return 0 if snapshot["status"] == "finished" else 1
        if not ended:
            time.sleep(1.5)


def _new_since(previous: str, current: str) -> str:
    """What was added to the conversation, for a harness that remembers the earlier part."""
    shared = len(os.path.commonprefix([previous, current]))
    return current[current.rfind("\n\n", 0, shared) + 2 if shared else 0 :]


def run_reasoner_next(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.wait
    while True:
        status, value = _call(args, "GET", "/v1/agent/reasoner/next")
        if status not in {200, 503}:
            print(json.dumps(value), file=sys.stderr)
            return 2
        request = value.get("request")
        if request and not args.out_dir:
            print(f"REQUEST_ID: {request['request_id']}\n\n===== SYSTEM =====\n{request['system']}\n\n===== CONVERSATION =====\n{request['transcript']}")
            return 0
        if request:
            folder = Path(args.out_dir)
            folder.mkdir(parents=True, exist_ok=True)
            conversation = folder / "conversation.txt"
            previous = conversation.read_text(encoding="utf-8") if conversation.is_file() else ""
            (folder / "system.txt").write_text(request["system"], encoding="utf-8")
            conversation.write_text(request["transcript"], encoding="utf-8")
            (folder / "new.txt").write_text(_new_since(previous, request["transcript"]), encoding="utf-8")
            print(f"REQUEST_ID: {request['request_id']}\nSystem: {folder / 'system.txt'}\nFull conversation: {conversation}\nNew since your last reply: {folder / 'new.txt'}")
            return 0
        if time.monotonic() >= deadline:
            print("NO_REQUEST_WAITING")
            return 3
        time.sleep(1.0)


def run_reasoner_reply(args: argparse.Namespace) -> int:
    text = Path(args.file).read_text(encoding="utf-8")
    status, value = _call(args, "POST", "/v1/agent/reasoner/reply", {"request_id": args.request_id, "text": text, "model": args.model})
    print(json.dumps(value))
    return 0 if status == 202 else 2


def run_status(args: argparse.Namespace) -> int:
    status, value = _call(args, "GET", "/v1/agent/status")
    print(json.dumps(value if not args.brief else {
        "tools": [tool["tool"] for tool in value.get("tools", [])],
        "workflows": value.get("workflows"), "reasoners": value.get("reasoners"),
        "active_sessions": value.get("active_sessions"), "waiting_for_operator": value.get("waiting_for_operator"),
    }, ensure_ascii=False, indent=1))
    return 0 if status == 200 else 2


def is_hud_title(title: str) -> bool:
    """The HUD's window title: "Chaser", or "Needs your yes · Chaser" while it waits. Older pages said "Chaser Agent"."""
    return title in {"Chaser", "Chaser Agent"} or title.endswith((" · Chaser", " · Chaser Agent"))


class _HudWindow:
    """The HUD's window on Windows: found by title, kept above other windows, in the bottom-right corner."""

    MARGIN = 16

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.wintypes = ctypes, wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user32.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        for name in ("IsWindowVisible", "IsIconic"):
            getattr(self.user32, name).argtypes = [wintypes.HWND]
        self.user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]

    def find(self) -> int | None:
        found: list[int] = []

        def visit(window: int, _extra: int) -> bool:
            text = self.ctypes.create_unicode_buffer(64)
            if self.user32.IsWindowVisible(window) and self.user32.GetWindowTextW(window, text, 64) and is_hud_title(text.value):
                self.user32.GetClassNameW(self.wintypes.HWND(window), text, 64)
                if not text.value.startswith("WindowsForms"):  # the overlay looks after its own place
                    found.append(window)
            return True

        self.user32.EnumWindows(self.callback(visit), 0)
        return found[0] if found else None

    def place(self, window: int, width: int | None = None, height: int | None = None) -> None:
        area, now = self.wintypes.RECT(), self.wintypes.RECT()
        self.user32.SystemParametersInfoW(0x0030, 0, self.ctypes.byref(area), 0)  # SPI_GETWORKAREA
        self.user32.GetWindowRect(window, self.ctypes.byref(now))
        width, height = width or now.right - now.left, height or now.bottom - now.top
        topmost, no_activate = self.wintypes.HWND(-1), 0x0010
        self.user32.SetWindowPos(window, topmost, area.right - width - self.MARGIN, area.bottom - height - self.MARGIN, width, height, no_activate)

    def bring_back(self) -> bool:
        """An open HUD comes back rather than a second one starting, even if it was minimized."""
        window = self.find()
        if window is None:
            return False
        if self.user32.IsIconic(window):
            self.user32.ShowWindow(window, 4)  # SW_SHOWNOACTIVATE
            time.sleep(0.5)
        self.place(window)
        return True

    def pin(self, width: int = 436, height: int = 115, wait: float = 30.0) -> bool:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            window = self.find()
            if window is not None:
                self.place(window, width, height)
                # Edge can still put the window back where it last was as the page finishes loading,
                # so place it once more at whatever size the page has settled on.
                time.sleep(1.5)
                self.place(window)
                return True
            time.sleep(0.2)
        return False


def run_open(args: argparse.Namespace) -> int:
    """Open the HUD with the token in the fragment. Never printed; never sent to a server."""
    token, port = _token(args), _port(args)
    url = f"http://127.0.0.1:{port}/#token={token}"
    pinned = False
    if os.name == "nt":
        from chaser_agent.overlay import launcher

        if (launcher.send({"do": "status"}) or {}).get("port") == args.port and launcher.send({"do": "show", "activate": True}):
            print("Chaser is on your screen.")
            return 0
        hud = _HudWindow()
        if hud.bring_back():
            print(f"Chaser Agent HUD is already open on port {port}, and is back in its corner.")
            return 0
        browser = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        command = [str(browser), f"--app={url}", "--window-size=436,115"] if browser.is_file() else ["cmd", "/c", "start", "", url]
        subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pinned = browser.is_file() and hud.pin()
    else:
        import webbrowser

        webbrowser.open(url)
    print(f"Chaser Agent HUD opened on port {port}{'' if pinned else '. It could not be kept on top'}.")
    return 0


def run_provider(args: argparse.Namespace) -> int:
    if args.model:
        status, value = _call(args, "POST", "/v1/agent/provider", {"provider": args.provider, "model": args.model})
    else:
        status, value = _call(args, "GET", "/v1/agent/provider")
    if status != 200 or not value.get("selected"):
        print((value.get("error") or {}).get("message") or "Model providers are unavailable.")
        return 2

    selected = value["selected"]
    names = {item["id"]: item["label"] for item in value["providers"]}
    print(f"Selected: {selected['model']} ({names[selected['provider']]})")
    if args.model:
        return 0

    requested = args.provider or selected["provider"]
    if requested not in names:
        print("Choose one of: " + ", ".join(names))
        return 2
    path = "/v1/agent/models?" + urlencode({"provider": requested})
    print(f"Models from {names[requested]}:", flush=True)
    deadline = time.monotonic() + 85
    while True:
        status, catalog = _call(args, "GET", path)
        if status != 200 or catalog.get("state") != "refreshing" or time.monotonic() >= deadline:
            break
        time.sleep(2)

    if status != 200:
        print((catalog.get("error") or {}).get("message") or "Model list unavailable.")
        return 2
    for model in catalog["models"]:
        name = f" · {model['label']}" if model["label"] != model["id"] else ""
        marker = " (saved selection)" if model.get("saved_only") else (" (selected)" if model["id"] == catalog["selected"] else "")
        print(f"  {model['id']}{name}{marker}")
    if catalog.get("detail"):
        print(catalog["detail"])
    elif catalog["state"] == "refreshing":
        print("The provider is still refreshing its models. Run this command again shortly.")
    elif not catalog["models"]:
        print("No models are available.")
    return 0


def add_agent_commands(subparsers: argparse._SubParsersAction) -> None:
    ask = subparsers.add_parser("ask", help="Give the running agent a task in one sentence and follow it.")
    _common(ask)
    ask.add_argument("message", nargs="+")
    ask.add_argument("--workflow")
    ask.add_argument("--playbook", help="Do this job by one of the playbooks that `playbooks` lists. Left out, the words in the task can pick one.")
    ask.add_argument("--reasoner", default="auto")
    ask.add_argument("--for", dest="work_for", choices=("owner", "client", "sale"), default="owner",
                     help="Who the work is for. Client work and anything sold run on an API key or ChaseOS Cloud, never a personal plan.")
    ask.add_argument("--headless", action="store_true", help="Run as an unattended job: a Claude plan won't take it.")
    ask.add_argument("--session", help="Continue this session instead of starting a new one.")
    ask.add_argument("--withhold", action="append", default=[], help="A tool this session must not have, even if its workflow grants it. Repeatable.")
    ask.add_argument("--from-agent", metavar="NAME", help="Say that another agent wrote this, not the person. Agents that hand work to Chaser should always use it.")
    ask.add_argument("--words-only", action="store_true", help="Answer from the message alone: this task gets no tools, whatever its workflow grants.")
    ask.set_defaults(func=_plainly(run_ask))

    status = subparsers.add_parser("agent-status", help="Show tools, workflows and which reasoning routes are available.")
    _common(status)
    status.add_argument("--brief", action="store_true")
    status.set_defaults(func=_plainly(run_status))

    console = subparsers.add_parser("open", help="Open the small always-on-top HUD for the running service.")
    _common(console)
    console.set_defaults(func=_plainly(run_open))

    provider = subparsers.add_parser("provider", help="Show or change the model used by Chaser Agent.")
    _common(provider)
    provider.add_argument("--provider", help="Which provider to list or use, by its id.")
    provider.add_argument("--model")

    def choose(args: argparse.Namespace) -> int:
        if args.model and not args.provider:
            provider.error("Choose --provider when selecting a model")
        return run_provider(args)

    provider.set_defaults(func=choose)
    reasoner = subparsers.add_parser("reasoner", help="Act as the reasoner for sessions using the bridge route.")
    actions = reasoner.add_subparsers(dest="reasoner_action", required=True)
    next_request = actions.add_parser("next", help="Wait for the next model request and print it.")
    _common(next_request)
    next_request.add_argument("--wait", type=float, default=60.0)
    next_request.add_argument("--out-dir", help="Write the request to files here instead of printing it.")
    next_request.set_defaults(func=_plainly(run_reasoner_next))
    reply = actions.add_parser("reply", help="Answer a model request with the contents of a file.")
    _common(reply)
    reply.add_argument("request_id")
    reply.add_argument("--file", required=True)
    reply.add_argument("--model", default="external")
    reply.set_defaults(func=_plainly(run_reasoner_reply))


def run_decide(args: argparse.Namespace) -> int:
    """Approve or reject the session's pending request. Shows exactly what is being decided."""
    status, snapshot = _call(args, "GET", f"/v1/agent/sessions/{args.session_id}")
    pending = snapshot.get("pending") if status == 200 else None
    if not pending or pending.get("kind") != "approval":
        print("Nothing is waiting for approval in that session.")
        return 3
    print(visible_text(json.dumps({"tool": pending["tool"], "args": pending["args"], "digest": pending["digest"]}, ensure_ascii=False, indent=1)))
    for note in [*(pending.get("notes") or []), *([pending["warning"]] if pending.get("warning") else [])]:
        print(visible_text(note))
    if args.decision is None:
        return 0
    status, value = _call(args, "POST", f"/v1/agent/sessions/{args.session_id}/approvals", {
        "approval_id": pending["id"], "digest": pending["digest"], "decision": args.decision, "decided_by": args.decided_by,
    })
    print(f"{args.decision}: {value.get('status') if status == 202 else value}")
    return 0 if status == 202 else 2


def _playbook_card(card: dict[str, Any]) -> str:
    checks = "\n".join(f"      checks: {say}" for say in card["checks"])
    return visible_text(f"  {card['name']} (version {card['version']}): {card['title']}\n      {card['description']}\n{checks}")


def run_playbooks(args: argparse.Namespace) -> int:
    """See the playbooks and the suggested ones, and say yes or no to a suggestion."""
    status, value = _call(args, "GET", "/v1/agent/playbooks")
    if status != 200:
        print(_why(value), file=sys.stderr)
        return 2
    waiting = {row["id"]: row for row in value["suggestions"] if row["status"] == "waiting"}
    if args.action is None:
        print("In use:" if value["playbooks"] else "No playbooks are in use.")
        for card in value["playbooks"]:
            print(_playbook_card(card))
        for row in waiting.values():
            change = f"a change to version {row['changes']['version']}" if row["changes"] else "new"
            print(visible_text(f"\nWaiting for you, {change}: {row['id']}\n  {row['playbook']['title']}. {row['basis'].get('why', '')}\n  Read it with: playbooks show {row['id']}"))
        for problem in value["problems"]:
            print(visible_text(f"\nNot used: {problem['file']}: {problem['reason']}"))
        return 0
    if not args.which:
        print(f"Say which one: playbooks {args.action} <name>", file=sys.stderr)
        return 2
    if args.action == "back":
        status, card = _call(args, "POST", "/v1/agent/playbooks/back", {"playbook": args.which})
        print(f"{card['name']} is back to version {card['version']}." if status == 200 else _why(card))
        return 0 if status == 200 else 2
    row = waiting.get(args.which)
    if row is None or row.get("problem"):
        print(row["problem"] if row else f"No suggestion called {args.which} is waiting.", file=sys.stderr)
        return 3
    if args.action == "show":
        lines = difflib.unified_diff(row["replaces"].splitlines(), row["text"].splitlines(), "in use", "suggested", lineterm="") if row["replaces"] else [row["text"]]
        print(visible_text("\n".join(lines)))
        if row["changes"]:
            trial = row["trial"]
            print("It changes one in use, so it needs a trial it won first." if not trial else f"Trial: {trial['before']} before, {trial['after']} after.")
        print(f"\nUse it: playbooks yes {row['id']}\nTurn it down: playbooks no {row['id']}")
        return 0
    status, answer = _call(args, "POST", "/v1/agent/playbooks/decide", {
        "suggestion": row["id"], "sha256": row["sha256"], "decision": "approve" if args.action == "yes" else "reject", "decided_by": args.decided_by})
    print(f"{row['playbook']['title']}: {answer['status']}." if status == 200 else _why(answer))
    return 0 if status == 200 else 2


def add_playbooks_command(subparsers: argparse._SubParsersAction) -> None:
    command = subparsers.add_parser("playbooks", help="See the playbooks the agent follows, and say yes or no to one it suggested.")
    _common(command)
    command.add_argument("action", nargs="?", choices=("show", "yes", "no", "back"), help="Leave out to list them. back returns to the version before.")
    command.add_argument("which", nargs="?", help="The suggestion's id, or for back the playbook's name.")
    command.add_argument("--decided-by", default="local_operator")
    command.set_defaults(func=_plainly(run_playbooks))


def run_receipts(args: argparse.Namespace) -> int:
    """Check every session's receipts. Exit 1 when any are damaged or missing."""
    status, value = _call(args, "GET", "/v1/agent/receipts")
    if status != 200:
        print(json.dumps(value), file=sys.stderr)
        return 2
    sessions = value["sessions"]
    print(json.dumps({
        "sessions": len(sessions), "with_a_recorded_length": sum(bool(row["anchored"]) for row in sessions.values()),
        "damaged": {name: sessions[name]["reason"] for name in value["damaged"]}, "missing": value["missing"], "ledger": value["ledger"],
    }, ensure_ascii=False, indent=1))
    return 0 if not value["damaged"] and not value["missing"] and value["ledger"]["verified"] else 1


def add_receipts_command(subparsers: argparse._SubParsersAction) -> None:
    receipts = subparsers.add_parser("receipts", help="Check that no session's receipts were edited, cut short or removed.")
    _common(receipts)
    receipts.set_defaults(func=_plainly(run_receipts))


def add_decide_command(subparsers: argparse._SubParsersAction) -> None:
    decide = subparsers.add_parser("decide", help="See and answer a session's pending approval.")
    _common(decide)
    decide.add_argument("session_id")
    decide.add_argument("decision", nargs="?", choices=("approve", "reject"), help="Leave out to only look at it.")
    decide.add_argument("--decided-by", default="local_operator")
    decide.set_defaults(func=_plainly(run_decide))
