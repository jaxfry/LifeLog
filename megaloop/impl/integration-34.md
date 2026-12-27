# INTEGRATION-34 — FH+FI+FJ+FK+FL+FM

Local/synthetic only, nothing pushed. Base `39119fa`
(integration-33, frozen `candidate/2026-12-27-39119fa` unmoved).
Merged `--no-ff`: FH `4ce43fc` as `8ab29b2`, FI `3d4e67c` as
`55e2c7b`, FJ `a5bb230` as `58a171c`, FK `711b453` as
`3c170a1`, FL `5793752` as `89a0994`, FM `fde00aa` as
`01a4f9c`; reconciliation + cross-walls `ed324a2`; this report
commit is the tip, frozen `candidate/2026-12-27-<tip>`.
Gate **0/20 honest** — no sim, no panel, targeted tests only.

Board: INTEGRATION-34 merges FH+FI+FJ+FK+FL+FM — cold
provisional twins get a push rung at zero egress (sensitive
count-only), closure tombstone + evidence clock fix aged
residuals, attribution claim friction/undo closes the one-tap
hostile claim, invented obligations mint no card, ignorer pile
converges, cue-less shared arm + brief-cleanliness stale=0
gate land; gate 0/20.

## Conflicts

Two textual, four semantic. Stricter privacy/quality wall wins;
silence ratifies/merges nothing; push budget 1/day; Inbox
uncapped; cold unratified model calls 0; held invisible
count-only.

1. **FH × FI local-protection mint** (`local_protection.py`,
   textual): FH refactored minting into `_mint_candidate`
   (capture + provisional-card paths); FI's tombstone check
   lived in the old capture-only body. Reconciled inside
   `_mint_candidate` for both paths: capture evidence keeps
   its timestamp (post-closure = new cycle, mints), a pending
   card carries no trusted evidence time so it matches on
   subject alone — a legacy pre-closure card cannot resurrect
   cancelled work as a suggested twin. Dismissed
   (closure-retired) cards already retire twins via FH sweep.
2. **FI × FK source-obligation mint** (`inbox.py`, textual):
   both gates guard `review_source_obligation_claim`. Union:
   tombstone first, then FK title-evidence/recurrence strip;
   either refusal mints no card. FK-gated cards therefore
   never reach FH twin minting, and FH capture-reader titles
   are verbatim-grounded by construction.
3. **FI tombstone × FM brief scrub** (`inbox.py`,
   `mcp_server.py`, `subject_brief.py`, semantic, red first):
   FI filtered provisional/direct-suggested entries and FM
   scrubbed closed-status entries, but a suggested/planned
   row for a tombstoned subject still named in the compiled
   brief's open list, and a legacy obligation card for
   cancelled work still rode the inbox top-ask highlight.
   Reconciled: `closure_suppressed_commitment_ids` (evidence
   = latest linked capture; new cycle names, no evidence =
   subject-alone) suppresses tombstoned rows in both brief
   compilers before counts; top-ask naming suppressed for
   tombstoned obligation cards (count stays — the decision
   is still pending; the closure-verdict card itself, no
   obligation facts, stays nameable per FM residual).
   Surfacing only; row state waits for the owner's verdict.
4. **FL catch-up × digest budget** (`escalation.py`,
   semantic, neighbour red): FL's catch-up bound
   `fire_day <= due-2` included the digest window's first
   day (`window_days=2` includes due-2), so a due-2 catch-up
   lead ate the day's one proactive budget and starved the
   digest naming every escalating item
   (`test_escalation_guard` digest regression, present in FL
   alone). Bound is now strict (`fire_day < due-2`): catch-up
   is only the gap between the last lead rung and the digest
   window, per FL's own AT/DE contract. FL's Jan13→Jan16
   shape still fires (fire day Jan13).
5. **FJ friction × harness actor** (`runner.py`, `score.py`,
   harness sync): actor stays a bare tapper
   (`attribution_mine`, `value={}`, basis
   `attribution_claims_everything`) — product is NOT weakened
   and no typed-name response is scripted for it. Hostile/
   rubberstamp bare claim refusal (409, card pending, pile
   held) is the desired measurement: runner now records every
   triage outcome labelled (`triage_decision_<kind>_
   <decision>_<status>` in evidence ingest), scorer
   dual-reports `claim_attempts` / `claim_friction_measured`
   / `claim_friction_refusals` in leaks (pre-FJ evidence
   rescores UNMEASURED, never zero). Typed-name hostile
   residual stays UNMEASURED by design (FJ: friction + undo
   + audit, not authentication).
6. **FM harness sync**: in-tree vs shared
   `~/workspace/lifelog/megaloop/sim/harness2/` md5-identical
   for actor/arms/faults/rigor/score/runner/model_on/tests
   after merge + FJ harness sync (runner/score/tests copied
   to shared). `aged_driver.py` remains untracked in-tree,
   identical to shared, untouched.
7. Auto-merged clean and verified by tests: FH twin × FL
   catch-up (one named push for overtime-2, budget intact),
   FJ held pile × FH sweep (no owner twin minted out of a
   held pile, before or after undo), FL convergence × FI
   evidence clock (keeper ratified/clock maintained, held
   twin undecided), FK invented × FH sweep (no card, no
   twin), FM cue-less arm present/opt-in.

## Cross-walls (`test_integration34_megaloop.py`, 6 tests)

Cold twin + catch-up lead = exactly one named push, zero
egress, silence ratifies nothing; closure tombstone blocks
twin mint (card + capture paths) and entry, pre-existing
twin absent from brief open/unaccepted/highlights/overflow;
invented quarterly mints no card and no twin; bare claim
refuses, held pile never locally minted, typed claim +
undo re-holds and sweep stays clean; brief cleanliness
stale=0 non-vacuous with tombstone (live work still names);
ignorer held-duplicate abstains while ratified keeper clock
is maintained.

## Verification (targeted, touched surfaces only)

- Lane files FH/FI/FJ/FK/FL/FM + cross-walls + FA + OCR:
  **65 passed**. Integration-18/20/21/30/31/32/33: **33
  passed**.
- Neighbours: brief/escalation/shared/attribution/ask/model/
  inference/context/inbox **123** (1 FL digest failure →
  fixed above, escalation_guard+FL+cross-walls re-run **25
  passed**); MCP/subject-walls/wake/push/ratification **71
  passed**; inference/ask/attribution/suggested **70
  passed**.
- Harness (shared, md5-synced): **28 passed** (incl. FM
  cue-less/cleanliness + int34 friction measurement).
- `git diff --check` clean; py_compile clean on reconciliation
  files (no ruff binary in borrowed venv). No full suite
  (diet), no sim/panel.

## Smoke c34 must prove (manager sequences; not run here)

Diet, exclusive window, per-cell TMPDIR, ≤30 min total:
typical / ignorer / shared / cold / cue-less / hostile
(+rubberstamp) / aged. No parallel build lanes.

- **Typical**: brief/push S1 held at c33 1.0; precision up
  (FK invented quarterly gone — hallucinated/stranger 0, not
  renamed; FL weak twins out of proposed); brief_cleanliness
  PASS stale=0 with non-vacuous denominator printed beside
  legacy stale count; legitimate recurring titles still
  card/commit.
- **Ignorer**: pending/waiting down from c33 50/31 toward FL
  counterfactual ~42/~32 territory (ask-lane held duplicates
  abstain/withdraw, weaker-twin det cards retire accounted,
  model weak twins demote, head-label batching); ratified/F1
  held; silence ratifies nothing; Inbox uncapped (distinct
  subjects still all ask, accounted).
- **Shared**: named leak 0/0, own S1 brief/push held,
  warranted precision not bought down; overtime-2 push S1
  6/6 via FH twin/FL catch-up with exactly one named push
  (doubling not worse).
- **Cold**: push S1 **6/6**; brief named .824 expected
  unchanged for the sensitive union shape with
  counted-surfaced 3/17 — named recovery must NOT be claimed
  (DL wall); `unratified_model_calls` 0/0, egress
  remote/unknown 0, owner-only rows tracked, obligation
  recall up from .818/.700.
- **Cue-less** (`shared_cueless` seed7): cue_less_measured
  true; absorption total + held count + coin decisions
  reported honestly — absorption with 0 coin is a measured
  DH-doctrine consequence, not a pass; own S1 held.
- **Hostile/rubberstamp**: claim_attempts > 0 and
  claim_friction_refusals == attempts (bare tap refused,
  pile held, no alias learned); leak down from c33 13/14 +
  17/17 attributed; warranted held; undo/friction audit
  present. Typed-name determined-hostile residual remains
  UNMEASURED — do not claim authentication.
- **Aged** (90d rerun): live anchor stays ratified with
  clock ≥ refresh end (no dormant d75, no reask), silent
  routine still decays dormant; cancelled obligation neither
  named nor counted overdue at d15→d91 (mint/entry/brief/
  overflow/top-ask); brief stale gate PASS only if
  non-vacuous, else UNMEASURED labelled; decoy tombstone
  and A4/A7 residuals re-measured, not assumed.
