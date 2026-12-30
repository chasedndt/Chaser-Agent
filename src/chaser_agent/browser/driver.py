"""One tab per task in a Chromium browser: open, read, press, type, choose, go back, and hand it back.

Two ways to connect, chosen by the person:

- `own` (the default): the Chrome or Edge already installed, with a profile that belongs to Chaser. It opens in
  its own window, so the person's mouse, keyboard and everyday tabs stay theirs. Sites they sign in to there stay
  signed in there.
- `mine`: the person's everyday Chrome. They switch it on once in Chrome itself, at
  chrome://inspect/#remote-debugging (Chrome 144 or later), and Chrome asks them each time Chaser connects.
  Chaser only ever touches the tabs it opened.

Presses and typing are sent as real input to Chaser's own tab, not to the screen. If the person clicks or types
in that tab, Chaser stops acting there until they say it may carry on.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

from chaser_agent.browser.link import CommandFailed, Link, LinkLost

PAGE_SCRIPT = Path(__file__).with_name("page.js")
WORLD = "chaser"
PORT_FILE = "DevToolsActivePort"
START_WAIT = 120.0
LOAD_WAIT = 30.0
# Chaser's window is nearly always behind yours. Without these, the browser drops a page that can't be seen to the lowest priority
# and slows its timers, so on a busy computer the page may never answer.
KEEP_WORKING = ("--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--disable-background-timer-throttling")
SLOW = 90.0  # a new tab's own process can take this long to start on a busy computer
KEEP_TABS = 6
BREAKAWAY = 0x01000000  # out of the service's own limits, which are for Chaser rather than a browser


class PageProblem(RuntimeError):
    """The page didn't allow it. The message is plain words for the model and the person."""


def find_browser(program: str = "") -> tuple[str, str] | None:
    """An installed browser that can be driven: (name, path)."""
    if program:
        return (Path(program).stem, program) if Path(program).is_file() else None
    roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    places = [("Chrome", "Google/Chrome/Application/chrome.exe"), ("Edge", "Microsoft/Edge/Application/msedge.exe"), ("Brave", "BraveSoftware/Brave-Browser/Application/brave.exe")]
    for name, tail in places:
        for root in filter(None, roots):
            if (Path(root) / tail).is_file():
                return name, str(Path(root) / tail)
    for name, path in (("Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"), ("Chrome", "/usr/bin/google-chrome"), ("Chromium", "/usr/bin/chromium")):
        if Path(path).is_file():
            return name, path
    return None


def everyday_profile() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
    mac = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    return mac if mac.is_dir() else Path.home() / ".config" / "google-chrome"


def _address(profile: Path) -> str | None:
    """The control channel a running browser wrote down in its profile."""
    try:
        port, path = (profile / PORT_FILE).read_text(encoding="utf-8").split("\n")[:2]
        return f"ws://127.0.0.1:{int(port)}{path.strip()}"
    except (OSError, ValueError):
        return None


@dataclass
class Tab:
    task: str
    target: str
    session: str
    world: str = ""
    url: str = "about:blank"
    loads: int = 0
    loaded: Event = field(default_factory=Event)
    started: bool = False
    closed: bool = False
    said: str = ""  # what a dialog on the page said
    popup: str = ""
    touched: bool = False  # the person has used this tab
    theirs: bool = False  # and hasn't said Chaser may carry on
    mark: str = ""
    page: dict[str, Any] = field(default_factory=dict)  # the last reading


class Browser:
    def __init__(self, profile: Path, *, mode: str = "own", program: str = "", headless: bool = False,
                 on_stop: Callable[[str], None] = lambda _task: None, on_person: Callable[[str], None] = lambda _task: None) -> None:
        self.profile, self.mode, self.program, self.headless = profile, mode, program, headless
        self.on_stop, self.on_person = on_stop, on_person
        self.refuses: Callable[[str], bool] = lambda _url: False  # addresses that may not load, set by tools.py
        self.acted: set[str] = set()  # tasks whose press or send has left for the page, so no answer no longer means nothing happened
        self._link: Link | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._connecting = threading.Lock()
        self._tabs: OrderedDict[str, Tab] = OrderedDict()
        self._script = PAGE_SCRIPT.read_text(encoding="utf-8")

    # --- Connecting ----------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        found = find_browser(self.program)
        return {"mode": self.mode, "browser": found[0] if found else None, "connected": self._link is not None and not self._link.closed.is_set(),
                "tabs": sum(not tab.closed for tab in self._tabs.values())}

    def _connect(self, cancel: Event) -> Link:
        with self._connecting:
            if self._link is not None and not self._link.closed.is_set():
                return self._link
            self._tabs.clear()
            self._link = Link(*self._reach(cancel))
            self._link.call("Target.setDiscoverTargets", {"discover": True}, cancel=cancel)
            if self.mode == "own":  # the person's own Chrome keeps its own way with downloads
                self._link.call("Browser.setDownloadBehavior", {"behavior": "deny"}, cancel=cancel)
            return self._link

    def _reach(self, cancel: Event) -> tuple[str, Callable[..., None], float]:
        if self.mode == "mine":
            address = _address(everyday_profile())
            if address is None:
                raise PageProblem("Your Chrome isn't letting Chaser in yet. In Chrome, open chrome://inspect/#remote-debugging and switch it on. Chrome 144 or later has it.")
            return address, self._event, 90.0  # Chrome is asking the person
        address = _address(self.profile)
        if address is not None:
            try:  # still open from before Chaser restarted
                Link(address, lambda *_: None, 5.0).close()
                return address, self._event, 20.0
            except LinkLost:
                pass
        found = find_browser(self.program)
        if found is None:
            raise PageProblem("Chaser needs Chrome, Edge or Brave on this computer to use web pages.")
        self.profile.mkdir(parents=True, exist_ok=True)
        (self.profile / PORT_FILE).unlink(missing_ok=True)
        command = [found[1], f"--user-data-dir={self.profile}", "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check",
                   "--disable-session-crashed-bubble", "--window-size=1280,900", *KEEP_WORKING, *(["--headless=new"] if self.headless else []), "about:blank"]
        flags = BREAKAWAY if os.name == "nt" else 0
        for creation in (flags, 0):
            try:
                self._process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation)
                break
            except OSError as exc:
                if not creation:
                    raise PageProblem(f"{found[0]} couldn't be started.") from exc
        end = time.monotonic() + START_WAIT
        while time.monotonic() < end:
            if cancel.is_set():
                raise PageProblem("Stopped.")
            address = _address(self.profile)
            if address is not None:
                return address, self._event, 30.0
            time.sleep(0.15)
        raise PageProblem(f"{found[0]} didn't start in time.")

    def close(self) -> None:
        """Close Chaser's own browser. The person's Chrome is only let go of."""
        link, self._link = self._link, None
        if link is not None and not link.closed.is_set():
            if self.mode == "own":
                try:
                    link.call("Browser.close", timeout=5)
                except (CommandFailed, LinkLost):
                    pass
            link.close()
        if self._process is not None:
            try:
                self._process.wait(10)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None
        self._tabs.clear()

    # --- What the browser reports. This runs on the reading thread, so nothing here may wait for an answer. ---

    def _event(self, method: str, params: dict[str, Any], session: str) -> None:
        if method == "Target.targetCreated":
            info = params["targetInfo"]
            opener = next((tab for tab in self._tabs.values() if info.get("openerId") == tab.target), None)
            if opener is not None and info.get("type") == "page":
                opener.popup = info["targetId"]
            return
        if method == "Target.targetDestroyed":
            for tab in self._tabs.values():
                if tab.target == params.get("targetId"):
                    tab.closed = True
                    tab.loaded.set()
            return
        tab = next((tab for tab in self._tabs.values() if tab.session == session), None)
        if tab is None:
            return
        if method == "Runtime.executionContextCreated":
            context = params["context"]
            if context.get("name") == WORLD and (context.get("auxData") or {}).get("frameId") == tab.target:
                tab.world = context["uniqueId"]
        elif method == "Runtime.executionContextsCleared":
            tab.world = ""
        elif method == "Page.frameStartedLoading" and params.get("frameId") == tab.target:
            tab.started = True
        elif method == "Page.frameNavigated" and not params["frame"].get("parentId"):
            tab.url, tab.loads, tab.started, tab.page = params["frame"]["url"], tab.loads + 1, True, {}
        elif method == "Fetch.requestPaused" and self._link is not None:
            request = {"requestId": params["requestId"]}
            if params.get("frameId") == tab.target and self.refuses(params["request"]["url"]):
                tab.said = "This page tried to go to a site that's blocked, so it was stopped."
                self._link.post("Fetch.failRequest", {**request, "errorReason": "BlockedByClient"}, session)
            else:
                self._link.post("Fetch.continueRequest", request, session)
        elif method == "Page.navigatedWithinDocument" and params.get("frameId") == tab.target:
            tab.url = params["url"]
        elif method == "Page.loadEventFired":
            tab.loaded.set()
        elif method == "Page.javascriptDialogOpening":
            tab.said = str(params.get("message") or "")[:300]
            accept = params.get("type") in {"alert", "beforeunload"}  # a question is never answered yes on the person's behalf
            if self._link is not None:
                self._link.post("Page.handleJavaScriptDialog", {"accept": accept}, session)
        elif method == "Runtime.bindingCalled" and params.get("name") == "chaserTell":
            self._told(tab, json.loads(params.get("payload") or '""'))

    def _told(self, tab: Tab, what: Any) -> None:
        if what == "stop":
            threading.Thread(target=self.on_stop, args=(tab.task,), daemon=True).start()
        elif what == "person":
            fresh, tab.touched, tab.theirs = not tab.theirs, True, True
            if fresh:
                threading.Thread(target=self._yield_page, args=(tab,), daemon=True).start()
        elif what == "ready" and tab.mark and self._link is not None and tab.world:
            self._link.post("Runtime.evaluate", {"expression": f"chaser.mark({json.dumps(tab.mark)})", "uniqueContextId": tab.world}, tab.session)

    def _yield_page(self, tab: Tab) -> None:
        if tab.mark:
            self.mark(tab.task, "yours")
        self.on_person(tab.task)

    # --- Tabs ------------------------------------------------------------------------------------------

    def tab(self, task: str) -> Tab | None:
        tab = self._tabs.get(task)
        return tab if tab is not None and not tab.closed else None

    def _attach(self, link: Link, task: str, target: str, cancel: Event) -> Tab:
        session = link.call("Target.attachToTarget", {"targetId": target, "flatten": True}, cancel=cancel)["sessionId"]
        tab = Tab(task=task, target=target, session=session)
        self._tabs.pop(task, None)
        self._tabs[task] = tab
        for method, params in (
            ("Page.enable", {}), ("Runtime.enable", {}),
            ("Runtime.addBinding", {"name": "chaserTell", "executionContextName": WORLD}),
            ("Page.addScriptToEvaluateOnNewDocument", {"source": self._script, "worldName": WORLD, "runImmediately": True}),
            ("Fetch.enable", {"patterns": [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}]}),
        ):
            link.call(method, params, session, timeout=SLOW, cancel=cancel)
        return tab

    def _need_tab(self, task: str, cancel: Event) -> tuple[Link, Tab]:
        link = self._connect(cancel)
        tab = self.tab(task)
        if tab is not None:
            return link, tab
        blank = None
        if self.mode == "own" and not self._tabs:  # the empty tab the browser opened with
            blank = next((info["targetId"] for info in link.call("Target.getTargets", timeout=SLOW, cancel=cancel)["targetInfos"]
                          if info["type"] == "page" and info["url"] == "about:blank" and not info.get("attached")), None)
        if blank is None:
            blank = link.call("Target.createTarget", {"url": "about:blank", "background": True, **({"newWindow": True} if self.mode == "mine" else {})}, timeout=SLOW, cancel=cancel)["targetId"]
        self._make_room(link)
        return link, self._attach(link, task, blank, cancel)

    def _make_room(self, link: Link) -> None:
        """Old tasks' tabs go, oldest first, unless the person has used them."""
        open_tabs = [tab for tab in self._tabs.values() if not tab.closed]
        for tab in open_tabs[: max(0, len(open_tabs) - KEEP_TABS + 1)]:
            if not tab.touched and not tab.mark:
                link.post("Target.closeTarget", {"targetId": tab.target})

    def _run(self, link: Link, tab: Tab, expression: str, cancel: Event, timeout: float = 20.0) -> Any:
        """Run one line of page.js's own functions beside the page."""
        end = time.monotonic() + timeout
        while True:
            if tab.closed:
                raise PageProblem("That page was closed.")
            if tab.world:
                try:
                    result = link.call("Runtime.evaluate", {"expression": expression, "uniqueContextId": tab.world, "returnByValue": True}, tab.session,
                                       timeout=max(1.0, end - time.monotonic()), cancel=cancel)
                    if "exceptionDetails" in result:
                        raise PageProblem("This page couldn't be read.")
                    return result["result"].get("value")
                except CommandFailed:
                    if cancel.is_set():
                        raise PageProblem("Stopped.") from None
            if time.monotonic() > end:
                raise PageProblem("The page didn't answer.")
            time.sleep(0.1)  # it's between pages

    def _settle(self, link: Link, tab: Tab, cancel: Event) -> None:
        """Wait for the page to load and stop changing, within reason."""
        end = time.monotonic() + LOAD_WAIT
        while not tab.loaded.wait(0.1):
            if cancel.is_set():
                link.post("Page.stopLoading", session=tab.session)
                raise PageProblem("Stopped.")
            if time.monotonic() > end:
                break  # some pages never finish loading, and can be read all the same
        last, calm, until = -1, 0, time.monotonic() + 4
        while calm < 2 and time.monotonic() < until and not cancel.is_set():
            size = self._run(link, tab, "chaser.size()", cancel)
            calm, last = (calm + 1, size) if size == last else (0, size)
            time.sleep(0.2)

    def _after(self, link: Link, tab: Tab, loads: int, cancel: Event) -> Tab:
        """After a press: follow it to a new page or tab, or let this one finish changing."""
        until = time.monotonic() + 0.8
        while time.monotonic() < until and tab.loads == loads and not tab.started and not tab.popup and not cancel.is_set():
            time.sleep(0.05)
        if tab.popup:
            target, tab.popup = tab.popup, ""
            mark = tab.mark
            tab = self._attach(link, tab.task, target, cancel)
            tab.mark = mark
            tab.url = next((info["url"] for info in link.call("Target.getTargets", cancel=cancel)["targetInfos"] if info["targetId"] == target), tab.url)
            tab.loaded.wait(3)
            tab.loaded.set()
        elif tab.loads == loads and not tab.started:
            tab.loaded.set()
        self._settle(link, tab, cancel)
        if tab.mark:
            self._run(link, tab, f"chaser.mark({json.dumps(tab.mark)})", cancel)
        return tab

    # --- What the tools do -------------------------------------------------------------------------------

    def open(self, task: str, url: str, cancel: Event) -> None:
        link, tab = self._need_tab(task, cancel)
        tab.loaded.clear()
        tab.said, tab.mark, tab.page = "", "working", {}
        result = link.call("Page.navigate", {"url": url}, tab.session, timeout=LOAD_WAIT + 10, cancel=cancel)
        if result.get("errorText"):
            raise PageProblem(f"The page couldn't be opened ({result['errorText'].removeprefix('net::').replace('_', ' ').lower()}).")
        if not result.get("loaderId"):
            tab.loaded.set()  # the same page, at another heading
        self._settle(link, tab, cancel)
        self._run(link, tab, 'chaser.mark("working")', cancel)

    def read(self, task: str, cancel: Event) -> dict[str, Any]:
        link, tab = self._have(task, cancel)
        tab.page = self._run(link, tab, "chaser.read()", cancel)
        tab.url = tab.page["url"]
        return {**tab.page, "said": tab.said}

    def _have(self, task: str, cancel: Event) -> tuple[Link, Tab]:
        tab = self.tab(task)
        if tab is None or self._link is None or self._link.closed.is_set():
            raise PageProblem("No page is open for this task. Open one first.")
        if tab.mark != "working":
            self.mark(task, "working")
        return self._link, tab

    def _find(self, link: Link, tab: Tab, ref: str, cancel: Event) -> dict[str, Any]:
        found = self._run(link, tab, f"chaser.locate({json.dumps(ref)})", cancel)
        problem = found.get("problem")
        if problem:
            raise PageProblem({
                "gone": "That's no longer on the page. Read the page again.",
                "changed": f"That now says “{found.get('name')}”, not what was read. Read the page again.",
                "unavailable": "That can't be pressed at the moment.",
                "hidden": "That isn't visible at the moment.",
                "covered": f"Something is in front of it: “{found.get('by')}”. Deal with that first.",
            }[problem])
        return found

    def _press_at(self, link: Link, tab: Tab, x: float, y: float, cancel: Event) -> None:
        self._run(link, tab, "chaser.hands(true)", cancel)
        try:
            for kind, more in (("mouseMoved", {}), ("mousePressed", {"button": "left", "clickCount": 1, "buttons": 1}), ("mouseReleased", {"button": "left", "clickCount": 1})):
                link.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **more}, tab.session, cancel=cancel)
        finally:
            self._hands_off(link, tab)

    @staticmethod
    def _hands_off(link: Link, tab: Tab) -> None:
        if tab.world and not link.closed.is_set():
            link.post("Runtime.evaluate", {"expression": "chaser.hands(false)", "uniqueContextId": tab.world}, tab.session)

    def press(self, task: str, ref: str, cancel: Event) -> None:
        link, tab = self._have(task, cancel)
        found = self._find(link, tab, ref, cancel)
        loads, tab.started, tab.popup, tab.said = tab.loads, False, "", ""
        tab.loaded.clear()
        self.acted.add(task)
        self._press_at(link, tab, found["x"], found["y"], cancel)
        self._after(link, tab, loads, cancel)

    def type(self, task: str, ref: str, text: str, submit: bool, cancel: Event) -> None:
        link, tab = self._have(task, cancel)
        found = self._find(link, tab, ref, cancel)
        loads, tab.started, tab.popup, tab.said = tab.loads, False, "", ""
        self._press_at(link, tab, found["x"], found["y"], cancel)
        self._run(link, tab, "chaser.hands(true)", cancel)
        try:
            if not (self._run(link, tab, f"chaser.selectAll({json.dumps(ref)})", cancel) or {}).get("focused"):
                raise PageProblem("That field couldn't be typed in.")
            link.call("Input.insertText", {"text": text}, tab.session, cancel=cancel)
            tab.loaded.clear()
            if submit:
                self.acted.add(task)
                key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
                link.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **key}, tab.session, cancel=cancel)
                link.call("Input.dispatchKeyEvent", {"type": "keyUp", **key}, tab.session, cancel=cancel)
        finally:
            self._hands_off(link, tab)
        self._after(link, tab, loads, cancel)

    def choose(self, task: str, ref: str, option: str, cancel: Event) -> None:
        link, tab = self._have(task, cancel)
        self._find(link, tab, ref, cancel)
        loads, tab.started = tab.loads, False
        tab.loaded.clear()
        result = self._run(link, tab, f"chaser.choose({json.dumps(ref)}, {json.dumps(option)})", cancel)
        if result.get("problem"):
            raise PageProblem("That list doesn't have that option." if result["problem"] == "no option" else "That's no longer on the page. Read the page again.")
        self._after(link, tab, loads, cancel)

    def filled(self, task: str, ref: str, cancel: Event) -> dict[str, Any]:
        """What pressing this would take with it. It only looks."""
        link, tab = self._have(task, cancel)
        found = self._run(link, tab, f"chaser.filled({json.dumps(ref)})", cancel)
        if found.get("problem"):
            raise PageProblem("That's no longer on the page. Read the page again.")
        return found

    def scroll(self, task: str, where: str, cancel: Event) -> None:
        link, tab = self._have(task, cancel)
        self._run(link, tab, f"chaser.scroll({json.dumps(where)})", cancel)
        tab.loaded.set()
        self._settle(link, tab, cancel)

    def back(self, task: str, cancel: Event) -> None:
        link, tab = self._have(task, cancel)
        history = link.call("Page.getNavigationHistory", session=tab.session, cancel=cancel)
        if history["currentIndex"] < 1:
            raise PageProblem("There's no page before this one.")
        loads, tab.started, tab.said = tab.loads, False, ""
        tab.loaded.clear()
        link.call("Page.navigateToHistoryEntry", {"entryId": history["entries"][history["currentIndex"] - 1]["id"]}, tab.session, cancel=cancel)
        self._after(link, tab, loads, cancel)

    def leave(self, task: str) -> None:
        """Get off a page Chaser may not be on."""
        tab = self.tab(task)
        if tab is not None and self._link is not None and not self._link.closed.is_set():
            tab.page, tab.url = {}, "about:blank"
            self._link.post("Page.navigate", {"url": "about:blank"}, tab.session)

    # --- Showing who has the page --------------------------------------------------------------------------

    def mark(self, task: str, state: str) -> None:
        """working, waiting, asking, yours, or "" to take the mark off and hand the page back."""
        tab = self.tab(task)
        if tab is None or self._link is None or self._link.closed.is_set():
            return
        tab.mark = "" if state == "yours" else state
        if tab.world:
            self._link.post("Runtime.evaluate", {"expression": f"chaser.mark({json.dumps(state)})", "uniqueContextId": tab.world}, tab.session)

    def carry_on(self, task: str) -> None:
        """The person said yes, or answered: the page is Chaser's to use again."""
        tab = self.tab(task)
        if tab is not None:
            tab.theirs = False

    def resume(self, task: str) -> None:
        tab = self.tab(task)
        if tab is not None and tab.mark in {"waiting", "asking"}:
            self.mark(task, "working")

    def show(self, task: str) -> bool:
        """Bring the task's tab to the front of its browser, at the person's request."""
        tab = self.tab(task)
        if tab is None or self._link is None or self._link.closed.is_set():
            return False
        self._link.post("Page.bringToFront", session=tab.session)
        return True
