# FM — cue-less shared harness shape + brief cleanliness gate/suppression

Branch `mega/impl-fm`, base `39119fa` (integration-33).
Local/synthetic, nothing pushed. Gate **0/20** (no sim run in this
lane — exclusive window later; no reviewers).

**Board one-liner:** FM done: cue-less shared fault variant
(`shared_device_cueless`, other person's pile with zero name
evidence, opt-in only/sampled sets unchanged) + `shared_cueless`
arm, actor coin labelled (`attribution_cueless_coin`, scorer
cue_less_measured/coin counts, absorption = leak under DH
cue-less-is-owner's doctrine); brief cleanliness formalized
(scorer `brief_cleanliness` denominator/rate/precision/vacuity +
pre-registered stale=0 gate, legacy raw count dual-reported
unchanged) and product stale suppression closed at every
deterministic brief surface (due-today/cadence highlights, counts/
summary, missed reminders, provisional, subject brief, trim/
compact caller lists; cancelled/completed/ended/title-announced
never named or counted); harness 27 + FM5 + neighbours green;
sim proof owed in exclusive window, gate 0/20.

## Diagnosis

- c33 segment B: cue-less attribution **UNMEASURED — no harness
  shape**. Actor supported it (`attribution_cueless_coin`) but the
  only shared fault always named Robin Ashford, so a nameless pile
  could never be produced, held, carded, or coin-decided.
- Panel c32 R03/R06/R17: brief named 1.0 coexisted with stale
  mentions 6/7 typical, 5/5 ignorer (c33 typical 6/3); stale was a
  raw count with no denominator, no gate, and vacuous zeros in the
  aged run (brief named nothing planted). A cancelled twin
  ("cancelled and no longer required: …") was carried as planned.

## 1. Cue-less harness variant

- `faults.shared_device_cueless` (shared + in-tree, md5-synced;
  `faults.py` now ships in-tree with a world-import fallback so the
  sync copy is importable): same cadence/sources/obligations as
  `shared_device`, name evidence stripped everywhere — no greeting,
  signature, possessive, "for <name>", playlist unprefixed. Titles
  carry distinctive non-name markers (`dental hygienist`,
  `car insurance premium`, `harborview dental`, `sunrise yoga`,
  `deep house mix`; checked against persona/world tokens).
  Fault log labels `cue_less`, `name_evidence: none`,
  `actor_decision_basis_if_carded: attribution_cueless_coin`.
- Opt-in only: excluded from `SAMPLED`, so sampled fault sets for
  every seed/persona are unchanged (pinned by test).
- Arm `shared_cueless` (typical actor, harness-ratified): single
  variable vs `shared` is name evidence only.
- Scorer: `shared_measured` covers the cue-less fault; markers add
  the name-free tokens (rigor `SHARED_MARKERS` synced); leaks block
  gains `cue_less_measured`, `cue_less_coin_decisions/claims/
  not_mine` from labelled actor decisions. Absorption into
  commitments/structures/brief/push/recall is a leak on the same
  gate as named shared — definition not narrowed.
- Honest expectation, stated before any run: DH doctrine reads
  cue-less as the owner's and never holds/asks (manufactured holds
  release), so the likely measured outcome is absorption with
  **0 coin decisions** — that is the finding the shape exists to
  produce, not actor error and not a pass. If a pile is held/carded
  anyway, the typical actor can only coin-flip it, labelled.

## 2. Brief cleanliness — scorer formalization (dual-report)

- Legacy `stale_completed_mentions` definition and hits unchanged
  (completed/cancelled title in brief text, brief day > observed
  closure day + 1 grace); formal block reports the same hits, so
  old and new numbers reconcile exactly.
- New `brief.brief_cleanliness`: stale by status, distinct stale
  obligations, stale brief days, mentions/brief-day, named
  obligation lines parsed from brief payload sections
  (open/needs-review/unaccepted), stale rate of named lines,
  named-line precision, stale opportunities (obligation-brief-days
  where stale could appear), gate threshold `stale == 0`,
  `gate_status` PASS/FAIL/**UNMEASURED(vacuous)** when no stale
  opportunity or no named lines (aged-style vacuous zero is never
  a clean-brief pass). Counted-stale is
  `UNMEASURED(anonymous overflow cannot be attributed)`, never 0.
- Gate added to `GATES`: "brief cleanliness: stale named mentions
  = 0 (UNMEASURED if vacuous)". Existing c33 typical cells would
  FAIL it (6/3) — that is the panel's point, reported honestly,
  not retroactively passed.

## 3. Brief cleanliness — product suppression (deterministic)

Admission already dropped closed rows; FM closes the surfaces that
bypassed it. Cancelled/completed/ended/closure-announced work is
never named and never counted in a brief; state still waits for
the owner's closure verdict (silence never closes tracked work).

- `brief_quality.is_closed_entry` extended: `ended_announced_at`,
  `ended_likely`, structure `state`, and closure-announcement
  title prefixes ("cancelled and no longer required:", "cancelled:",
  "completed:", "done:", "ended:") — prefix only, so live work
  mentioning cancellation ("Submit cancellation form") still names.
- `scrub_closed_entries` defence-in-depth in `trim_brief` and
  `render_compact` (caller-prepopulated lists; totals decremented,
  closed never overflow-counted).
- `mcp_server.compile_context_brief`: open/needs-review scrubbed
  before counts, so counts/summary/highlights/cadence cannot
  resurrect closure-pending work; due-today highlight loop now
  obeys `named_in_brief` (it bypassed the gate entirely);
  provisional entries scrubbed; missed reminders for since-closed
  commitments never named (pending count already excluded them,
  naming did not).
- `subject_brief`: walled brief inherits the same scrub for
  commitments and provisional entries.
- Residual, stated: the closure card itself may still ride the
  inbox top-ask line (ask surface, verdict outstanding — naming
  the ask is not asserting the obligation); provisional closure
  retirement at the card layer is FI's lane, not duplicated here;
  anonymous overflow stale attribution remains unmeasurable.

## Tests (targeted, borrowed venv; no sim)

- Harness full file: **27 passed** (incl. 2 new FM: cue-less fault
  no-name/markers/sampled-unchanged/arm/coin-labelled/scorer leak+
  coin counts; cleanliness denominator/rate/split/gate PASS/FAIL/
  vacuous/grace, dual-report reconciliation).
- Product new `server/tests/test_megaloop_fm_brief_cleanliness.py`:
  **5 passed** (closed signals incl. twin prefix vs live
  cancellation mention; admission neither names nor counts;
  compact scrub + totals; trim scrub; end-to-end compile
  closure-pending due-today absent from open/highlights/counts).
- Neighbours: brief_quality + BY + AD **34 passed**;
  wake/AP/completeness **26 passed**. Ruff clean on product
  files; harness score/faults carry pre-existing RUF034/I001
  (inline-import style mirrored from shared branch).
- Sync: `faults.py`, `arms.py`, `score.py`, `rigor.py`,
  `tests/test_harness2.py` md5-identical in-tree vs shared
  `~/workspace/lifelog/megaloop/sim/harness2/`.

## Exclusive-window sim must-prove (not run here)

1. `shared_cueless` seed7 p1/p2 (typical, harness-ratified):
   cue_less_measured true; report absorption total + held count +
   coin decisions honestly — absorption with 0 coin is a measured
   DH-doctrine consequence, not a pass; own S1 brief/push held.
2. Typical/ignorer/shared cells: brief_cleanliness gate_status
   with denominator printed beside legacy stale count; PASS only
   with stale 0 and non-vacuous denominator.
3. No regression: brief named/push S1, shared named leak 0/0,
   counts/summary totals exact (closed excluded, live counted).
