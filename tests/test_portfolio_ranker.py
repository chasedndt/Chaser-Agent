"""The portfolio ranker: deterministic scores, blockers, moat flags and the CLI."""

from __future__ import annotations

import copy
import json
from datetime import date

import pytest

from chaser_agent import portfolio as pf
from chaser_agent.cli import main as cli_main


def _option(oid: str, **overrides):
    base = {
        "id": oid,
        "name": oid.title(),
        "weeks_to_first_revenue": 4,
        "recurring": "subscription",
        "owner_hours_per_week": 5,
        "monthly_cost_gbp": 50,
        "upfront_cost_gbp": 0,
        "moat": {"agent_rebuild_fast": True, "cheaper_tool_exists": True, "hard_to_copy": ["hosted_layer"]},
        "traction": {"paying_customers": 0, "committed_partners": 0, "warm_contacts": 1},
        "evidence": [{"path": "records/example.md", "observed_at": "2027-03-01"}],
        "blockers": [],
    }
    base.update(overrides)
    return base


def _portfolio(*options):
    return {"schema": pf.SCHEMA, "as_of": "2027-03-05", "options": list(options)}


def test_half_marks_at_the_documented_scale_points():
    scores = pf.score_option(_option("harbordesk"))
    assert scores["time_to_revenue"] == pytest.approx(2.5)
    assert scores["effort"] == pytest.approx(2.5)
    assert scores["cost"] == pytest.approx(2.5)
    assert scores["recurring"] == 5.0


def test_moat_counts_kinds_and_the_two_test_answers():
    assert pf.score_moat({"agent_rebuild_fast": True, "cheaper_tool_exists": True, "hard_to_copy": []}) == 0
    full = {
        "agent_rebuild_fast": False,
        "cheaper_tool_exists": False,
        "hard_to_copy": ["hosted_layer", "history_that_builds_up", "record_across_vendors", "named_person_accountable"],
    }
    assert pf.score_moat(full) == 5.0  # kinds cap at three
    with pytest.raises(pf.PortfolioError):
        pf.score_moat({"hard_to_copy": ["nice_interface"]})


def test_a_paying_customer_outranks_an_identical_line_without_one():
    paid = _option("harbordesk", traction={"paying_customers": 1})
    unpaid = _option("quaymail")
    result = pf.rank(_portfolio(unpaid, paid))
    assert [r["id"] for r in result["ranking"]] == ["harbordesk", "quaymail"]


def test_an_open_revenue_blocker_adds_weeks_and_clearing_it_re_ranks():
    blocked = _option(
        "harbordesk",
        blockers=[{"what": "payment account checks", "owner": "operator", "blocks_revenue": True, "adds_weeks": 8}],
    )
    other = _option("quaymail")
    before = pf.rank(_portfolio(blocked, other))
    assert before["ranking"][0]["id"] == "quaymail"
    row = next(r for r in before["ranking"] if r["id"] == "harbordesk")
    assert row["effective_weeks_to_first_revenue"] == 12
    assert any("waits on operator" in f for f in row["flags"])

    cleared = copy.deepcopy(blocked)
    cleared["blockers"][0]["done"] = True
    cleared["traction"] = {"warm_contacts": 2}
    after = pf.rank(_portfolio(cleared, other))
    assert after["ranking"][0]["id"] == "harbordesk"


def test_failing_the_moat_test_and_low_scores_get_flagged_and_unfunded():
    weak = _option(
        "fogcards",
        weeks_to_first_revenue=40,
        recurring="variable",
        owner_hours_per_week=30,
        monthly_cost_gbp=300,
        moat={"agent_rebuild_fast": True, "cheaper_tool_exists": True, "hard_to_copy": []},
        traction={},
    )
    result = pf.rank(_portfolio(_option("harbordesk"), weak))
    row = result["ranking"][-1]
    assert row["id"] == "fogcards"
    assert row["compute_share"] == 0.0
    assert any("fails moat test" in f for f in row["flags"])
    assert any("pause agent compute" in f for f in row["flags"])
    assert sum(r["compute_share"] for r in result["ranking"]) == pytest.approx(1.0, abs=0.002)


def test_stale_evidence_is_flagged_against_the_as_of_date():
    result = pf.rank(_portfolio(_option("harbordesk")), as_of=date(2027, 4, 30))
    assert any("days old" in f for f in result["ranking"][0]["flags"])


def test_weight_overrides_renormalise_and_reject_unknown_criteria():
    weights = pf.resolve_weights({"moat": 0.5}, {"cost": 0.0})
    assert sum(weights.values()) == pytest.approx(1.0)
    assert weights["cost"] == 0
    with pytest.raises(pf.PortfolioError):
        pf.resolve_weights({"vibes": 1})


def test_the_same_input_gives_the_same_ranking():
    data = _portfolio(_option("harbordesk"), _option("quaymail"), _option("fogcards", recurring="one_off"))
    assert pf.rank(data) == pf.rank(copy.deepcopy(data))
    ties = pf.rank(_portfolio(_option("zeta"), _option("alpha")))
    assert [r["id"] for r in ties["ranking"]] == ["alpha", "zeta"]


def test_bad_input_is_refused():
    with pytest.raises(pf.PortfolioError):
        pf.rank({"schema": "other", "options": [_option("a")]})
    with pytest.raises(pf.PortfolioError):
        pf.rank(_portfolio(_option("a"), _option("a")))
    with pytest.raises(pf.PortfolioError):
        pf.rank(_portfolio(_option("a", recurring="sometimes")))


def test_cli_rank_command_prints_table_and_json(tmp_path, capsys):
    path = tmp_path / "portfolio.json"
    path.write_text(json.dumps(_portfolio(_option("harbordesk"), _option("quaymail", recurring="one_off"))), encoding="utf-8")

    assert cli_main(["rank", "--input", str(path)]) == 0
    table = capsys.readouterr().out
    assert table.splitlines()[0] == "Ranking as of 2027-03-05"
    assert "1. Harbordesk" in table

    assert cli_main(["rank", "--input", str(path), "--json", "--weight", "recurring=0"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["weights"]["recurring"] == 0
    assert payload["schema"] == "chaser-agent.portfolio-ranking.v1"


def test_cli_reports_a_bad_file_without_a_traceback(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text("{}", encoding="utf-8")
    assert cli_main(["rank", "--input", str(path)]) == 2
    assert "error:" in capsys.readouterr().err


def test_a_line_that_fails_the_moat_test_keeps_its_rank_but_gets_no_compute():
    quick_sale = _option(
        "fogcards",
        weeks_to_first_revenue=0,
        recurring="one_off",
        moat={"agent_rebuild_fast": True, "cheaper_tool_exists": True, "hard_to_copy": []},
        traction={"paying_customers": 1},
    )
    result = pf.rank(_portfolio(quick_sale, _option("harbordesk")))
    first = result["ranking"][0]
    assert first["id"] == "fogcards"
    assert first["compute_share"] == 0.0
    assert result["ranking"][1]["compute_share"] == 1.0


def test_marketing_readiness_lifts_a_line_people_can_already_see():
    seen = _option("harbordesk", marketing={"films_ready": 5, "channel_active": True, "audience": 5000})
    unseen = _option("quaymail")
    assert pf.score_marketing(seen["marketing"]) == 5.0
    assert pf.score_marketing({}) == 0.0
    result = pf.rank(_portfolio(unseen, seen))
    assert result["ranking"][0]["id"] == "harbordesk"
    assert any("little to show" in f for f in result["ranking"][1]["flags"])
