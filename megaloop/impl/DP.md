# DP — ask quality (not caps)

Branch `mega/impl-dp`, base `935a1f0` (integration-24), local/
synthetic. Panel: cards 34/24 typical, 34/23 ignorer, precision
.167–.231, pile 40/26, push 20/14d. DG uncapping stays — **no
visibility cap returns**; every row lands in front cards, waiting,
or suppressed-counted, all pull-expandable. Gate honest 0/20.
No sim/full suite.

## Implemented

- **Planner** (`services/ask_quality.py`, pure): `plan_asks` over
  the pending pile — dedupe, batch, rank, decay, suppress.
  - Near-duplicate dedupe: same kind + same due day, title-token
    Jaccard ≥0.8 / containment ≥0.9 (numbers significant, card
    prefixes stripped) → one card, members named in
    `payload.ask_group{member_ids,member_titles,decisions,expand}`.
  - Same-structure batch: shared `structure_id`/`proposal_id`/
    inferred-structure source → one card listing its decisions.
    Commitment digest batching (DG) folded into the same planner.
  - Attribution, named S1 and sensitive asks never group.
  - Rank: attribution > named S1 > **value × unlock × urgency**
    (P × unlocks: life-area structure 3, merge 2, attribution
    1+held, consequential +1; urgency due≤48h ×2, ≤7d ×1.5,
    ancient-overdue ×0.5; priority is a factor, not a tier).
    `amendments.ask_rank_key` delegates — inbox and brief share it.
  - Answered-by-data: explicit payload markers suppressed from
    cards, counted (`X-Inbox-Suppressed`), rows untouched.
    Generation side: `ask_pipeline` stage-0 dedupes near-identical
    candidates before the answered-by-data model check (highest
    value kept, drops named `near_duplicate_of:<id>`).
  - Decay: age >14d and value×unlock <0.35 (or >45d and <0.8,
    non-consequential) → waiting bucket. Exempt: attribution, S1,
    high priority, live deadline (−30d…+14d). A group decays only
    if every member does.
- **Inbox API**: planner replaces digest-only collapse. Headers
  `X-Inbox-Total` (front+waiting cards), `X-Inbox-Waiting`,
  `X-Inbox-Decayed`, `X-Inbox-Suppressed`; `?include_waiting=true`
  pull-expands decayed, `?expand_group=<rep_id>` returns members.
  `limit` still slices ranked front only.
- **Brief**: count + top only, now planned cards (deduped/batched/
  suppressed/decayed out of the front count) with `(+N waiting)`
  and top by value×unlock. Privacy walls for naming unchanged.
- **Push ~1/day strict**: daily cap binds every tier (preemption
  within the slot, DG). Escalation digest weekly ceiling now
  exempts a digest naming a proven tier-A S1 (`digest_has_named_s1`)
  — exempt **by tier, not volume**: it may take a day's slot in a
  full week, never a second slot in a day. This closes DG's
  residual (attention P1 was weekly-exempt, escalation was not).

## Measured (fixture, `test_c24_pile_cards_before_after`)

c24-shaped 40-row pile (1 attribution, 1 S1, 6 digest members,
8 near-dupes = 4 decisions, 6 same-structure = 2 structures,
6 stale low-value, 4 answered-by-data, 8 distinct fresh):

- Before (DG digest-collapse only): **35 cards shown**.
- After: **17 front cards** + 6 waiting (counted, expandable)
  + 4 suppressed (counted). 40/40 rows accounted exactly once.
- Front-card reduction 35 → 17 (−51%) with zero asks hidden:
  waiting/suppressed counts are in headers and brief line.

Precision itself is a generation property; DP removes duplicate/
answered/stale cards from the denominator the owner triages and
puts value×unlock first — panel must re-measure.

## Tests (targeted, sibling venv python)

- New `test_megaloop_dp_ask_quality.py`: **7 passed** (fixture
  before/after, rank, decay exemptions, sensitive ungrouped,
  pipeline dedupe pre-model, S1 tier predicate, API
  headers/expand/include_waiting).
- Neighbours: DG+BW+integration24+BR+context/inbox+inbox-trust+
  attention **51 passed**; brief completeness/quality+wake+
  BY ignorer+escalation-guard **48 passed**.
- Ruff unavailable in sibling venv (no module); not run.

## Residuals

- Push 20/14d: proactive lanes are daily-capped; excess is
  explicit ratified lead+main reminders (owner-chosen, bypass by
  design, counted in allocation). DP does not ration those.
- Answered-by-data suppression reads explicit markers only;
  unmarked answered asks still rely on pipeline checker + DK
  holds at generation. No title-text inference (false-suppress
  risk).
- Grouped card decision decides the representative only; members
  stay pending individually (expand to decide). Bulk-applying one
  verdict to near-dupes is a follow-up, not assumed.
- Sensitive digest members now stand alone instead of collapsing
  (never grouped) — count can rise for a sensitive pile; walls win.
- Web client does not yet render `ask_group`/waiting expansion;
  API + headers are the contract.
