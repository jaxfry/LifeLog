# EA — ask-pile front/waiting (emitted, sane front, dedupe)

Branch `mega/impl-ea`, base `e93515a` (integration-27), local/
synthetic/no-push. Context: DP planner existed but c27 typical
recomputed pending36 → front30/waiting0/suppressed0; ignorer p4
39 cards/51 pending front-waiting UNMEASURED (evidence fetch hid
waiting); c24 panel pile 34/24, precision .167–.231; p4
duplicate_proposals 3, proposed 47 prec .149. Gate honest 0/20.

Board: EA front sized 10 (attribution/S1 always front), ranked
remainder waits visibly/pull-expandable, front/waiting/suppressed
emitted in API+brief+evidence with reasons, suppression derived
from row data, llm+det proposals dedupe — accounted_rows ==
pending_rows everywhere.

## Diagnosis (why DP didn't show in measurements)

- Front was unbounded: decay was the only waiting path, so a
  fresh 36-row pile was front30. A 30-card front is the pile.
- Suppressed was structurally 0: `answered_by_data` read payload
  markers nobody sets. Expired/decided/stale rows stayed live.
- Evidence pending fetch returned the front list only (limit
  slices front, waiting excluded), so waiting was unmeasured
  and pending undercounted.
- llm+det duplicates could not dedupe: deterministic title is a
  claim sentence, LLM title is the bare label; title-token
  near-duplicate never matches across those phrasings.

## Implemented

- **Planner** (`services/ask_quality.py`):
  - `FRONT_SIZE=10` presentation split: top-10 ranked cards front
    (+ any attribution/named-S1 beyond, always front); remainder
    `waiting` with `bucket_reason=rank_overflow`, decayed cards
    `bucket_reason=decayed`. Waiting uncapped + ranked +
    pull-expandable — presentation, not denial (no cap disease:
    `include_waiting` returns the whole remainder, counts emitted
    wherever the front is). `front_size=None` = DP behaviour.
  - Suppression derived from row data with reasons:
    `answered_by_data` (explicit markers), `already_<state>`
    (payload state ratified/rejected/merged/withdrawn/…),
    `expired` (expires_at past), `stale_low_value` (>45d and
    value×unlock <0.2). Derived reasons never suppress
    attribution/named-S1/consequential/high-priority. Rows
    untouched, counted by reason, pull-expandable.
  - llm+det dedupe: proposal identity (structure kind, label
    tokens) from det payload `{kind,label}` and LLM payload
    `{structure_kind,label}` → one card (`same_proposal` or joins
    the same-structure card), members named with `source_type`.
  - `AskPlan.accounting()`: pending/front/waiting/suppressed
    cards+rows, waiting/suppressed by reason, grouped rows;
    invariant accounted == pending.
- **Inbox API**: headers `X-Inbox-Front`, `X-Inbox-Waiting-Cards`,
  `X-Inbox-Pending-Rows` beside existing total/waiting/suppressed
  (decayed header now counts decayed only, not all waiting);
  `?include_suppressed=true` pull-expands suppressed rows;
  `GET /inbox/plan` emits full accounting + front/waiting cards
  (ids, reason, bucket_reason, member source types) + suppressed
  rows with reasons, same visibility gate as GET /inbox.
- **Brief**: `inbox_review` carries `suppressed` + full `plan`
  accounting; compact shape passes suppressed through. Count is
  now the sized front, waiting named beside it as before.
- **Evidence export** (harness2): pending fetch uses
  `include_waiting+include_suppressed`; `evidence["inbox_plan"]`
  from `/inbox/plan`; score admin + rigor emit
  `inbox_front_cards/waiting_cards/suppressed_rows` (+by-reason in
  score), `None` = unmeasured on old evidence, never silent 0.

## Measured (fixtures)

- c27 shape, 36 fresh distinct: front10 / waiting26
  (rank_overflow) / suppressed0, accounted 36/36, rank order
  continuous across the front/waiting seam.
- c24 DP fixture: 17 live cards → front10 + waiting13
  (7 rank_overflow + 6 decayed) + suppressed4, 40/40 accounted.
- Suppression fixture: expired/decided/stale-weak/answered each
  suppressed with its reason; expired consequential stays live.
- llm+det same (routine, "Tuesday climbing gym") → 1 card,
  both source types named; different label stays separate.
- API fixture 15 pending → front10/waiting4/suppressed1 headers
  + plan endpoint; pull-expand returns all 15.

Precision itself is generation-side; EA removes duplicate/
expired/decided cards from the triaged denominator and makes
the pile's shape measurable on every surface. Panel re-measure
is the verdict (front should read ≤10+exempt, waiting >0,
suppressed >0 on ignorer).

## Tests (targeted, sibling venv python)

- New `test_megaloop_ea_ask_pile.py`: 5 passed (front/waiting,
  exempt tiers, suppression reasons, llm+det dedupe, API
  headers/plan/pull-expand).
- DP suite updated to EA contract + EA: 12 passed.
  Integration-25 DP×DG guard updated (40 → front10+waiting30,
  all accounted): passed. Brief completeness/quality + BY
  ignorer + context/inbox: 37 passed.
- Harness2 tests cannot collect in this worktree (partial tree,
  pre-existing on base — verified by stash); score/rigor import
  clean, runner py-compiles. Ruff unavailable in sibling venv.

## Residuals

- Web/iOS clients still don't render waiting/suppressed
  expansion (DP residual); API + headers + plan are the contract.
- Suppression is presentation only: expired rows stay pending in
  DB until generation re-surfaces or owner pull-decides them;
  no auto-dismiss was added (denial risk).
- Proposal dedupe needs payload label+kind; ask_pipeline claims
  about a structure (no label) still dedupe by title only.
- Front size 10 is a constant, not owner-tunable yet.
