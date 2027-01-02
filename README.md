# Chaser Agent

**The agent that shows its work.** Chaser does real multi-step work on your computer, with any AI model you choose. Anything that matters waits for your named yes, and every step lands on a record you can verify.

![Chaser Agent canonical identity](brand/chaser-agent/releases/v1.0.0/public-identity/chaser-agent_github-readme-hero_1600x900.webp)

## Get it for Windows

Download `Chaser-Setup` from [Releases](https://github.com/chasedndt/Chaser-Agent/releases) and open it. It's free, needs no account and no administrator, and installs for you only. Paste a [ChaseOS Cloud](https://chaseos.ai/account) key, then hold `Ctrl` and the `Windows` key and talk. [Using Chaser](docs/USING-CHASER.md) shows you round. There's a zip too, if you'd rather not install anything.

Windows may say it doesn't recognise a new download. Check that the publisher shown is John Idowu, or compare the file with `SHA256SUMS.txt`. Windows 10 or 11, 64-bit.

## Or run it from source

```bash
pip install .                 # from a clone of this repository; Python 3.11+ (Windows first)
chaser onboard                # checks, where it keeps its work, how it thinks, your name, start
chaser chat                   # talk to it, attach images, approve inline
```

Then just `chaser`: a home screen with what's running, which model, what's waiting for you, and every action one key away. `chaser help` lists every command.

## How you stay in charge

- **Approvals carry your name and cover one exact action.** Chaser shows the tool and its arguments, and your yes is bound to that request's digest. It works once, and is signed "Sam (terminal)", "Sam (Telegram)" and so on.
- **Every step is on a tamper-evident record.** `chaser receipt` re-derives the session's hash chain from disk, lists who approved what, and hashes every file it wrote. An edited line shows up as a broken chain.
- **You choose how much it may do alone,** per session:
  - `ask`, the default, asks before anything that needs your yes;
  - `plan` only reads and plans;
  - `bypass` says yes itself. It must be typed to confirm, is shown in red, and every automatic yes is still in the receipt. Messaging channels can never turn it on.
  - "Always allow this tool here" covers just the rest of one session.
- **Hard limits the model can't talk its way past:** a daily model-call cap and optional credit caps that stop work rather than warn, a loop guard, and approvals that turn into a "no" if nobody answers. Secrets are redacted before anything is written to a receipt. `chaser limits` and `chaser doctor --security`.
- **One command stops everything:** `chaser stop` (or `/stopall` from a channel). Keyboard shortcuts stop Chaser or take over at once.
- **Local-first.** The service listens only on 127.0.0.1 with a private token. Keys, tokens and passwords are saved encrypted for your Windows account and never shown.

## Choose your model

`chaser model` offers ChaseOS Cloud first, as recommended: it's built for Chaser, with one key and pricing tuned for agent work. Any of these also works:
- Claude through your Claude Code sign-in;
- OpenRouter, OpenAI, Google Gemini, xAI, DeepSeek, Mistral, Groq, Together, Fireworks;
- Ollama or LM Studio on your own computer;
- any OpenAI-compatible endpoint;
- another agent harness over the local bridge.

Keys are checked for free by listing the provider's models, which you then pick from. `chaser model reserve add` adds up to four backup providers, tried in order if the main key or provider stops working; the receipt records which one answered.

## Talk to it from anywhere you are

`chaser channels add telegram`, `discord`, `slack`, `email`, `signal` or `matrix`.
- **Only the accounts you allow are heard.** Email also requires the sender's mail server to vouch for them (DKIM or SPF).
- **Approvals arrive in the same app:** Telegram buttons, or a typed yes. Each is checked against the waiting request before anything runs.
- **Photos and screenshots come through as context.**
- **No public address or webhook needed.**

WhatsApp and Microsoft Teams are next; both need a hosted relay, because their official APIs only deliver to a public address.

## Show it, say it

- **Images:** drag an image into the terminal, `/paste` a screenshot, `/image path`, or `chaser chat --image photo.png`. Each image is saved and hashed into the receipt. Vision-capable models see it; others are told plainly that they can't.
- **Voice:** `/voice` records one short take, transcribes it on your own computer, and shows you the text before anything is sent. It needs the `voice-input` extra and a local model: `chaser voice set FOLDER`.

## On your desktop (Windows)

`chaser overlay` opens Chaser as a full app, or as a small window over whatever you're doing: a panel, a bar, a head in a box, a tab at the side or just its face.
- **You can see it listening and working** at any size: bars that move with your voice, and a light that runs round its frame.
- **Hold `Ctrl` and the `Windows` key and talk,** in any app, or choose your own keys. The words appear as you say them, and Chaser can answer aloud. Your voice can start work, but never approve an action.
- **It works in web pages** in a browser window of its own, so your mouse and tabs stay yours. It asks before a site that's new to the task, and every time before it sends, buys, posts or deletes. It never types a password or a card number.
- **You can see its memory.** Chaser suggests, you keep, change or delete, and each task shows which memories it used and why.
- **Everything is on record:** where it went, what it did, who said yes and what was refused, in one list you can search and check.
- **One list of what needs you,** from Chaser and from your other agents. `chaser attention setup claude-code` (or `codex`) prints the hook to add.
- **Come back and catch up.** Ask "what did I miss?" and see what finished, failed or needs you, whichever AI did it, on a timeline. Share a folder and it covers your other computers too.
- **A private copy to carry:** `chaser overlay package FOLDER` makes a folder with `Chaser.exe` and everything it needs. Nothing to install.

The same in the terminal: `chaser memory`, `chaser sites` and `chaser record`. How it works, and its limits: [Chaser on the desktop](docs/01_Product/Chaser-Agent-Desktop-Overlay.md).

## Runs all the time, quietly

`chaser gateway` keeps Chaser running in the background under a supervisor that restarts it if it stops. `chaser gateway install` starts it at sign-in. `chaser doctor` runs pre-flight checks, `chaser status` and `chaser logs -f` show what it's doing, and `chaser open` opens the small always-on-top HUD.

## Honest limits

| | Today |
|---|---|
| Channels | Telegram, Discord, Slack, email, Signal, Matrix. WhatsApp and Teams need a hosted relay. |
| Schedules, recurring briefings | `chaser schedule`, or Schedules in the app. They run while Chaser is running, and stop at anything that needs your yes. |
| Web pages | In a browser window of its own. Using your own Chrome is built and untested. Frames inside a page aren't read. |
| MCP servers | stdio and Streamable HTTP, tools only. Allowlisted per server; tools that act ask before every call. See [MCP client](docs/05_Runtime_Adapters/MCP-Client.md). |
| Other desktop apps (mouse and keyboard) | Not yet. |
| Outcome scorecard (which model your accepted work favours) | Runs in ChaseOS. Not yet in this build. |
| Installer | Windows only. It doesn't update itself yet. |

More: [setup and every command](docs/01_Product/Chaser-Agent-Setup-and-Onboarding.md) · [the agent loop](docs/01_Product/Chaser-Agent-Agent-Loop.md) · [security policy](SECURITY.md) · [contributing](CONTRIBUTING.md)

Chaser runs on its own. If you use more than one AI, we recommend [ChaseOS](https://chaseos.ai/chaser-agent): it sits on your own computer, gives each of them your work to start from, and asks before anything is sent or bought.

---

## Engineering detail

The rest of this page is the longer engineering record: the review-first runtime, its maturity notes and verification. Where it describes the earlier P0.1 review-only path (`serve --review-only`), that path still exists. The agent loop above has moved past it: it runs real local tools behind digest-bound approvals.

The lower-level `chaser-agent` commands remain: `doctor` (read-only preflight), `serve` (local API), `desktop` (API plus native HUD), `hud` and `voice-mode`. The default bind is `127.0.0.1:8765`, not a public or LAN endpoint.

**Standalone-first. Local-first. Evidence-linked. Human-governed. ChaseOS-enhanced.**

Chaser Agent is a standalone-first, local-first agent harness for turning goals and sources into evidence-linked, reviewable work. Its MIT-licensed core runs independently, learns from explicit human review, preserves approved local memory, and curates a user-owned provenance map. Optional ChaseOS integration adds shared governance, cross-runtime orchestration, shared canonical state, policy, approvals, routing, and cross-project memory.


## Inside Chaser: explore the engineering

[![Inside Chaser engineering guide: mascot, navigation and architecture entry](docs/media/chaser-engineering-guide-2026-09-28.png)](https://chaseos.ai/chaser-agent/architecture/)

[Explore all 18 layers](https://chaseos.ai/chaser-agent/architecture/) · [Local gateway instructions](https://chaseos.ai/chaser-agent/architecture/#run-local) · [Engineering preview branch](https://github.com/chasedndt/Chaser-Agent/tree/codex/2026-09-27-standalone-http-foundation)

The guide explains each responsibility, what has been implemented, and what still needs proof. Search the layers, take the guided tour, or inspect the local command sequence. The mascot is illustrative—not a recording of autonomous work. The public website does not start an agent or access your files.

**Release boundary:** the local HTTP API and native HUD belong to the separate engineering preview branch, not this `main` release. That branch provides `doctor`, `serve` and `desktop`, with a default loopback address of `127.0.0.1:8765`. Stop `serve` with Ctrl+C in its original terminal, or close the combined desktop HUD. Dedicated `gateway` and `stop` aliases do not exist yet. General reasoning and real computer-use execution remain unconnected. See the [guide update record](docs/01_Product/2026-09-28-Engineering-Guide-Publication.md).

## See the review boundary

![Chaser Agent review-first runtime workspace development preview](docs/media/chaser-agent-campaign-r3-readme.gif)

<p align="center">
  <strong>P0.1 browser-local run:</strong> one source becomes eight inspectable artifacts and nothing is promoted or executed without human review.<br />
  <a href="https://chaseos.ai/chaser-agent/workspace/#run">Run one source locally</a> ·
  <a href="https://chaseintech.com/projects/chaser-agent/workspace/#workspace">Explore all ten runtime states</a> ·
  <a href="https://chaseos.ai/chaser-agent">ChaseOS product page</a> ·
  <a href="https://chaseintech.com/projects/chaser-agent/">ChaseInTech case study</a>
</p>

### Every state, one companion

![Chaser Agent in ten native 3D runtime motions, with connected provenance and clear state labels](docs/media/chaser-agent-native-motion-v1.1.gif)

The approved **native motion pack v1.1.0** adds deliberate steps, evidence-gathering
gestures, planted approval and stop boundaries, and scene-native provenance.
[Watch the full-quality reel with sound](brand/chaser-agent/releases/motion-v1.1.0/all-ten-native-motions.mp4)
or [read the versioned asset contract](brand/chaser-agent/releases/motion-v1.1.0/README.md).
These are character animations illustrating runtime states—not proof of live
autonomous activity. Front-view media remains available; speech is a separate study.

ChaseOS remains the parent operating system/control plane and canonical governance owner. Chaser Agent is the focused product/runtime implementation and learning lab. It is not a foundation model, not production-ready autonomy, not a canonical truth engine, and not a replacement for ChaseOS.

> Chaser Agent is a persistent, approval-gated agent harness for real-world personal and business workflows. It compiles sources, evidence, memory, goals, and operator preferences into contextual proposals and controlled action.

## Identity canon

- Public product name: **Chaser Agent**.
- Canonical category: **persistent approval-gated agent harness**.
- ChaseOS relationship: **Runs independently. Works best with ChaseOS.**
- Human authority: generated output, learned preference, or agent confidence never grants permanent permission.
- Visual canon: [character specification](docs/brand/chaser-agent/CHASER-AGENT-CHARACTER-CANON-AND-VISUAL-SPEC.md) and [production roadmap](docs/brand/chaser-agent/CHASER-AGENT-FULL-ASSET-ROADMAP-AND-PRODUCTION-SPEC.md).
- Canonical consumer release: [visual assets and public identity v1.0.0](brand/chaser-agent/releases/v1.0.0/README.md).

This is product and identity canon, not a claim that the current P0.1 implementation is a continuously running production agent. Current implementation truth remains below.

## Product boundary

The MIT-licensed core must run without ChaseOS. It must not import ChaseOS, a provider SDK, MCP runtime, or browser runtime.

Deployment-scoped durable state:

```text
standalone: human-approved durable local state
ChaseOS-integrated: ChaseOS-governed shared canonical state
```

In both modes:

```text
generated output != approved truth
memory candidate != memory
action candidate != action
review packet != approval
integration packet != dispatch
agent confidence != authority
```

See:

- [Product narrative and utility](docs/01_Product/Chaser-Agent-Product-Narrative-and-Utility.md)
- [Standalone and ChaseOS architecture](docs/01_Product/Chaser-Agent-Standalone-vs-ChaseOS-Architecture.md)
- [Layer 0 Behaviour Contract](docs/01_Product/Chaser-Agent-Layer-0-Behaviour-Contract.md)
- [P0.1 open decisions](docs/01_Product/Chaser-Agent-P0.1-Open-Decisions.md)

## Current maturity

Chaser Agent is a **P0.1 / pre-alpha standalone deterministic harness**. The canonical visual asset release and browser-local one-time run are public consumer surfaces; provider routing, browser authority, autonomous execution and managed hosting remain future engineering lanes.

An isolated engineering worktree now also has a [local HTTP foundation](docs/05_Runtime_Adapters/Chaser-Agent-Local-HTTP.md): a token-protected `127.0.0.1:8765` source-review API that retains the original submitted public text with each pending run. After operator-approved ACL repair and token rotation on 2026-09-27, the private local service passed a live create/read and authorization smoke test. See the [18-layer interactive architecture map](docs/01_Product/Runtime-Architecture.html) and [Mermaid architecture](docs/01_Product/Runtime-Architecture.md). This is a local engineering snapshot, not a released version. An optional Pocket Alba library prewarms locally and generates offline speech-out jobs behind the same token. A separate [opt-in offline voice-input command](docs/05_Runtime_Adapters/Chaser-Agent-Local-Voice-Input.md) transcribes bounded microphone takes as unverified drafts, can play a fixed acknowledgement, and now has a narrowly allowlisted read-only service-status reply. It does not generally reason over the request or dispatch actions. The desktop HUD has a tested, executor-gated control-and-acknowledgement path, but no real computer-use executor is attached. This is local engineering evidence, not a merged release or a complete conversational agent.

New HTTP review runs include a read-time SHA-256 integrity record; changed artifacts are refused, and older runs without that record are labelled unverified. This detects file drift but does not make the local files immutable or replace human review.

A `desktop` CLI now owns the loopback API and a visible idle HUD in one foreground process, shows its fixed port, and stops its owned server when the window closes. The initial broad-ACL blocker was repaired with operator approval on 27 September; later live desktop evidence is recorded in the runtime logs. That historical launch does not prove a listener is running now. This does not automatically start the microphone or enable computer use.

The local HTTP listener now caps simultaneous client handlers at 16 and returns `503` when full, in addition to its authenticated POST rate limit. This bounds one local connection-exhaustion path; it does not make the service safe for public or LAN exposure.

Run `python -m chaser_agent.cli doctor --data-dir <local-runtime-directory>` for a read-only check of the runtime ACLs and fixed loopback port before launching. It never reads the bearer-token value or changes permissions; a clear preflight still does not prove successful startup.

An optional `desktop --model-dir <pinned-local-STT-model>` adds a push-to-talk panel: Talk starts one bounded take, Cancel discards it, and the transcript is shown as an unverified in-memory draft. With an explicitly configured local Pocket Alba library, the operator may separately click Speak status for a few exact read-only questions. No microphone opens on launch, and neither a draft nor a button click grants tool authority. The panel has synthetic visual QA and local-model-load proof, not operator microphone or audible-response acceptance.

During a spoken status reply, an explicit **Talk next** click now requests cancellation and waits for the speech worker to finish before opening the next bounded take. This ordering is tested with fake devices; audible interruption and real microphone behavior remain unverified.

The native HUD now wraps its status text and reflows controls into two rows at narrow window widths. The [local visual-QA receipt](logs/build/2026-09-27-talk-next-hud-qa.md) records readable Talk-next and computer-use labels at the tested width; keyboard, assistive-technology and real-device acceptance remain open.

Pending local speech can now be cancelled from the HUD or its token-protected HTTP route. Cancellation is recorded so late audio is not exposed after restart; a fake-worker recovery test passes. HUD playback now uses short output-only PCM chunks and aborts pending output on cancellation in the optional speech environment. Actual audible quality and stop latency remain unverified.

Verified P0.1 implementation:

- domain-neutral deterministic Source Card Harness with explicit workflow profiles;
- source card, claims, evidence, uncertainty, action, memory-candidate, review-packet, and run-log artifacts;
- immutable human-review records in SQLite;
- accepted/rejected memory-candidate writeback with append-only lifecycle history;
- governance-gated local promotion and audit records;
- lexical, scope, type, tag, status, and recency memory retrieval without embeddings;
- SQLite provenance nodes, edges, and source-to-memory trace queries;
- optional inactive ChaseOS proposal adapter with no dispatch;
- artifact-field Layer 0 contract runner;
- six public-safe contract seeds, all `pending_operator_review`;
- bounded SkillGate;
- metadata-only visual-completion evaluator;
- explicit public arXiv ingestion and separate config-only weekly research dry run;
- 55 deterministic tests;
- seven golden JSONL files with three rows each;
- one six-row Layer 0 contract seed file;
- generated [current test matrix](docs/02_Evals/Chaser-Agent-Current-Test-Matrix.md) with exact values and honest maturity labels.

The test count proves the current deterministic contracts, not product-quality intelligence. The six Layer 0 cases remain wiring seeds pending operator review.

## Core utility

```text
goal, question, source, or bounded task
-> trust and privacy classification
-> source-grounded claims and evidence
-> separate Chaser Agent inference
-> uncertainty and contradiction status
-> safe action candidates
-> relevant reviewed-memory retrieval
-> memory candidates
-> human review and correction
-> governance-controlled durable state
-> provenance-first knowledge map
```

The deterministic implementation remains a reference baseline, test oracle, fallback, and auditable comparison point. Models may be introduced later only behind provider-neutral interfaces and reviewed eval/data policy.

## Domain-neutral profiles

Domain behaviour belongs in a workflow profile, never in the default core.

P0.1 profiles:

- `general_source_review` — default, conservative, source-neutral;
- `ai_engineering_research_review` — technical claims, methods, limitations, baselines, eval and RFC questions;
- `website_design_review` — hierarchy, contrast, spacing, readability, restraint, user intent, and missing visual proof.

Profiles shape analysis only. They cannot grant permissions, call providers/tools, execute actions, or promote memory.

## What Chaser Agent is not

Chaser Agent is not currently:

- a foundation model;
- production autonomy;
- a finished personal AI;
- a website-design, media-generation, or trading-execution agent;
- a public FastAPI service or web UI;
- a semantic RAG/vector system;
- a live MCP/tool registry;
- a runtime for controlling other desktop apps;
- an autonomous planner/executor;
- a fine-tuning, LoRA, or PEFT pipeline;
- all 17 layers implemented.

## Safety rules

- Never commit `.env`, credentials, tokens, private keys, private datasets, raw personal logs, or local SQLite state.
- Never infer authority from a workflow profile, skill, adapter, provider, or confidence score.
- Never auto-promote a memory candidate.
- Never mutate original run artifacts during review or correction.
- In the P0.1 review-only path, never activate providers, tools, MCP, browsers, public actions, payments, trading, deployment or model training. The agent loop runs only registered local tools, behind approvals for anything that changes things.
- Never mutate ChaseOS canonical state from the standalone core.
- Keep generated run and research artifacts ignored unless separately reviewed for provenance, privacy, and licensing.

## Verification

From WSL or another POSIX shell using the repository virtual environment:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m scripts.validate_jsonl evals/datasets/golden/*.jsonl evals/datasets/contract/*.jsonl
```

Run the deterministic source-review path:

```bash
.venv/bin/python -m chaser_agent.cli source-card \
  --input examples/sources/toy_website_design_note.md \
  --out logs/runs \
  --profile website_design_review
```

Persist a human review into an explicit local database without modifying the run folder:

```bash
.venv/bin/python -m chaser_agent.cli review logs/runs/<run-id> \
  --database /safe/local/path/chaser-agent.db \
  --reviewer-id <local-operator-id> \
  --source-fidelity-score 3 \
  --inference-separation-score 3 \
  --uncertainty-handling-score 2 \
  --action-usefulness-score 2 \
  --memory-safety-score 3 \
  --decision pass
```

The default database is `~/.chaser-agent/chaser-agent.db`. Review may create reviewed/rejected memory records for explicitly selected candidate IDs, but it never promotes them.

Run the Layer 0 contract seed:

```bash
PYTHONPATH=src .venv/bin/python -m chaser_agent.cli contract-eval \
  --input evals/datasets/contract/layer0_contract_seed.jsonl \
  --out logs/runs/contract-eval-results.jsonl
```

Generated output remains review-only. The six contract rows are wiring seeds, not reviewed coverage.

## Separate research-intake lane

The weekly dry run validates local YAML configuration only:

```bash
.venv/bin/python scripts/weekly_research_intake_dry_run.py --out logs/runs
```

Public arXiv ingestion is a separate explicit command:

```bash
PYTHONPATH=. .venv/bin/python -m research_intake.ingest \
  --max-results 25 \
  --query 'cat:cs.AI AND (agent OR harness OR tool use)' \
  --out research_intake/data
```

It writes ignored local raw/normalized artifacts. Neither lane calls a model provider, implements candidates, promotes memory, or grants execution authority.

## Read next

1. [Start Here](START_HERE.md)
2. [Layer 0](docs/01_Product/Chaser-Agent-Layer-0-Behaviour-Contract.md)
3. [Product narrative](docs/01_Product/Chaser-Agent-Product-Narrative-and-Utility.md)
4. [Standalone architecture](docs/01_Product/Chaser-Agent-Standalone-vs-ChaseOS-Architecture.md)
5. [V0 Definition](docs/01_Product/Chaser-Agent-V0-Definition.md)
6. [V0 Blueprint](docs/01_Product/Chaser-Agent-V0-Blueprint.md)
7. [Roadmap](docs/01_Product/Chaser-Agent-Roadmap.md)
