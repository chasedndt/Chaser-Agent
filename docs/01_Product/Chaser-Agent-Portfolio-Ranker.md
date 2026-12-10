# Portfolio ranker

`chaser-agent rank` ranks several lines of work by where agent effort should go next, and suggests a share of agent compute for each. An operator keeps the facts in one JSON file; each time a record changes (a blocker clears, a first contact replies, a cost changes) they run it again and see what moved. It calls no model, sends nothing, and only reads the file. The same file and date always give the same answer.

Code: `src/chaser_agent/portfolio.py`. Tests: `tests/test_portfolio_ranker.py`.

## Running it

```
chaser-agent rank --input portfolio.json
chaser-agent rank --input portfolio.json --json
chaser-agent rank --input portfolio.json --weight moat=0.3 --weight cost=0
chaser-agent rank --input portfolio.json --as-of 2027-03-05
```

Without the installed launcher: `python -m chaser_agent.portfolio --input portfolio.json` with `src` on `PYTHONPATH`.

## Input (`chaser-agent.portfolio.v1`)

```json
{
  "schema": "chaser-agent.portfolio.v1",
  "as_of": "2027-03-05",
  "stale_after_days": 21,
  "weights": {"moat": 0.2},
  "options": [
    {
      "id": "harbordesk",
      "name": "HarborDesk",
      "weeks_to_first_revenue": 4,
      "recurring": "subscription",
      "owner_hours_per_week": 5,
      "monthly_cost_gbp": 20,
      "upfront_cost_gbp": 0,
      "moat": {
        "agent_rebuild_fast": true,
        "cheaper_tool_exists": false,
        "hard_to_copy": ["history_that_builds_up", "named_person_accountable"]
      },
      "traction": {"paying_customers": 0, "committed_partners": 0, "warm_contacts": 2},
      "marketing": {"films_ready": 3, "channel_active": true, "audience": 1200},
      "evidence": [{"path": "records/harbordesk.md", "observed_at": "2027-03-01", "note": "pilot notes"}],
      "blockers": [
        {"what": "payment account checks", "owner": "operator", "blocks_revenue": true, "adds_weeks": 2, "done": false}
      ]
    }
  ]
}
```

- `weeks_to_first_revenue`: the operator's estimate with nothing blocked. Open blockers with `blocks_revenue` add their `adds_weeks`, so clearing one re-ranks the line.
- `recurring`: one of `subscription`, `retainer`, `repeat_per_job`, `one_off`, `variable`, `none`.
- `owner_hours_per_week`: hours the owner (not the agents) must give.
- `monthly_cost_gbp`, `upfront_cost_gbp`: cash out. Upfront cost is spread over six months.
- `moat`: the moat test. `hard_to_copy` takes only `installed_on_customer_machines`, `history_that_builds_up`, `record_across_vendors`, `hosted_layer`, `named_person_accountable`. The interface, the feature list and the cryptography are not moats.
- `traction`: real counts from records, never estimates.
- `marketing`: how ready the line is to be seen: films ready to post, whether its own channel posted in the last 30 days, and its audience. A line nobody can see yet scores 0 here, and is flagged.
- `evidence`: the records each figure came from, with the date they were read.

## Scores (each 0 to 5)

| Criterion | Rule | Default weight |
|---|---|---|
| time_to_revenue | `5 / (1 + effective_weeks / 4)`: 4 weeks scores 2.5 | 0.25 |
| recurring | subscription 5, retainer 4, repeat per job 3, one-off 1.5, variable 0.5, none 0 | 0.20 |
| traction | 5 with any paying customer, else `min(4, 2 × committed partners + 0.5 × warm contacts)` | 0.15 |
| moat | one point per distinct hard-to-copy kind (at most 3), +1 if an agent could not rebuild it fast, +1 if no free or cheaper tool does the job | 0.15 |
| marketing | 0.5 per ready film (at most 2.5), +1.5 if its own channel posted in the last 30 days, + up to 1 for audience (1 at 5,000) | 0.10 |
| effort | `5 / (1 + owner_hours / 5)`: 5 hours a week scores 2.5 | 0.075 |
| cost | `5 / (1 + (monthly + upfront / 6) / 50)`: £50 a month scores 2.5 | 0.075 |

The weights favour a first recurring income soon. File weights and `--weight` overrides are applied in that order, then renormalised to sum to 1.

**Total** = Σ weight × score ÷ 5 × 100, from 0 to 100. Ties sort by id.

**Compute share** = total² ÷ Σ total² over the lines scoring at least 35. Squaring gives the leaders clearly more. Lines under 35 get no share and are flagged to pause. Lines that fail the moat test also get no share, whatever their total: a quick sale can rank them high, but building more of something an agent can copy in minutes is not where compute should go. They keep their place in the ranking, so selling what already exists stays visible.

## Flags

- fails the moat test (an agent could rebuild it, a cheaper tool exists, and nothing is hard to copy): keep it as an internal engine, not a product;
- no evidence cited, or the newest evidence is older than `stale_after_days`: re-check the records before trusting the rank;
- each open revenue blocker owned by someone other than `agent`, so the operator sees exactly what waits on them;
- no contact or customer yet;
- below the pause line.

## Limits

The ranker is only as good as the facts file. `weeks_to_first_revenue` and the moat answers are judgements; write down where each came from in `evidence`, and keep traction to real counts. It ranks where effort goes. It does not judge whether any line is a good financial decision.
