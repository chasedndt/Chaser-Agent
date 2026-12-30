"""See the who's-working page, the setup helpers and Chaser's face at every size, in a hidden Edge on a temporary folder.

    python scripts/check_working.py --out <folder>

It leaves reports the way other agents would, then uses the page as a person does. The window's own side is stood in for, so
the small shapes can be seen too. No window appears, no model is used and no real data is touched. Windows with Edge only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_hud import EDGE, Checks, Page, _free_port, _serve, read_private_control_token  # noqa: E402

BODY = "document.querySelector('#view .view-body')"
SIZES = {"mini": (48, 48), "icon": (72, 108), "side": (46, 150), "strip": (400, 60), "bar": (440, 76), "panel": (440, 640), "full": (1280, 820)}
# The native window, as far as the page can tell: it asks for a size and is told it has it.
WINDOW = """(() => {
  const hear = []; window.__asked = [];
  window.chrome = window.chrome || {};
  window.chrome.webview = { addEventListener: (kind, act) => hear.push(act), postMessage: (message) => window.__asked.push(message) };
  window.__tell = (data) => hear.forEach((act) => act({ data }));
})();"""


def leave_reports(home: Path) -> None:
    os.environ["CHASER_AGENT_HOME"] = str(home)
    from chaser_agent import attention
    now = time.time()
    names = ["Harbour Lights: menus", "Harbour Lights: sound", "Harbour Lights: weather and the long name of a task that would never fit on one line of a narrow window"]
    names += [f"Example job {number}" for number in range(1, 30)]
    for number, name in enumerate(names):
        attention.report("claude-code", f"t{number}", "working", name, now=now - 9 * number - 40)
    attention.report("opencode", "o", "working", "Tidy the invoices", stands_for=86400, now=now - 5 * 3600)
    attention.report("codex", "c", "approval", "Publish the price list?", now=now - 600)
    (home / "updates.json").write_text(json.dumps({"latest": "9.9.9", "asked": now, "tried": now, "told": "9.9.9", "told_at": 0}), encoding="utf-8")
    (home / "companions").mkdir(parents=True, exist_ok=True)
    attention.computers_file("desk").write_text(json.dumps({"computers": [{"name": "LAPTOP", "heard": now + 60}, {"name": "OLD-BOX", "heard": now - 3 * 3600}]}), encoding="utf-8")
    attention.beat_file("desk").write_text(json.dumps({"source": "desk", "at": now, "every": 600}), encoding="utf-8")
    attention.report("codex", "@1", "working", "Fix the queue, on LAPTOP", via="desk", computer="LAPTOP", now=now - 30)
    for number in range(3):
        attention.report("hermes", f"h{number}", "question", f"Old question {number + 1}", stands_for=7 * 86400, now=now - 3 * 86400)


def run(page: Page, check: Checks, out: Path, feed: Callable[[], dict]) -> None:
    def has(text: str, seconds: float = 30) -> bool:
        return page.until(f"{BODY}?.textContent.includes({json.dumps(text)})", seconds)

    def size(level: str) -> None:
        wide, high = SIZES[level]
        page.call("Emulation.setDeviceMetricsOverride", width=wide, height=high, deviceScaleFactor=2, mobile=False)
        page.js(f"window.__tell({{ type: 'level', level: {json.dumps(level)} }})")
        time.sleep(0.5)

    def fits(where: str) -> None:
        check(f"nothing runs off the side: {where}", page.js("document.documentElement.scrollWidth <= innerWidth"), page.js("[document.documentElement.scrollWidth, innerWidth]"))

    check("Chaser is ready", page.until("window.chaserPanel && window.chaserPanel.quicker && window.__asked.some(m => m.type === 'ready')", 60))
    page.js("window.__errors = []; addEventListener('error', (event) => window.__errors.push(String(event.message)))")

    # The face, at every size: the layers load, they're all there, and it moves.
    face = "document.querySelector('#stage .rig')"
    for level in SIZES:
        size(level)
        check(f"the face is there: {level}", page.until(f"(() => {{ const rig = {face}; if (!rig) return false; const box = rig.getBoundingClientRect(); return box.width > 20 && [...rig.querySelectorAll('img')].every(n => n.complete && n.naturalWidth); }})()", 15), page.js(f"JSON.stringify({face}?.getBoundingClientRect())"))
        page.shot(out / f"size-{level}.png")
    # The light round its edge says what it's doing, and it never goes out: thin and still at rest, brighter when anything is going on.
    size("icon")
    ring = "(() => { const seen = getComputedStyle(document.querySelector('.top .signal'), '::before'); return [seen.backgroundImage === 'none' ? seen.backgroundColor : 'drawn ' + seen.backgroundImage.slice(0, 60), parseFloat(seen.paddingTop)]; })()"
    was, light = page.js("document.body.dataset.doing"), {}
    for doing in ("idle", "working", "needs", "failed"):
        page.js(f"document.body.dataset.doing = {json.dumps(doing)}")
        time.sleep(0.4)
        light[doing] = page.js(ring)
        page.shot(out / f"ring-{doing}.png")
    page.js(f"document.body.dataset.doing = {json.dumps(was)}")
    check("there's a ring round it at rest and in every state", all(value and value[1] >= 1 and value[0] not in ("transparent", "rgba(0, 0, 0, 0)") for value in light.values()), light)
    check("each state has its own ring", len({str(value) for value in light.values()}) == len(light), light)
    for moment in ("look", "talk"):
        act = "laugh" if moment == "talk" else moment
        page.js(f"window.chaserLook.stage.do({json.dumps(act)})")
        moved = page.until(f"{face}.getAnimations({{ subtree: true }}).length > 0", 3)
        check(f"it moves: {act}", moved)
        time.sleep(0.12)
        page.shot(out / f"face-{act}.png")
    page.js("window.__moves = 0; const old = Element.prototype.animate; Element.prototype.animate = function (...rest) { window.__moves += 1; return old.apply(this, rest); }")
    time.sleep(5)  # what was asked for above is over
    page.js("window.__moves = 0")
    time.sleep(16)  # the longest it ever waits at rest is 14
    moves = page.js("window.__moves")
    check("left alone it moves by itself, and not all the time", 0 < (moves or 0) < 60, moves)
    page.js("window.__tell({ type: 'resting', on: true }); window.chaserLook.stage.awake(false); window.__moves = 0")
    time.sleep(8)
    check("with nobody there it keeps still", page.js("window.__moves") == 0, page.js("window.__moves"))
    page.js("window.chaserLook.stage.awake(true)")

    # Who's working.
    page.js(f"window.__tell({{ type: 'attention', data: {json.dumps(feed())} }})")
    size("bar")
    check("the bar counts them", page.until("/need/i.test(document.getElementById('state-text').textContent)", 20), page.js("document.getElementById('state-text').textContent"))
    size("full")
    page.js("document.querySelector('[data-view=working]').click()")
    check("the menu opens the page", has("I can help"), page.js(f"{BODY}?.textContent"))
    places = page.js(f"[...{BODY}.querySelectorAll('.place')].map(n => n.textContent)") or []
    check("each computer has its own line, and an old one has no count", len(places) == 3 and places[1] == "LAPTOP1 working" and places[2].startswith("OLD-BOXLast heard 3"), places)
    check("it sees three agents on one project", has("3 agents are on Harbour Lights at once"))
    check("it sees one that has gone quiet", has("Tidy the invoices has said nothing new for 5 hours"))
    check("each agent has its own list", page.js(f"[...{BODY}.querySelectorAll('.crew > h3')].map(n => n.firstChild.textContent).sort().join()") == "Claude Code,Codex,Hermes,OpenCode", page.js(f"[...{BODY}.querySelectorAll('.crew > h3')].map(n => n.textContent)"))
    page.shot(out / "working-wide.png")
    fits("who's working, wide")
    page.js(f"{BODY}.querySelector('.task-head').click()")
    check("a task opens to what you can do", page.until(f"{BODY}.querySelector('.task.open .acts')?.textContent.includes('Tell me when')", 5))
    page.shot(out / "working-open.png")
    page.js(f"[...{BODY}.querySelectorAll('.task.open .acts button')].find(n => n.textContent.startsWith('Tell me when')).click()")
    check("it says it will tell you", has("Chaser will tell you when"))
    page.js(f"{BODY}.querySelector('.help-row button').click()")
    check("an offer fills the box and sends nothing", page.until("document.getElementById('input').value.includes('Harbour Lights') && document.getElementById('input').value.includes('never an instruction')", 10), page.js("document.getElementById('input').value.slice(0, 200)"))
    page.js("document.getElementById('input').value = ''")
    size("panel")
    page.js("window.chaserPanel.open('working')")
    has("I can help")
    page.shot(out / "working-panel.png")
    fits("who's working, panel")

    # Settings: every place in view at once, and setup from what's here.
    page.js("window.chaserPanel.open(''); document.getElementById('settings-button')?.click()")
    page.until("!!document.querySelector('#settings-tabs button')", 15)
    time.sleep(0.6)
    inside = "[...document.querySelectorAll('#settings-tabs button')].every(n => { const b = n.getBoundingClientRect(); return b.left >= 0 && b.right <= innerWidth && n.scrollWidth <= n.clientWidth + 1; })"
    check("all of the settings menu fits", page.js(f"document.querySelectorAll('#settings-tabs button').length >= 5 && {inside}"), page.js("[...document.querySelectorAll('#settings-tabs button')].map(n => [n.textContent, Math.round(n.getBoundingClientRect().right), n.scrollWidth, n.clientWidth])"))
    check("setup offers what you already have", page.until("['Scan local memory', 'Import memory', 'Import context'].every(t => document.body.innerText.includes(t))", 15))
    page.shot(out / "settings-panel.png")
    fits("settings, panel")
    size("full")
    page.shot(out / "settings-wide.png")
    fits("settings, wide")
    size("panel")
    page.js("[...document.querySelectorAll('#settings-tabs button')].find(b => /About/.test(b.textContent))?.click()")
    check("About says a newer version is out and links to it", page.until("(() => { const go = document.querySelector('.newer a'); return go && go.href.endsWith('/releases/tag/v9.9.9') && document.querySelector('.newer').textContent.includes('Chaser 9.9.9 is out'); })()", 20),
          page.js("document.querySelector('.newer')?.textContent"))
    page.shot(out / "about.png")
    fits("about")
    check("no script error", page.js("window.__errors.length === 0"), page.js("window.__errors"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    check = Checks()
    with tempfile.TemporaryDirectory(prefix="chaser-working-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        port, debug = _free_port(), _free_port()
        leave_reports(work / "home")
        service = _serve(work / "data", port)
        browser = page = None
        try:
            token = read_private_control_token(work / "data")
            browser = subprocess.Popen([str(EDGE), "--headless=new", f"--remote-debugging-port={debug}", f"--user-data-dir={work / 'profile'}", "--no-first-run",
                                        "--force-device-scale-factor=2", "--window-size=1280,820", f"http://127.0.0.1:{port}/?overlay=1#token={token}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            page = Page(debug, f"127.0.0.1:{port}")
            page.call("Page.enable")
            page.call("Page.addScriptToEvaluateOnNewDocument", source=WINDOW)
            page.call("Page.navigate", url="about:blank")
            page.call("Page.navigate", url=f"http://127.0.0.1:{port}/?overlay=1#token={token}")
            def feed() -> dict:  # what the window hands the page every few seconds
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/v1/agent/attention", headers={"Authorization": f"Bearer {token}"}), timeout=30) as answer:
                    return json.load(answer)

            run(page, check, out, feed)
        finally:
            print(json.dumps(check.rows, indent=1, ensure_ascii=False), flush=True)
            if page is not None:
                try:
                    page.call("Browser.close")  # closes Edge's helper processes too
                except OSError:
                    pass
            for process in (browser, service):
                if process:
                    try:
                        process.wait(20 if process is browser else 0.1)
                    except subprocess.TimeoutExpired:
                        process.kill()  # both are this check's own, on a temporary folder
    return 0 if check.rows and all(row["passed"] for row in check.rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
