# EE — suppression never fires: producers for EA reasons

Local/synthetic/no-push. Base `56c3169` (integration-28).
Gate **0/20 honest** — no sim, no reviewers, targeted tests only.

Board: EE wires BR answered-checker verdicts (nightly sweep
stamping `answered_check`) and live already-decided state into
planner suppression with by-reason + checked accounting;
attribution/S1 never suppressed; stale ceiling reachable,
age honestly >14d; gate 0/20.

## Diagnosis (c28 suppressed 0/0/0/0, ignorer piles 59/46)

Every EA suppression reason was unreachable in production shape:

- `answered_by_data`: markers stamped by **nobody**. The BR
  checker ran only inside ask generation, on candidates,
  pre-creation. Pending cards from det/llm structure, merge,
  obligation and claim generators were never re-checked as data
  accumulated, so an ask answered on day 3 sat in the pile on
  day 14. Confirmed: the only writers of the marker keys were
  tests.
- `already_<state>`: read `payload.state`, which
  `proposal_card` and model_layer payloads do not carry.
  Decided state lives on structure/entity/commitment/claim
  rows; an llm twin stayed pending after its det sibling was
  ratified/rejected (grouping dedupes presentation, deciding
  the representative does not decide members).
- `expired`: only det structure cards carry `expires_at`
  (surface+14d); every other kind has none, and 14d is the
  whole sim window.
- `stale_low_value`: age >45d is outside a 14d window, and the
  value ceiling 0.2 sat below the value scale (unknown
  confidence 0.5 x unlock >=1), so almost no real card could
  ever qualify at any age.

## Fix

- New `ask_suppression.py` (producer half; planner stays pure):
  - `live_decided_reasons`: bulk-resolved already-decided from
    live rows — det structure state, llm twin (kind,label)
    decided, pair_key known-different / gone pair sides
    (ratified merge sides stay live, EB), entity merged/
    superseded, mention resolved, claim accepted/rejected/
    superseded/invalidated, commitment completed/cancelled/
    superseded, commitment_acceptance already planned.
    Wired into GET /inbox, /inbox/plan and the MCP brief plan
    so pile and brief counts cannot disagree.
  - `sweep_answered_suppression`: nightly (model_wiring
    ask_pipeline lane, after generation) BR checker over the
    pending pile, oldest first, chunks of 25, limit 80/owner.
    Stamps `payload.answered_check {verdict, checked_at,
    checker}`; False verdicts re-check after 7d. Attribution/
    S1, sensitive and suppressed-topic cards never reach the
    checker. Checker failure/missing verdict stamps and
    suppresses **nothing** (contrast generation fail-closed:
    pending asks are already visible; hiding them on a checker
    outage would silently shrink the pile) and accounting
    names checked/answered/unchecked/skipped-by-reason.
  - Evidence summary now includes rejected/merged/ended/
    withdrawn structures, not ratified only.
  - Generation-selected cards stamp `candidate_id` +
    answered_check False (they just passed), so the sweep does
    not re-spend on them and live-decided can resolve them.
- Planner (`ask_quality`): `answered_verdicts` +
  `decided_reasons` inputs; attribution/named-S1 never
  suppressed for **any** reason (previously answered markers
  overrode the exemption); answered/already-decided suppress
  even consequential/high (decision moot), expired/stale keep
  those exemptions. Accounting emits `answered_checked_rows`
  beside `suppressed_by_reason` (+ `X-Inbox-Answered-Checked`
  header) so 0-suppressed is distinguishable from
  never-checked — the c28 ambiguity.
- Stale thresholds honest vs 14d: ceiling 0.2 -> 0.8
  (mirrors DECAY_STALE_FLOOR, reachable on the value scale);
  age stays 45d. Decay/waiting owns 14-45d visibly;
  suppression is the long-horizon tier and contributes ~0
  inside a 14-day window by design — not lowered to
  manufacture sim suppressions. In-window suppression must
  come from answered/already-decided; if c29 still reads 0
  with answered_checked_rows > 0, that is a real finding
  about checker/evidence, not plumbing.

Rows are never deleted or decided by suppression; suppressed
stays pull-expandable (`include_suppressed`).

## Verification (targeted only, borrowed bf venv)

- New `test_megaloop_ee_suppression.py`: **9 passed** —
  planner verdict/decided inputs + accounting, attribution/S1
  never (all reasons), consequential answered suppresses /
  expired stays, stale reachable at 50d and inert at 13d,
  live-decided from rows (det ratified, llm twin rejected,
  known-different pair, entity merged, acceptance planned,
  live proposal untouched), sweep stamps + planner suppresses
  + fresh-verdict no re-spend, checker failure/missing
  suppresses nothing, inbox endpoint reasons/header/pull,
  nightly lane runs sweep.
- Neighbours: EA+DP+BR+BU **28 passed**; DW+integration-13
  **16 passed**; integration-28 EA/EB/DZ pile test passed.
- `git diff --check` clean. Ruff not in borrowed venv, not run.
  Web/iOS untouched. No harness change (accounting field is
  additive in /inbox/plan + brief plan).
