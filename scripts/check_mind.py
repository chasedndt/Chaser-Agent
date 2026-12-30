"""Use the Keep in mind page as a person would, in a hidden Edge on a temporary folder and port.

    python scripts/check_mind.py --out <folder>

It types a reminder and a watch, leaves a work file the way another program would, and answers the news. No window
appears, no model is used and no real data is touched. Windows with Edge only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_hud import EDGE, Checks, Page, _free_port, _serve, read_private_control_token  # noqa: E402

from chaser_agent import watch  # noqa: E402

BODY = "document.querySelector('#view .view-body')"


def leave_work(home: Path, done: int, state: str) -> None:
    folder = home / "watch" / "work"
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    nodes = [{"id": "map", "kind": "project", "title": "Example map", "state": state, "done": done, "total": 50, "changed": now}]
    temporary = folder / "new.tmp"
    temporary.write_text(json.dumps(watch.work_file("example", "this-computer", nodes, now=now)), encoding="utf-8")
    os.replace(temporary, folder / "example.this-computer.json")


def run(page: Page, check: Checks, out: Path, home: Path) -> None:
    def has(text: str, seconds: float = 40) -> bool:
        return page.until(f"{BODY}?.textContent.includes({json.dumps(text)})", seconds)

    def say(text: str) -> None:
        page.js(f"(() => {{ const box = {BODY}.querySelector('form input'); box.value = {json.dumps(text)}; box.form.requestSubmit(); }})()")

    def show() -> None:
        page.js("window.chaserPanel.open('mind')")

    check("Chaser is ready", page.until("window.chaserPanel && document.getElementById('state-text').textContent === 'Ready'", 90))
    leave_work(home, 20, "working")
    page.js("document.getElementById('chevron').click()")
    page.js("document.querySelector('[data-view=mind]').click()")
    check("the menu opens it", has("Nothing yet. Try: keep an eye on"), page.js(f"{BODY}?.textContent"))
    say("remind me tomorrow at 9am about the next build")
    check("a reminder is kept", has("I'll remind you tomorrow at 09:00: The next build"), page.js(f"{BODY}?.textContent"))
    say("keep an eye on the example map")
    check("a watch says where it stands, from the counts", has("Right now Example map is under way, 20 of 50 done"), page.js(f"{BODY}?.textContent"))
    say("what's the weather like")
    check("other words aren't kept", has("Start with: remind me to"))
    leave_work(home, 46, "working")
    show()
    check("news gives the real share", has("Example map is 92% done (46 of 50)"), page.js(f"{BODY}?.textContent"))
    check("nothing runs off the side", page.js("document.documentElement.scrollWidth <= innerWidth"))
    page.shot(out / "mind-wide.png")
    page.js(f"[...{BODY}.querySelectorAll('button')].find(n => n.textContent === 'Got it').click()")
    check("an answered notice goes", page.until(f"!{BODY}?.textContent.includes('92% done')", 40))
    say("stop watching the example map")
    check("the same words take it away", has("Removed: Example map"), page.js(f"{BODY}?.textContent"))
    # Typed in the chat, with no task started and no AI.
    page.js("window.chaserPanel.open('')")
    page.js("(() => { const box = document.getElementById('input'); box.value = 'remind me in 20 minutes to stretch'; box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); })()")
    check("the chat box takes a reminder too", page.until("document.getElementById('notice').textContent.includes(\"I'll remind you in 20 minutes: Stretch\")", 40), page.js("document.getElementById('notice').textContent"))
    check("and clears what was typed", page.until("document.getElementById('input').value === ''", 10))
    page.call("Emulation.setDeviceMetricsOverride", width=440, height=760, deviceScaleFactor=2, mobile=False)
    show()
    check("it's there in a narrow window", has("Stretch"))
    check("and nothing runs off the side there", page.js("document.documentElement.scrollWidth <= innerWidth"), page.js("[document.documentElement.scrollWidth, innerWidth]"))
    page.shot(out / "mind-narrow.png")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    check = Checks()
    with tempfile.TemporaryDirectory(prefix="chaser-mind-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        port, debug = _free_port(), _free_port()
        service = _serve(work / "data", port)
        browser = page = None
        try:
            token = read_private_control_token(work / "data")
            browser = subprocess.Popen([str(EDGE), "--headless=new", f"--remote-debugging-port={debug}", f"--user-data-dir={work / 'profile'}", "--no-first-run",
                                        "--force-device-scale-factor=2", "--window-size=1200,820", f"http://127.0.0.1:{port}/#token={token}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            page = Page(debug, f"127.0.0.1:{port}")
            page.call("Page.enable")
            run(page, check, out, work / "home")
            print(json.dumps(check.rows, indent=1, ensure_ascii=False), flush=True)
        finally:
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
    return 0 if all(row["passed"] for row in check.rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
