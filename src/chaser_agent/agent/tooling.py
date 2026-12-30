"""Tools that really run, behind grants the model cannot touch.

Gates, in order: registered, granted for this session, under its call budget,
arguments match the schema, target inside the tool's own scope check. Passing all
five still leaves approval: a tool that needs it pauses the turn until a person
decides on the exact arguments. The gates run again when the yes arrives.

A gate that can't give a clear answer refuses. A scope check that raises, or that
returns anything except None or True, is a refusal, and a schema rule this module
can't enforce stops the tool from registering.

External effects have one narrow route: a tool that declares `external_effect` can
be registered only if it needs approval, and the loop never approves one itself.
Bypass mode and "always allow" do not apply to it, so each call waits for a person's
yes on its exact arguments. MCP servers' tools that are not marked read-only take
this route, because Chaser can't see what a server does with a call (see
docs/05_Runtime_Adapters/MCP-Client.md). Built-in tools still never send mail,
publish, pay or deploy.

An approval covers where a call would really go, not only its words. A tool that sends or changes something for someone
declares `resolve`, which works that out: the recipient, the account and what is carried. The loop records it with the
request, works it out again right before acting, and asks again if anything differs. A tool that loses the line after it
may have acted raises OutcomeUnknown, and the loop never repeats that by itself.

A tool that acts somewhere a person can set rules for, such as a website, declares `need`. It works out from the
exact arguments whether this call waits for a person or runs under a rule they already set, and says so in plain
words. Bypass mode, "always allow" and a schedule's standing grant still don't apply to it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

from chaser_agent.agent.acting import Target
from chaser_agent.tools.models import SideEffectClass
from chaser_agent.tools.registry import ToolDenied

RUNNABLE_SIDE_EFFECTS = frozenset({"read_only", "local_write"})
# Registrable only with requires_approval=True, and never approved automatically (agent/runtime.py).
APPROVAL_ONLY_SIDE_EFFECTS = frozenset({"external_effect"})
_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}
_ENFORCED = frozenset({
    "type", "enum", "minLength", "maxLength", "pattern", "minimum", "maximum", "minItems", "maxItems", "items",
    "properties", "required", "additionalProperties",
})
_ANNOTATIONS = frozenset({"title", "description", "default", "examples"})
SHOWN_KINDS = frozenset({"file", "page", "site", "record"})


@dataclass
class ToolContext:
    """What a running tool may see. Grants and approvals are deliberately absent."""

    session_id: str
    turn_id: str
    call_id: str
    workspace: Path
    outputs: Path
    answers: list[dict[str, Any]]
    cancel: Event
    set_mood: Callable[[str], None] = lambda _mood: None
    set_plan: Callable[[list[dict[str, str]]], None] = lambda _plan: None
    read_only_folders: tuple[str, ...] = ()
    # Tool results already in front of the model: call id, tool, hash and warnings, so a hand-off can carry its origins.
    sources: tuple[dict[str, Any], ...] = ()
    # Where this call was checked to go, moments ago (acting.Target.as_record). A tool should act on this rather than look it up once more.
    target: dict[str, Any] | None = None


@dataclass(frozen=True)
class Need:
    """What one exact call needs before it runs. A call that isn't allowed at all raises ToolDenied instead."""

    person: bool  # wait for a person's yes on this call
    words: str = ""  # what it does, in plain words: "Press “Send” on example.com"
    reason: str = ""  # why it asks, or the rule that covers it
    site: str = ""
    remember: str = ""  # what "always" would mean for this call; empty when it can't be remembered


class ToolFailure(RuntimeError):
    """A tool could not do its job. The message is shown to the model and the operator."""


class OutcomeUnknown(ToolFailure):
    """The action may have happened and there's no telling from here: no answer came back, or the line went dead after it was sent."""


Handler = Callable[[dict[str, Any], ToolContext], Any]
ScopeCheck = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class AgentTool:
    tool_id: str
    description: str
    parameters: dict[str, Any]
    side_effect_class: SideEffectClass
    handler: Handler
    requires_approval: bool = False
    max_calls_per_session: int = 40
    check: ScopeCheck | None = None
    toolset: str = "core"
    # Plain words for the HUD, supplied by whoever registers the tool, so a pack's own tools are described without the
    # core naming them: `label` says what happened ("Read an advert"), `ask_label` asks before it happens.
    label: str = ""
    ask_label: str = ""
    # The one argument others may see while the tool runs, as (kind, argument name): a "file", a "page" (host and path),
    # a "site" (host only) or a "record". None shows nothing but the tool's name (agent/activity.py).
    shows: tuple[str, str] | None = None
    # Reads or adds to what is kept about the person between tasks: their memories, or anything like them in a pack. A private
    # task never gets it. Whoever registers the tool must say so, because its name can't be relied on to.
    personal: bool = False
    # Tools that share a budget, such as every tool from one MCP server: together they may run this many times a session.
    call_group: str = ""
    max_calls_per_group: int = 0
    # Worked out per call from its arguments and session (see Need), for tools a person sets rules for.
    need: Callable[[dict[str, Any], str], Need] | None = None
    # Told about a person's yes: (the request they saw, session_id, decided_by, remember). Returns words for the receipt when it
    # saved a rule. It gets the request rather than looking around again, so a yes covers what was asked and nothing newer.
    on_approved: Callable[[dict[str, Any], str, str, bool], str | None] | None = None
    # Where these exact arguments would really lead right now: who receives it, as which account, carrying what. It may look, never act.
    resolve: Callable[[dict[str, Any], ToolContext], Target] | None = None
    # Asks the service whether an action that got no answer arrived. True or False only when the service is certain; None when it isn't.
    arrived: Callable[[dict[str, Any], ToolContext], bool | None] | None = None
    # What a person should look at when nobody can tell, if "Look at <recipient>" isn't enough.
    to_check: str = ""

    def catalogue_entry(self) -> dict[str, Any]:
        return {
            "tool": self.tool_id,
            "description": self.description,
            "side_effect": self.side_effect_class,
            "needs_human_approval": self.requires_approval,
            "max_calls": self.max_calls_per_session,
            **({"shared_budget": {"group": self.call_group, "max_calls": self.max_calls_per_group}} if self.call_group and self.max_calls_per_group else {}),
            "args_schema": self.parameters,
        }


def check_schema(schema: dict[str, Any], path: str = "args") -> None:
    """Refuse a schema whose rules would be silently ignored. A rule its author wrote must be a rule that runs."""
    ignored = sorted(set(schema) - _ENFORCED - _ANNOTATIONS)
    if ignored:
        raise ValueError(f"{path}: schema rules {ignored} are not enforced here")
    if "type" in schema and (not isinstance(schema["type"], str) or schema["type"] not in _TYPES):
        raise ValueError(f"{path}: unsupported type {schema['type']!r}")
    if not isinstance(schema.get("additionalProperties", False), bool):
        raise ValueError(f"{path}: additionalProperties must be true or false")
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for name, item in schema.get("properties", {}).items():
        check_schema(item, f"{path}.{name}")
    if "items" in schema:
        check_schema(schema["items"], f"{path}[]")


def _validate(value: Any, schema: dict[str, Any], path: str) -> None:
    expected = schema.get("type")
    if expected:
        kinds = _TYPES[expected]
        if not isinstance(value, kinds) or (expected in {"integer", "number"} and isinstance(value, bool)):
            raise ToolDenied("invalid_arguments", f"{path} must be {expected}")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolDenied("invalid_arguments", f"{path} must be one of {schema['enum']}")
    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        raise ToolDenied("invalid_arguments", f"{path} exceeds {schema['maxLength']} characters")
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        raise ToolDenied("invalid_arguments", f"{path} is shorter than {schema['minLength']} characters")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        raise ToolDenied("invalid_arguments", f"{path} does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolDenied("invalid_arguments", f"{path} is below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolDenied("invalid_arguments", f"{path} is above {schema['maximum']}")
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ToolDenied("invalid_arguments", f"{path} has more than {schema['maxItems']} items")
        if len(value) < schema.get("minItems", 0):
            raise ToolDenied("invalid_arguments", f"{path} has fewer than {schema['minItems']} items")
        for index, item in enumerate(value):
            if "items" in schema:
                _validate(item, schema["items"], f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        missing = [name for name in schema.get("required", []) if name not in value]
        if missing:
            raise ToolDenied("invalid_arguments", f"{path} is missing {missing}")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(properties))
            if extra:
                raise ToolDenied("invalid_arguments", f"{path} has unsupported fields {extra}")
        for name, item in value.items():
            if name in properties:
                _validate(item, properties[name], f"{path}.{name}")


def validate_arguments(schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Enough JSON Schema for tool arguments, without a dependency in the core."""
    _validate(args, {"type": "object", "additionalProperties": False, **schema}, "args")


def args_digest(tool_id: str, args: dict[str, Any]) -> str:
    """The exact thing a person approves. Any change to the arguments changes it."""
    canonical = json.dumps({"tool": tool_id, "args": args}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def definition_digest(tool: AgentTool) -> str:
    """What a person was told the tool is. A yes given to one definition doesn't cover another.

    This covers what the tool declares, not the code behind it."""
    canonical = json.dumps({**tool.catalogue_entry(), "max_calls": None}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _run_check(check: ScopeCheck, args: dict[str, Any]) -> None:
    try:
        verdict = check(args)
    except ToolDenied:
        raise
    except Exception as exc:  # noqa: BLE001 - a check that breaks has not allowed anything
        raise ToolDenied("check_failed", f"the tool's own check could not finish ({type(exc).__name__})") from exc
    if verdict is not None and verdict is not True:
        raise ToolDenied("check_not_passed", "the tool's own check did not give a clear pass")


@dataclass
class Toolbox:
    """Declared tools. Registration is not permission; sessions carry their own grants."""

    _tools: dict[str, AgentTool] = field(default_factory=dict)
    blocked: set[str] = field(default_factory=set)  # switched off by the person, whatever a session was granted
    # Whether the person blocked the site an address is on. A block holds for every tool that takes one, not only the browser.
    site_blocked: Callable[[str], bool] | None = None

    def register(self, tool: AgentTool) -> None:
        if tool.side_effect_class in APPROVAL_ONLY_SIDE_EFFECTS:
            if not tool.requires_approval:
                raise ValueError(f"{tool.tool_id}: {tool.side_effect_class} tools have no route through the agent loop without approval")
        elif tool.side_effect_class not in RUNNABLE_SIDE_EFFECTS:
            raise ValueError(f"{tool.tool_id}: {tool.side_effect_class} tools have no route through the agent loop")
        if tool.tool_id in self._tools:
            raise ValueError(f"tool already registered: {tool.tool_id}")
        if tool.shows is not None and (len(tool.shows) != 2 or tool.shows[0] not in SHOWN_KINDS or tool.shows[1] not in tool.parameters.get("properties", {})):
            raise ValueError(f"{tool.tool_id}: shows must name one of {sorted(SHOWN_KINDS)} and one of the tool's own arguments")
        try:
            check_schema(tool.parameters)
        except (ValueError, re.error) as exc:
            raise ValueError(f"{tool.tool_id}: {exc}") from exc
        self._tools[tool.tool_id] = tool

    def get(self, tool_id: str) -> AgentTool | None:
        return self._tools.get(tool_id)

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def catalogue(self, grants: frozenset[str]) -> list[dict[str, Any]]:
        return [self._tools[tool_id].catalogue_entry() for tool_id in sorted(grants - self.blocked) if tool_id in self._tools]

    def authorize(self, tool_id: str, args: dict[str, Any], grants: frozenset[str], counts: dict[str, int]) -> AgentTool:
        tool = self._tools.get(tool_id)
        if tool is None:
            raise ToolDenied("unregistered_tool", f"{tool_id!r} does not exist")
        address = args.get("url") if isinstance(args, dict) else None
        if self.site_blocked is not None and tool.need is None and isinstance(address, str) and self.site_blocked(address):
            raise ToolDenied("site_blocked", "that website is blocked in Permissions")
        if tool_id not in grants:
            raise ToolDenied("tool_not_granted", f"{tool_id!r} is not granted to this session")
        if tool_id in self.blocked:
            raise ToolDenied("tool_switched_off", f"The operator has switched {tool_id!r} off")
        if counts.get(tool_id, 0) >= tool.max_calls_per_session:
            raise ToolDenied("call_budget_exceeded", f"{tool_id!r} used its {tool.max_calls_per_session} calls")
        if tool.call_group and tool.max_calls_per_group:
            used = sum(counts.get(other.tool_id, 0) for other in self._tools.values() if other.call_group == tool.call_group)
            if used >= tool.max_calls_per_group:
                raise ToolDenied("call_budget_exceeded", f"{tool.call_group} used its {tool.max_calls_per_group} calls this session")
        validate_arguments(tool.parameters, args)
        if tool.check is not None:
            _run_check(tool.check, args)
        return tool
