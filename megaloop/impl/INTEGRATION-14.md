# Megaloop INTEGRATION 14 — BW/BX (cycle 14)

Branch `experiment/megaloop-2026-12-26`, base tip `3a17f79`
(integration-13). Local/synthetic only, nothing pushed.

Merged (verified at tasked tips, zero textual conflicts):
BW `4c76efd` (ask-load decay: budgeted/coalesced digest cards,
named-S1-only exemption), BX `1ca7e01` (default-self hole:
cue/shared-source quarantine, brief/push exclusion, held
obligations) — sequential `--no-ff` merges `4842569`, `6506c11`;
cross-wall fixes `7f2e7df`. No new migration; Alembic head stays
**059**.

## Semantic conflicts found and fixed at integration

Both merges were textually clean; every conflict below was
semantic, found by cross-lane audit of the tasked walls (digest
ask + quarantined commitment not in digest/brief/push, S1 exempt
named only, shared sweep):

- **Quarantined card rode the BW digest**: BX blocked minting a
  source-obligation card from an unknown-actor capture, but a card
  minted before quarantine (or via another lane, or a
  commitment_acceptance card for a held commitment) still charged
  into / joined the digest, named in `digest_card.member_titles`,
  expandable, and bulk-acceptable. `charge_review_item_ask` now
  checks quarantine first — payload flags, linked capture
  (unknown/other actor or unknown subject, no open partition), or
  held linked commitment — before the outstanding-charge reuse,
  the S1 exemption, and non-ask hint kinds alike. The card stays
  pending/invisible (`ask_deferred: attribution_quarantined`);
  owner correction restores it on its original charge, no
  double-charge. Quarantined open loops likewise never join/open
  a digest (`charge_commitment_digest_ask`) and are not briefed
  or counted in `brief_open_loops`.
- **Whole-life brief named quarantined provisional items**: BX
  annotated provisional entries `subject_open`/
  `attribution_quarantined` and subject-brief/push filtered them,
  but the MCP whole-life brief's `unaccepted_due` filtered only
  suppression. It now filters both flags. Escalation annotation
  also held only one linkage: a clean commitment record masked a
  quarantined capture (elif); either linkage quarantining now
  holds the entry, and unknown-subject captures quarantine too.
- **Unflagged linked commitment briefed/pushed**: a commitment
  minted after its capture was quarantined may carry no held
  flags; brief (MCP + subject) and `ensure_due_reminder` checked
  flags only. New `commitment_link_quarantined` (flags OR
  quarantined linked capture via `source_capture_id`/
  `capture_ids`/shared-device mapping) gates all three, with
  `populate_existing` fresh reads so a session holding a stale
  pre-correction capture copy cannot keep the wall up (or down).
- **S1 exemption was not named-only**: `is_named_s1_escalation`
  accepted missing confidence (unrefuted, not ≥0.70), a generic
  placeholder title ("Deadline"), and quarantine-flagged payloads.
  All three now fail S1 and ride the digest / attribution queue;
  named tier-A + consequential-as-proposed + confidence ≥0.70 +
  real title + due ≤72h remains the sole exemption.
- **Shared sweep did not retract what already surfaced**: sweep
  quarantined the capture and held a *new* obligation, but a
  pre-existing planned commitment (including the shared-device
  row itself, returned unchanged), its already-scheduled push
  notification, and its digest-charged review card kept naming
  the obligation. Sweep — and the AZ propose endpoint and the
  attribution PATCH, the other quarantine transitions — now sync
  linked surfaces (`sync_capture_surfaces`): linked commitments
  held (`suggested` + flags, pending notifications cancelled),
  pending cards out of the digest; sweep reports
  `commitments_held`/`review_items_held`. An explicit owner
  confirmation of the commitment outranks an inferred sweep; an
  explicit batch correction outranks both. `batch_correct` now
  follows every linked commitment/card (not just the shared-device
  row): correction to owner restores planned + card (unless
  another linked capture is still quarantined), correction to
  other holds and cancels pushes.

Preserved throughout: ask load = cards seen (≤4/30d steady +
named S1), AT ladder naming for clean deferred items, held
obligations tracked never lost, silence ≠ consent, explicit
corrections stick, subject-other alone is not quarantine.

## Cross-lane wall tests

`server/tests/test_integration14_megaloop.py` (5 tests):
tier-A S1-shaped quarantined card charges nothing, absent from
inbox digest/member titles, brief, escalation push set, and bulk
accept; pre-charged digest member hidden when quarantine lands
and restored on owner correction with exactly one ledger row;
S1 named-only matrix (missing/low confidence, generic title,
quarantine flags fail; named tier-A passes); shared sweep
retracts planned commitment + scheduled push + digest card,
owner's mail untouched, correction restores; quarantined open
loop charges no digest and briefs/counts nothing.

## Verification

Interpreter/`node_modules` borrowed as in prior integrations
(`loop-wt-c/server/.venv`, `mega-impl-ax/web/node_modules`
symlink removed after); no `uv` in VM.

- **Targeted**: integration-14 + BW + BX **16 passed**;
  neighbours inbox-trust/ledger-O/open-loops/anylife/AZ/
  escalation/subject-walls/captures/context-inbox **94 passed**;
  c1/c2 adversarial + integration-12/13 + AB/AT/AR/BR/BS +
  brief quality/completeness/wake/workload **133 passed,
  28 xfailed** (BS strict-xfail packs as designed).
  Total targeted **243 passed, 28 xfailed**.
- **Web full suite**: **11 files, 67 tests, all passed**.
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true (grants not restored = 1).
- **Proving fresh-copy at new tip**: `git archive HEAD` →
  `/tmp/i14-fresh` (no `.pilot`, no docker, interpreter via
  `LIFELOG_PYTHON`), `python3 scripts/proving.py check --mode
  local` → **PASS 18/18**. Local-mode limits unchanged (BV §1):
  `create_all` schema not Alembic, no Redis/worker/web/iOS,
  degraded ready, no photo reading / live model.
- **Ruff** on touched files: clean.

Full backend suite not re-run this cycle (integration-12:
1598 green-equivalent at base; targeted lanes above cover every
file BW/BX and the cross-wall fixes touched plus neighbours).

## Caveats / remainders

- BW remainders stand: no sim re-run (≤4/30d synthetic-proven,
  harness2 must confirm; sim actor must learn the digest card);
  tier-A stamping upstream incomplete, so most production S1
  cards ride the digest until `payload.stakes.tier` is stamped
  at card creation; ignorer steady state defers after 2 open
  digests.
- BX remainders stand: owner labels = username only (real-name
  greeting quarantines until a display-name source exists);
  cue-less housemate items before the source is known shared
  enter at clip/source 0.65 until the sweep (no scheduler wiring
  for the sweep); pre-BX absorbed claims not re-tagged; event
  ingestion still defaults actor unknown.
- Quarantined cards still count in the brief's neutral
  `pending_inbox_count` (a number, never a title); the
  attribution queue is where they are named as proposals.
- Nothing pushed.
