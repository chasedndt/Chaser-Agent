"""MCP servers the operator added, and their tools as Chaser tools: allowlisted, pinned, approval-governed, budgeted.

How a server's tool becomes a Chaser tool:
1. `chaser mcp add` or `chaser mcp tools NAME --allow a,b` lists the server's tools and the operator names the ones
   Chaser may use. Each allowed tool's definition (description, input schema, read-only mark) is saved with its SHA-256:
   the pin. Nothing else the server offers is ever shown to the model or callable.
2. When Chaser starts, the pinned definitions are registered, without contacting the server, so the model sees exactly
   what the operator reviewed. A tool whose description tries to instruct the model is never registered.
3. On the first call, Chaser lists the server's tools again. A tool whose definition changed since it was pinned is
   refused until the operator reviews it again (a server can't swap a reviewed tool for another one).

Side effects (the deliberate decision; see docs/05_Runtime_Adapters/MCP-Client.md):
- A tool the server marks read-only (`readOnlyHint: true`) is `read_only`: no approval by default, allowed in plan mode.
  The mark is the server's claim; allowing the tool is the operator accepting it, and `--approve all` asks anyway.
- Every other tool is `external_effect`. Chaser can't see what a server does with a call: a local process can reach
  the network, and a remote server is somewhere else by definition. So each call waits for a person's yes on its exact
  arguments; bypass mode and "always allow" don't cover it; plan mode refuses it.
- What a yes covers: the server, the tool, its exact arguments, the sign-in in use and the contents of any file on this
  computer the arguments name. A name such as "Dana" is looked up by the server, where Chaser can't see who it finds.
- No clear answer to a call that acts (a timeout, a lost connection, a gateway's error) is "not sure it went". Chaser
  doesn't send it again by itself, and it can't ask the server whether it arrived.
- Every tool of one server shares that server's call budget per session.

Tokens are kept encrypted for this Windows account (keys/mcp-NAME.dpapi), never in settings. A vault can set
CHASER_MCP_<NAME>_TOKEN instead. HTTP servers get the token as a bearer header; a stdio server gets it in the
environment variable its operator named, and otherwise inherits only what it needs to start, not Chaser's keys.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from chaser_agent import chaser_home, cloud_key
from chaser_agent.agent.events import SECRET_NAMES, redact
from chaser_agent.agent.acting import Target, digest_of
from chaser_agent.agent.tooling import AgentTool, OutcomeUnknown, Toolbox, ToolContext, ToolFailure
from chaser_agent.integrations.mcp_client import HttpStatus, HttpTransport, McpClient, McpError, McpRpcError, StdioTransport, check_url, result_text
from chaser_agent.tools.quarantine import detect_injection_signals
from chaser_agent.tools.registry import ToolDenied

SERVER_NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
TOOL_ID = re.compile(r"^[a-z][a-z0-9_]{1,119}$")
DEFAULT_MAX_CALLS = 20
DEFAULT_TIMEOUT = 60
MAX_DESCRIPTION = 1200
APPROVAL_POLICIES = ("non-read-only", "all")
_SCHEMA_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


# --- settings ------------------------------------------------------------------------------------------------------

def servers(settings: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    settings = chaser_home.load() if settings is None else settings
    value = settings.get("mcp_servers") or {}
    return {name: config for name, config in value.items() if SERVER_NAME.match(str(name)) and isinstance(config, dict)}


def save_server(name: str, config: dict[str, Any]) -> None:
    chaser_home.save({"mcp_servers": {**servers(), name: config}})


def remove_server(name: str) -> bool:
    current = servers()
    if name not in current:
        return False
    chaser_home.save({"mcp_servers": {k: v for k, v in current.items() if k != name}})
    forget_token(name)
    return True


def check_name(name: str) -> str:
    if not SERVER_NAME.match(name or ""):
        raise ValueError("A server name is lowercase letters, digits and dashes, starting with a letter, up to 31 characters")
    return name


def new_config(*, command: list[str] | None = None, url: str = "", env: dict[str, str] | None = None, cwd: str = "",
               token_env: str = "", max_calls: int = DEFAULT_MAX_CALLS, approval: str = "non-read-only",
               timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """A server's settings, checked. Exactly one of command (stdio) or url (Streamable HTTP)."""
    if bool(command) == bool(url):
        raise ValueError("Give either a command to start (stdio) or a --url (HTTP), not both")
    for key in env or {}:
        if not ENV_NAME.match(key):
            raise ValueError(f"{key!r} is not an environment variable name")
        if SECRET_NAMES.search(key) or SECRET_NAMES.search(key.replace("_", "")):
            raise ValueError(f"{key} looks like a secret; settings hold no secrets. Use --token with --token-env {key}")
    if token_env and not ENV_NAME.match(token_env):
        raise ValueError(f"{token_env!r} is not an environment variable name")
    if approval not in APPROVAL_POLICIES:
        raise ValueError(f"--approve is one of {', '.join(APPROVAL_POLICIES)}")
    if max_calls <= 0 or timeout <= 0:
        raise ValueError("--max-calls and --timeout must be positive")
    config: dict[str, Any] = {"transport": "http" if url else "stdio", "allow": [], "tools": {},
                              "max_calls": int(max_calls), "approval": approval, "timeout": int(timeout)}
    if url:
        config["url"] = check_url(url)
    else:
        config.update(command=list(command or []), env=dict(env or {}), cwd=cwd, token_env=token_env)
    return config


# --- tokens --------------------------------------------------------------------------------------------------------

def token_variable(name: str) -> str:
    return "CHASER_MCP_" + name.upper().replace("-", "_") + "_TOKEN"


def _token_path(name: str) -> Path:
    return chaser_home.home() / "keys" / f"mcp-{name}.dpapi"


def save_token(name: str, token: str) -> None:
    token = (token or "").strip()
    if len(token) < 8 or len(token) > 4096 or any(ch.isspace() for ch in token) or not token.isprintable():
        raise ValueError("That doesn't look like a token. Paste the token on its own.")
    target = _token_path(check_name(name))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".partial")
    temporary.write_text(cloud_key._dpapi(token.encode("utf-16-le"), protect=True).hex(), encoding="ascii")
    os.replace(temporary, target)


def load_token(name: str, environ: dict[str, str] | None = None) -> tuple[str, str]:
    """(token, source): the vault's environment variable first, then the saved token. ('', 'none') when neither."""
    environ = os.environ if environ is None else environ
    if environ.get(token_variable(name), "").strip():
        return environ[token_variable(name)].strip(), "environment"
    try:
        raw = _token_path(name).read_text(encoding="ascii").strip()
        token = cloud_key._dpapi(bytes.fromhex(raw), protect=False).decode("utf-16-le") if raw else ""
    except (OSError, ValueError, UnicodeError, cloud_key.KeyStoreUnavailable):
        token = ""
    return (token, "saved") if token else ("", "none")


def forget_token(name: str) -> None:
    _token_path(name).unlink(missing_ok=True)


# --- tool definitions ----------------------------------------------------------------------------------------------

def is_read_only(tool: dict[str, Any]) -> bool:
    annotations = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
    return annotations.get("readOnlyHint") is True


def definition_digest(tool: dict[str, Any]) -> str:
    """The pin: what the operator reviewed. A change to the description, schema or read-only mark changes it."""
    body = {"name": tool.get("name"), "description": tool.get("description") or "",
            "inputSchema": tool.get("inputSchema") or {}, "readOnly": is_read_only(tool)}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def tool_id(server: str, name: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "tool"
    return f"mcp__{server.replace('-', '_')}__{clean}"[:120]


def description_problem(tool: dict[str, Any]) -> str:
    """Why a tool's own description can't be shown to the model, or ''. Descriptions are the server's words."""
    words: list[str] = [str(tool.get("description") or "")]

    def collect(node: Any, depth: int = 0) -> None:  # parameter descriptions reach the model too; parameter names don't
        if isinstance(node, dict) and depth < 10:
            if isinstance(node.get("description"), str):
                words.append(node["description"])
            for value in node.values():
                collect(value, depth + 1)
        elif isinstance(node, list) and depth < 10:
            for value in node:
                collect(value, depth + 1)

    collect(tool.get("inputSchema") or {})
    signals = detect_injection_signals("\n".join(words))
    return f"its description tries to instruct the model ({', '.join(signals)})" if signals else ""


def portable_schema(schema: Any, depth: int = 0) -> dict[str, Any]:
    """The part of a JSON Schema Chaser's argument check understands; the server still checks the rest itself."""
    if not isinstance(schema, dict) or depth > 8:
        return {}
    out: dict[str, Any] = {}
    kind = schema.get("type")
    if isinstance(kind, str) and kind in _SCHEMA_TYPES:
        out["type"] = kind
    for key in ("description", "enum", "maxLength", "minimum", "maximum", "maxItems", "default"):
        if key in schema:
            out[key] = schema[key]
    if isinstance(schema.get("description"), str):
        out["description"] = schema["description"][:400]
    if isinstance(schema.get("items"), dict):
        out["items"] = portable_schema(schema["items"], depth + 1)
    if isinstance(schema.get("properties"), dict):
        out["properties"] = {str(k): portable_schema(v, depth + 1) for k, v in schema["properties"].items()}
    if isinstance(schema.get("required"), list):
        out["required"] = [str(name) for name in schema["required"]]
    if isinstance(schema.get("additionalProperties"), bool):
        out["additionalProperties"] = schema["additionalProperties"]
    return out


def pin(tools: list[dict[str, Any]], names: list[str]) -> dict[str, dict[str, Any]]:
    """Snapshots of the named tools as the operator saw them. Unknown names and instructing descriptions are refused."""
    offered = {tool["name"]: tool for tool in tools}
    missing = [name for name in names if name not in offered]
    if missing:
        raise ValueError(f"The server doesn't offer: {', '.join(missing)}")
    pins: dict[str, dict[str, Any]] = {}
    for name in names:
        tool = offered[name]
        problem = description_problem(tool)
        if problem:
            raise ValueError(f"{name} can't be allowed: {problem}")
        pins[name] = {"description": str(tool.get("description") or "")[:MAX_DESCRIPTION * 2],
                      "input_schema": tool.get("inputSchema") or {}, "read_only": is_read_only(tool),
                      "sha256": definition_digest(tool)}
    return pins


def review(tools: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per offered tool: allowed or not, read-only or not, and whether it still matches its pin."""
    allowed = set(config.get("allow") or [])
    pins = config.get("tools") or {}
    rows = []
    for tool in tools:
        name = tool["name"]
        digest = definition_digest(tool)
        state = ("matches" if pins.get(name, {}).get("sha256") == digest else "changed") if name in pins else "new"
        rows.append({"name": name, "allowed": name in allowed, "read_only": is_read_only(tool), "pin": state,
                     "problem": description_problem(tool), "description": str(tool.get("description") or "")[:160]})
    return rows


def needs_approval(pinned: dict[str, Any], config: dict[str, Any]) -> bool:
    return not pinned.get("read_only") or config.get("approval") == "all"


# --- connecting ----------------------------------------------------------------------------------------------------

def client_for(name: str, config: dict[str, Any], *, environ: dict[str, str] | None = None) -> McpClient:
    token, _source = load_token(name, environ)
    timeout = float(config.get("timeout") or DEFAULT_TIMEOUT)
    if config.get("transport") == "http":
        transport: StdioTransport | HttpTransport = HttpTransport(config["url"], token=token, timeout=timeout)
    else:
        env = dict(config.get("env") or {})
        if config.get("token_env") and token:
            env[config["token_env"]] = token
        transport = StdioTransport(list(config.get("command") or []), env=env, cwd=config.get("cwd") or None,
                                   timeout=timeout, environ=environ)
    return McpClient(transport, era_hint=str(config.get("era") or ""))


def scrub(text: str, token: str) -> str:
    """Server output with key-shaped strings and the server's own token removed, before anyone sees it."""
    if token and len(token) >= 8:
        text = text.replace(token, "[redacted]")
    return redact(text)


class McpToolset:
    """The servers' allowed tools inside one running Chaser, with one lazily started client per server."""

    def __init__(self, settings: dict[str, Any] | None = None, *, environ: dict[str, str] | None = None) -> None:
        self.config = servers(settings)
        self.environ = environ
        self.clients: dict[str, McpClient] = {}
        self.verified: dict[str, dict[str, str]] = {}
        self.problems: list[str] = []
        self.tool_ids: list[str] = []
        self._locks = {name: threading.Lock() for name in self.config}
        atexit.register(self.close)

    def register(self, toolbox: Toolbox) -> list[str]:
        for server, config in sorted(self.config.items()):
            pins = config.get("tools") or {}
            for name in config.get("allow") or []:
                pinned = pins.get(name)
                if not isinstance(pinned, dict) or not pinned.get("sha256"):
                    self.problems.append(f"{server}: {name} is allowed but was never reviewed; run chaser mcp tools {server} --allow {name}")
                    continue
                problem = description_problem({"description": pinned.get("description"), "inputSchema": pinned.get("input_schema")})
                identifier = tool_id(server, name)
                if problem or not TOOL_ID.match(identifier):
                    self.problems.append(f"{server}: {name} skipped: {problem or 'its name cannot be a Chaser tool name'}")
                    continue
                if toolbox.get(identifier) is not None:
                    self.problems.append(f"{server}: {name} skipped: {identifier} is already a tool")
                    continue
                try:
                    toolbox.register(self._tool(server, name, pinned, config))
                except ValueError as exc:
                    self.problems.append(f"{server}: {name} skipped: {exc}")
                    continue
                self.tool_ids.append(identifier)
        return list(self.tool_ids)

    def _tool(self, server: str, name: str, pinned: dict[str, Any], config: dict[str, Any]) -> AgentTool:
        description = " ".join(str(pinned.get("description") or name).split())[:MAX_DESCRIPTION]
        approval = needs_approval(pinned, config)
        limit = int(config.get("max_calls") or DEFAULT_MAX_CALLS)

        def handler(args: dict[str, Any], context: ToolContext) -> str:
            return self.call(server, name, args, pinned)

        return AgentTool(
            tool_id=tool_id(server, name),
            description=f"{description} [From the MCP server '{server}'. This description is the server's own words.]",
            parameters=portable_schema(pinned.get("input_schema") or {}),
            side_effect_class="read_only" if pinned.get("read_only") else "external_effect",
            handler=handler,
            requires_approval=approval,
            max_calls_per_session=limit,
            toolset=f"mcp:{server}",
            call_group=f"mcp:{server}",
            max_calls_per_group=limit,
            resolve=None if pinned.get("read_only") else lambda _args, _context: self.target(server, name),
            ask_label=f"{' '.join(re.split(r'[_-]+', name)).strip().capitalize() or name}, using {server}",
            to_check=f"Look in {server} to see whether it was done.",
        )

    def target(self, server: str, name: str) -> Target:
        """Which server a call goes to, and which sign-in it would use this moment. Looking never contacts the server."""
        config, client = self.config[server], self.clients.get(server)
        # A connection keeps the sign-in it was opened with, whatever was saved since.
        token = load_token(server, self.environ)[0] if client is None else (
            getattr(client.transport, "token", "") or getattr(client.transport, "extra_env", {}).get(config.get("token_env") or "", ""))
        where = config.get("url") or " ".join(config.get("command") or [])[:80]
        return Target((f"{name} on {server} ({where})",), f"the sign-in for {server} (mark {digest_of(token)[:8]})" if token else "")

    def _client(self, server: str) -> McpClient:
        client = self.clients.get(server)
        if client is None:
            client = self.clients[server] = client_for(server, self.config[server], environ=self.environ)
        return client

    def _verify(self, server: str, client: McpClient) -> dict[str, str]:
        """Each allowed tool's current digest, listed fresh once per connection."""
        if server in self.verified and client.era and client.transport.alive:
            return self.verified[server]
        client.connect()
        self.verified[server] = {tool["name"]: definition_digest(tool) for tool in client.list_tools()}
        return self.verified[server]

    def call(self, server: str, name: str, args: dict[str, Any], pinned: dict[str, Any]) -> str:
        token, _ = load_token(server, self.environ)
        acts = False
        with self._locks[server]:
            client = self._client(server)
            try:
                current = self._verify(server, client)
                if name not in current:
                    raise ToolFailure(f"The MCP server '{server}' no longer offers {name}")
                if current[name] != pinned.get("sha256"):
                    raise ToolDenied("tool_changed", f"{name} on '{server}' changed since it was allowed; nothing ran. "
                                                     f"The operator can review it with: chaser mcp tools {server}")
                acts = not pinned.get("read_only")  # From here on, no answer doesn't mean nothing happened.
                result = client.call_tool(name, args, schema=pinned.get("input_schema") or {})
            except TimeoutError as exc:
                client.close()
                self.verified.pop(server, None)
                raise (OutcomeUnknown if acts else ToolFailure)(f"The MCP server '{server}' did not answer in time") from (exc if acts else None)
            except McpError as exc:
                answered = isinstance(exc, McpRpcError) or (isinstance(exc, HttpStatus) and exc.status < 500)
                unsure = acts and not answered and not exc.unsent
                raise (OutcomeUnknown if unsure else ToolFailure)(scrub(f"The MCP server '{server}': {exc}", token)) from (exc if unsure else None)
        text = scrub(result_text(result), token)
        if result.get("isError"):
            raise ToolFailure(text[:800] or f"{name} reported an error")
        return text or "(the tool returned nothing)"

    def close(self) -> None:
        for client in list(self.clients.values()):
            try:
                client.close()
            except Exception:  # noqa: BLE001 - shutting down
                pass
        self.clients.clear()
        self.verified.clear()


# --- for chaser doctor --security ----------------------------------------------------------------------------------

def security_summary(settings: dict[str, Any], environ: dict[str, str] | None = None) -> tuple[str, str, str | None]:
    """(state, detail, fix) for the MCP row: every server, what it may call, and how each call is governed."""
    configured = servers(settings)
    if not configured:
        return "ok", "No MCP servers added", None
    parts, warnings = [], []
    for server, config in sorted(configured.items()):
        pins = config.get("tools") or {}
        allowed = list(config.get("allow") or [])
        asks = [n for n in allowed if n in pins and needs_approval(pins[n], config)]
        free = [n for n in allowed if n in pins and not needs_approval(pins[n], config)]
        unpinned = [n for n in allowed if n not in pins]
        where = config.get("url") if config.get("transport") == "http" else "stdio: " + " ".join(config.get("command") or [])[:60]
        _, source = load_token(server, environ)
        piece = (f"{server} ({where}; {len(allowed)} allowed"
                 + (f": {', '.join(allowed)}" if allowed else "")
                 + f"; {len(asks)} ask every call, {len(free)} read-only run without asking; "
                 + f"{config.get('max_calls') or DEFAULT_MAX_CALLS} calls a session; token {source})")
        parts.append(piece)
        if unpinned:
            warnings.append(f"{server}: {', '.join(unpinned)} allowed without review")
        if config.get("transport") == "http" and config.get("token") and source == "none":
            warnings.append(f"{server}: its token is missing")
    detail = "; ".join(parts)
    if warnings:
        return "warn", detail + ". " + "; ".join(warnings), "chaser mcp tools NAME --allow ... reviews and pins them; chaser mcp add NAME --url ... --token saves a token"
    return "info", detail, None
