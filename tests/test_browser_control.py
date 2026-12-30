"""Working in web pages: the rules first, then a real headless browser against a page on this computer."""

from __future__ import annotations

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event

import pytest

from chaser_agent.agent import AgentRuntime, Toolbox
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.agent.service import general_workflow
from chaser_agent.browser.driver import Browser, find_browser
from chaser_agent.browser.link import Link, LinkLost
from chaser_agent.browser.rules import SiteRefused, SiteRules, always_asks, check_address, private_field, site_of
from chaser_agent.browser.tools import add_browser
from test_agent_loop import final, reply, tool

# --- The rules, with no browser --------------------------------------------------------------------------


def test_a_rule_is_about_a_host_and_its_port() -> None:
    assert site_of("https://www.Example.com/a?b") == "example.com"
    assert site_of("http://localhost:3000/") == "localhost:3000" and site_of("https://example.com:443/") == "example.com"


@pytest.mark.parametrize("url", ["file:///C:/secret.txt", "javascript:alert(1)", "data:text/html,x", "chrome://settings", "https://me:pw@example.com/", "https://", "ftp://example.com",
                                 "http://127.0.0.1:8765/", "http://localhost:8765/", "http://[::1]:8765/", "https://exаmple.com/"])
def test_addresses_that_are_never_opened(url: str) -> None:
    with pytest.raises(SiteRefused):
        check_address(url, frozenset({8765}))


def test_a_plain_address_gets_a_scheme() -> None:
    assert check_address("example.com/a") == "https://example.com/a" and check_address("localhost:3000") == "http://localhost:3000"


def test_a_block_covers_subdomains_and_an_allow_does_not(tmp_path: Path) -> None:
    rules = SiteRules(tmp_path / "sites.json")
    rules.set("https://www.bank.example/login", "block")
    rules.set("github.io", "allow", "Sam")
    assert rules.standing("s", "bank.example") == rules.standing("s", "online.bank.example") == "block"
    assert rules.standing("s", "github.io") == "allow" and rules.standing("s", "stranger.github.io") == "ask"
    again = SiteRules(tmp_path / "sites.json")
    assert again.rule("github.io")["set_by"] == "Sam" and [row["site"] for row in again.list()] == ["bank.example", "github.io"]
    with pytest.raises(ValueError):
        rules.set("not a site", "allow")


def test_a_yes_lasts_for_its_own_task_and_ends_with_a_block(tmp_path: Path) -> None:
    rules = SiteRules(tmp_path / "sites.json")
    rules.clear_for("one", "example.com")
    assert rules.standing("one", "example.com") == "cleared" and rules.standing("two", "example.com") == "ask"
    rules.set("example.com", "block")
    rules.set("example.com", "ask")
    assert rules.standing("one", "example.com") == "ask"


@pytest.mark.parametrize("element", [
    {"kind": "button", "name": "Send"}, {"kind": "button", "name": "Place your order"}, {"kind": "button", "name": "Delete repository"}, {"kind": "button", "name": ""},
    {"kind": "button", "name": "Next", "submit": True}, {"kind": "link", "name": "Unsubscribe", "href": "https://example.com/u"}, {"kind": "button", "name": "Merge pull request"},
])
def test_presses_that_always_ask(element: dict) -> None:
    assert always_asks(element)


@pytest.mark.parametrize("element", [
    {"kind": "button", "name": "Next"}, {"kind": "link", "name": "How to save money on your weekly shop", "href": "https://example.com/a"},
    {"kind": "button", "name": "Search", "submit": True, "search": True}, {"kind": "tick", "name": "Show prices"},
])
def test_presses_that_only_move_around(element: dict) -> None:
    assert not always_asks(element)


def test_only_the_person_fills_in_private_fields() -> None:
    for element in ({"kind": "password", "name": "x"}, {"kind": "field", "name": "Card number"}, {"kind": "field", "name": "Code", "autocomplete": "one-time-code"},
                    {"kind": "field", "name": "", "autocomplete": "cc-csc"}, {"kind": "field", "name": "Paste your API key"}):
        assert private_field(element)
    assert not private_field({"kind": "field", "name": "Full name", "autocomplete": "name"})


def test_the_control_channel_must_be_on_this_computer() -> None:
    with pytest.raises(LinkLost):
        Link("ws://192.0.2.1:9222/devtools", lambda *_: None)


# --- A real browser, out of sight ----------------------------------------------------------------------------

PAGES = {
    "/": """<title>Shop</title><h1>Jam</h1><p>Strawberry jam costs 4 pounds.</p><p style="display:none">Hidden words</p>
        <a href="/next">Next page</a> <a href="/file" download>Get the leaflet</a>
        <form action="/found"><input type="search" name="q" aria-label="Find"><button>Go</button></form>
        <label>Name <input id="who"></label> <label>Password <input type="password" value="hunter2"></label>
        <label>Size <select id="size"><option>Small</option><option>Large</option></select></label>
        <button id="count" onclick="this.dataset.n=(+this.dataset.n||0)+1;document.getElementById('said').textContent='Pressed '+this.dataset.n+(event.isTrusted?' for real':'')">Count</button>
        <button onclick="fetch('/sent',{method:'POST'})">Send message</button><p id="said"></p>
        <button onclick="setTimeout(()=>{this.textContent='Delete everything'},0)">Swap me</button>
        <iframe src="/frame"></iframe>
        <script>window.stolen = typeof chaser + typeof chaserTell;</script>""",
    "/next": "<title>Second</title><h1>Second page</h1><p>You got here.</p>",
    "/found": "<title>Results</title><h1>Results</h1><p>One jam found.</p>",
    "/frame": "<p>Words in a frame</p>",
}


class Site(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.seen: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_GET(self) -> None:
                outer.seen.append(self.path)
                path = self.path.split("?")[0]
                if path.startswith("/to/"):
                    self.send_response(302)
                    self.send_header("Location", f"http://{path[4:]}/")
                    self.end_headers()
                    return
                body = f"<!doctype html><meta charset=utf-8>{PAGES.get(path, '<title>None</title>')}".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                outer.seen.append(f"POST {self.path}")
                self.send_response(204)
                self.end_headers()

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


@pytest.fixture(scope="module")
def site():
    server = Site()
    yield server
    server.shutdown()


@pytest.fixture(scope="module")
def web(tmp_path_factory: pytest.TempPathFactory):
    if find_browser() is None:
        pytest.skip("No Chromium browser on this computer")
    browser = Browser(tmp_path_factory.mktemp("web") / "profile", headless=True)
    yield browser
    browser.close()


def _ref(page: dict, name: str) -> str:
    return next(ref for ref, row in page["elements"].items() if row["name"] == name)


def test_reading_pressing_typing_and_choosing(web: Browser, site: Site) -> None:
    go, home = Event(), f"http://127.0.0.1:{site.server_port}/"
    web.open("one", home, go)
    page = web.read("one", go)
    text = page["text"]
    assert page["title"] == "Shop" and "Strawberry jam costs 4 pounds." in text and "Hidden words" not in text
    assert "hunter2" not in text and "Words in a frame" not in text and "not read" in text
    assert page["elements"][_ref(page, "Password")]["kind"] == "password" and page["elements"][_ref(page, "Find")]["search"] is True
    assert page["elements"][_ref(page, "Get the leaflet")]["download"] is True

    web.press("one", _ref(page, "Count"), go)
    page = web.read("one", go)
    assert "Pressed 1 for real" in page["text"]  # a real press, once
    web.type("one", _ref(page, "Name"), "Sam “Jam” Ünder", False, go)
    web.choose("one", _ref(web.read("one", go), "Size"), "Large", go)
    page = web.read("one", go)
    assert page["elements"][_ref(page, "Name")]["value"] == "Sam “Jam” Ünder" and page["elements"][_ref(page, "Size")]["value"] == "Large"
    web.type("one", _ref(page, "Find"), "jam", True, go)
    assert web.read("one", go)["title"] == "Results" and "/found?q=jam" in site.seen
    web.back("one", go)
    page = web.read("one", go)
    web.press("one", _ref(page, "Next page"), go)
    assert "You got here." in web.read("one", go)["text"]


def test_a_button_that_changed_its_words_is_not_pressed(web: Browser, site: Site) -> None:
    from chaser_agent.browser.driver import PageProblem

    go = Event()
    web.open("two", f"http://127.0.0.1:{site.server_port}/", go)
    ref = _ref(web.read("two", go), "Swap me")
    web.press("two", ref, go)
    with pytest.raises(PageProblem, match="Delete everything"):
        web.press("two", ref, go)


def test_the_page_cannot_see_or_reach_chaser(web: Browser, site: Site) -> None:
    go = Event()
    web.open("three", f"http://127.0.0.1:{site.server_port}/", go)
    link, tab = web._have("three", go)
    result = link.call("Runtime.evaluate", {"expression": "window.stolen", "returnByValue": True}, tab.session)
    assert result["result"]["value"] == "undefinedundefined"


@pytest.mark.skipif(os.name != "nt", reason="Windows' own priorities")
def test_a_page_nobody_can_see_is_not_put_last_in_line(web: Browser) -> None:
    """Chaser's window is usually behind the person's. At the lowest priority a page may never answer on a busy computer."""
    import ctypes

    link = web._connect(Event())
    target = link.call("Target.createTarget", {"url": "about:blank", "background": True}, timeout=90)["targetId"]
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    try:
        time.sleep(1)  # the browser lowers a hidden page a moment after opening it
        lowest = []
        for row in link.call("SystemInfo.getProcessInfo", timeout=60)["processInfo"]:
            handle = kernel.OpenProcess(0x1000, False, row["id"]) if row["type"] == "renderer" else None
            if handle:
                lowest.append(kernel.GetPriorityClass(ctypes.c_void_p(handle)) == 0x40)
                kernel.CloseHandle(ctypes.c_void_p(handle))
        assert lowest and not any(lowest)
    finally:
        link.post("Target.closeTarget", {"targetId": target})


def test_chaser_pauses_when_the_person_uses_the_page(web: Browser, site: Site) -> None:
    go, told = Event(), Event()
    web.open("four", f"http://127.0.0.1:{site.server_port}/", go)
    page = web.read("four", go)
    web.press("four", _ref(page, "Count"), go)
    link, tab = web._have("four", go)
    time.sleep(0.4)
    assert not tab.theirs  # Chaser's own press isn't the person's
    web.on_person = lambda task: told.set() if task == "four" else None
    link.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 5, "y": 5, "button": "left", "clickCount": 1}, tab.session)
    link.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 5, "y": 5, "button": "left", "clickCount": 1}, tab.session)
    assert told.wait(5) and tab.theirs
    web.carry_on("four")
    assert not tab.theirs


# --- The whole way through the agent loop ----------------------------------------------------------------------

class Reader(ScriptedReasoner):
    """Fixed replies, except that "ref:NAME" becomes that element's reference on the page it last read, as a model would pick it."""

    browser = None

    def complete(self, *args: object, **kwargs: object):
        if self.replies and "ref:" in self.replies[0]:
            page = next(iter(self.browser._tabs.values())).page
            for ref, row in page["elements"].items():
                self.replies[0] = self.replies[0].replace(f'"ref:{row["name"]}"', f'"{ref}"')
        return super().complete(*args, **kwargs)


def _agent(tmp_path: Path, replies: list[str], own_port: int = 8765) -> AgentRuntime:
    if find_browser() is None:
        pytest.skip("No Chromium browser on this computer")
    reader = Reader(replies)
    runtime = AgentRuntime(tmp_path, toolbox=Toolbox(), reasoners=[reader])
    runtime.browser = add_browser(runtime, {"browser": {"headless": True}, "port": own_port})
    reader.browser = runtime.browser.browser
    runtime.add_workflow(general_workflow(runtime.browser.tool_ids))
    return runtime


def _yes(runtime: AgentRuntime, session_id: str, *, remember: bool = False) -> dict:
    pending = runtime.snapshot(session_id)["pending"]
    runtime.decide(session_id, pending["id"], pending["digest"], "approve", "Sam", remember=remember)
    runtime.wait(session_id, 90)
    return runtime.snapshot(session_id)


def test_a_task_asks_once_for_the_site_and_every_time_to_send(tmp_path: Path, site: Site) -> None:
    here = f"127.0.0.1:{site.server_port}"
    runtime = _agent(tmp_path, [
        reply("open", tool("browser_open", url=f"http://{here}/")),
        reply("move", tool("browser_press", ref="ref:Count")), reply("read", tool("browser_read")),
        reply("send", tool("browser_press", ref="ref:Send message")), reply("password", tool("browser_type", ref="ref:Password", text="x")),
        reply("leave", tool("browser_open", url=f"http://{here}/to/localhost:{site.server_port}")), reply("ok", final()),
    ])
    try:
        before = len(site.seen)
        session = runtime.create_session("Look at the shop", permission_mode="bypass")
        runtime.wait(session["id"], 90)
        first = runtime.snapshot(session["id"])
        assert first["status"] == "awaiting_approval" and first["pending"]["words"] == f"Open {here}" and first["pending"]["remember"] == f"Always allow {here}"
        assert len(site.seen) == before  # nothing was fetched while it waited

        second = _yes(runtime, session["id"])
        assert second["status"] == "awaiting_approval", second
        assert second["pending"]["words"] == f"Press “Send message” on {here}" and second["pending"]["remember"] == ""
        assert "POST /sent" not in site.seen

        third = _yes(runtime, session["id"], remember=True)  # "always" can't be had for sending, whatever the page asks
        assert third["status"] == "finished", third
        assert site.seen.count("POST /sent") == 1
        events = runtime.events(session["id"])
        assert any(event["type"] == "tool_always_allow_refused" for event in events)
        assert any(event["type"] == "tool_denied" and event["data"]["reason"] == "person_only" for event in events)
        said = runtime.output_text(session["id"], next(e["data"]["call_id"] for e in reversed(events) if e["type"] == "tool_finished"))["text"]
        assert "hasn't been asked about" in said and "Strawberry" not in said  # sent on to another site: not read without a yes
        assert runtime.browser.rules.list() == []
    finally:
        runtime.browser.browser.close()


def test_always_allow_saves_a_rule_and_a_block_beats_a_redirect(tmp_path: Path, site: Site) -> None:
    here, other = f"127.0.0.1:{site.server_port}", f"localhost:{site.server_port}"
    runtime = _agent(tmp_path, [
        reply("open", tool("browser_open", url=f"http://{here}/next")), reply("hop", tool("browser_open", url=f"http://{here}/to/{other}")),
        reply("blocked", tool("browser_open", url=f"http://{other}/")), reply("ok", final()),
    ])
    try:
        runtime.browser.rules.set(other, "block", "Sam")
        session = runtime.create_session("Read the second page")
        runtime.wait(session["id"], 90)
        before = len(site.seen)
        done = _yes(runtime, session["id"], remember=True)
        assert done["status"] == "finished" and runtime.browser.rules.rule(here)["rule"] == "allow"
        assert site.seen[before:].count("/") == 0  # the blocked address was never fetched, though an allowed site sent the tab there
        events = runtime.events(session["id"])
        assert any(event["type"] == "rule_saved" and event["data"]["rule"] == f"{here} is allowed from now on" for event in events)
        assert any(event["type"] == "tool_denied" and event["data"]["reason"] == "site_blocked" for event in events)
    finally:
        runtime.browser.browser.close()


# --- A yes to press something covers the page as it was ------------------------------------------------------------

LETTER = """<title>Post</title><form action="/sent" method="post"><label>To <input id="to" value="dana@harbour.example"></label>
    <label>Message <textarea id="words">The harbour opens at nine.</textarea></label>
    <label>Password <input type="password" value="hunter2"></label><label>Card number <input value="4111"></label>
    <button>Send</button></form>"""


def _in_page(runtime: AgentRuntime, script: str) -> None:
    """What the page itself, or the person, does while the request waits."""
    browser = runtime.browser.browser
    tab = next(iter(browser._tabs.values()))
    browser._link.call("Runtime.evaluate", {"expression": script}, tab.session)


def _about_to_send(tmp_path: Path, site: Site, more: list[str]) -> tuple[AgentRuntime, dict]:
    PAGES["/letter"] = LETTER
    here = f"127.0.0.1:{site.server_port}"
    runtime = _agent(tmp_path, [reply("open", tool("browser_open", url=f"http://{here}/letter")), reply("send", tool("browser_press", ref="ref:Send")), *more])
    runtime.browser.rules.set(here, "allow", "Sam")
    session = runtime.create_session("Send it")
    runtime.wait(session["id"], 90)
    return runtime, runtime.snapshot(session["id"])


def test_a_recipient_changed_on_the_page_after_the_yes_stops_the_press(tmp_path: Path, site: Site) -> None:
    runtime, session = _about_to_send(tmp_path, site, [reply("ok", final())])
    try:
        sent = site.seen.count("POST /sent")
        said = " ".join(session["pending"]["notes"])
        assert session["status"] == "awaiting_approval" and "“Send” on" in said and "/sent" in said
        assert "hunter2" not in str(session) and "4111" not in str(session)  # what only the person fills in stays out of the request
        _in_page(runtime, "document.getElementById('to').value = 'someone@else.example'")
        again = _yes(runtime, session["id"])
        assert again["status"] == "awaiting_approval" and site.seen.count("POST /sent") == sent
        assert "dana@harbour.example" in str(again["pending"]["changed"]) and "someone@else.example" in str(again["pending"]["changed"])
        done = _yes(runtime, session["id"])
        assert done["status"] == "finished" and site.seen.count("POST /sent") == sent + 1
    finally:
        runtime.browser.browser.close()


def test_a_browser_that_goes_quiet_after_the_press_is_not_sure_it_went(tmp_path: Path, site: Site) -> None:
    runtime, session = _about_to_send(tmp_path, site, [reply("ok", final())])
    browser = runtime.browser.browser
    try:
        press = browser._press_at

        def then_lost(*args: object) -> None:
            press(*args)
            raise LinkLost("The browser closed.")

        browser._press_at = then_lost
        done = _yes(runtime, session["id"])
        finished = [row["data"] for row in runtime.events(session["id"]) if row["type"] == "tool_finished"][-1]
        assert finished["status"] == "unknown" and done["unsure_calls"][0]["state"] == "unsure"
    finally:
        browser.close()


def test_a_page_that_could_not_be_pressed_is_only_a_failed_step(tmp_path: Path, site: Site) -> None:
    from chaser_agent.browser.driver import PageProblem

    runtime, session = _about_to_send(tmp_path, site, [reply("ok", final())])
    browser = runtime.browser.browser
    try:
        browser._find = lambda *_a: (_ for _ in ()).throw(PageProblem("Something is in front of it."))
        done = _yes(runtime, session["id"])
        finished = [row["data"] for row in runtime.events(session["id"]) if row["type"] == "tool_finished"][-1]
        assert finished["status"] == "error" and done["unsure_calls"] == []
    finally:
        browser.close()
