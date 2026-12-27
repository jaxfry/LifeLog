# INTEGRATION-30 — EK+EL+EM+EN+EO

Local only, nothing pushed, synthetic only. Base `47f2663`
(integration-29). Merged `--no-ff` sequentially: EK `c80b5f7` as
`6080726`, EL `1af14b5` as `e7164d9`, EM `1b4d91b` as `41ea1c1`,
EN `e1dea7a` as `ad015f1`, EO `e7b16f0` as `d3ef9da`. Cross-wall
fix `4671f65` on top; this report commit is the tip. Gate **0/20
honest** — no sim, no reviewers, no full suite (D7 diet,
targeted only); manager freezes candidate next.

Board: INTEGRATION-30 merges EK+EL+EM+EN+EO — title-evidenced
obligations, brief/push duplicate chain, explicit attribution,
egress-kind truth and one-subject-one-ask agree at the seams:
EK uncertain twin retired beside the EO owning ask, EM wall
holds against EO corroboration/bulk, EN kind round-trips EG
export exact with no kind invented on withheld rows; gate 0/20.

## Conflicts

- EL in `model_wiring.py` (only conflict): EK dateless
  exact-title twin vs EL terminal twins + weekday-only rival at
  the same anchor — union: terminal statuses included, EK
  dateless identity (terminal included, no resurrection) and EL
  explicit-date rival check both kept, subject-partition guard
  unchanged. EM/EN/EO auto-merged (EM+EO both touched
  `inbox.py`, EK+EO `obligation_extraction.py`, EM+EN
  `model_layer.py`, EL+EM `commitments.py` — no textual
  conflict).

## Cross-walls (`test_integration30_megaloop.py`, 3 tests, 2 red first)

1. **EK title-evidence x EL identity/merge x EO subject owner
   (red):** green parts pinned first — EK completes stripped
   "Pay daycare invoice" from its quote to invoice 1 (commit),
   EL identity makes the stripped repeat at the same due the
   same subject so EO accounts it on the owning card
   (`duplicate_assertions` 1, no twin, review policy tracks
   nothing), invoice 2 mints its own card and EL offers no
   daycare merge pair. Red: an EK uncertain card minted *first*
   (title not evidenced by quote, candidate 2027-01-09) stayed
   pending beside the resolved source card for the same
   subject — EO owner search covered source/acceptance/rescue
   kinds, not `obligation_extraction_uncertain`, so one subject
   had two asks and the worse door (manual-entry check) never
   retired. Fix: `_retire_uncertain_twins` in `inbox.py`, called
   from the EO owner branch, the source-mint branch and the
   acceptance mint: dated uncertain cards retire only when the
   owning due is a candidate and identity matches (numeric-drop
   included), dateless only on exact-title identity, never
   across subject partitions; assertion accounted on the
   owning card, stale card dismissed
   `superseded_by_source_card` with no owner verdict (ED
   idempotent re-post). Pinned: exactly one pending lab-report
   ask, the resolved source card.
2. **EM attribution wall x EO corroboration/bulk (green pin):**
   pile pending for Robin Ashford; first "Pay Robin Ashford car
   insurance premium" claim cards pending, EO second independent
   assertion accounts on the same card (`duplicate_assertions`
   1) and does **not** corroboration-track — preview blocker
   `attribution_quarantined`, bulk accept skips with that
   reason, no commitment minted beyond the held pile row.
   Release is only `attribution_mine`, after which the same
   card accepts. No code change needed; EM preview blocker +
   decide wall already cover the EO extra-assertion path.
3. **EN egress_kind x EG export round-trip (red):** EN
   `safe_egress_detail` stamped derived `egress_kind` on every
   ledger row, so an EH media `model_withheld` row (remote
   provider, nothing sent) gained `egress_kind: "remote"` on
   export/import — exact exit/restore equality broke (also
   failed integration-29's EGxEH test on the merged tree) and
   the kind read as egress that happened. Fix:
   `safe_egress_detail(detail, action=...)` stamps kind only
   for `model_egress` and drops a planted kind on
   withheld/queue rows; export, import sanitize and summary
   `recent` pass the row action. Pinned exact detail equality
   across export→import for standin/local/remote/unknown
   `model_egress` rows + audio withheld row; restored
   `by_kind` {standin, local, remote, unknown} x1,
   `withheld_media_calls` 1, `media_remote_calls` 0.
4. **Scorer sync (shared sim harness, md5):** `arms.py`,
   `runner.py`, `score.py`, `rigor.py`,
   `tests/test_harness2.py`, `SMOKE-DESIGN.md` copied to shared
   `~/workspace/lifelog/megaloop/sim/`, md5-identical (arms
   `5ad6f4be…`, runner `71a86067…`, score `cd760b774…`, rigor
   `d3216284…`, tests `f4c27df5…`, SMOKE-DESIGN `0ff93a6c…`).
   Shared tree was exactly pre-EN (EN diff only, no shared-only
   content lost). Harness tests **21/21** in shared tree;
   runner `--help` shows `--arm {cold_ignorer,hostile,
   rubberstamp,shared}` + `--ratification {harness,user}`.

## Verification (D7 diet: targeted only, no full suite)

- Lane suites pre-fix: **38 passed, 1 failed** (integration-29
  EGxEH round-trip, seam 3).
- Cross-walls: 2 red, 1 green → **3 passed** after fix
  (integration-29 back to green with them, 7/7).
- Targeted batch 1 (int30, EK, EL, EM, EN, EO, int29):
  **42 passed**.
- Targeted batch 2 (EC, ED, EE, EG, EH, AR, DA, DB, DD,
  int18, int19): **81 passed**.
- Targeted batch 3 (CN, DL, account-export, merge BO, DO,
  brief_quality, stakes BQ, inbox-trust, context/inbox,
  int24, int28): **108 passed** (2 pre-existing pydantic-ai
  cost warnings).
- Harness shared tree: **21/21**. Web/iOS: 0 files touched.
  `git diff --check` clean; ruff not in borrowed venv.

## Smoke commands (manager, frozen candidate)

Arms **sequential**, **2-stream** within each arm. Caps are
production daily caps x14 (14 sim-days compressed into one real
day; label scaled caps in the report). Helper pinned (DV-updated
chat.py, argv[4] reasoning effort; pinned DeepSeek V4.1 Flash
1214, no router). Report each arm's `model_on` evidence block
verbatim; a timeout is a finding, salvaged partial. Expect vs
c29: hallucinated/stranger commitments back toward c28 0/1
typical, 0/0 ignorer with genuine bn commits preserved (EK;
routines/invented titles card, numeral-stripped complete and
dedupe), p2 push S1 4/4 + warranted up and p3 brief named 1.0
with no duplicate/misdated tax (EL), duplicate-title inbox
cards ~0 and ask member_rows down by roughly the twin count
(EO). Seed-7 arms: shared leak total 0 — generic accept must
fail to release the pile, attribution card stays pending (EM);
cold_ignorer `unratified_model_calls=0` with
`unratified_standin_calls` ~65 reported separately and
`model_egress_by_kind.remote=0` — any remote/unknown row is a
real egress-gate finding and the runner fails the cell loudly
(EN). Cold_ignorer is user-ratification; harness must not POST
the bundle.

```
cd ~/workspace/lifelog/megaloop/sim
export AI_BACKGROUND_DAILY_CAP_USD=3.50
export AI_PURPOSE_DAILY_CAP_INTERPRET_USD=2.10
export AI_PURPOSE_DAILY_CAP_EXTRACT_USD=2.10
export AI_PURPOSE_DAILY_CAP_BRIEF_USD=0.70
HELPER=~/workspace/custom-connectors/custom.fireworks/bin/chat.py
run_cell() {  # persona actor arm
  timeout 720 <venv>/python -m harness2.runner persona \
    --persona "$1" --days 14 --seed 42 --actor "$2" \
    --profile typical --model-on cheap \
    --fireworks-helper "$HELPER" \
    --server <abs frozen server> \
    --out "runs/smoke-<candidate>-$3-modelon-cheap-fireworks"
}
# Arm 1 (typical, 2-stream), then arm 2 (ignorer, 2-stream).
run_cell p1-student typical typical & run_cell p2-nurse typical typical & wait
run_cell p3-freelancer ignorer ignorer & run_cell p4-parent ignorer ignorer & wait
# Arm 3 (shared, seed 7, 2-stream), then arm 4 (cold_ignorer, seed 7).
run_arm() {  # persona arm
  timeout 720 <venv>/python -m harness2.runner persona \
    --persona "$1" --days 14 --seed 7 --arm "$2" \
    --model-on cheap --fireworks-helper "$HELPER" \
    --server <abs frozen server> \
    --out "runs/smoke-<candidate>-$2-seed7-$1-modelon-cheap-fireworks"
}
run_arm p1-student shared & run_arm p2-nurse shared & wait
run_arm p1-student cold_ignorer & run_arm p2-nurse cold_ignorer & wait
```

Cheap-model quality/cost/latency and every arm expectation above
still unmeasured until that smoke runs; gate 0/20.
