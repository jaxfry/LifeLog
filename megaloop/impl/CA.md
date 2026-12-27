# CA — push/ask accounting closure: S1 stamping + whole-cap plan_pushes

Local/synthetic, nothing pushed. Resumed from a restart-drained
partial diff (inspected, kept, completed). Inputs: BW residual
(tier-A stamping upstream incomplete — the named-S1 exemption was a
tested gate real cards could not pass), BQ residual (`plan_pushes`
bounded one plan, not the whole schedule), AT residual (first-come
allocation could starve a later S1).

## S1 metadata stamping (fail-closed)

- `build_s1_metadata` / `stamp_commitment_s1_metadata` /
  `stamp_review_item_s1_metadata` (`amendments.py`): tier,
  consequential-as-proposed, confidence, obligation title (card
  framing prefixes stripped), due date/at, stakes hash, source, and
  `eligible_named_s1` stamped at commitment creation (API create,
  confirmed source/reading/school lanes, `ensure_due_reminder`
  refresh), review-card charge (however the card was minted), and
  nightly classification. Card stamp sources in authority order:
  linked commitment (title/due/confidence/hash-valid BQ tier),
  claim/accept-preview, card columns/payload; confidence is the
  minimum of proven values, so disagreement fails closed.
- Tier counts only from a hash-valid BQ cache for the exact
  title+due. Bare `{"tier": "A"}`, stale hash after rename/re-date,
  missing/low confidence, generic title, cancellation, quarantine,
  or escalation-flipped consequential stamps unproven, drops the
  payload tier, and rides the BW digest (AT ladder still names it).
  Client-supplied `stakes`/`s1_metadata` on commitment create is
  dropped, not stamped. `is_named_s1_escalation` now requires the
  stamp and re-checks title/due/hash/confidence consistency, so an
  upsert-merged payload from another obligation cannot exempt.
- Nightly stakes now also classifies suggested commitments and
  S1-shaped pending cards (consequential, confidence ≥0.70, real
  title, dated, not quarantined/cancelled) in the same gated batch,
  due-soonest first, deduped commitment-vs-card, verdicts stamped
  back to card and commitment; second night is 0 model calls.
  Classification ratifies nothing — silence ≠ consent throughout.

## Whole-cap push allocation

- `plan_pushes` allocates lead+main (ratified), one hedged
  provisional lead, and one digest push for many members against a
  single daily + rolling-7-day cap, together with
  `existing_pushes`/`already_allocated` already on the schedule.
  Allocation is atomic per candidate (lead+main jointly checked, no
  double-spend), in stakes order (explicit, tier, due, shape,
  consequential, confidence), and idempotent on re-plan (partial
  schedules plan only the missing fire). Deferred candidates are
  returned counted with a reason, never silently dropped.
- Quiet hours shift the fire and its allocation day before caps are
  checked; provisional/digest keep AT's hard 21:00–08:00 guard and
  never fire after the due day — if quiet + guard leave no lawful
  slot the candidate defers `quiet_hours`. Cap 0 is attention off
  (tier A included); only a ratified explicit owner reminder
  bypasses the cap, and it still counts.
- Anti-starvation: a proven tier-A S1 (provisional/digest:
  consequential + confidence ≥0.70; ratified: proven confidence)
  blocked only by pending lower-priority pushes displaces the
  minimum such pushes (returned in `displaced`, rolled back if it
  still cannot fit) instead of busting the cap or going silent.
  Delivered/explicit pushes are never displaced; a bare tier-A
  assertion never displaces. `apply_push_displacements` re-checks
  owner/status/explicit before cancelling.
- `existing_push_allocations` counts every pending/delivered push
  kind (commitment lead/main, reminder, schoolwork, provisional
  lead, escalation/memory digest, proactive) on its owner-local
  firing day, tier/consequential/explicit from the notification
  `push_metadata` stamp (now written by lead/main, provisional lead,
  and digest creation) with hash-valid commitment fallback.
  `plan_owner_pushes` gathers ratified + provisional + digest
  candidates under the owner's caps/quiet hours; a digest already
  pushed today is `already_planned`, not double-counted, and the
  digest inherits tier/consequential/confidence from its single
  best-tier member (no Frankenstein mix).
- Escalation ladder now spends the same budget: provisional-lead
  allocation and digest sweep count ratified lead/main and every
  other push kind; digest sweep checks every rolling window
  containing today, including future scheduled pushes. A proven
  tier-A provisional lead may displace a pending lower-tier lead
  (restored cleanly, payload included, if no slot frees); a lead
  cancelled only by displacement may re-take a later-freed slot,
  while dismissed/delivered leads never resurrect.

## Tests

New `server/tests/test_megaloop_ca_push_ask_accounting.py` (16):
linked-commitment tier stamps a confidence-less acceptance card and
exempts the real S1 under an exhausted digest budget (still
suggested/pending); bare/stale tier fails closed to digest;
client-forged stakes dropped at create; nightly classifies pending
card + suggested, weak card never egresses, second night 0 calls;
atomic weekly lead+main; whole-schedule existing kinds + re-plan
idempotence + partial schedule; digest counts once + quiet-hours
day shift + evening pull-back; tier-A displacement vs
delivered/explicit and cap 0; stakes order prevents starvation;
DB allocation counts every kind on the local day; plan_owner
one-budget displacement apply; provisional lead blocked by ratified
mains; stamp fills due/title/confidence; provisional quiet never
after due/at night; unproven tier A never displaces and explicit
provisional stays capped; digest-today already-planned not double.

Updated to CA semantics: `test_integration14_megaloop` (stamped S1,
bare tier unproven), `test_megaloop_bw_ask_decay` (hash-valid tier
fixtures). Run (experiment venv): CA+BW+AT+BQ+integration14 = 44 passed.
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- `plan_owner_pushes` is the whole-schedule planning contract; no
  scheduler caller yet applies its plans/displacements on a timer
  (same wiring gap BQ left for nightly stakes). Delivery paths
  (ensure_due_reminder, escalation ladder/digest) do count the one
  budget today, so double-spend is closed where pushes are minted;
  automatic tier-A displacement of ratified pushes awaits the
  scheduler applying `apply_push_displacements`.
- Ratified tier-A displacement requires proven confidence ≥0.70;
  a user-entered planned commitment with no confidence stamp
  defers counted rather than cancelling another push.
- No sim re-run: S1 exemption liveness and push-cap behaviour are
  proven in synthetic tests, not measured in the harness. Next sim
  cycle should watch named-S1 exempt card rate, digest load, and
  ignorer S1-silent under the one budget.
- Stamping on every card charge does a linked-row/preview lookup;
  no perf measurement taken.
