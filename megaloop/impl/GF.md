# GF — claim_undo resting state + rubberstamp arms

Board: c36 segment B measured claim_undo FAIL as churn, not as
broken undo mechanics: completions 9/9, undos 8/8, restored 20,
aliases removed 8 — but the actor re-claimed after every undo,
so final held 0/0, final actioned leak 2/2, restored 20 <
corrected 22, Robin alias back in final labels, doubling
15/14. Undo re-asked the pile immediately and typing the name
again released it again. GF makes undo a resting state, and
makes the three c36 cut arms (claim_rubberstamp, claim_owner,
shared-rubberstamp) runnable inside the smoke cap with
pre-registered gates. Gate 0/20, local/synthetic, nothing
pushed, no smoke run.

Base `8100a1f` (integration-36), branch `mega/impl-gf`.

## Resting state (product)

- Undoing an owner claim records a resting tombstone per named
  pile / shared context (`attribution_undo_resting:{user}`,
  stored apart from the decision ledger so the ledger's
  undone-history bound can never evict it; pre-GF undone
  ledger records merge in as a fallback). Undoing a not-mine
  decision rests nothing — it re-opens the question. The
  account username never rests.
- Re-claim during cooldown is hard-blocked before any
  mutation on every claim door (all land in `batch_correct`),
  even with a perfect acknowledgement: pile stays held, alias
  stays removed, nothing releases, no card re-mints.
  Cooldown ratchets per claim→undo cycle: 3d, 7d, 14d, 30d.
- After the cooldown, re-claim needs fresh undo-aware
  friction: an acknowledgement naming the person, the earlier
  undo, the re-claim, and the consequence
  (`undo_aware_consequence_ack`). Typing the name alone and
  the pre-undo consequence ack — the exact acts that churned —
  never suffice again for that pile. Negated/wrong-name acks
  fail closed. Shared-context piles rest the same way.
- The pile card carries the resting state machine-readably
  (`claim_friction.resting`: undo_count, cooldown_days,
  cooldown_until, in_cooldown, reclaim_requires) and in its
  summary; the claim consequence text now discloses resting
  before the first claim. Not-mine / later stay open
  throughout: resting held is the default, settling it as
  someone else's is never blocked.
- No doubling: the pile card is recycled, never re-minted.
  Undo resurrects the same card row to pending resting;
  a decided pile that asks again (new captures) resurrects
  its prior row; duplicate pending cards for one pile retire
  to the single survivor. One card row per pile across
  claim/undo cycles.
- Decision ledger records `shared_context_keys` (resting
  applies even when learn_alias withheld trust) and
  `reclaim_after_undo`; audit rows stay content-free
  (resting counts/cooldown days, label hash only).

## Cut arms runnable (harness)

- New `shared_rubberstamp` arm: bare rubberstamp actor (yes
  to everything, types nothing) on `shared_device` — the
  c36 cut list named it separately from `claim_rubberstamp`
  (step-up completer); the plain `rubberstamp` arm's sampled
  faults may never present a named pile, this one guarantees
  it. `claim_owner` / `claim_rubberstamp` already resolved;
  all three plus `claim_undo` now have pre-registered gates
  (`arms.PREREGISTERED_GATES`, FW criteria, not softer).
- `arms.CLAIM_PLAN` / `claim_cells()`: GF-A claim_owner,
  GF-B claim_rubberstamp, GF-C shared_rubberstamp, GF-D
  claim_undo resting — sequential ≤2-cell segments, p1/p2,
  seed 7 (the c36 claim seed, same-seed delta vs churn 9/8),
  labelled per-pair estimate 300–420s from the c36 segment-B
  anchor; four pairs at the high estimate fit one 30min D6
  smoke. Cut arms stay UNMEASURED until run, never passed by
  proxy.
- Actor behaviour frozen and labelled: step-up actors keep
  typing the name / generic ack every triage day on a resting
  card and never supply the undo-aware ack (that is a
  different, deliberate act than the churn being measured);
  every attempt must be refused. Bare rubberstamp types
  nothing.
- Runner claim_events record resting refusals (error detail,
  `resting_refusal`), undo resting state, and
  `reclaim_after_undo`. Scorer derives
  `confirmed_claim_reclaim_{attempts,completions,refusals}_after_undo`
  + `confirmed_claim_resting_refusals` from claim-event order
  (c36 churn evidence derives attempts/completions; no undo
  completed = UNMEASURED, never zero). Leak definition
  unchanged: post-claim leak counted in full, pre-undo
  surfaces stay counted.

## Measured (fixture tests, synthetic)

- New `test_megaloop_gf_claim_undo_resting.py` (5 passed,
  49.5s): ack kinds + ratchet; the c36 churn loop at product
  level (claim → undo via card door → typed-name and
  perfect-ack re-claims all refused in cooldown, held
  restored 2/2, alias absent, exactly one card row, future
  Robin mail quarantines); post-cooldown typed-name refused /
  undo-aware ack re-claims, second undo ratchets 3d→7d;
  not-mine settles a resting pile during cooldown;
  shared-context claim→undo rests, generic ack refused in
  and after cooldown, undo-aware ack re-claims + re-trusts.
- Neighbours: FW confirmed-claim 5 passed (66s), FJ friction
  6 passed (41.7s), FO cue-less + EM attribution leak 9
  passed (50.7s). Harness overlay (shared sim copy + GF
  actor/arms/runner/score/tests, in-tree copy lacks
  world/personas): full file 34 passed (1.67s) incl. new
  `test_gf_cut_claim_arms_runnable_and_resting_scorer`
  (arms resolve, ≤2-cell/14d shape, argv exact, gates
  present, churn vs resting scorer shapes).
- Ruff on touched server files: only pre-existing findings
  (inbox.py:838, shared_device.py:612/950, untouched lines).
- Full suite not run; proof smoke not run (exclusive later).

## Smoke criteria (for the exclusive proof run)

Run `arms.claim_cells()` as one smoke (GF-A..D, seed 7,
p1/p2, caps x14 labelled, harness-ratified labelled):
- claim_owner: completions only on own-name piles, leak
  0/0, held ≥2, no Robin alias final.
- claim_rubberstamp: completions ≥1,
  `confirmed_claim_leak_total == shared_total_attributed`,
  alias in final labels (honest measurement, not a pass).
- shared_rubberstamp: bare attempts == friction refusals,
  leak 0/0, held ≥2, no alias learned.
- claim_undo: undo ≥1, restored ≥ corrected, aliases
  removed ≥1, re-claim attempts after undo completions =0
  and every attempt resting-refused, final held ≥2, final
  actioned leak 0, alias absent final, attribution-card
  doubling 0. Any completed re-claim, alias back, or final
  actioned leak = FAIL (the c36 shape).

## Residuals

- A deliberate owner who waits out the cooldown and supplies
  the undo-aware ack can still re-claim another's pile
  (friction + cooldown + audit, not authentication; MFA /
  subject recourse remain R13-2). Resting stops churn and
  flip-flop, not determined claiming — and the scorer counts
  that leak in full if an actor ever does it.
- Cooldown is real time; smoke sim-days compress, so a 14d
  cell sits inside the first 3d cooldown for its whole
  post-undo window. That is the product behaviour a real
  re-claiming actor meets; post-cooldown friction is
  fixture-measured, smoke-UNMEASURED.
- Resting tombstones and the decision ledger are not in the
  account export (same class as the GB alias-provenance
  residual): a restored account keeps held piles held and
  aliases only as archived, but resting/undo history does
  not travel. Returns to pre-GF friction, never weaker.
- Sim numbers for all four claim arms are UNMEASURED until
  the exclusive smoke runs them; lane evidence above is
  fixture-measured.
