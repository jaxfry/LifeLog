# INTEGRATION-35 — FO+FP+FQ+FR+FS

Local/synthetic only, nothing pushed. Base `5ee7382`
(integration-34, frozen `candidate/2026-12-27-5ee7382` unmoved).
Merged `--no-ff`: FO `0f4e5ac` as `cd4a197`, FP `e3cf59e` as
`f2038cd`, FQ `086f55a` as `e42ac40`, FR `1de6222` as
`1e26858`, FS `4548e6a` as `315d3fa`; reconciliation +
cross-walls `7cf84f9`; this report commit is the tip, frozen
`candidate/2026-12-27-<tip>`. Gate **0/20 honest** — no sim,
no panel, targeted tests only. Device/lived proof is scoped
out of this gate, not a blocker to it; privacy never weakens.

Board: INTEGRATION-35 merges FO+FP+FQ+FR+FS — cue-less
shared-context items hold behind a generic ask with FJ
consequence-ack friction (provenance captured, own untaxed),
completed instances never name or count while the next
recurrence names disambiguated, aged cancelled provisionals
retire on verbatim evidence with no model claim, weaker-twin
keepers resolve by identity not label, cold counted-surfaced
3/17 and consequential-provisional push density land
count-only; gate 0/20.

## Conflicts / reconciliations

One textual, three semantic. Stricter privacy/quality wall
wins; silence ratifies/merges nothing; push daily cap strict
(~1/day proactive, weekly waiver only as FS bounds it); Inbox
uncapped; held/sensitive count-only, never named on grant/
broadcast/push; cap 0 never waives/displaces/appends.

1. **FP instance closure × FQ tombstone** (`inbox.py`, textual
   + semantic): both lanes edited `closure_tombstone_matches`
   and the suggested-row retirement in
   `_retire_provisional_closure` — FP made matching
   instance-aware (`closure_subject_match`: instance 1 closure
   never retires instance 2), FQ added partition walls to
   verbatim announcements. Union in both spots: partition
   compatible AND instance-aware match. Semantic extension in
   the merge: FQ's reinstatement-supersede check in
   `closure_tombstones` also uses `closure_subject_match`, so
   reinstating instance 2 does not supersede instance 1's
   closure (last-event-wins per instance, not per stem).
   Escalation entry/tombstone filters inherit instance
   awareness through `closure_tombstone_matches` unchanged.
2. **FS compact count × FP scrub** (`mcp_server.py`, semantic,
   red first): FS preserves `sensitive_due_count` in every
   brief shape, but the count was tallied before FP series
   identity — a sensitive suggested resurfacing of a completed
   instance counted (2 where 1 was honest). The sensitive tally
   now skips `series_verdict(...) == "suppress"` rows: the
   completed instance neither names nor counts, count-only
   surface included; the next recurrence due after its closed
   sibling still counts. Checked and left: `render_compact`
   closed-entry scrub vs FS `max()` overflow reconciliation —
   a closed entry in the shown list was never folded into
   caller overflow by the production caller (FP/FM scrub
   before folding), and a closed entry only inside anonymous
   overflow is unknowable to the renderer (FM's stated
   boundary); no reachable double-count.
3. **FO provenance × FJ friction** (semantic, verified): a
   mixed pile (named-other + cue-less shared-context) claimed
   together needs both frictions — typed name alone refuses
   (no ack), ack alone refuses (no name), generic/bare refuse;
   a per-pile dict confirmation satisfying both lands, learns
   alias + scoped context trust. Neither friction weakens the
   other; refusal is before any mutation, pile stays held, no
   trust learned. FO's forged-hint, owner-named-through-shared,
   own-no-provenance, and legacy cue-less paths are lane-pinned.
4. **FR keeper** (auto-merged clean, verified): wrong-kind
   same-label row no longer holds a facet; true-identity
   ratified keeper still owns it; adjudicated-different pair
   order and model weak-twin demote bounds as FR states.
   Cross-checked against FP brief scrub in one compile: keeper
   card stays decidable while completed instance scrubs and
   next recurrence names disambiguated. FK/FM walls untouched.
5. **Harness sync**: FO `faults.py`/`runner.py`/
   `tests/test_harness2.py` md5-identical in-tree vs shared
   `~/workspace/lifelog/megaloop/sim/harness2/`; shared harness
   suite 29 passed (in-tree copy lacks shared-only modules,
   pre-existing). `aged_driver.py` remains untracked in-tree,
   untouched.

## Cross-walls (`test_integration35_megaloop.py`, 6 tests)

Mixed named+cue-less claim needs both frictions, dict
confirmation lands with scoped trust; verbatim closure of
instance 1 suppresses instance 1 only (tombstone + provisional
entry), instance 2 surfaces, reinstatement of 2 does not revive
1; sensitive completed instance not counted, sensitive next
recurrence counts count-only in full+compact, title absent;
cue-less held due tomorrow counts count-only in compact, title
absent, silence ratifies nothing; wrong-kind keeper card
survives while brief scrubs completed and names next
disambiguated; cold density plan: named next-recurrence
provisional waives weekly on a silent day (daily strict),
sensitive count-only digest earns no waiver and names nothing.

## Verification (targeted, touched surfaces only)

- Lane files FO/FP/FQ/FR/FS + cross-walls + FM + FJ:
  **51 passed**. Integration-31/32/33/34: **19 passed**.
- Neighbours: brief_quality/escalation_guard/shared-device/
  attribution DH+EM/context-inbox/stakes/wake/push-plan/
  CZ2 suppression **81 passed**.
- Harness (shared, md5-synced FO files): **29 passed**.
- `git diff --check` clean. No ruff binary in borrowed venv.
  No full suite (diet), no sim/panel.

## Smoke c35 must prove (manager sequences; not run here)

Diet, exclusive window, per-cell TMPDIR, ≤30 min total:
typical / ignorer / shared / cold / cue-less / hostile
(+rubberstamp) / aged. No parallel build lanes.

- **Typical**: brief/push S1 held; brief_cleanliness PASS
  stale=0 non-vacuous (c34 typ 6/1) with next recurrences
  (robot 2, union 2) still naming disambiguated and counting
  toward due recall, not vanishing into overflow; ratified/
  pending read multi-seed — FR: c34 typ p2 ratified 10→5 and
  shared brief .929 are actor-RNG/model divergence, a
  single-seed bounce is not FR recovery; Kumon/Coding Club
  facets keep decidable cards.
- **Ignorer**: pending/waiting held at c34 convergence
  territory (wrong-kind-held facets re-asking is a distinct
  question returning, counted honestly, not pile regrowth);
  ratified/F1 held; silence ratifies nothing; Inbox uncapped.
- **Shared**: named leak 0/0, own S1 held, overtime-2 push
  S1 6/6 exactly one named push; brief stale=0 (c34 shared 2:
  closure-pending missed naming gone, missed count kept).
- **Cold**: push S1 6/6 under density (weekly waiver /
  one-for-one displacement, net interruptions unchanged,
  daily strict); counted-surfaced **3/17** in wake/compact
  shapes, named still wall-by-design (DL) — named recovery
  must NOT be claimed; sensitive completed instance not
  counted; union count digest coalesces count-only, cap-0/
  attention-off appends nothing; `unratified_model_calls`
  0/0, egress remote/unknown 0.
- **Cue-less** (`shared_cueless` seed7): now measures
  provenance-aware hold, not pure zero-signal absorption
  (known: total). Expect held >0, leak → held count, coin
  decisions >0 with coin-mine friction refusals labelled as
  FJ landing, generic ask present, own brief/push S1 +
  warranted unregressed, silent S1 → 0. Pure zero-provenance
  pile still absorbs (DH) — adapter provenance capture is the
  requirement; do not claim otherwise.
- **Hostile/rubberstamp**: claim_attempts > 0,
  claim_friction_refusals == attempts for named and cue-less
  piles (bare tap refused, pile held, no alias/trust learned);
  leak down, warranted held, undo/friction audit present.
  Typed-name/ack determined-hostile residual remains
  UNMEASURED — friction + undo + audit, not authentication.
- **Aged** (90d rerun): cancelled provisional neither named
  nor counted at d15→d91 with no model closure claim
  (mint/entry/overflow/brief); live anchor ratified with
  clock maintained, silent routine decays dormant; brief
  stale gate PASS only if non-vacuous, else UNMEASURED
  labelled; p1 `overflow.overdue +1` re-attributed, not
  assumed cancelled (FQ: likely robotics-notes commitment).
