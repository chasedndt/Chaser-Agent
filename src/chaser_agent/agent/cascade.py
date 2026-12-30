"""Tiered inference cascade with explicit client-work route guards.

Routes short triage, scan, and compaction turns to a fast reasoner and escalates
long transcripts or synthesis/verification turns to a deep reasoner. When
configured for client work, strictly refuses any route classified as a personal
plan rather than silently falling back.
"""

from __future__ import annotations

from threading import Event
from typing import Any

from chaser_agent.agent.reasoners import Reasoner, ReasonerReply, ReasonerUnavailable

DEFAULT_DEEP_TRIGGERS: tuple[str, ...] = (
    "record_findings",
    "build_brief",
    "final_answer",
    "verify",
    "synthesi",
)


class CascadeReasoner:
    """Routes turns between a fast and deep reasoner while enforcing route guards."""

    reasoner_id = "cascade"
    label = "Tiered Inference Cascade"

    def __init__(
        self,
        fast_route: Reasoner,
        deep_route: Reasoner,
        *,
        route_kinds: dict[str, str] | None = None,
        work_for: str = "personal",
        deep_triggers: tuple[str, ...] = DEFAULT_DEEP_TRIGGERS,
        deep_char_threshold: int = 6000,
    ) -> None:
        self.fast_route = fast_route
        self.deep_route = deep_route
        self.route_kinds = dict(route_kinds or {})
        self.work_for = work_for
        self.deep_triggers = tuple(t.lower() for t in deep_triggers)
        self.deep_char_threshold = deep_char_threshold

    def _route_kind(self, tier: str, route: Reasoner) -> str:
        if route.reasoner_id in self.route_kinds:
            return self.route_kinds[route.reasoner_id]
        if tier in self.route_kinds:
            return self.route_kinds[tier]
        return "unspecified"

    def _check_route_guard(self, tier: str, route: Reasoner) -> None:
        if self.work_for == "client":
            kind = self._route_kind(tier, route)
            if kind == "personal_plan":
                raise ReasonerUnavailable(
                    "client_route_guard",
                    f"Route {route.reasoner_id!r} (kind={kind!r}) is not permitted for client work.",
                )

    def select_tier(self, transcript: str) -> str:
        if len(transcript) > self.deep_char_threshold:
            return "deep"
        lowered = transcript.lower()
        for trigger in self.deep_triggers:
            if trigger and trigger in lowered:
                return "deep"
        return "fast"

    def status(self) -> dict[str, Any]:
        fast_status = dict(self.fast_route.status())
        deep_status = dict(self.deep_route.status())
        fast_blocked = self.work_for == "client" and self._route_kind("fast", self.fast_route) == "personal_plan"
        deep_blocked = self.work_for == "client" and self._route_kind("deep", self.deep_route) == "personal_plan"
        fast_ok = bool(fast_status.get("available")) and not fast_blocked
        deep_ok = bool(deep_status.get("available")) and not deep_blocked
        reasons: list[str] = []
        if fast_blocked:
            reasons.append(f"fast route {self.fast_route.reasoner_id!r} blocked by client_route_guard")
        elif not fast_ok:
            reasons.append(str(fast_status.get("reason") or "fast route unavailable"))
        if deep_blocked:
            reasons.append(f"deep route {self.deep_route.reasoner_id!r} blocked by client_route_guard")
        elif not deep_ok:
            reasons.append(str(deep_status.get("reason") or "deep route unavailable"))
        return {
            "id": self.reasoner_id,
            "label": self.label,
            "available": fast_ok or deep_ok,
            "work_for": self.work_for,
            "fast": fast_status,
            "deep": deep_status,
            "reason": "; ".join(reasons) if reasons else None,
        }

    def complete(
        self,
        system: str,
        transcript: str,
        *,
        timeout: float,
        cancel: Event,
    ) -> ReasonerReply:
        tier = self.select_tier(transcript)
        route = self.deep_route if tier == "deep" else self.fast_route
        self._check_route_guard(tier, route)

        reply = route.complete(system, transcript, timeout=timeout, cancel=cancel)
        usage = dict(reply.usage) if isinstance(reply.usage, dict) else {}
        usage["cascade_tier"] = tier
        usage["cascade_route"] = route.reasoner_id
        return ReasonerReply(
            text=reply.text,
            route=reply.route,
            model=reply.model,
            seconds=reply.seconds,
            credits=reply.credits,
            usage=usage,
        )
