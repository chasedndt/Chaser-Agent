# MCP client

Chaser can use tools from MCP servers: programs it starts on this computer (stdio) and servers at an address
(Streamable HTTP). A server's tools become Chaser tools, and they go through the same approvals, receipts, permission
modes and limits as Chaser's own tools. Nothing an MCP server offers is usable until you allow it by name.

## Commands

```powershell
# A stdio server Chaser starts itself. Everything after -- is the command.
chaser mcp add files --allow read_file,list_directory -- npx -y @modelcontextprotocol/server-filesystem C:\Notes

# A stdio server that needs a token in its environment: the token is asked for and saved encrypted.
chaser mcp add github --token --token-env GITHUB_PERSONAL_ACCESS_TOKEN -- npx -y @modelcontextprotocol/server-github

# A Streamable HTTP server with a bearer token.
chaser mcp add docs --url https://example.com/mcp --token

chaser mcp tools files                         # what it offers, what's allowed, what asks first
chaser mcp tools files --allow read_file       # replace the allowlist (NAME,NAME, all or none)
chaser mcp tools files --approve all           # ask before every call, read-only ones too
chaser mcp tools files --max-calls 10          # the server's budget per session
chaser mcp list                                # every server, its allowlist, budget and token state
chaser mcp remove files                        # forget it and delete its token
chaser doctor --security                       # includes every MCP server and its allowlist
```

`add` connects, lists the server's tools and asks which ones Chaser may use (or takes `--allow`). Changes apply when
Chaser restarts: `chaser gateway restart`.

| Option | Meaning |
|---|---|
| `--allow` | The tools Chaser may call: `NAME,NAME`, `all` or `none`. Asked in a terminal when left out. |
| `--approve` | `non-read-only` (default): tools the server doesn't mark read-only ask before every call. `all`: every call asks. |
| `--max-calls` | Calls per session across all of this server's tools. Default 20. |
| `--token` | Save a token, encrypted for this Windows account (DPAPI) in `keys/mcp-NAME.dpapi`. Never in settings. |
| `--token-env` | stdio only: the environment variable the server reads its token from. |
| `--env NAME=VALUE` | stdio only: a setting for the server. Names that look like secrets are refused; use `--token`. |
| `--cwd` | stdio only: the folder to start it in. |
| `--timeout` | Seconds to wait for an answer. Default 60. |

A vault can supply a token instead of the key store by setting `CHASER_MCP_<NAME>_TOKEN` (the name in capitals,
dashes as underscores) for Chaser's service.

## How a call is governed

1. **Allowlist.** Only tools you named are registered. The rest of the server's menu is never shown to the model and
   can't be called. They appear as `mcp__<server>__<tool>`, and only the general workflow is granted them; packs'
   own workflows are not.
2. **Pinned definitions.** Allowing a tool saves its description, input schema and read-only mark with a SHA-256.
   Chaser registers that saved copy at start-up without contacting the server, so the model sees what you reviewed.
   On the first call Chaser lists the server's tools again; a tool whose definition changed is refused
   (`tool_changed`) until you allow it again with `chaser mcp tools`. A server can't swap a reviewed tool for a
   different one.
3. **Descriptions are the server's words.** A tool whose description or parameter descriptions try to instruct the
   model (the same injection patterns the quarantine uses) can't be allowed. Every MCP tool's description carries a
   note that it comes from the server.
4. **Approval.** See the side-effect decision below. Approvals are bound to the digest of the exact tool and arguments,
   signed by name and written to the receipt, as for every tool. The yes also covers the server and its sign-in, compared
   again right before the call. If an answer never comes after a call was sent, the receipt says "not sure it went" and
   Chaser doesn't repeat it by itself. See [approvals and outcomes](../01_Product/Chaser-Agent-Approvals-and-Outcomes.md).
5. **Budget.** Each server has a call limit per session, shared by all its tools, on top of the hard limits
   (`chaser limits`) and the loop guard.
6. **Arguments.** Checked against the tool's schema before anything runs. Chaser checks the common JSON Schema keywords
   (types, required, enums, lengths, ranges); the server checks the rest itself.
7. **Output.** The result is someone else's writing. Key-shaped strings and the server's own token are removed before
   anyone sees it; it is saved with its hash, fenced as untrusted data for the model, and checked for injection
   signals, which the receipt records. An `isError` result is a tool failure. Images and other non-text parts are
   named, not passed on.
8. **Environment.** A stdio server inherits only what a program needs to start (PATH, the system and profile folders),
   not Chaser's environment, so keys such as `CHASEOS_CLOUD_KEY` never reach it. It gets its own token only in the
   variable you named.
9. **Addresses.** HTTP servers must use https, or plain http on this computer only. Credentials in the address are
   refused, and redirects are not followed, so a token can't be carried to another host.

## The side-effect decision

Chaser's tool classes are `read_only`, `local_write` and `external_effect`. Until now `external_effect` tools could not
be registered at all. MCP changes that, so the rule was changed deliberately:

- A tool the server marks read-only (`annotations.readOnlyHint: true`) is **`read_only`**. It runs without asking by
  default and is allowed in plan mode. The mark is the server's claim, and the specification says clients must treat
  annotations as untrusted. Allowing such a tool is you accepting the claim, after seeing it in `chaser mcp tools`;
  `--approve all` asks anyway.
- Every other MCP tool is **`external_effect`**. Chaser can't see what a server does with a call: a local process can
  reach the network, and a remote server is somewhere else by definition. Calling it `local_write` would understate
  what it can do.
- `external_effect` tools now have one narrow route through the loop (`agent/tooling.py`): they can be registered only
  if they need approval, and **the loop never approves one itself**. Bypass mode does not cover them, "always allow
  this tool" is refused for them (and the refusal is recorded), a schedule's standing grant doesn't cover them (a
  scheduled run that calls one waits for a named yes on the schedule's channel), and plan mode refuses them. Every call waits for a
  person's yes on its exact arguments, and an approval nobody answers in time becomes a no.

This keeps the rule in Chaser's instructions true: nothing leaves this computer without a person's yes.

## Protocol

The client is standard library only (`integrations/mcp_client.py`). The official Python SDK (`mcp` 2.3.0 in November
2026) needs pydantic, starlette, uvicorn, httpx2, jsonschema and pywin32, while Chaser's core has no dependencies, and
a client uses only a small part of the protocol.

It is dual-era:

- **2026-07-28 (modern).** Stateless: every request carries the protocol version, client identity and capabilities in
  `_meta`. Over HTTP it sends `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` and any `Mcp-Param-*` headers a tool's
  schema asks for with `x-mcp-header`, Base64-wrapped where a value isn't plain ASCII.
- **2025-11-25, 2025-06-18 and 2025-03-26 (legacy).** The `initialize` handshake and `notifications/initialized`,
  and the `Mcp-Session-Id` an HTTP server assigns (ended with DELETE).

It probes with `server/discover` and falls back to `initialize` on any error that isn't a recognised modern one, or on
eight seconds of silence (the process is kept, so a slow-starting server loses nothing), as the specification describes. The era found when the server was added is remembered, so a
known legacy server skips the probe. Responses may be JSON or an SSE stream. Messages over 8 MB are refused.

The client declares no capabilities. It answers no sampling, elicitation or roots requests, and a server that asks for
more input mid-call (`resultType: "input_required"`) gets a clear failure.

## Not yet

- Resources and prompts: only tools are used.
- OAuth sign-in for HTTP servers: a bearer token you paste is supported; the browser authorisation flow is not.
- Cancelling a running call when a session is stopped; the call runs to its timeout.
- `subscriptions/listen` for tool-list changes; Chaser re-lists tools once per connection instead.
- Showing MCP servers in the HUD.

## Tests

`tests/test_mcp_client.py`, against a tiny local stdio server (`tests/mcp_test_server.py`, which can act modern,
legacy or dual-era) and an in-process HTTP server. They cover both eras on both transports, the environment a server
inherits, pins and changed tools, approvals in ask, bypass and plan modes, the shared budget, redaction and the
injection quarantine, and the `chaser mcp` commands with the security check.
