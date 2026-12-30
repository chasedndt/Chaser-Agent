"""A workflow narrows what a session may do. It never widens authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WorkflowSpec:
    workflow_id: str
    title: str
    instructions: str
    grants: frozenset[str]
    triggers: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    max_steps: int = 40
    max_seconds: int = 3_600
    # Score each turn before it may stop (agent/objective.py); off unless a workflow asks for it.
    objective_check: bool = False
    # Sources a matching request must have read before it may stop (objective.Requirement).
    objective_requires: tuple[Any, ...] = ()
    # Optional claim verifier (objective.verify_claims): checks a passing final answer against the sources read.
    objective_verifier: Any = None
    # Who this workflow's work is for: "client" or "sale" keeps a personal plan off it (agent/routes.py). None leaves it to the caller.
    work_for: str | None = None

    def __post_init__(self) -> None:
        if not self.workflow_id.strip() or not self.instructions.strip():
            raise ValueError("a workflow needs an id and instructions")
        if self.max_steps <= 0 or self.max_seconds <= 0:
            raise ValueError("workflow budgets must be positive")
        if self.work_for not in (None, "owner", "client", "sale"):
            raise ValueError("work_for must be owner, client or sale")

    def trigger_in(self, message: str) -> str | None:
        """The words that pick this workflow for a message, so a wrong guess can be explained."""
        lowered = message.lower()
        return next((trigger for trigger in self.triggers if trigger in lowered), None)

    def matches(self, message: str) -> bool:
        return self.trigger_in(message) is not None
