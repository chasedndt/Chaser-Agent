"""`chaser mcp`: add, list, review and remove MCP servers whose tools Chaser may use.

    chaser mcp add NAME [options] -- COMMAND [ARGS...]   a stdio server Chaser starts itself
    chaser mcp add NAME --url https://... [--token]      a Streamable HTTP server
    chaser mcp tools NAME [--allow a,b | all | none]     what the server offers, and which tools Chaser may call
    chaser mcp list                                      servers, allowlists, budgets, tokens
    chaser mcp remove NAME                               forget a server and delete its token

Adding a server lists its tools and asks which Chaser may use; none are allowed until you say. Allowing a tool pins
its definition, so if the server later changes it, Chaser refuses to call it until you review it again here.
Changes apply when Chaser restarts (chaser gateway restart).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from chaser_agent import mcp_servers
from chaser_agent.agent.events import redact
from chaser_agent.integrations.mcp_client import McpError, StdioTransport


def _ui() -> Any:
    from chaser_agent import chaser_cli

    return chaser_cli


def _names(value: str, tools: list[dict[str, Any]]) -> list[str]:
    value = (value or "").strip()
    if value.lower() in {"", "none"}:
        return []
    if value.lower() == "all":
        return [tool["name"] for tool in tools if not mcp_servers.description_problem(tool)]
    return list(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))


def _connect(name: str, config: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    client = mcp_servers.client_for(name, config)
    try:
        described = client.connect()
        tools = client.list_tools()
    except (McpError, TimeoutError, ValueError) as exc:
        tail = list(client.transport.stderr_tail)[-3:] if isinstance(client.transport, StdioTransport) else []
        detail = str(exc) + ("".join(f"\n      {line}" for line in tail) if tail else "")
        token, _ = mcp_servers.load_token(name)
        raise McpError(mcp_servers.scrub(detail, token)) from None
    finally:
        client.close()
    return described, tools


def _show_tools(rows: list[dict[str, Any]], config: dict[str, Any]) -> None:
    ui = _ui()
    if not rows:
        print(ui.paint("    The server offers no tools.", "dim"))
        return
    width = max(len(r["name"]) for r in rows)
    for r in rows:
        mark = ui.paint("●", "ok") if r["allowed"] else ui.paint("○", "dim")
        if r["problem"]:
            how = ui.paint(f"can't be allowed: {r['problem']}", "fail")
        elif r["read_only"] and config.get("approval") != "all":
            how = ui.paint("read-only (the server says so): runs without asking", "teal")
        else:
            how = ui.paint("acts: asks you before every call", "warn")
        pin = ""
        if r["allowed"] and r["pin"] == "changed":
            pin = ui.paint("  ! changed since you allowed it: refused until you allow it again", "fail")
        print(f"    {mark} {r['name']:<{width}}  {how}{pin}")
        if r["description"]:
            print(ui.paint(f"      {redact(r['description'])}", "dim"))


def _read_token(name: str) -> str:
    ui = _ui()
    if ui.interactive_terminal():
        return ui.secret_input(f"  Token for {name} (shown as dots, saved encrypted): ")
    return sys.stdin.readline().strip()


def run_add(args: argparse.Namespace) -> int:
    ui = _ui()
    name = mcp_servers.check_name(args.name)
    if name in mcp_servers.servers():
        print(f"{name} is already added. Review its tools with: chaser mcp tools {name}   or remove it: chaser mcp remove {name}")
        return 2
    command = list(args.command or [])
    if command and command[0] == "--":
        command = command[1:]
    env = {}
    for item in args.env or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise ValueError(f"--env takes NAME=VALUE, not {item!r}")
        env[key] = value
    config = mcp_servers.new_config(command=command, url=args.url or "", env=env, cwd=args.cwd or "", token_env=args.token_env or "",
                                    max_calls=args.max_calls, approval=args.approve, timeout=args.timeout)
    if args.token_env and not args.token:
        print("--token-env names where the server reads its token; add --token to save one.")
        return 2
    if args.token:
        mcp_servers.save_token(name, _read_token(name))
        config["token"] = True
    print(ui.paint(f"  Connecting to {name}…", "dim"))
    try:
        described, tools = _connect(name, config)
    except McpError as exc:
        mcp_servers.forget_token(name)
        print(f"{ui.MARK['fail']} Couldn't use {name}: {exc}")
        return 1
    config["era"] = described.get("era") or ""
    server = described.get("server") or {}
    print(f"{ui.MARK['ok']} {server.get('name') or name} {server.get('version') or ''}".rstrip()
          + ui.paint(f"  MCP {described.get('protocol_version')}, {len(tools)} tools", "dim"))
    _show_tools(mcp_servers.review(tools, config), config)
    if args.allow is not None:
        chosen = _names(args.allow, tools)
    elif ui.interactive_terminal() and tools:
        chosen = _names(ui.ask("Which tools may Chaser use? Names separated by commas, all, or Enter for none"), tools)
    else:
        chosen = []
    config["allow"], config["tools"] = chosen, mcp_servers.pin(tools, chosen)
    mcp_servers.save_server(name, config)
    print(f"{ui.MARK['ok']} Added {name}: " + (f"{len(chosen)} tool(s) allowed: {', '.join(chosen)}" if chosen else
                                               f"no tools allowed yet. Choose with: chaser mcp tools {name} --allow NAME,NAME"))
    print(ui.paint("  Restart Chaser to use it: chaser gateway restart", "dim"))
    return 0


def run_tools(args: argparse.Namespace) -> int:
    ui = _ui()
    configured = mcp_servers.servers()
    if args.name not in configured:
        print(f"No MCP server called {args.name}. Add one with: chaser mcp add {args.name} ...")
        return 3
    config = dict(configured[args.name])
    if args.approve:
        config["approval"] = args.approve
    if args.max_calls:
        config["max_calls"] = args.max_calls
    try:
        _described, tools = _connect(args.name, config)
    except McpError as exc:
        print(f"{ui.MARK['fail']} Couldn't reach {args.name}: {exc}")
        return 1
    if args.allow is not None:
        chosen = _names(args.allow, tools)
        config["tools"] = mcp_servers.pin(tools, chosen)
        config["allow"] = chosen
    changed = args.allow is not None or args.approve or args.max_calls
    if changed:
        mcp_servers.save_server(args.name, config)
    print()
    ui.heading(f"{args.name}: {len(tools)} tools offered, {len(config.get('allow') or [])} allowed")
    _show_tools(mcp_servers.review(tools, config), config)
    print(ui.paint(f"\n  {config.get('max_calls')} calls a session across this server's tools. "
                   + ("Saved; restart Chaser to apply: chaser gateway restart" if changed else
                      f"Change with: chaser mcp tools {args.name} --allow NAME,NAME"), "dim"))
    return 0


def run_list(_args: argparse.Namespace) -> int:
    ui = _ui()
    configured = mcp_servers.servers()
    print()
    ui.heading("MCP servers")
    if not configured:
        print(ui.paint("    None yet. Add one: chaser mcp add NAME -- COMMAND ARGS   or   chaser mcp add NAME --url https://...", "dim"))
        return 0
    for name, config in sorted(configured.items()):
        where = config.get("url") if config.get("transport") == "http" else " ".join(config.get("command") or [])
        _, source = mcp_servers.load_token(name)
        allowed = config.get("allow") or []
        pins = config.get("tools") or {}
        asks = sum(1 for n in allowed if n in pins and mcp_servers.needs_approval(pins[n], config))
        print(f"    {ui.paint(name, 'teal')}  {ui.paint(config.get('transport', ''), 'dim')}  {where}")
        print(ui.paint(f"      {len(allowed)} allowed" + (f": {', '.join(allowed)}" if allowed else "")
                       + f" · {asks} ask every call · {config.get('max_calls')} calls a session · token {source}", "dim"))
    print(ui.paint("\n  Tools that aren't read-only ask before every call, in every mode. Settings hold no tokens.", "dim"))
    return 0


def run_remove(args: argparse.Namespace) -> int:
    ui = _ui()
    if not mcp_servers.remove_server(args.name):
        print(f"No MCP server called {args.name}.")
        return 3
    print(f"{ui.MARK['ok']} Removed {args.name}; its token is deleted. Restart Chaser to drop its tools: chaser gateway restart")
    return 0


def run(args: argparse.Namespace) -> int:
    action = getattr(args, "mcp_action", None) or "list"
    handler = {"add": run_add, "tools": run_tools, "list": run_list, "remove": run_remove}[action]
    try:
        return handler(args)
    except ValueError as exc:
        print(f"{_ui().MARK['fail']} {exc}")
        return 2


def add_parser(sub: Any) -> None:
    mcp = sub.add_parser("mcp", help="Tools from MCP servers, allowlisted and approval-governed.", description=__doc__,
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = mcp.add_subparsers(dest="mcp_action")
    add = actions.add_parser("add", help="Add a stdio or HTTP server and choose its tools.")
    add.add_argument("name", help="A short name: lowercase letters, digits and dashes.")
    add.add_argument("--url", help="A Streamable HTTP server's address (https, or http on this computer).")
    add.add_argument("--token", action="store_true", help="Save a token for this server, encrypted for this Windows account.")
    add.add_argument("--token-env", help="stdio: the environment variable the server reads its token from.")
    add.add_argument("--env", action="append", default=[], help="stdio: NAME=VALUE for the server; no secrets. Repeatable.")
    add.add_argument("--cwd", help="stdio: the folder to start the server in.")
    add.add_argument("--allow", help="Tools Chaser may use: NAME,NAME, all or none. Asked when left out in a terminal.")
    add.add_argument("--max-calls", type=int, default=mcp_servers.DEFAULT_MAX_CALLS, help="Calls a session across this server's tools.")
    add.add_argument("--approve", choices=mcp_servers.APPROVAL_POLICIES, default="non-read-only",
                     help="Which calls ask you first: those not marked read-only (default) or all.")
    add.add_argument("--timeout", type=int, default=mcp_servers.DEFAULT_TIMEOUT, help="Seconds to wait for an answer.")
    add.add_argument("command", nargs="*", help="stdio: -- then the command and its arguments.")
    tools = actions.add_parser("tools", help="What a server offers and which tools Chaser may call.")
    tools.add_argument("name")
    tools.add_argument("--allow", help="Replace the allowlist: NAME,NAME, all or none.")
    tools.add_argument("--approve", choices=mcp_servers.APPROVAL_POLICIES)
    tools.add_argument("--max-calls", type=int)
    actions.add_parser("list", help="Servers, allowlists, budgets and tokens.")
    remove = actions.add_parser("remove", help="Forget a server and delete its token.")
    remove.add_argument("name")
    mcp.set_defaults(func=run)
