"""Rank where agent effort goes across several lines of work.

An operator keeps one JSON file of facts about each line of work: how long until
it earns, what kind of income it brings, how many hours a week it asks of the
owner, what it costs, the answers to the moat test, its traction and the
blockers still open. This module turns those facts into a ranked order and a
suggested share of agent compute. It is deterministic: the same file and the
same date give the same answer, so a re-rank after a record changes shows
exactly what moved.

The algorithm is documented in docs/01_Product/Chaser-Agent-Portfolio-Ranker.md.
No model is called, nothing is sent, and the input is only read.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

SCHEMA = "chaser-agent.portfolio.v1"

CRITERIA = ("time_to_revenue", "recurring", "traction", "moat", "marketing", "effort", "cost")

DEFAULT_WEIGHTS: dict[str, float] = {
    "time_to_revenue": 0.25,
    "recurring": 0.20,
    "traction": 0.15,
    "moat": 0.15,
    "marketing": 0.10,
    "effort": 0.075,
    "cost": 0.075,
}

# Income kinds, from steadiest to least predictable.
RECURRING_KINDS: dict[str, float] = {
    "subscription": 5.0,
    "retainer": 4.0,
    "repeat_per_job": 3.0,
    "one_off": 1.5,
    "variable": 0.5,
    "none": 0.0,
}

# The moat kinds that count as hard to copy. Interface, features and
# cryptography are deliberately not here.
MOAT_KINDS = frozenset(
    {
        "installed_on_customer_machines",
        "history_that_builds_up",
        "record_across_vendors",
        "hosted_layer",
        "named_person_accountable",
    }
)

# Scale constants for the smooth scores (each maps to half marks).
HALF_SCORE_WEEKS = 4.0       # 4 weeks to first revenue scores 2.5 of 5
HALF_SCORE_HOURS = 5.0       # 5 owner hours a week scores 2.5 of 5
HALF_SCORE_COST_GBP = 50.0   # £50 a month (upfront spread over 6 months) scores 2.5 of 5
PAUSE_BELOW = 35.0           # total under this gets no compute share
DEFAULT_STALE_AFTER_DAYS = 21


class PortfolioError(ValueError):
    """The input file does not follow the schema."""


@dataclass
class Ranked:
    id: str
    name: str
    total: float
    scores: dict[str, float]
    effective_weeks: float
    compute_share: float = 0.0
    flags: list[str] = field(default_factory=list)
    open_blockers: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "total": self.total,
            "compute_share": self.compute_share,
            "effective_weeks_to_first_revenue": self.effective_weeks,
            "scores": self.scores,
            "flags": self.flags,
            "open_blockers": self.open_blockers,
        }


def _number(value: Any, what: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PortfolioError(f"{what} must be a number")
    if value < minimum:
        raise PortfolioError(f"{what} must be at least {minimum}")
    return float(value)


def _date(value: Any, what: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise PortfolioError(f"{what} must be an ISO date") from exc


def _smooth(value: float, half: float) -> float:
    """5 at zero, 2.5 at ``half``, falling towards 0."""
    return 5.0 / (1.0 + value / half)


def score_moat(moat: dict[str, Any]) -> float:
    """Score the moat test answers from 0 to 5.

    One point for each distinct hard-to-copy kind (at most three), one if an
    agent working alone could not rebuild it quickly, one if no free or cheaper
    tool already does the job.
    """
    if not isinstance(moat, dict):
        raise PortfolioError("moat must be an object")
    kinds = moat.get("hard_to_copy", [])
    if not isinstance(kinds, list):
        raise PortfolioError("moat.hard_to_copy must be a list")
    unknown = sorted(set(kinds) - MOAT_KINDS)
    if unknown:
        raise PortfolioError(f"unknown moat kind: {', '.join(unknown)}")
    score = float(min(3, len(set(kinds))))
    if moat.get("agent_rebuild_fast") is False:
        score += 1.0
    if moat.get("cheaper_tool_exists") is False:
        score += 1.0
    return score


def score_traction(traction: dict[str, Any]) -> float:
    """5 with a paying customer; otherwise warm contacts and committed partners."""
    if not isinstance(traction, dict):
        raise PortfolioError("traction must be an object")
    paying = _number(traction.get("paying_customers", 0), "traction.paying_customers")
    if paying > 0:
        return 5.0
    committed = _number(traction.get("committed_partners", 0), "traction.committed_partners")
    warm = _number(traction.get("warm_contacts", 0), "traction.warm_contacts")
    return min(4.0, 2.0 * committed + 0.5 * warm)


def score_marketing(marketing: dict[str, Any]) -> float:
    """How ready a line is to be seen: films made, a channel posting now, an audience.

    Half a point per ready film (at most 2.5), 1.5 if its own channel posted in
    the last 30 days, and up to 1 for audience size (1 at 5,000 followers).
    A line nobody can see yet scores 0, however good it looks on paper.
    """
    if not isinstance(marketing, dict):
        raise PortfolioError("marketing must be an object")
    films = _number(marketing.get("films_ready", 0), "marketing.films_ready")
    audience = _number(marketing.get("audience", 0), "marketing.audience")
    score = min(2.5, 0.5 * films)
    if marketing.get("channel_active"):
        score += 1.5
    score += min(1.0, audience / 5000.0)
    return score


def open_blockers(option: dict[str, Any]) -> list[dict[str, Any]]:
    blockers = option.get("blockers", [])
    if not isinstance(blockers, list):
        raise PortfolioError("blockers must be a list")
    return [b for b in blockers if isinstance(b, dict) and not b.get("done")]


def effective_weeks(option: dict[str, Any]) -> float:
    """Weeks to first revenue once open blockers that hold revenue are added."""
    weeks = _number(option.get("weeks_to_first_revenue"), f"{option.get('id')}.weeks_to_first_revenue")
    for blocker in open_blockers(option):
        if blocker.get("blocks_revenue"):
            weeks += _number(blocker.get("adds_weeks", 0), "blocker.adds_weeks")
    return weeks


def score_option(option: dict[str, Any]) -> dict[str, float]:
    oid = option.get("id", "?")
    kind = option.get("recurring", "none")
    if kind not in RECURRING_KINDS:
        raise PortfolioError(f"{oid}.recurring must be one of {', '.join(RECURRING_KINDS)}")
    monthly = _number(option.get("monthly_cost_gbp", 0), f"{oid}.monthly_cost_gbp")
    upfront = _number(option.get("upfront_cost_gbp", 0), f"{oid}.upfront_cost_gbp")
    hours = _number(option.get("owner_hours_per_week", 0), f"{oid}.owner_hours_per_week")
    return {
        "time_to_revenue": _smooth(effective_weeks(option), HALF_SCORE_WEEKS),
        "recurring": RECURRING_KINDS[kind],
        "traction": score_traction(option.get("traction", {})),
        "moat": score_moat(option.get("moat", {})),
        "marketing": score_marketing(option.get("marketing", {})),
        "effort": _smooth(hours, HALF_SCORE_HOURS),
        "cost": _smooth(monthly + upfront / 6.0, HALF_SCORE_COST_GBP),
    }


def resolve_weights(file_weights: dict[str, Any] | None, overrides: dict[str, float] | None = None) -> dict[str, float]:
    weights = dict(DEFAULT_WEIGHTS)
    for source in (file_weights or {}, overrides or {}):
        for key, value in source.items():
            if key not in CRITERIA:
                raise PortfolioError(f"unknown weight: {key}")
            weights[key] = _number(value, f"weight {key}")
    total = sum(weights.values())
    if total <= 0:
        raise PortfolioError("weights must not all be zero")
    return {key: value / total for key, value in weights.items()}


def fails_moat(option: dict[str, Any]) -> bool:
    """An agent could rebuild it, a cheaper tool exists, and nothing is hard to copy."""
    moat = option.get("moat", {})
    return bool(moat.get("agent_rebuild_fast") and moat.get("cheaper_tool_exists") and not moat.get("hard_to_copy"))


def _flags(option: dict[str, Any], scores: dict[str, float], as_of: date, stale_after: int) -> list[str]:
    flags: list[str] = []
    if fails_moat(option):
        flags.append("fails moat test: sell what exists, no build compute; keep as an engine, not a product")
    evidence = option.get("evidence", [])
    if not evidence:
        flags.append("no evidence cited")
    else:
        newest = max(_date(e.get("observed_at"), "evidence.observed_at") for e in evidence)
        age = (as_of - newest).days
        if age > stale_after:
            flags.append(f"evidence is {age} days old: re-check the records")
    for blocker in open_blockers(option):
        if blocker.get("blocks_revenue") and blocker.get("owner") not in (None, "agent"):
            flags.append(f"waits on {blocker['owner']}: {blocker.get('what', 'unnamed blocker')}")
    if scores["traction"] == 0:
        flags.append("no contact or customer yet")
    if scores["marketing"] < 1:
        flags.append("little to show yet: no films or active channel")
    return flags


def rank(portfolio: dict[str, Any], *, as_of: date | None = None, overrides: dict[str, float] | None = None) -> dict[str, Any]:
    if not isinstance(portfolio, dict) or portfolio.get("schema") != SCHEMA:
        raise PortfolioError(f"schema must be {SCHEMA}")
    options = portfolio.get("options")
    if not isinstance(options, list) or not options:
        raise PortfolioError("options must be a non-empty list")
    ids = [o.get("id") for o in options]
    if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
        raise PortfolioError("every option needs a unique id")
    as_of = as_of or (_date(portfolio["as_of"], "as_of") if portfolio.get("as_of") else date.today())
    weights = resolve_weights(portfolio.get("weights"), overrides)
    stale_after = int(_number(portfolio.get("stale_after_days", DEFAULT_STALE_AFTER_DAYS), "stale_after_days"))

    ranked: list[Ranked] = []
    moatless: set[str] = set()
    for option in options:
        if fails_moat(option):
            moatless.add(option["id"])
        scores = score_option(option)
        total = sum(weights[c] * scores[c] for c in CRITERIA) / 5.0 * 100.0
        ranked.append(
            Ranked(
                id=option["id"],
                name=option.get("name", option["id"]),
                total=round(total, 1),
                scores={c: round(scores[c], 2) for c in CRITERIA},
                effective_weeks=effective_weeks(option),
                flags=_flags(option, scores, as_of, stale_after),
                open_blockers=open_blockers(option),
            )
        )
    ranked.sort(key=lambda r: (-r.total, r.id))

    # Compute share: squared totals so the leaders get clearly more. Nothing
    # for lines under the pause line, and nothing for lines that fail the moat
    # test: a quick sale can rank them high, but building more of something an
    # agent can copy in minutes is not where compute should go.
    funded = [r for r in ranked if r.total >= PAUSE_BELOW and r.id not in moatless]
    denominator = sum(r.total**2 for r in funded)
    for r in ranked:
        if r in funded and denominator:
            r.compute_share = round(r.total**2 / denominator, 3)
        else:
            r.compute_share = 0.0
            if r.total < PAUSE_BELOW:
                r.flags.append(f"below {PAUSE_BELOW:g}: pause agent compute")

    return {
        "schema": "chaser-agent.portfolio-ranking.v1",
        "as_of": as_of.isoformat(),
        "weights": {k: round(v, 4) for k, v in weights.items()},
        "ranking": [r.to_dict() for r in ranked],
    }


def format_table(result: dict[str, Any]) -> str:
    lines = [f"Ranking as of {result['as_of']}", ""]
    for position, row in enumerate(result["ranking"], start=1):
        share = f"{row['compute_share'] * 100:.0f}%"
        lines.append(
            f"{position}. {row['name']}  score {row['total']:.1f}  compute {share}  "
            f"first revenue ~{row['effective_weeks_to_first_revenue']:g} wk"
        )
        lines.append("   " + "  ".join(f"{k} {v:.1f}" for k, v in row["scores"].items()))
        for flag in row["flags"]:
            lines.append(f"   - {flag}")
    return "\n".join(lines)


def _parse_weight(text: str) -> tuple[str, float]:
    key, sep, value = text.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError("use criterion=weight, for example moat=0.3")
    try:
        return key.strip(), float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"weight for {key} is not a number") from exc


def run_rank_command(args: argparse.Namespace) -> int:
    try:
        portfolio = json.loads(Path(args.input).read_text(encoding="utf-8"))
        as_of = _date(args.as_of, "--as-of") if args.as_of else None
        result = rank(portfolio, as_of=as_of, overrides=dict(args.weight or []))
    except (OSError, json.JSONDecodeError, PortfolioError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else format_table(result))
    return 0


def add_rank_command(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "rank", help="Rank lines of work from a portfolio facts file and suggest a share of agent compute.",
    )
    _add_arguments(parser)


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, help=f"Portfolio facts file ({SCHEMA}).")
    parser.add_argument("--as-of", help="Date to judge evidence age against (default: the file's as_of, else today).")
    parser.add_argument("--weight", action="append", type=_parse_weight,
                        help="Override one weight, e.g. --weight moat=0.3. Repeatable; weights are renormalised.")
    parser.add_argument("--json", action="store_true", help="Print the full ranking as JSON.")
    parser.set_defaults(func=run_rank_command)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chaser-agent rank", description=__doc__.splitlines()[0])
    _add_arguments(parser)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
