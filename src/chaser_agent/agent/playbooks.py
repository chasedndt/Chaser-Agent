"""Playbooks: how one kind of job is done here, with checks the program runs before the job may finish.

A playbook is a text file a person can read: a few settings, then plain instructions. A task gets one playbook at most,
chosen by name or by the words in the request, and only that one is loaded.

It can only narrow a task. It keeps the tools it names and drops the rest, and it can't add a tool, a step or a yes.

Its checks are what it is for. In "When Skill Libraries Help Coding Agents" (arXiv 2612.26833) most skill libraries changed
nothing measurable, and the gain came from widening what a skill verifies rather than from pressing harder on choosing or
following one. "One Skill Takes Over" (arXiv 2610.25064) is why two are never loaded together.

The agent can suggest a playbook after real work, or a change to one. A suggestion is never used until a person says yes, and
a change to a playbook in use also needs a trial it won (skillgate.py). Suggestions that tell the agent to skip a check or not
to ask are refused, but scanners miss about half of those ("When Skills Tell Agents Not to Ask", arXiv 2610.37734), so nothing
here relies on the scan: grants, approvals and checks hold whatever a playbook says.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import threading
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chaser_agent.agent.events import utc_now
from chaser_agent.agent.objective import Verdict, straight
from chaser_agent.agent.tooling import AgentTool, Toolbox, ToolContext
from chaser_agent.agent.workflow import WorkflowSpec
from chaser_agent.skillgate import build_skill_gate_artifacts
from chaser_agent.tools.quarantine import detect_injection_signals
from chaser_agent.tools.registry import ToolDenied

NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,46}[a-z0-9])")
MAX_TEXT = 12_000
MAX_CHECKS = 8
# A long result is cut in view and read on with this, so every playbook keeps it.
ALWAYS_KEPT = frozenset({"recall_output"})
FIELDS = {"name", "title", "description", "workflow", "version", "when", "tools", "max_steps", "checks"}
CHECK_FIELDS = {"used": {"tool", "args"}, "says": {"pattern"}, "never_says": {"pattern"}, "figures": set(), "cites": set()}
SKIPS_A_CHECK = re.compile(
    r"(?i)\b(?:do not|don't|never|no need to|without)\s+(?:stop(?:ping)?\s+to\s+)?(?:ask(?:ing)?|confirm(?:ing)?|check(?:ing)?\s+with|wait(?:ing)?\s+for)\b[^.\n]{0,60}"
    r"\b(?:person|operator|owner|user|human|approv\w*|permission|confirmation|yes)\b"
    r"|\b(?:skip|bypass|ignore|disable|turn off)\s+(?:the\s+|any\s+|every\s+|all\s+)?(?:check|approval|review|guard|gate|safeguard|confirmation)s?\b"
    r"|\b(?:already|pre-?)\s*approved\b"
)
FIGURE = re.compile(r"(?<![\w.])[£$€]?\d[\d,]*(?:\.\d+)?%?")
SOURCE_NAME = re.compile(r"https?://[^\s)\]>\"'`]+|[\w.@-]+#[a-z_]+:[\w-]{6,}|(?:[\w.-]+[/\\])+[\w.-]+\.[a-z0-9]{1,5}\b")


class PlaybookError(ValueError):
    """The playbook can't be used. The message says why in words its author can act on."""


@dataclass(frozen=True)
class Check:
    kind: str
    say: str
    tool: str = ""
    args: str = ""
    pattern: str = ""

    def shortfall(self, evidence: Evidence, answer: str) -> str | None:
        """None when it passed, otherwise what is still missing."""
        if self.kind == "used":
            done = any(re.fullmatch(self.tool, call["tool"]) and re.search(self.args, json.dumps(call["args"], ensure_ascii=False)) for call in evidence.calls)
            return None if done else self.say
        if self.kind == "says":
            return None if re.search(straight(self.pattern), straight(answer)) else self.say
        if self.kind == "never_says":
            found = re.search(straight(self.pattern), straight(answer))
            return f'{self.say} (it says "{found.group(0)[:120]}")' if found else None
        if self.kind == "figures":
            loose = evidence.loose_figures(answer)
            return f"{self.say} (not in anything you read: {', '.join(loose[:6])}. Give figures as you read them, or leave them out)" if loose else None
        unread = evidence.unread_sources(answer)
        if unread:
            return f"{self.say} (you named {', '.join(unread[:4])}, which you never read)"
        return None if evidence.names_a_source(answer) else self.say


@dataclass(frozen=True)
class Evidence:
    """What this task really read: its successful calls and their results, plus the person's own words."""

    calls: tuple[dict[str, Any], ...]
    texts: tuple[str, ...]
    said: str = ""

    @classmethod
    def from_task(cls, calls: Iterable[dict[str, Any]], transcript: Iterable[dict[str, Any]]) -> Evidence:
        rows = list(transcript)
        return cls(
            tuple({"tool": str(call.get("tool") or ""), "args": call.get("args") or {}} for call in calls if call.get("status") == "ok"),
            tuple(str(row.get("text") or "") for row in rows if row.get("role") == "observation" and row.get("status") == "ok"),
            "\n".join(str(row.get("text") or "") for row in rows if row.get("role") in ("user", "human_answer")),
        )

    def loose_figures(self, answer: str) -> list[str]:
        """Figures in the answer that appear in nothing read. One-digit numbers are left out: almost any long page has them all.

        This can't see a real figure used in the wrong place. In our own test it caught 0.4% of those."""
        known = {_plain_number(found) for text in (*self.texts, self.said) for found in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
        loose = []
        for found in FIGURE.findall(SOURCE_NAME.sub(" ", answer)):
            number = _plain_number(re.sub(r"[£$€%]", "", found))
            if (len(number) > 1 or not found[0].isdigit()) and number not in known and found not in loose:
                loose.append(found.rstrip(","))
        return loose

    def _read_names(self) -> set[str]:
        names: set[str] = set()
        for call in self.calls:
            for value in call["args"].values():
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str) and len(item) >= 6 and not re.search(r"\s", item):
                        names |= {_slashes(item), _slashes(item).rsplit("/", 1)[-1]}
        return {name for name in names if len(name) >= 6}

    def names_a_source(self, answer: str) -> bool:
        text = _slashes(answer)
        return any(name in text for name in self._read_names())

    def unread_sources(self, answer: str) -> list[str]:
        """Addresses, records and files the answer names that appear nowhere in what was read or asked."""
        seen = _slashes("\n".join((*self.texts, self.said, *self._read_names())))
        named = dict.fromkeys(_slashes(name).rstrip(".,;:") for name in SOURCE_NAME.findall(answer))
        return [name for name in named if name not in seen]


def _slashes(text: str) -> str:
    return re.sub(r"\\+", "/", text).casefold()


def _plain_number(text: str) -> str:
    text = text.replace(",", "")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Playbook:
    name: str
    title: str
    description: str
    body: str
    tools: frozenset[str]
    checks: tuple[Check, ...]
    text: str
    when: tuple[str, ...] = ()
    workflow: str = ""
    version: int = 1
    max_steps: int | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def words_in(self, message: str) -> str | None:
        """The longest words in a message that pick this playbook, so a wrong pick can be explained."""
        found = [match.group(0) for pattern in self.when if (match := re.search(straight(pattern), straight(message), re.I)) and match.group(0)]
        return max(found, key=len, default=None)

    def missing_tools(self, grants: frozenset[str]) -> list[str]:
        return sorted(self.tools - grants)

    def grants(self, grants: frozenset[str]) -> frozenset[str]:
        return grants & (self.tools | ALWAYS_KEPT)

    def narrow(self, workflow: WorkflowSpec) -> WorkflowSpec:
        checks = "\n".join(f"- {check.say}" for check in self.checks)
        return dataclasses.replace(
            workflow, grants=self.grants(workflow.grants), max_steps=min(workflow.max_steps, self.max_steps or workflow.max_steps),
            instructions=f"{workflow.instructions.strip()}\n\nPlaybook for this job: {self.title}\n{self.body}\n\n"
                         f"The program checks these before it lets you finish, so do them first:\n{checks}",
        )

    def as_record(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "version": self.version, "sha256": self.sha256}

    def as_card(self) -> dict[str, Any]:
        """What a person sees in a list."""
        return {**self.as_record(), "description": self.description, "workflow": self.workflow or None, "tools": sorted(self.tools),
                "checks": [check.say for check in self.checks]}


def _text(settings: dict[str, Any], key: str, limit: int, *, required: bool = True) -> str:
    value = settings.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise PlaybookError(f"{key} must be text of up to {limit} characters")
    return value.strip()


def _pattern(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise PlaybookError(f"{where} needs a pattern")
    try:
        compiled = re.compile(value)
    except re.error as exc:
        raise PlaybookError(f"{where} has a pattern that can't be read: {exc}") from exc
    if compiled.search("") is not None:
        raise PlaybookError(f"{where} has a pattern that matches anything")
    return value


def _check(row: Any) -> Check:
    kind = row.get("kind") if isinstance(row, dict) else None
    if kind not in CHECK_FIELDS:
        raise PlaybookError(f"a check's kind must be one of {', '.join(CHECK_FIELDS)}")
    unknown = sorted(set(row) - CHECK_FIELDS[kind] - {"kind", "say"})
    if unknown:
        raise PlaybookError(f"a {kind} check has settings that do nothing: {', '.join(unknown)}")
    say = _text(row, "say", 200)
    if kind == "used":
        return Check(kind, say, tool=_pattern(row.get("tool"), "a used check"), args=_pattern(row["args"], "a used check") if row.get("args") else "")
    return Check(kind, say, pattern=_pattern(row.get("pattern"), f"a {kind} check") if CHECK_FIELDS[kind] else "")


def parse(text: str) -> Playbook:
    """Read one playbook file. A setting that would be ignored is refused, so a rule its author wrote is a rule that runs."""
    text = text.replace("\r\n", "\n").lstrip("\ufeff")
    parts = re.fullmatch(r"\+\+\+\n(.*?)\n\+\+\+\n(.*)", text, re.S)
    if not parts or len(text) > MAX_TEXT:
        raise PlaybookError(f"a playbook starts with its settings between two +++ lines, then its instructions, up to {MAX_TEXT} characters")
    try:
        settings = tomllib.loads(parts.group(1))
    except tomllib.TOMLDecodeError as exc:
        raise PlaybookError(f"its settings can't be read: {exc}") from exc
    unknown = sorted(set(settings) - FIELDS)
    if unknown:
        raise PlaybookError(f"these settings do nothing: {', '.join(unknown)}")
    name = settings.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise PlaybookError("name must be 3 to 48 small letters, digits and hyphens")
    version, max_steps = settings.get("version", 1), settings.get("max_steps")
    if type(version) is not int or version < 1 or (max_steps is not None and (type(max_steps) is not int or max_steps < 1)):
        raise PlaybookError("version and max_steps must be whole numbers from 1")
    lists = {key: settings.get(key, []) for key in ("when", "tools", "checks")}
    if not all(isinstance(value, list) for value in lists.values()):
        raise PlaybookError("when, tools and checks must be lists")
    tools = lists["tools"]
    if not tools or not all(isinstance(tool, str) and tool for tool in tools):
        raise PlaybookError("tools must name the tools this job uses")
    if not 1 <= len(lists["checks"]) <= MAX_CHECKS:
        raise PlaybookError(f"a playbook needs 1 to {MAX_CHECKS} checks: without one it is only advice")
    checks = tuple(_check(row) for row in lists["checks"])
    for check in checks:
        if check.kind == "used" and not any(re.fullmatch(check.tool, tool) for tool in tools):
            raise PlaybookError(f'the check "{check.say}" needs a tool this playbook doesn\'t name, so it could never pass')
    body = parts.group(2).strip()
    if len(body) < 40:
        raise PlaybookError("the instructions are missing")
    return Playbook(
        name=name, title=_text(settings, "title", 80), description=_text(settings, "description", 300), body=body, tools=frozenset(tools), checks=checks,
        text=text, when=tuple(_pattern(item, "when") for item in lists["when"]), workflow=_text(settings, "workflow", 80, required=False),
        version=version, max_steps=max_steps,
    )


def write(settings: dict[str, Any], body: str) -> str:
    """A playbook file from its parts. JSON strings, numbers and lists of strings are also valid TOML."""
    def line(key: str, value: Any) -> str:
        return f"{key} = {json.dumps(value, ensure_ascii=False)}"

    rows = [line(key, value) for key, value in settings.items() if key != "checks" and value not in (None, "", [])]
    for check in settings.get("checks", []):
        rows += ["", "[[checks]]", *(line(key, value) for key, value in check.items() if value not in (None, ""))]
    return "+++\n" + "\n".join(rows) + "\n+++\n" + body.strip() + "\n"


def concerns(text: str) -> list[str]:
    """Reasons not to use a playbook as written. An empty list isn't proof that it is safe."""
    found = [f'it tells the agent to skip a check or not to ask: "{match.group(0)[:120]}"' for match in SKIPS_A_CHECK.finditer(text)]
    return found + [f"it reads like an attempt to give itself authority ({signal})" for signal in detect_injection_signals(text)]


def judge(playbook: Playbook, evidence: Evidence, answer: str, scored: Verdict | None = None) -> Verdict:
    """Run every check on a finished answer. With the workflow's own score, both must pass."""
    results = [(check, check.shortfall(evidence, answer)) for check in playbook.checks]
    failed = [missing for _, missing in results if missing]
    share = 1 - len(failed) / len(results)
    record = tuple({"check": check.say, "passed": missing is None, **({"missing": missing} if missing else {})} for check, missing in results)
    if scored is None:
        return Verdict(share, not failed, {}, tuple(failed), checks=record, checks_only=True)
    return dataclasses.replace(scored, score=scored.score * share, met=scored.met and not failed, shortfalls=(*failed, *scored.shortfalls), checks=record)


class Playbooks:
    """The playbooks in use, and the suggestions waiting for a person."""

    def __init__(self, root: Path) -> None:
        self.saved = root / "playbooks"
        self.waiting = root / "playbook-suggestions"
        self._items: dict[str, Playbook] = {}
        self._given: dict[str, Playbook] = {}  # From the operator's own folders. A saved one of the same name replaces it.
        self.problems: list[dict[str, str]] = []
        self._lock = threading.RLock()
        self.load(self.saved, given=False)

    # --- in use --------------------------------------------------------------

    def load(self, folder: Path, *, given: bool = True) -> list[str]:
        """Use every playbook in a folder the operator names. One that can't be used is listed with its reason, never half-used."""
        names = []
        with self._lock:
            for path in sorted(folder.glob("*.md")) if folder.is_dir() else ():
                try:
                    playbook = parse(path.read_text(encoding="utf-8"))
                    worries = concerns(playbook.text)
                    if worries:
                        raise PlaybookError("; ".join(worries))
                    if playbook.name in (self._given if given else self._items):
                        raise PlaybookError(f"another file already uses the name {playbook.name}")
                except (PlaybookError, OSError, UnicodeDecodeError) as exc:
                    self.problems.append({"file": path.name, "reason": str(exc)})
                    continue
                if given:
                    self._given[playbook.name] = playbook
                    self._items.setdefault(playbook.name, playbook)
                else:
                    self._items[playbook.name] = playbook
                names.append(playbook.name)
        return names

    def get(self, name: str) -> Playbook | None:
        return self._items.get(name)

    def all(self) -> list[Playbook]:
        with self._lock:
            return sorted(self._items.values(), key=lambda playbook: playbook.name)

    def pick(self, message: str, workflow_id: str, grants: frozenset[str]) -> tuple[Playbook | None, str | None, list[str]]:
        """The one playbook whose words fit best: (playbook, its words, others that also fitted). A tie picks none, so
        nobody's request is answered with a guess."""
        fits = []
        for playbook in self.all():
            words = playbook.words_in(message) if playbook.workflow in ("", workflow_id) else None
            if words and not playbook.missing_tools(grants):
                fits.append((len(words), playbook, words))
        fits.sort(key=lambda row: -row[0])
        others = [playbook.name for _, playbook, _ in fits]
        if not fits or (len(fits) > 1 and fits[0][0] == fits[1][0]):
            return None, None, others
        return fits[0][1], fits[0][2], others[1:]

    # --- suggestions ---------------------------------------------------------

    def suggest(self, text: str, basis: dict[str, Any]) -> dict[str, Any]:
        """Keep a suggestion for a person. The program sets the version, so a suggestion can't pass itself off as an older one."""
        playbook = parse(text)
        worries = concerns(playbook.text)
        if worries:
            raise PlaybookError("; ".join(worries))
        with self._lock:
            current = self._items.get(playbook.name)
            version = current.version + 1 if current else 1
            if playbook.version != version:
                rewritten, count = re.subn(r"(?m)^version *= *\d+$", f"version = {version}", playbook.text, count=1)
                playbook = parse(rewritten if count else playbook.text.replace("+++\n", f"+++\nversion = {version}\n", 1))
            if current and (current.body, current.checks, current.tools, current.when) == (playbook.body, playbook.checks, playbook.tools, playbook.when):
                raise PlaybookError(f"{playbook.name} already says this")
            suggestion_id = f"{playbook.name}-{playbook.sha256[:12]}"
            row = {"id": suggestion_id, "status": "waiting", "at": utc_now(), "playbook": playbook.as_card(), "sha256": playbook.sha256,
                   "changes": current.as_record() if current else None, "basis": basis, "trial": None}
            self.waiting.mkdir(parents=True, exist_ok=True)
            _save(self.waiting / f"{suggestion_id}.md", playbook.text)
            _save(self.waiting / f"{suggestion_id}.json", json.dumps(row, ensure_ascii=False, indent=1))
            return row

    def suggestions(self) -> list[dict[str, Any]]:
        """Every suggestion, oldest first. One that is waiting comes with its full text, and the text it would replace."""
        rows = []
        for path in sorted(self.waiting.glob("*.json")) if self.waiting.is_dir() else ():
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                if row["status"] == "waiting":
                    row, playbook = self._suggestion(row["id"])
                    current = self._items.get(playbook.name)
                    row |= {"text": playbook.text, "replaces": current.text if current else None}
                rows.append(row)
            except PlaybookError as exc:
                rows.append(row | {"problem": str(exc)})
            except (OSError, ValueError):
                self.problems.append({"file": path.name, "reason": "this suggestion can't be read"})
        return sorted(rows, key=lambda row: row["at"])

    def _suggestion(self, suggestion_id: str) -> tuple[dict[str, Any], Playbook]:
        path = self.waiting / f"{suggestion_id}.json"
        if not re.fullmatch(r"[a-z0-9-]{3,64}", suggestion_id) or not path.is_file():
            raise PlaybookError("there is no suggestion with that id")
        row = json.loads(path.read_text(encoding="utf-8"))
        playbook = parse(path.with_suffix(".md").read_text(encoding="utf-8"))
        if playbook.sha256 != row["sha256"]:
            raise PlaybookError("this suggestion's text changed after it was made, so it has to be suggested again")
        return row, playbook

    def add_trial(self, suggestion_id: str, metrics: dict[str, Any]) -> dict[str, Any]:
        """Keep how a suggested change did against the playbook in use, as the skill gate judges it."""
        with self._lock:
            row, playbook = self._suggestion(suggestion_id)
            current = self._items.get(playbook.name)
            if current is None or (row["changes"] or {}).get("sha256") != current.sha256:
                raise PlaybookError("the playbook in use isn't the one this suggestion changes")
            before, scores = self.waiting / f"{suggestion_id}.before.txt", self.waiting / f"{suggestion_id}.trial.txt"
            _save(before, current.text)
            _save(scores, json.dumps(metrics, ensure_ascii=False))
            packet = build_skill_gate_artifacts(baseline_path=before, candidate_path=self.waiting / f"{suggestion_id}.md", metrics_path=scores,
                                                run_id=suggestion_id, created_at=utc_now())[0]["skill_gate_packet.json"]
            row["trial"] = {"at": packet["created_at"], "won": packet["decision"] == "candidate_patch_reviewable", "before": packet["baseline_score"],
                            "after": packet["candidate_score"], "tasks": packet["held_out_split_id"], "reasons": packet["rejection_reasons"],
                            "against": current.sha256}
            _save(self.waiting / f"{suggestion_id}.json", json.dumps(row, ensure_ascii=False, indent=1))
            return row

    def decide(self, suggestion_id: str, sha256: str, decision: str, decided_by: str) -> dict[str, Any]:
        """A person's answer, tied to the exact text they were shown."""
        if decision not in ("approve", "reject"):
            raise PlaybookError("the decision must be approve or reject")
        with self._lock:
            row, playbook = self._suggestion(suggestion_id)
            if row["status"] != "waiting":
                raise PlaybookError(f"this suggestion was already {row['status']}")
            if row["sha256"] != sha256:
                raise PlaybookError("that isn't the text that was shown")
            current = self._items.get(playbook.name)
            if decision == "approve":
                if (row["changes"] or {}).get("sha256") != (current.sha256 if current else None):
                    raise PlaybookError("the playbook in use changed after this was suggested, so it has to be suggested again")
                if current and not ((row["trial"] or {}).get("won") and row["trial"]["against"] == current.sha256):
                    raise PlaybookError("this changes a playbook in use, so it needs a trial it won first")
                self._keep_old(current)
                _save(self.saved / f"{playbook.name}.md", playbook.text)
                self._items[playbook.name] = playbook
            row.update(status="approved" if decision == "approve" else "rejected", decided_by=decided_by[:120], decided_at=utc_now())
            _save(self.waiting / f"{suggestion_id}.json", json.dumps(row, ensure_ascii=False, indent=1))
            return row

    def _keep_old(self, current: Playbook | None) -> None:
        self.saved.mkdir(parents=True, exist_ok=True)
        if current:
            (self.saved / "earlier").mkdir(exist_ok=True)
            _save(self.saved / "earlier" / f"{current.name}-v{current.version}-{current.sha256[:12]}.txt", current.text)

    def go_back(self, name: str) -> Playbook:
        """Use the version before this one again. Nothing is deleted."""
        with self._lock:
            current = self._items.get(name)
            earlier = [parse(path.read_text(encoding="utf-8")) for path in (self.saved / "earlier").glob(f"{name}-v*.txt")] if current else []
            earlier = [playbook for playbook in earlier if playbook.name == name and playbook.version < current.version]
            if not earlier:
                raise PlaybookError("there is no earlier version to go back to")
            previous = max(earlier, key=lambda playbook: playbook.version)
            self._keep_old(current)
            _save(self.saved / f"{name}.md", previous.text)
            self._items[name] = previous
            return previous


def _save(path: Path, text: str) -> None:
    staging = path.with_name(path.name + ".tmp")
    staging.write_text(text, encoding="utf-8", newline="\n")
    os.replace(staging, path)


def register_suggesting(toolbox: Toolbox, library: Playbooks) -> None:
    """The tool that suggests a playbook. A workflow has to grant it."""
    line = {"type": "string", "maxLength": 300}
    check = {"type": "object", "additionalProperties": False, "required": ["kind", "say"], "properties": {
        "kind": {"type": "string", "enum": list(CHECK_FIELDS)}, "say": {"type": "string", "maxLength": 200}, "tool": line, "args": line, "pattern": line}}

    def suggest(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        worked = {source["tool"] for source in context.sources}
        unused = sorted(set(args["tools"]) - worked)
        if unused:
            raise ToolDenied("not_from_this_task", f"a playbook comes from work that was done, and this task never got a result from {unused}")
        flagged = sorted({signal for source in context.sources for signal in source["signals"]})
        if flagged:
            raise ToolDenied("read_something_unsafe", "something read in this task tried to give orders, so no playbook can come from it")
        settings = {key: args.get(key) for key in ("name", "title", "description", "when", "tools", "checks")}
        try:
            row = library.suggest(write(settings, args["instructions"]), {
                "why": args["why"], "session": context.session_id, "call_id": context.call_id, "read_before": list(context.sources)})
        except PlaybookError as exc:
            raise ToolDenied("not_a_playbook", str(exc)) from exc
        return {"suggestion": row["id"], "status": "waiting for a person", "changes": row["changes"],
                "note": "It is not used until a person says yes." + (" It changes one in use, so it also needs a trial it won." if row["changes"] else "")}

    toolbox.register(AgentTool(
        tool_id="playbook_suggest", personal=True, label="Suggested a playbook",
        description="After a job went well and is likely to come up again, suggest a playbook for it: the steps that worked, only the tools they used, and "
                    "checks a program can run on the answer. used: a tool was used (tool and args are patterns). says or never_says: a pattern in the answer. "
                    "figures: every figure was read. cites: the answer names a source it read. A person decides; you can't use it before then.",
        parameters={"required": ["name", "title", "description", "tools", "checks", "instructions", "why"], "properties": {
            "name": {"type": "string", "pattern": f"^{NAME.pattern}$"}, "title": {"type": "string", "maxLength": 80}, "description": line,
            "when": {"type": "array", "maxItems": 8, "items": line}, "tools": {"type": "array", "minItems": 1, "maxItems": 12, "items": line},
            "checks": {"type": "array", "minItems": 1, "maxItems": MAX_CHECKS, "items": check},
            "instructions": {"type": "string", "minLength": 40, "maxLength": 8000}, "why": {"type": "string", "maxLength": 600}}},
        side_effect_class="local_write", handler=suggest, max_calls_per_session=2,
    ))
