"""Stands in for the Codex CLI in the route tests. FAKE_CODEX_MODE picks how it behaves.

It records the arguments and the names of the environment variables it was given, so a
test can prove the plan route hands it no API key and no ChaseOS Cloud key.
"""

import json
import os
import subprocess
import sys
import time

args = sys.argv[1:]
mode = os.environ.get("FAKE_CODEX_MODE", "ok")
log = os.environ.get("FAKE_CODEX_LOG")
if log:
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"args": args, "env": sorted(os.environ)}) + "\n")
if args[:2] == ["login", "status"]:
    print("Logged in using an API key - sk-***" if mode == "apikey" else "Logged in using ChatGPT")
    sys.exit(0)
sent = sys.stdin.read()


def stop(*said: str) -> None:
    """What Codex prints when it can't answer, plus a secret-looking string that must never reach a receipt."""
    sys.stderr.write("\n".join(said) + " session=plan-session-secret-7f3a\n")
    sys.exit(1)


if mode == "limit":
    stop("ERROR: You've hit your usage limit. Try again later.")
if mode == "used-up":  # As a real one did on 22 December 2026, with the time on this computer's clock.
    stop(f"ERROR: You've hit your usage limit. Upgrade to Pro, purchase more credits or try again at {os.environ['FAKE_CODEX_UNTIL']}.")
if mode == "broken":
    stop("ERROR: something else went wrong.")
if mode == "echo":  # Some versions print the request back first.
    stop("user", sent, "ERROR: something else went wrong.")
if mode == "signed-out":
    stop("ERROR: Your access token could not be refreshed. Please log out and sign in again.")
if mode == "hang":  # Stuck, with a helper of its own still running.
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    with open(os.environ["FAKE_CODEX_MARK"], "w", encoding="utf-8") as stream:
        stream.write(f"{os.getpid()} {helper.pid}")
    time.sleep(120)
out = args[args.index("--output-last-message") + 1]
with open(out, "w", encoding="utf-8") as stream:
    stream.write(json.dumps({"thought": "on the plan", "actions": [{"type": "final", "answer": "Done on the ChatGPT plan."}]}))
if mode == "held":  # Something else, such as a scanner, still has the answer open when Codex ends.
    holder = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1]); print('open', flush=True); time.sleep(1.5)", out],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    holder.stdout.readline()
