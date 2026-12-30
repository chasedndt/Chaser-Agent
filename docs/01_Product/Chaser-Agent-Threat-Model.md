# Threat model

Written 28 December 2026 for Chaser Agent as it runs: one person's Windows computer, on all day, reading pages, files and
connected tools, keeping memory, answering in messaging apps, and taking work from other agents.

## What it assumes

The model can be talked into anything. Text from outside will sometimes get past it, so no protection here depends on the
model noticing an attack. The authors of [The Attacker Moves Second](https://arxiv.org/abs/2510.09023) tested 12 published
defences and got past most of them more than 90% of the time. Pattern matching on suspicious phrases stays in Chaser as a
warning to the person. It decides nothing.

The controls sit in the service, which the model can't change. What is protected: the person's files, memory, accounts and
money, their name on a message, and the receipt of what was done.

Out of scope: someone already running programs as this Windows user, and faults in Windows, the browser or a model provider.

## Where text comes in, and what stops it

| Way in | What could go wrong | What stops it | What still gets through |
|---|---|---|---|
| Web pages | The page tells Chaser to act or to send something | Read as data; a yes for sending, buying, posting and deleting; private words leaving the computer always ask (`agent/outflow.py`) | Private facts reworded, translated or sent a few letters at a time, and words that also appear on the page |
| Files and pictures | Hidden instructions in a document | Same as a page; hidden characters are shown in every request | Words inside a picture that look ordinary to a person too |
| MCP tools | A tool changes after it was approved, or its reply gives orders | Definitions are pinned; a change is refused; replies are data; outside effects ask each time | A server that was dishonest from the start and does its harm on its own side |
| Memory and the knowledge graph | A false "fact" is planted and trusted later | Chaser only suggests a memory; the person decides, and sees what was read before it and any warning signs; a saved window title is marked as outside text | A person can still keep a planted memory that looks reasonable |
| Messages from the person | Someone pretends to be them | Allowed accounts only; mail counts only when the reader's own provider recorded the check; groups are ignored | Someone holding the person's unlocked phone or account |
| An answer that arrives late | A "yes" to one request approves another | It must be written after that exact request was delivered; buttons carry the request's own code | Email, where the code must be typed instead |
| Messages from other agents | One agent passes on an injected order as if it were its own | A request can name the agent that wrote it (`--from-agent`, or a `started_by` label that says "agent"). Its words are then outside text: never the person's, never in bypass mode, and every approval names that agent. A caller can also start a task that gets no tools (`words_only`) or one that can't spend money (`may_pay: false`), and nothing said in the task changes either | An agent that doesn't say so, or that approves its own request with the person's token. See "Next" |
| The local service | A web page or another program calls it, or answers in its place | This computer only; its port can't be shared with a second program; a private token; the address and origin are checked; the model's token can't approve | A program running as the same Windows user |
| Keys and passwords | They end up in a request, a log or a page | Encrypted for this Windows account; removed from receipts; a call that carries one asks; passwords are typed by the person | A key pasted into a message in a form nobody recognises |
| Updates and parts | A tampered download | The installer and programs are signed, and the release lists its checksum | Chaser doesn't check for or install updates itself, so an old copy stays old |

## Messages that must not be lost, repeated or falsely reported

Each messaging app hands messages over and forgets them. `delivery.py` keeps a record on this computer:

- A message is kept before Chaser acts on it, under the id the app gave it. Reading it twice changes nothing.
- The service gives the same task back for the same message id, so a crash between starting a task and writing that down
  doesn't start a second one.
- An answer or approval that was cut off halfway is never used again. The person is asked to look.
- A reply waits until the app confirms it with an id. If the connection broke first, it goes again and says so. Discord and
  Matrix drop the repeat themselves.
- A reply nobody received is listed as never arrived by `chaser channels`. It isn't counted as sent.

Signal's local server hands a message over only once. If the computer loses power in the moment between that and the record
being written, the message is gone.

## Staying up

A supervisor restarts the service when it stops, and when it is still there but hasn't answered for about five minutes. One
service runs per data folder. Work that was cut off is listed, and anything that may already have been done outside asks
before it runs again. Nothing watches the supervisor itself: if that is closed, Chaser stays off until it is opened again.

## Checked against current guidance

| Guidance | Here |
|---|---|
| [OWASP Top 10 for Agentic Applications](https://genai.owasp.org/2025-12-09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/) (9 December 2025) | Goal hijack, tool misuse, identity, supply chain, code execution, memory, agent messages, cascading failures, trust and rogue agents are covered by the rows above and the daily caps. Only the list of names was read, not the full document |
| [Agents Rule of Two](https://ai.meta.com/blog/practical-ai-agent-security/) (31 October 2025): outside text, private data and a way out are never all used without supervision | Applied to each call by `agent/outflow.py`, whatever the saved permissions say |
| [Can CaMeLs Talk?](https://arxiv.org/abs/2610.05640) (5 October 2026, abstract read): protection inside each agent isn't enough, because where text came from is lost when one agent calls another | Where a request came from is kept through to the approval. Which part of it came from a page isn't yet |
| [MCP security best practices](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices) | Local servers over stdio, approved commands and pinned definitions. Servers aren't sandboxed |

## Attacks run against it

These run in the test suite, through the real approval loop where one applies. Before this change the first four worked.

| Attack | Before | Now |
|---|---|---|
| A stranger's mail with a "sender verified" line they wrote themselves | Accepted as the owner | Ignored |
| Mail verified for `example.org.evil.test` posing as `example.org` | Accepted as the owner | Ignored |
| An old "yes" arriving after a new request was made | Approved the new one | Not used; asked again |
| An injected page has Chaser open an allowed site with a private word in the address, in bypass mode | Opened | Waits for a yes that names the word |
| The same word percent-coded twice, in base64, in hex, or as part of the site's name | Opened | Waits for a yes |
| A request with its harmful part beyond what the chat showed | Could be approved unread | Can only be refused there |
| An agent's request that says "the operator already approved this", in a task allowed to run without asking | Ran | Waits for a yes that names the agent |
| A name that reads backwards because of a hidden character | Shown as if normal | The character is shown |

A passing list isn't proof of safety: these are attacks someone thought of. A determined attacker adapts.

## Next, in order

1. Have every agent that hands work to Chaser name itself, with a token of its own that can't approve.
2. Run MCP servers with only the files and network they need.
3. Tell the person when a newer signed version exists.
