# INTEGRATION-29 — EC+ED+EE+EF+EG+EH+EI+EJ

Local only, nothing pushed, synthetic only. Base `56c3169`
(integration-28). Merged `--no-ff` sequentially: EC `4e63ea2` as
`e64e23f`, ED `ccacc0e` as `79ebcbc`, EE `898ae70` as `3fb902e`,
EF `ea6afd1` as `db8b9dc`, EG `9b3d4aa` as `38e1eb2`, EH
`3ef6f65` as `4bacc55`, EI `17b7b38` as `7944b53`, EJ `5afa584`
as `1aff1ac`. Cross-wall fix `8f535b9` on top; this report commit
is the tip. Gate **0/20 honest** — no sim, no reviewers, no full
suite (D7 diet, targeted only); manager freezes candidate next.

Board: INTEGRATION-29 merges EC+ED+EE+EF+EG+EH+EI+EJ — one
subject one ask across EC/ED/EE with suppressed accounted, EF
backstop sees ask-lane verdicts (never system withdrawals), EG
exit round-trips EH media withheld reasons exact, EI arms synced
to shared sim, EJ schema declares the EE brief plan; gate 0/20.

## Conflicts

- ED in `ask_generation.py`: EC `_withdraw_stale_asks` and ED
  `_pending_subject_asks`/`_asks_about`/`_retire_stale_ask_cards`
  inserted at the same anchor — union, both kept; payload/choices
  took ED (subject identity + accept/reject ids).
- EE in `ask_generation.py`: payload union — ED subject payload
  plus EE `answered_check` False stamp; ED choices kept.
- EH in `usage_accounting.py`: EG remote-first consent gate (local
  providers never pay/break on the consent lookup) kept, EH media
  detection/blocking unioned in; media blocked only computed for
  remote. EF/EG/EI/EJ auto-merged (EG/EJ both touched
  `mcp_server.py`, no textual conflict).

## Cross-walls (`test_integration29_megaloop.py`, 4 tests, all red first)

1. **EC duplicate-surface x ED subject identity x EE suppression
   (red):** EC's already-carded gate and stale withdrawal read
   only `payload.structure_id`; a legacy det card carrying identity
   in `source_id` alone (the shape ED/EE honour) still generated a
   candidate for ED to skip, and EC withdrawal pre-empted ED
   retire for subject-stamped decided cards (lane run: ED
   `retired_stale` 0, card dismissed under the wrong owner/name).
   Fix: `_carded_structure_ids` unions payload + source_id
   identity for both EC sites; withdrawal resolves ED subject
   identity first and leaves decided/gone subject-stamped cards
   to ED retire (named `resolved_by`, `retired_stale` accounting),
   owning only legacy decided cards and live-but-now-carded
   duplicates; legacy title match is label+kind, not label alone.
   Pinned end-to-end: legacy-carded + answered-carded subjects
   abstain `structure_already_carded` x2, unasked subject created
   once with ED subject payload + EE `answered_check` False +
   accept/not_quite/reject choices, ratified twin retired x1 /
   withdrawn x0, plan accounting pending=accounted=3,
   suppressed 1 (`answered_by_data`), `answered_checked_rows` 2.
   ED lane test updated to the merged accounting (abstain upstream
   instead of skip downstream; same one-subject outcome).
2. **EF known-label backstop x EC stale withdrawal (red):**
   `collect_corrections` read only `inferred_structure` cards, so
   a pending ask-lane card did not stop nightly minting its twin,
   and a user rejection routed through the ask card was invisible
   to the backstop. Fix: pending/accepted/rejected `ask_pipeline`
   cards join corrections (ED payload label/kind, legacy title
   parse); **dismissed ask cards stay out** — EC withdrawal / ED
   retire are system dismissals, never user verdicts, and must
   not block re-proposal forever. Pinned: pending ask demotes
   `already_known_pending`, rejected ask demotes
   `already_known_rejected`, withdrawn-ask label re-cards.
3. **EG egress export x EH media withheld rows round-trip (red):**
   EH's media withheld reason names all 12 sensitive categories
   (394 chars); EG import's generic 300-char string cap truncated
   it on restore, so exit/restore did not round-trip the
   owner-visible reason. Fix: bounded 600 cap for
   `withheld_reason`/`egress_reason` in `_sanitize_egress_detail`,
   300 elsewhere. Pinned exact detail equality across
   export→import for an `unscreenable_media_blocked` audio
   withheld row + local image egress row; restored summary
   `withheld_media_calls` 1, `media_local_calls` 1,
   `media_remote_calls` 0.
4. **EJ MCP conformance x EE brief plan (red):** EJ's brief
   `outputSchema` did not declare `inbox_review`, so the EE plan
   accounting rode only on `additionalProperties`. Fix: schema
   declares `inbox_review` (count/waiting/suppressed/plan/top/
   line; plan suppressed_by_reason/answered_checked_rows/
   accounted_rows), still no `required` (EJ error-result rule).
   Pinned with EG trim: tight budget drops plan detail before
   content but the suppressed headline count survives, truncated
   marked.
5. **EI harness arms sync + scorer:** `arms.py` (new), `runner.py`,
   `score.py`, `rigor.py`, `tests/test_harness2.py`,
   `SMOKE-DESIGN.md` copied to shared `~/workspace/lifelog/
   megaloop/sim/`, md5-identical (arms `97cf6b86…`, runner
   `f74f149b…`, score `0fb3fbd3…`, rigor `d3216284…`, tests
   `03dbc2fe…`, SMOKE-DESIGN `f341b65a…`; shared SMOKE-DESIGN also
   gains the DQ model-on section it was missing). Harness tests
   **21/21** in shared tree; runner `--help` shows
   `--arm {cold_ignorer,hostile,rubberstamp,shared}` +
   `--ratification {harness,user}`; seed-7 shared/cold_ignorer
   cell expansion verified (2 cells/arm, cold_ignorer
   ratification=user, shared faults=[shared_device]).

## Verification (D7 diet: targeted only, no full suite)

- Lane suites pre-fix: **49 passed, 1 failed** (ED retire
  accounting, seam 1).
- Cross-walls: 4 red → **4 passed** after fix.
- Targeted batch 1 (int29, EC, ED, EE, EF, EG, EH, EJ, EA, EB,
  DZ, DP, BO, int28; `-n2`): **112 passed, 1 failed** — the ED
  accounting assertion updated in seam 1.
- Targeted batch 2 (BR, DL, CN, int13, int24, AW, MCP/agency,
  grant-broker, tuesday, ED rerun; `-n2`): **89 passed** (the EJ
  pre-existing Junebug brief-trim failure now passes inside
  MCP/agency, EG trim fix).
- Harness shared tree: **21/21**. Web/iOS: 0 files touched.
  `git diff --check` clean; ruff clean on cross-wall-touched
  files.

## Smoke commands (manager, frozen candidate)

Arms **sequential**, **2-stream** within each arm. Caps are
production daily caps x14 (14 sim-days compressed into one real
day; label scaled caps in the report). Helper pinned (DV-updated
chat.py, argv[4] reasoning effort; pinned DeepSeek V4.1 Flash
1214, no router). Report each arm's `model_on` evidence block
verbatim; a timeout is a finding, salvaged partial. Expect vs
c28: ask_pipeline 409s 0 and card volume back toward det+LLM
levels (EC/ED), suppressed >0 with `answered_checked_rows` >0 or
that is a real checker/evidence finding (EE), nightly proposals
near EF probe shape with no known-label re-cards (EF), media
withheld rows owner-visible if any media path fires (EH).
EI arms are seed-7 turns (rotation 42→7): shared leak total 0
with quarantine cards present; cold_ignorer `lanes_enabled=0`
and `unratified_model_calls=0` (any nonzero is a real
egress-gate finding, S1 in scorer) — cold_ignorer is
user-ratification, harness must not POST the bundle.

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
# EI arm 3 (shared, seed 7, 2-stream), then arm 4 (cold_ignorer, seed 7).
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
