"""`chaser memory`, `chaser sites` and `chaser record`: the same view of Chaser the app gives, in the terminal."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

RULE_WORDS = {"allow": "allowed", "ask": "asks first", "block": "blocked"}


def _ask(path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    """The running service's answer, or (0, why not)."""
    from chaser_agent import chaser_cli, chaser_home

    settings = chaser_home.load()
    if not chaser_cli._running(settings):
        return 0, "Chaser isn't running. Start it with: chaser gateway start"
    return chaser_cli._service_call(settings, "GET" if body is None else "POST", path, body)


def _said(status: int, value: Any) -> int:
    """Print what went wrong, if anything did."""
    if 200 <= status < 300:
        return 0
    print(f"  {value if isinstance(value, str) else ((value or {}).get('error') or {}).get('message') or 'That did not work.'}")
    return 1


def _when(stamp: str | None) -> str:
    return datetime.fromisoformat(stamp).astimezone().strftime("%d %b %H:%M") if stamp else ""


def _find(rows: list[dict[str, Any]], start: str) -> str:
    """A memory's full id from its first few characters after "mem-"."""
    found = [row["id"] for row in rows if row["id"] == start or row["id"].removeprefix("mem-").startswith(start.removeprefix("mem-"))]
    if len(found) != 1:
        raise ValueError(f"{'No memory starts' if not found else 'More than one memory starts'} with {start!r}. See: chaser memory")
    return found[0]


def _confirm(question: str, yes: bool) -> bool:
    from chaser_agent import chaser_cli

    return yes or (chaser_cli.interactive_terminal() and chaser_cli.confirm(question, default=False))


def run_memory(args: argparse.Namespace) -> int:
    status, view = _ask("/v1/agent/memory")
    if _said(status, view):
        return 1
    action, words = args.action, " ".join(args.words).strip()
    try:
        if action == "list":
            if args.json:
                print(json.dumps(view, ensure_ascii=False, indent=1))
                return 0
            if view["paused"]:
                print("  Memory is paused: nothing is used or suggested. Start it again with: chaser memory resume")
            for topic in view["topics"]:
                print(f"\n  {topic['title']}  ({topic['kind_label']})" + (f"\n  {topic['summary']}" if topic["written"] else ""))
                for row in topic["memories"]:
                    print(f"    {row['id'][4:10]}  {row['text']}" + (f"  (used {row['used']} times)" if row["used"] else ""))
            if view["suggested"]:
                print("\n  Chaser would like to remember")
                for row in view["suggested"]:
                    print(f"    {row['id'][4:10]}  {row['text']}")
                print("\n  Keep or refuse one with: chaser memory keep ID, or chaser memory decline ID. Keep them all with: chaser memory keep-all")
            if view["settings"]["noticed"]:
                print(f"\n  Chaser left something out because it was about {view['settings']['noticed']}. Allow that with: chaser memory sensitive on")
            if not view["kept"] and not view["suggested"]:
                print("  Nothing is remembered yet. Add something with: chaser memory add WORDS")
            return 0
        if action == "export":
            status, value = _ask("/v1/agent/memory/export")
            if not _said(status, value):
                print(value["text"])
            return 0 if status == 200 else 1
        if action == "keep-all":
            status, value = _ask("/v1/agent/memory/keep-all", {})
            if not _said(status, value):
                print(f"  Kept {value['kept']}.")
            return 0 if status == 200 else 1
        if action in {"sensitive", "suggest"}:
            if words not in {"on", "off"}:
                state = "on" if view["settings"][action] else "off"
                print(f"  {'Sensitive subjects are' if action == 'sensitive' else 'Suggesting new memories is'} {state}. Change it with: chaser memory {action} {'off' if state == 'on' else 'on'}")
                return 0 if not words else 2
            code = _said(*_ask("/v1/agent/memory/switch", {"name": action, "on": words == "on"}))
            if not code:
                print(f"  {'Sensitive subjects are' if action == 'sensitive' else 'Suggesting new memories is'} {words}.")
            return code
        if action == "import":
            from pathlib import Path

            path = Path(words)
            if not words or not path.is_file():
                print("  Name a text file with one memory on each line: chaser memory import FILE")
                return 2
            status, value = _ask("/v1/agent/memory/bring", {"text": path.read_text(encoding="utf-8-sig", errors="replace")})
            if not _said(status, value):
                print(f"  {value['suggested']} waiting for you to keep or refuse. {value['known']} were known already and {value['left_out']} were left out.")
            return 0 if status == 200 else 1
        if action in {"pause", "resume"}:
            code = _said(*_ask("/v1/agent/memory/pause", {"paused": action == "pause"}))
            if not code:
                print("  Memory is paused. Nothing was deleted." if action == "pause" else "  Memory is on.")
            return code
        if action == "clear":
            count = len(view["kept"]) + len(view["suggested"])
            if not count or not _confirm(f"Delete all {count} memories? This can't be undone.", args.yes):
                print("  Nothing was deleted.")
                return 0
            code = _said(*_ask("/v1/agent/memory/delete-all", {"confirm": True}))
            if not code:
                print(f"  Deleted {count}.")
            return code
        if not words:
            print(f"  Say what: chaser memory {action} {'WORDS' if action == 'add' else 'ID'}")
            return 2
        if action == "add":
            body = {"text": words, "kind": args.kind, "topic": args.topic, "allow": args.sensitive}
        else:
            first, _, rest = words.partition(" ")
            body = {"id": _find(view["kept"] + view["suggested"], first)}
            if action == "edit":
                if not rest:
                    print("  Say the new words: chaser memory edit ID WORDS")
                    return 2
                body["text"] = rest
            if action in {"edit", "keep"}:
                body |= {"allow": args.sensitive} | ({"topic": args.topic} if args.topic else {})
    except ValueError as exc:
        print(f"  {exc}")
        return 2
    if action == "show":
        status, value = _ask(f"/v1/agent/memory/{quote(body['id'])}")
        if _said(status, value):
            return 1
        print(f"  {value['text']}\n  {value['kind_label']}, under {value['topic']}. " + (f"Kept {_when(value['changed_at'])}." if value["changed_at"] else "Waiting for you to keep or refuse it."))
        if value["why"]:
            print(f"  Why it was suggested: {value['why']}")
        for row in value["earlier"]:
            print(f"  Before: {row['text']}")
        for row in value["used_in"]:
            print(f"  Used {_when(row['at'])} in {row['session_id']}. {row['why']}")
        return 0
    if action == "delete" and not _confirm("Delete it for good?", args.yes):
        print("  Nothing was deleted.")
        return 0
    code = _said(*_ask(f"/v1/agent/memory/{'keep' if action == 'edit' else action}", body))
    if not code:
        print({"add": "  Remembered.", "keep": "  Kept.", "edit": "  Changed.", "decline": "  Refused. It won't be suggested again.", "delete": "  Deleted."}[action])
    return code


def run_sites(args: argparse.Namespace) -> int:
    if args.action == "list":
        status, view = _ask("/v1/agent/permissions")
        if _said(status, view):
            return 1
        if args.json:
            print(json.dumps({"sites": view["sites"], "visited": view["visited"]}, ensure_ascii=False, indent=1))
            return 0
        rules = {row["site"]: row["rule"] for row in view["sites"]}
        for site, rule in sorted(rules.items()):
            print(f"  {site:<40} {RULE_WORDS[rule]}")
        for row in view["visited"]:
            if row["site"] not in rules:
                print(f"  {row['site']:<40} asks first, last used {_when(row['last'])}")
        if not rules and not view["visited"]:
            print("  No sites yet. Chaser asks before the first visit to each one.")
        print("\n  Sending, buying, posting and deleting always ask, on every site.")
        return 0
    if not args.site:
        print(f"  Name the site: chaser sites {args.action} example.com")
        return 2
    status, value = _ask("/v1/agent/permissions/site", {"site": args.site, "rule": args.action})
    if _said(status, value):
        return 1
    print(f"  {value['site']}: {RULE_WORDS[value['rule']]}.")
    return 0


def run_record(args: argparse.Namespace) -> int:
    if args.check:
        status, value = _ask("/v1/agent/record/check")
        if _said(status, value):
            return 1
        print(f"  Checked {value['events']} entries in {value['checked']} receipts. " + ("Nothing has been changed." if value["ok"] else f"{len(value['broken'])} don't add up:"))
        for row in value["broken"]:
            print(f"    {row['title']} ({row['session']}), from entry {row['failed_at'] or 'one that can no longer be read'}")
        return 0 if value["ok"] else 1
    query = {"limit": str(args.limit), **{name: value for name, value in (("group", args.group), ("q", args.find), ("site", args.site), ("session", args.session)) if value}}
    status, value = _ask(f"/v1/agent/record?{urlencode(query)}")
    if _said(status, value):
        return 1
    if args.json:
        print(json.dumps(value, ensure_ascii=False, indent=1))
        return 0
    for row in value["rows"]:
        tail = ": ".join(part for part in (row["words"], row["detail"]) if part)
        print(f"  {_when(row['at'])}  {tail}" + (f"  [{row['by']}]" if row["by"] else "") + ("  (failed)" if row["status"] == "error" else ""))
    if not value["rows"]:
        print("  Nothing on record matches.")
    elif value["more"]:
        print(f"\n  There's more. Show it with: chaser record --limit {args.limit * 4}")
    return 0


def add_parsers(sub: Any) -> None:
    def parser(name: str, words: str, run: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        made = sub.add_parser(name, help=words)
        made.add_argument("--json", action="store_true")
        made.set_defaults(func=run)
        return made

    memory = parser("memory", "What Chaser remembers about you: see it, add to it, change it, delete it, pause it.", run_memory)
    memory.add_argument("action", nargs="?", default="list", choices=["list", "show", "add", "edit", "keep", "decline", "delete", "pause", "resume", "clear", "keep-all", "export", "import", "suggest", "sensitive"])
    memory.add_argument("words", nargs="*", help="The words to remember, or the memory's first few letters as `chaser memory` shows them.")
    memory.add_argument("--kind", default="fact", choices=["about", "preference", "project", "fact"])
    memory.add_argument("--topic", default="", help="The heading to keep it under. Chaser picks one if you don't.")
    memory.add_argument("--sensitive", action="store_true", help="Keep this one even though it's about something sensitive.")
    memory.add_argument("--yes", action="store_true", help="Delete without asking.")
    sites = parser("sites", "Which websites Chaser may use: allow, ask first or block.", run_sites)
    sites.add_argument("action", nargs="?", default="list", choices=["list", "allow", "ask", "block"])
    sites.add_argument("site", nargs="?")
    record = parser("record", "Everything Chaser has done: where it went, what it did, who said yes, what was refused.", run_record)
    record.add_argument("--find", help="Words to look for.")
    record.add_argument("--group", choices=["site", "file", "action", "read", "decision", "refused", "memory", "task"])
    record.add_argument("--site")
    record.add_argument("--session")
    record.add_argument("--limit", type=int, default=40)
    record.add_argument("--check", action="store_true", help="Re-read every receipt from disk and say whether any was changed.")
