"""`chaser overlay` and `chaser attention`."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from chaser_agent import attention
from chaser_agent.overlay import build as builder
from chaser_agent.overlay import launcher
from chaser_agent.overlay import package as packager
from chaser_agent.overlay import release as releaser

SIZES = {"mini": "just the face", "icon": "a head in a box", "side": "a tab on the side", "bar": "the bar", "panel": "the panel", "full": "filling the screen"}
SAID = {"hide": "Hidden. Find Chaser by the clock.", "toggle": "Done.", "close": "The overlay is closed. Chaser itself is still running."}


def _build(args: argparse.Namespace) -> int:
    try:
        built = builder.build(launcher.program().parent, webview2=Path(args.webview2) if args.webview2 else None)
    except PermissionError:
        print("The overlay is open, so its program can't be replaced. Close it first with: chaser overlay close")
        return 1
    except (builder.CannotBuild, OSError) as exc:
        print(exc)
        return 1
    print(f"Built {built}")
    return 0


def _package(args: argparse.Namespace) -> int:
    if not args.value:
        print("Name an empty folder to make the private copy in: chaser overlay package FOLDER")
        return 2
    try:
        made = packager.package(Path(args.value).resolve(), webview2=Path(args.webview2) if args.webview2 else None)
    except (builder.CannotBuild, OSError) as exc:
        print(exc)
        return 1
    if args.json:
        print(json.dumps(made, indent=1))
    else:
        print(f"Made {made['program']} ({made['bytes'] / 1e6:.0f} MB, {made['files']} files). It isn't signed, so Windows may warn about it on another computer.")
    return 0


def _release(args: argparse.Namespace) -> int:
    if not args.value or not args.python:
        print("Name an empty folder, and the Python from python.org to put inside: chaser overlay release FOLDER --python PYTHON_FOLDER")
        return 2
    try:
        made = releaser.release(Path(args.value).resolve(), python=Path(args.python), webview2=Path(args.webview2) if args.webview2 else None, sign=args.sign)
    except (builder.CannotBuild, subprocess.SubprocessError, OSError) as exc:
        print(exc)
        return 1
    if args.json:
        print(json.dumps(made, indent=1))
        return 0
    for name, row in made["downloads"].items():
        print(f"{name}  {row['bytes'] / 1e6:.0f} MB  {row['sha256']}")
    print("Signed." if made["signed"] else "Not signed. Name a signing command with --sign before giving it to anyone.")
    return 0


def _show_status(reply: dict) -> None:
    print(f"Chaser is {SIZES.get(reply['level'], reply['level'])}, {'on screen' if reply['visible'] else 'hidden'}, with {reply['waiting']} waiting for you.")
    print(f"  Connected: {'yes' if reply['contact'] else 'no. ' + reply['message']}")
    print(f"  Left out of screenshots and screen shares: {'yes' if reply['left_out_of_capture'] else 'no'}")
    for name, row in reply["keys"].items():
        print(f"  {row['chord'] or name}: {'on' if row['held'] else 'taken by another app'}")


def run_overlay(args: argparse.Namespace) -> int:
    if args.action == "build":
        return _build(args)
    if args.action == "package":
        return _package(args)
    if args.action == "release":
        return _release(args)
    if args.action == "capture" and args.value not in {"show", "hide"}:
        print("Say which: chaser overlay capture show, or chaser overlay capture hide")
        return 2
    if args.action in {"open", *launcher.LEVELS}:
        ok, message, state = launcher.start(None if args.action == "open" else args.action)
        print(json.dumps(state, indent=1) if args.json and state else message)
        return 0 if ok else 1
    command = {"do": {"close": "quit"}.get(args.action, args.action)}
    if args.action == "capture":
        command["visible"] = args.value == "show"
    reply = launcher.send(command)
    if reply is None:
        print("The overlay isn't open. Start it with: chaser overlay")
        return 3
    if args.json:
        print(json.dumps(reply, indent=1))
    elif args.action == "status":
        _show_status(reply)
    elif args.action == "capture":
        print("Screenshots and screen shares " + ("show it now." if args.value == "show" else "leave it out."))
    else:
        print(SAID[args.action])
    return 0


def _event(args: argparse.Namespace) -> dict:
    """A hook's event: Codex passes it as the last argument, Claude Code on standard input."""
    value = json.loads(args.event if args.event else sys.stdin.read(200_000))
    if not isinstance(value, dict):
        raise ValueError("The event isn't an object")
    return value


def _list(args: argparse.Namespace) -> None:
    rows = attention.reported()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    for row in rows:
        print(f"{attention.label(row['source'])}: {row['title']} ({'no recent word' if row['state'] == 'silent' else row['kind']}, {int((time.time() - row['heard']) // 60)} min)")
    if not rows:
        print("No other agent has reported anything. Chaser's own are under: chaser waiting")


def run_attention(args: argparse.Namespace) -> int:
    source = args.source or ""
    if args.action == "hook":
        # An agent's own work must never fail because this did, so a hook always succeeds and says nothing.
        try:
            attention.from_hook(source, _event(args))
        except (ValueError, OSError):
            pass
        return 0
    try:
        if args.action == "report":
            item = attention.report(source, args.id or "main", args.kind, args.title or "", detail=args.detail or "", link=args.link or "",
                                    stands_for=args.minutes * 60 if args.minutes else None, every=args.every)
            print(f"Reported: {item['title']}")
        elif args.action == "clear":
            print(f"Cleared {attention.clear(source, args.id)}.")
        elif args.action == "setup":
            print(attention.hook_setup(source))
        else:
            _list(args)
    except ValueError as exc:
        print(exc)
        return 2
    return 0


def add_parsers(sub: argparse._SubParsersAction) -> None:
    window = sub.add_parser("overlay", help="Chaser on screen in every app: a head in a box, a tab at the side, a bar, a panel or the full screen (Windows).")
    window.add_argument("action", nargs="?", default="open", choices=["open", *launcher.LEVELS, "hide", "toggle", "status", "capture", "close", "build", "package", "release"])
    window.add_argument("value", nargs="?", help="With capture: show or hide, for screenshots and screen shares, which leave it out by default. With package: the empty folder for a private copy. With release: the empty folder for the files people download.")
    window.add_argument("--webview2", help="With build and package: a folder holding Microsoft's WebView2 libraries.")
    window.add_argument("--python", help="With release: the python.org Python to put inside.")
    window.add_argument("--sign", help="With release: a command that signs one program, given its path.")
    window.add_argument("--json", action="store_true")
    window.set_defaults(func=run_overlay)
    needs = sub.add_parser("attention", help="What other agents on this computer need from you, in the same list as Chaser's.")
    needs.add_argument("action", nargs="?", default="list", choices=["list", "report", "clear", "hook", "setup"])
    needs.add_argument("source", nargs="?", help="The agent, for example codex or claude-code.")
    needs.add_argument("event", nargs="?", help=argparse.SUPPRESS)
    needs.add_argument("--id", help="Which of its tasks. The same id replaces the last report.")
    needs.add_argument("--kind", default="question", choices=sorted(attention.STANDS_FOR))
    needs.add_argument("--title")
    needs.add_argument("--detail")
    needs.add_argument("--link", help="https, or a page on this computer.")
    needs.add_argument("--minutes", type=float, help="How long it stands if nothing replaces it.")
    needs.add_argument("--every", type=float, metavar="SECONDS", help="A promise to report again this often. Miss it and the list says there's been no recent word.")
    needs.add_argument("--json", action="store_true")
    needs.set_defaults(func=run_attention)
