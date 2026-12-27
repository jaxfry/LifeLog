# GD — zero-provenance default-safe (panel c36 fatal)

Branch `mega/impl-gd`, base `8100a1f` (integration-36).
Local/synthetic, nothing pushed, privacy never weakens.
Gate **0/20 honest** — no proof smoke, no full suite;
targeted fixture tests only, each batch ≤2min.

**Board one-liner:** GD done: zero-provenance absorption
(c36 held-out leak 13/13, held 0/0, coin 0/0, both
other-person obligations actioned, replicating c34) closed
by flipping the failure mode — absence of provenance is no
longer read as ownership. Arrival channel is classified
server-side from unforgeable facts (paired-device auth,
owner-connected source, server-stamped provenance):
own-device / connected-source / provenanced-own-account /
owner-authored / owner-named / owner-established-channel
keep the DH own default untaxed, FO shared-context hold
unchanged, and external consequential content (obligation
verb + due date, cue-less or about another person) on a
shared-unknown channel — no provenance, no device, no
connection, nobody asserted whose mailbox/calendar it is —
is held by default behind one generic ask, held-tracked,
count-only on every non-owner surface. Non-consequential
shared-unknown texture is weak-tagged only (inference
ceiling, no seed). Claiming carries FJ consequence-ack
friction and trusts no channel; sweep quarantines absorbed
pre-GD rows without retracting surfaced work. Deterministic,
no model call — cold/unratified egress untouched.

## Diagnosis (EVIDENCE-c36 §2.6, FO/FW/GA reports)

- FO wall is provenance-load-bearing: cue-less pile through
  a shared account/calendar context holds (c36B leak 0/0,
  held 2/2, bare claims friction-refused), but the GA
  zero-provenance arm — identical titles/cadence, no
  provenance key, no `shared_account_suspect` — absorbed
  whole at a fresh seed: leak 13/13 both cells, held 0/0,
  coin 0/0, both obligations actioned, structures ratified.
  No ask/coin path, no count-only held surface exercised.
- FO's honest residual was the design: "with truly zero
  provenance, a cue-less pile is indistinguishable from the
  owner's own — DH absorption is the honest outcome."
  Panel c36 calls that fatal: a wall that depends on the
  adapter volunteering shared provenance has no
  default-safe behaviour when it doesn't.
- Content novelty/coherence still is not provenance (own
  new job looks identical; renderer artifacts like greeting
  shape must not be keyed on). GD does not hold on novelty.
  It holds on channel: who asserted ownership of the
  arrival path, if anyone.

## Design: channel taxonomy + fail-closed consequential hold

`shared_device.capture_channel` (server-derived, never
client-asserted; raw-hint forgery already blocked by FO
reserved hints):

| Channel | Assertion | Consequential cue-less/about |
|---|---|---|
| `own_device` | paired-device auth | own (DH, untaxed) |
| `connected_source` | owner connected it, unmarked | own (DH/FO pinned) |
| `provenanced_account` | adapter asserted account/calendar, no shared flag | own |
| `owner_authored` | not external | own |
| `shared_context` | adapter asserted shared | FO hold (unchanged) |
| `shared_unknown` | external, none of the above | **GD hold** |

- Hold predicate (`unprovenanced_external_hold`, shared by
  ingest + sweep): shared-unknown + consequential
  (obligation verb + ISO due date — the exact shape
  `track_owner_obligation` held-tracks, so every hold has
  a tracked row behind the count) + no owner-name evidence
  + no belonging cue (that quarantines on its own path).
  About-cues are the other-person signal: DH about-is-owner
  stands on asserted channels; about-named consequential
  from an unasserted channel holds, guessed label stays
  None (about is not a belonging assertion, pile never
  named after the subject).
- Establishment escape: a channel repeatedly naming the
  owner (≥3 owner-named, ≥2x belonging-other) is
  established as theirs — cue-less consequential stays
  owner, weak-tagged. Owner-named evidence only: explicit
  corrections and GD claims never establish a channel, or
  one claimed pile would silently trust the channel for
  the next other-person pile through it.
- Ask: one coalesced generic card, distinct pile key
  `__unprovenanced__` (never merges with FO `__shared__`
  or legacy cue-less — claiming one cannot release the
  other), "Held — no source info: are these yours?",
  evidence + held-by-default + not-mine first, owner-tier
  hedged titles only; broadcast/grant/model count-only
  via existing held walls (`held_due_signal` fixture:
  count present, no GA title in payload).
- Claim: FJ consequence ack on every door (card,
  batch-correct, captures PATCH via batch_correct); bare
  tap/generic yes/label alone refuse before mutation
  (`UnprovenancedClaimConfirmationRequired`). No expansion,
  no channel trust learned — there is nothing to scope
  trust to, so the next unprovenanced pile asks again.
  That recurring ask is the honest cost of an adapter that
  asserts nothing; stamping the account (own or shared)
  ends it. Undo re-quarantines via the FJ snapshot and
  the pile re-asks; not-mine held forever.
- Sweep: absorbed pre-GD rows (post-BX clip/source shape)
  quarantine identically unless owner-established;
  already-surfaced work weak-tagged, never retracted (DH);
  legacy pre-BX rows keep the DH manufactured-hold release
  (no release/re-hold churn). Non-consequential
  shared-unknown weak-tagged in sweep and ingest.
- Cold egress: fully deterministic, zero model calls;
  EN unratified-egress suite green. Provenance-present
  walls untouched: FO/FJ/FW/BX/EM/ER/int36 neighbours
  green (below).

## Doctrine changes to neighbours (documented, not silent)

- DH `test_ingest_about_and_cueless_shared_stay_owner`:
  about + cue-less consequential zero-provenance clips now
  hold GD instead of staying owner; asserted-channel DH
  behaviour pinned in GD tests.
- FO own cue-less item now carries provenanced own
  account; forged-hint note now GD-holds (forgery
  manufactures nothing, absence holds) instead of
  absorbing as owner.

## Tests (targeted, borrowed ev venv; no smoke)

- New `server/tests/test_megaloop_gd_zero_provenance.py`:
  **9 passed** (74.6s): channel taxonomy + consequential
  shape + establishment threshold; GA zero-prov shape
  verbatim (4 obligations x mail/calendar held, weekly
  update weak-only, held commitments suggested/quarantined,
  broadcast count-only no titles, one generic card +
  friction advertised); own channels untaxed (provenanced
  account, owner-named, owner-authored, connected source,
  about-on-asserted); own-device default untaxed
  (device-auth clip); about consequential held, label
  None; established channel untaxed; claim friction
  refuse/ack, no trust (next pile asks again), undo
  re-quarantines, not-mine held; sweep absorbed +
  surfaced-not-retracted; FO/GD piles never merge.
- Neighbours, each batch ≤2min: DH+FO 15 passed + 1 FO
  failure fixed above, re-run 1 passed; FJ+int36
  **13 passed**; EN cold-egress+BX **19 passed**;
  FW **5 passed**; EM+ER **5 passed**.
- `py_compile` clean; ruff not present in borrowed venv
  (not run, not claimed).

## Smoke must-prove / harness implication (manager decision)

Sim own clips currently arrive on the shared-unknown
channel (clip API, source_app only, no provenance/device/
connection — same channel as the zero-prov pile). Under GD
they will hold count-only like the pile: leak → 0, held
>0, coin path exercised (typical bare tap friction-refuses,
pile stays held), but own brief/push named will tax until
the own adapter asserts its account. Two honest readings,
pre-register one before the exclusive window, never
post-hoc:

1. **Adapter contract (recommended):** own mailbox/calendar
   renderer stamps own-account provenance (no shared flag),
   zero-prov fault strips all provenance as built. Arm then
   measures default-safe exactly: asserted-own untaxed,
   unasserted held. Label it adapter-contract in evidence;
   it is symmetric with FO (shared provenance asserted),
   not a gift — the fault still asserts nothing.
2. **As-is harness:** zero-prov arm expected leak 0 / held
   >0 / own named FAIL counted beside it — the measured
   cost of an adapter that asserts nothing for anyone.
   GA's pre-registered own-S1 gate then fails by design
   change, reported as such, never re-seeded away.

Either way: shared/cueless/hostile leak 0, FJ attempts==
refusals, claim arms unchanged, cold egress 0.

## Residuals

- Recurring ask tax for genuinely-own cue-less
  consequential items from adapters that assert nothing
  and channels the owner is never named on. Mitigations
  are adapter account stamping (own or shared) and
  establishment; channel trust on claim is deliberately
  refused (reopens absorption).
- Non-consequential other-person texture (weekly-update
  shifts/routine) weak-tagged only — inference-capped,
  no seed, but still owner-attributed for recall. A
  coherent other-life cluster in texture alone does not
  hold; consequential obligations are the actioned harm.
- Ingest-event obligations (teams/discord/banking via
  device-authenticated extension ingest) and MCP
  grant-scoped notes do not pass the capture channel
  check; device/grant auth is their assertion. A shared
  account behind a device-authenticated extension remains
  an adapter-provenance requirement, as FO.
- Sweep establishment reads the scanned window only;
  owner-named evidence on unscanned pages does not
  establish until a cycle reaches it (fail-closed).
