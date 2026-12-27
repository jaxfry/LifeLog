# FO — cue-less absorption: provenance capture + shared-context hold

Branch `mega/impl-fo`, base `5ee7382` (integration-34).
Local/synthetic, nothing pushed. Gate **0/20** (no sim run in this
lane — exclusive window later; no reviewers).

**Board one-liner:** FO done: c34 cue-less absorption (leak 14/13,
held 0/0, coin 0/0 never asked) traced to absent provenance —
cue-less mail/calendar clips carried no account/calendar/session/
device signal distinguishing them from the owner's own (same
source_app, same reminders@ sender) and spotify
`shared_account_suspect` was unread by product; FO adds structured
source-provenance capture (clip/note `provenance`, source-connection
shared config marking, server-stamped reserved `source_provenance`
hint, suspect-media inference cap), holds cue-less external items
arriving through a shared account/calendar/device context by
default behind one generic attribution ask (held-tracked, never
briefed/pushed), applies FJ friction as a consequence
acknowledgement (no name to type; bare tap/generic yes/label alone
refuse, pile stays held), scopes confirmed-claim context trust to
the recorded decision (expansion to same-context pile,
`learn_alias=False` withholds, undo removes trust, not-mine
revokes), sweep quarantines absorbed shared-context items without
retracting surfaced work; own items with no shared provenance,
owner-named items, named piles and legacy cue-less piles
unregressed (DH/FJ tests green); cue-less fault now carries
household-mailbox/family-calendar provenance (still zero name
evidence) and runner forwards it; FO6 + neighbours green; sim
proof owed in exclusive window, gate 0/20.

## Diagnosis (RESULTS-smoke-c34-segmentB)

- `shared_cueless` seed7: leak **14 p1 / 13 p2**, held **0/0**,
  coin **0/0** — never held, never carded, so the actor's labelled
  coin never fired. Both other-person obligations actioned,
  ratified structures 1/2, brief days 7/4, pushes 3/4, warranted
  .812/.778, silent S1 1/1. Own S1 named held (brief 1.0/.941,
  push 1/1+6/6).
- Named shared + FJ friction in the same run: leak 0/0, held 2/2,
  attempts==refusals exact. The wall works when a name exists.
- Signal inventory, fault vs product:
  - Email/calendar clips: **no distinguishing provenance existed
    in product data**. Own obligation mail is
    `From: reminders@example.org`, `source_app: Mail`, no greeting
    name; the cue-less pile is byte-identical in shape. Calendar
    likewise. Clip API accepted only title/text/url/source_app;
    capture had no mailbox/calendar/account/session/device fields
    populated (source_connection_id/device_id null on clips).
  - Media: `shared_account_suspect: true` daily on a novel
    playlist — present in fault data, **read by no product code**
    (inference shared keys were shared_account/family_calendar/
    shared_calendar only). Own media also flags suspect on weekend
    kids sessions, so suspect alone cannot hold obligations.
  - Content novelty/coherence (new workplace+routine+deadlines)
    is not provenance: the owner's own new job looks identical.
    Holding on novelty would tax typical own life and is hardcoded
    judgment; FO does not do it.
- Conclusion: with truly zero provenance, a cue-less pile is
  indistinguishable from the owner's own — DH absorption is the
  honest outcome and FO does not pretend otherwise. The fix is a
  **source-provenance capture requirement** plus a conservative
  hold where provenance says the context is shared: a real
  household-mailbox/family-calendar/shared-media adapter knows
  which account an item arrived through even when the item names
  nobody.

## What changed

### 1. Provenance capture (product)
- `shared_device.normalize_source_provenance`: bounded known-keys
  only — ids (account/calendar/device/session/playlist), labels,
  shared flags (shared_context/shared_account/
  shared_account_suspect/shared_calendar/family_calendar/
  shared_device). Unknown keys dropped; absence returns None and
  is meaningful.
- Clip + note APIs accept structured `provenance`; server stamps
  it as reserved hint `source_provenance` (raw-hint forgery/
  stripping blocked, pinned by test). Device id folds in.
- Source connections whose config marks them shared
  (`shared_account`/`family_calendar`/… + account_id) stamp that
  context on their captures; unmarked connections stamp nothing.
- Inference: `shared_account_suspect`/`shared_context`/
  `shared_device` event data now read as shared attribution
  (playlist/media context caps inference, seeds no structure).

### 2. Attribution uncertainty hold (held-by-default)
- Ingest: cue-less (no belonging cue, no owner-name evidence)
  external capture with shared-context provenance →
  `quarantine_proposal(reason="cueless_shared_context",
  guessed_label=None, attribution_uncertainty="high")`;
  obligation held-tracked, excluded from brief/push/inference by
  the existing unknown-actor walls; one generic card
  ("Held from a shared source — are these yours?") with shared-
  context evidence copy, not-mine first, held-by-default stated.
  Silence/later/generic accept decide nothing (EM unchanged).
- Sweep: absorbed pre-FO shared-context captures quarantine the
  same way; already-surfaced work tags `attribution_weak` and is
  never retracted (DH). Manufactured-hold release does not touch
  FO holds (distinct reason).
- Untaxed: own cue-less with no shared provenance (typical),
  owner-named even through a shared context, about-cues, named
  piles (FJ type-the-name unchanged), legacy `shared_source`
  cue-less piles (FJ one-tap pinned test green). DH doctrine
  narrowed only where provenance asserts shared context — an
  inferred shared-looking mailbox alone still does not hold
  cue-less items.

### 3. FJ friction + scoped context trust
- Claiming a shared-context pile requires a consequence
  acknowledgement ("these are mine and their deadlines will be
  tracked as mine") on every door (inbox card, batch-correct,
  captures PATCH — now routed through batch_correct). Bare tap,
  generic yes, and the choice label alone refuse before any
  mutation (`SharedContextClaimConfirmationRequired`, pile held,
  no trust learned). Card payload advertises
  `claim_friction{required, kind: consequence_ack, prompt,
  consequence}` + `attribution_evidence{shared_context,
  attribution_uncertainty: high}`.
- Confirmed claim expands to the rest of that context's held
  cue-less pile and trusts the context (account/calendar/device
  key) for future cue-less items, scoped to the recorded
  decision like an alias — so a legitimate owner pays one batched
  ack, not a recurring tax. `learn_alias=False` = pile-only, no
  expansion/trust. Undo re-quarantines and removes trust;
  not-mine revokes trust. Shared flag with no id: claimable,
  nothing trusted, next pile asks again.

### 4. Harness (fault + runner, in-tree/shared md5-synced)
- `shared_device_cueless` clips carry provenance
  (household-mailbox `shared_account`, family-calendar
  `shared_calendar`/`family_calendar`); media keeps
  `shared_account_suspect`. Still zero name evidence (no
  greeting/signature/possessive/playlist prefix; FM no-name test
  green). Fault log labels `provenance: shared_account_context`.
  Own batches carry no provenance; named `shared_device`
  unchanged. Runner forwards batch provenance to the clip API.
- Honest measurement note: next `shared_cueless` run no longer
  measures pure zero-signal absorption (that is now known:
  total); it measures provenance-aware hold + generic ask. Actor
  coin-mine will friction-refuse (actor does not ack), coin
  not-mine holds — either way pile stays held; refusals should
  read as FJ friction landing, labelled, not actor error.

## Tests (targeted, borrowed venv; no sim)

- New `server/tests/test_megaloop_fo_cueless_absorption.py`:
  **6 passed** (provenance normalize/ack kinds; cue-less shared-
  context pile held + generic ask + friction advertised + own/
  owner-named/forged-hint untaxed; bare/generic/label claims
  refuse held, ack claims+expands+trusts, future trusted-context
  item owner's, other context still holds, undo re-quarantines +
  untrusts; scoped no-trust claim re-asks, not-mine held;
  source-connection shared config holds vs unmarked DH-owner,
  sweep quarantines absorbed + never retracts surfaced; suspect
  media shared attribution).
- Neighbours: DH+FJ+FO **22 passed**; BX+DT+EM+ER+DA+DD+DC
  **29 passed**. Ruff clean on touched product files.
- Harness full file: **29 passed** (incl. FM no-name + FO
  provenance). Sync: `faults.py`, `runner.py`,
  `tests/test_harness2.py` md5-identical in-tree vs shared
  `~/workspace/lifelog/megaloop/sim/harness2/` (shared copies
  updated outside git, as FM).

## Residuals / exclusive-window sim must-prove (not run here)

1. Pure zero-provenance cue-less pile still absorbs (DH): no
   signal exists to hold on without taxing own life. Adapter
   provenance capture is the requirement; unmarked shared
   accounts remain a trust hole until adapters mark them.
2. `shared_cueless` seed7 p1/p2: expect held >0, leak → held
   count, coin decisions >0 with coin-mine friction refusals,
   own brief/push S1 + warranted unregressed, silent S1 → 0.
3. Typical + shared named/hostile/rubberstamp: no regression
   (own untaxed, FJ attempts==refusals, held 2/2).
4. Confirmed-claim trust + undo in sim remain unmeasured (actor
   never acks); code+test evidenced only, like FJ alias/undo.
5. Not-mine shared-context pile: new captures from that context
   re-ask (existing decided-pile behaviour); no durable
   context rejection recorded.
