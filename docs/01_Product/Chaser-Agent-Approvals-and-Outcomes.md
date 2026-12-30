# Approvals and outcomes

What a yes covers, what happens when nobody can tell whether an action went, and who asked and approved. The last part
is the interface other programs can rely on.

## What a person sees

**Something changed after the yes.** Chaser works out where the action would really go, and as whom, twice: when it asks
and again right before it acts. If anything differs, nothing is done and it asks again:

> You said yes, but this changed before it ran, so nothing was done.
> Goes to: was dana@harbour.example, now someone@else.example

The receipt keeps both, and says it stopped just before acting.

**Nobody can tell whether it went.** The intent is on disk before an outside action starts, and the outcome after. If the
line drops, the answer never comes or the service stops in between, the step reads "Not sure it went" and says what to look
at. Chaser never does it again by itself. Asking for the same action again, in this task or another, always waits for a
person, in every permission mode, with a warning that it may already have gone. Where a tool can look (`arrived`), Chaser looks first. In the
HUD the person can answer "It's there" or "It isn't there", and that goes on the receipt too.

**Who asked and who approved.** Both are on the request and the receipt. `chaser approvals --different-person on` makes a
yes count only when its name differs from everyone who asked in that task. It's off by default, for one person.

## What a name is worth

**Chaser can't tell two people apart.** Its service has one key, and whoever holds it can type any name. `decided_by` and
`asked_by` are names as typed, and every record of them says `identity: "names_only"`. The different-person setting is
a reminder for people who share Chaser and act in good faith. It is not a control, and nothing should present it as one.
It would become one only with a separate sign-in for each person. An automatic yes (bypass mode, "always allow", a
schedule's grant) never counts as another person, and neither does a yes without a name.

Words never approve. A message, typed or spoken, is only ever a message.

## Whether a program can say yes

**Yes, if it runs as the same Windows user.** Nothing Chaser records proves that a person pressed anything.

| Who tries | What happens | How it's known |
|---|---|---|
| Another program under the same account, such as an agent with a shell | It can read the control token and approve, under any name. The receipt looks the same as a person's. | Tested |
| Software that controls the screen and presses the button | It counts. The browser marks the press as trusted. | Tested in a hidden browser with its own input commands. A desktop tool wasn't tried. |
| The key a model answers with | Refused: it can't approve. | Tested |
| Chaser's own model, through Chaser's tools | A call that names a key file or carries a key is refused (`own_key`), and a key is taken out of whatever a tool brings back. | Tested |
| Chaser's own browser | It won't open Chaser's own address. | Tested |

The fourth row is a guard on Chaser's own model, not on the computer. An MCP server is a separate program and could read the
file itself, or hand it over in another form, such as encoded.

Chaser doesn't block software-made presses, on purpose. Dictation, screen readers, the on-screen keyboard and remote desktop
can look the same as an agent, and approving from a phone has no press on this computer at all. So the receipt keeps
facts instead: the name as typed, how the caller got in (`authenticated_as`) and how long the request waited
(`after_seconds`). A yes within a second of the question is worth a look. It proves nothing.

What would close it: running agents that have a shell under another Windows account, so they can't read the token, or asking for
Windows Hello on the actions that matter most. Neither is built. The second would need its own way to approve from a phone.

## What a tool says about itself

All four are optional fields of `AgentTool` (`agent/tooling.py`):

| Field | What it does |
|---|---|
| `resolve(args, context) -> Target` | Where this exact call would go now: `to`, `account` and what it `carries` (a name, a SHA-256 and a short text to show). It may only look. If it can't say, it raises, and the call is refused. |
| `arrived(args, context) -> bool \| None` | Whether an earlier call got there. `False` only when that's certain, because it lets the action be asked for again as if it never went. `None` when unsure. |
| `to_check` | What the person should look at when nobody can tell. |
| raise `OutcomeUnknown` | From the handler, when the action may have happened. A timeout or a dropped connection counts as that already. A refused connection doesn't: it never got there. |

A tool that says nothing is still covered for its arguments, its definition and every file on this computer that its
arguments name in full.

- **MCP servers:** the yes covers the server, its sign-in and the arguments. An answer that never comes after the call was
  sent is unsure. The server resolves names itself, so a contact it changes on its own side isn't seen.
- **Web pages:** the yes covers the button, the page, where its form goes and what's filled in. Fields only the person
  fills in (passwords, codes, cards) are left out and never shown. A recipient the page shows as text or a tag, not in a
  field, isn't seen.

## The interface other programs can rely on

Fields may be added. These keep their meaning.

**A waiting request**, `pending` on `GET /v1/agent/sessions/<id>`:

| Field | Meaning |
|---|---|
| `id`, `digest` | Send both back to decide. The digest covers the tool, the arguments and the target. |
| `target` | `{to: [...], account, carries: [{what, sha256, shown?}]}`, or null. |
| `asked_by` | `[{kind: "person" \| "agent" \| "schedule", name, set_by?}]`. An empty name means nobody gave one. |
| `notes` | The sentences to show a person before they decide, ready to print as plain text. |
| `changed` | `[{what, was, now}]` when an earlier yes was stopped. |
| `warning` | Set when it may already have happened, or another agent asked. Show it. |

**Deciding**, `POST /v1/agent/sessions/<id>/approvals`: as before. 409 when the digest is old, the request is used, or the
name isn't allowed to approve. The message says which, in words for a person.

**Saying who asked**: `asked_by` (a name, up to 120 characters) on `POST /v1/agent/sessions` and `.../messages`. A service
from before this refuses it on the first with 400 and starts nothing.

**An unsure action**, `unsure_calls` on the session: `[{call_id, tool, words, to, check, state, why, at}]`, `state` being
`unsure`, `arrived` or `not_arrived`. To settle one: `POST .../outcomes` with `{call_id, arrived: true|false, decided_by}`.
200 with the session; 404 for a call it doesn't know, 409 if it's settled, 400 if `arrived` isn't true or false. It never runs anything.

**Finding them**: each task in `GET /v1/agent/sessions` has `unsure`, how many are still open. The list is the newest 40 tasks, then
any older one with an open one, so it can be longer than 40. `updated_at` changes whenever one is noted or settled.

**The rule in force**, `approvals` on `GET /v1/agent/status`: `{separate_approver, identity: "names_only", words}`. Show `words`
wherever the setting is shown.

**Events**, in each session's `events.jsonl`:

| Event | Added |
|---|---|
| `approval_requested` | `target`, `asked_by`, `changed` |
| `approval_decided` | `asked_by`, `identity`, `separate_approver`, `after_seconds` |
| `approval_not_taken` | A yes that wasn't accepted, and why |
| `approval_outdated` | `changed`: stopped right before acting |
| `tool_started` | `target`; on disk before an outside action begins |
| `tool_finished` | `status: "unknown"` with `check` |
| `outcome_checked`, `outcome_settled` | `call_id`, `arrived`, and who for the second |

A `tool_started` with no `tool_finished` means the service stopped partway: read it as unsure, never as not done.

**One key per action.** `<session id>:<call id>` never repeats, so a service that takes an idempotency key can use it.

Tasks and receipts from before this have none of these fields and still open. A request left waiting by an older version is
asked again before it runs if there's now something to compare.

## Not covered

- A moment stays between the check and the action. Only the service that acts can close it.
- Chaser's own replies on a chat channel may be sent twice when it's unsure, marked "Sent again", and only to an allowed account
  (`delivery.py`). A missed answer is worse there than a repeated one.
- Site rules ("always allow this site") aren't approvals, so what they let through isn't checked twice.
- The same action asked for through a different tool isn't recognised as the same.
- Relative file paths aren't followed. A tool that takes them should use `resolve`.
- Someone who only answers a question during a task isn't recorded as having asked.

## Tests

`tests/test_who_can_approve.py`, `tests/test_safe_sending.py`, `tests/test_safe_sending_clients.py` and the last part of `tests/test_browser_control.py`.
