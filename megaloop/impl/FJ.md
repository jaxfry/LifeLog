# FJ — attribution claim friction/undo

Board: FJ closes the c33 hostile/rubberstamp one-tap claim (leak 13/14 + 17/17, R13-1) — claiming a pile naming someone other than the account name/confirmed alias now requires type-the-name or a consequence acknowledgement on every door (inbox card, batch-correct, ratification, captures PATCH; generic yes never satisfies, refusal leaves pile held, no alias learned), alias learning is scoped to the recorded decision and withholdable (`learn_alias=False` = pile-only, no same-name expansion), every decision is audit-ledgered (content-free) with an undo snapshot, and undo (`attribution_undo` on the card / `POST /anylife/attribution/undo`) re-quarantines captures incl. expansion, re-holds obligations, removes the learned alias, and re-asks the pile; named-self/confirmed-alias/cue-less piles keep the one-tap path (typical evidence actor unregressed); gate 0/20, local/synthetic, nothing pushed.

Base `39119fa` (integration-33), branch `mega/impl-fj`.
Targeted tests: new `test_megaloop_fj_claim_friction.py` (6: blocked
one-tap/generic-yes, typed claim + expansion + scoped alias + audit,
undo drill, named-self/cue-less one-tap, scoped no-alias claim, API
doors 422/undo/PATCH) plus EM/ER/DA/DD/DB/DT/EV attribution lanes
37 passed together; BX/CB/integration-14 17 passed;
integration-18/20/21/30/32 + ratification/anylife batches passed
after updating deliberate-owner claims in prior lane tests to type
the name (Maya Chen/Jaxon/Robin Ashford piles). Full suite not run.
Residuals: hostile actor who reads the card and types the name can
still claim (friction + undo + audit, not authentication — step-up/
MFA and subject-side recourse remain R13-2); pushes/briefs already
emitted before undo are not retracted; decision snapshots bounded
to last 50 per user (audit ledger permanent); sim hostile/
rubberstamp rerun not run, so leak-rate change is code+test
evidenced, UNMEASURED in sim.
