# The Chaser Agent loop

Status, 31 October 2026: implemented and running locally on the operator's machine. This moves past the provider-free, tool-free P0.1 boundary at the operator's explicit direction. The P0.1 review harness, its tests and its deterministic source-card path are unchanged and still available with `serve --review-only`.

The rule that makes this safe to run is the one the earlier design set out: **the reasoner proposes; deterministic code owns authority, budgets, state and what runs.**

```mermaid
flowchart TD
    Operator[Operator: one sentence] --> API[127.0.0.1:8765 / Host, Origin and bearer checks]
    API --> Session[Saved session and hash-chained events]
    Session --> Context[Bounded context / fenced tool output / goal restated last]
    Context --> Reasoner[Reasoner: returns text only]
    Reasoner --> Parser[Strict reply parser / unknown fields refused]
    Parser --> Gates[Registered? Granted? In budget? Schema? In scope?]
    Gates -->|Denied| Session
    Gates -->|Needs a person| Human[Question or exact-digest approval]
    Human --> Session
    Gates -->|Allowed| Tool[Tool runs]
    Tool --> Output[Full output kept on disk / content scanned, never trusted]
    Output --> Session
    Parser -->|final| Answer[Answer to the operator]
```

## What each part does

| Part | File | Rule |
|---|---|---|
| Reply protocol | `agent/protocol.py` | One JSON object with `thought` and `actions`. An extra field such as `owner_approved` or `executed` refuses the whole reply, so there is nowhere for a claim of authority to land. |
| Tools | `agent/tooling.py` | Five gates: registered, granted to this session, under budget, arguments match the schema, target in scope. `external_effect` tools can be registered only if they need approval, and the loop never approves one itself: bypass mode and "always allow" don't cover them. |
| Approval | `agent/runtime.py` | A tool that needs a person pauses the turn. The decision must carry the digest of the exact tool and arguments, works once, and needs the operator's token. When the yes arrives, the request, the tool's definition and every gate are checked again; anything that changed is refused and the model is told. A yes also covers where the call leads, worked out again right before it acts, and an outcome nobody can be sure of is never repeated by itself ([approvals and outcomes](Chaser-Agent-Approvals-and-Outcomes.md)). The receipt keeps the name the caller gave (`decided_by`) apart from how the caller got in (`authenticated_as`). An action that may already have been done when the service was cut off always asks, even if it was "always allowed". |
| Questions | `agent/runtime.py` | The turn ends and saves. The question survives a restart, and the answer resumes from the saved transcript. |
| Context | `agent/context.py` | Full outputs stay on disk. The model gets a bounded window and `recall_output`. Tool output is fenced as untrusted data. The goal is restated at the end. |
| Reasoners | `agent/reasoners.py` | Any route that returns text. Installed routes are reused under their own identity. A route that is down stops the turn and says so; there is no silent fallback. |
| Events | `agent/events.py` | Append-only and hash-chained, so a person or a test can judge the run by what happened, and an edited line is detectable. `agent/session-heads.jsonl` records each session's length and last hash whenever it comes to rest, so missing last events or a rewritten log show too. `receipts` checks them all. A damaged session is set aside and can't continue; the others carry on. |
| Packs | `agent/service.py` | A Python file the operator names at startup can add tools, routes and workflows. Nothing is discovered automatically, and the core imports none of them. |
| Playbooks | `agent/playbooks.py` | How one kind of job is done, with checks the program runs before the job may finish. A task gets one at most, and it can only take tools and steps away. [More below](#playbooks). |
| MCP | `integrations/mcp_client.py`, `mcp_servers.py` | A standard-library client for stdio and Streamable HTTP, both protocol eras. A server's tool list is a menu, not a grant: the operator allows tools by name, their definitions are pinned, and tools not marked read-only are `external_effect`. See [MCP client](../05_Runtime_Adapters/MCP-Client.md). |
| MCP for packs | `integrations/mcp_stdio.py` | The smaller stdio client packs use for a server they start themselves. Callers name the tools they expose. A tool's definition is pinned when first seen, and calls stop if the server later describes it differently. |

## Running it

```powershell
python -m chaser_agent.cli serve --data-dir <private folder> --port 8765 --pack <optional pack.py>
python -m chaser_agent.cli open --data-dir <private folder>
python -m chaser_agent.cli ask --data-dir <private folder> "What should I work on?"
python -m chaser_agent.cli agent-status --brief --data-dir <private folder>
python -m chaser_agent.cli receipts --data-dir <private folder>
python -m chaser_agent.cli playbooks --data-dir <private folder>
```

The [HUD](Chaser-Agent-HUD.md) at `http://127.0.0.1:8765/` shows the run, asks its questions and takes approvals. `open` starts it as a small window above your other work, and passes the token in the URL fragment, which is never sent to a server. It shows the approved native motion for the current state; those motions illustrate state and are not evidence of work.

## Reasoning routes

| Route | Needs | Notes |
|---|---|---|
| `claude-cli` | `claude auth login` on this machine | Claude Code's CLI with every native tool switched off, so this loop stays the only thing that acts. |
| `bridge` | Another harness | That harness polls `reasoner next` and answers `reasoner reply` with its own `reasoner-token`, which can't read sessions, start work or approve anything. It sees only what the loop assembled, and its replies pass the same parser. |
| Pack routes | Whatever the pack declares | Added by the operator's pack. |

## Playbooks

A playbook is a text file: settings between two `+++` lines, then plain instructions.

```toml
+++
name = "refund-answer"
title = "Answer a refund question"
description = "How long a customer has to ask for a refund."
when = ["refunds?", "money back"]           # words in the request that pick it
tools = ["shelf_search", "shelf_read"]      # everything else is taken away
max_steps = 6

[[checks]]
kind = "used"                               # a tool was used, and worked
tool = "shelf_read"
args = "refund"
say = "read the refund policy itself"

[[checks]]
kind = "figures"                            # every figure was read, or came from the person
say = "every figure comes from something you read"
+++
Search the shelf for the policy, open it, and answer from its own words.
```

The other kinds are `cites` (the answer names something it read and nothing it didn't), and `says` and `never_says` (a pattern in the answer).

- **Picking.** By name, or by the longest matching words in the request. A tie picks none, and the receipt says which ones tied. Only the picked one is loaded.
- **Checking.** An answer that fails is sent back with what is missing, twice at most. After that it ends as not met. The receipt lists every check and how it went.
- **The text a task started with is the text it keeps.** Its own copy is saved with it, and an edited copy stops the task.
- **Suggesting.** A workflow can grant `playbook_suggest`. The agent may then suggest a playbook from work it just did, using only tools that gave it a result. A person reads it with `playbooks show` and answers with `playbooks yes` or `playbooks no`. A change to one in use also needs a trial it won, judged by the [skill gate](../06_Skills/Chaser-Agent-Skill-System.md). `playbooks back` returns to the version before.

What the checks can't do: `figures` can't see a real figure used in the wrong place, and leaves out one-digit numbers. `used` proves a tool ran, not that the result was understood. Text that tells the agent to skip a check is refused when it is recognised, and recognising it is not reliable, so grants, approvals and checks never depend on it.

## What this does not do

No shell, no computer use, no autonomous schedule, no background worker and no channel gateway. It cannot send, publish, pay or deploy. Native provider tool-calling and token streaming are not used: each step is one complete reply. The in-memory turn thread does not survive a restart mid-step; the turn is marked interrupted and is resumed by a new message.

A gate that can't give a clear answer refuses: a scope check that raises or returns anything but `None` or `True`, a schema rule the validator doesn't implement, an MCP reply without a result. A claim verifier that breaks doesn't stop the turn, but the answer is recorded as not checked.

These limits stay. Programs on the same computer account can read both token files, so the separate token keeps an honest harness in its seat rather than containing a hostile one. Someone who can edit both the event log and the ledger of heads can rewrite both. A definition check sees what a tool or server says about itself, not the code behind it.

Passing tests prove the controls, not the quality of the model's reasoning. See `tests/test_agent_loop.py`, `tests/test_agent_http.py` and `tests/test_playbooks.py`.
