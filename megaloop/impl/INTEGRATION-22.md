# INTEGRATION-22 — DE ignorer S1 push (smoke c21 ignorer fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `2e59cae`
(integration-21, backend 1887/web 115). DE `adab43b` merged
`--no-ff` (merge `ddb1063`; DE was based directly on `2e59cae`, no
textual conflicts, no web/iOS files). Cross-wall fix+pins
`0ea15a5`; code tip `0ea15a5` plus this report commit. Inputs:
impl/DE.md (carried in the lane commit),
sim/RESULTS-smoke-c21-ignorer.md (brief due 1.0/1.0 mostly
count-hedge credit, push S1 0/4 and 0/3 FAIL, silent S1 0,
attribution card pending undecided the whole run, all final
commitments `suggested`; typical push S1 1.0 was
decision-dependent). No sim, no reviewers (per task) — manager
freezes/re-smokes.

## What DE brings

Protection must not require a decision. (1) Non-held suggested
S1: a title+due-matched `s1_metadata` conclusion stamp >= 0.70
proves the reading gate (conclusion = interpretation x factors
<= 1, so interpretation >= conclusion) and earns the AT due-3
named hedged lead under existing caps/quiet/night; a weaker
stamp leaves confidence unknown (digest hedged inside 48h, no
lead) instead of excluding the row on the 0.55 attribution-cap
column; a known weak interpretation (< 0.70) still holds the
row. Consequential reads the stamp only when it matches this
title+due; the matched stamp rides the entry for tier
ordering/displacement; no tier stamp required to lead. (2) Held
S1: `held_due_signal` reports `undecided_count`; held-due still
appends count-only to a pending named digest when one exists
(DD), but with no digest to append to, an undecided pile due
<= 48h earns ONE standalone count-only urgent push in the day's
digest slot — same idempotency key, bounded 1/day, re-sweeps
update it, delivered/dismissed never resurrected or doubled,
same proactive daily/weekly caps, attention-off wall, and
quiet/night clamp exactly. Title/body/payload carry count +
window only (`standalone_held_due: true`, no items); held
titles/labels never appear. Post-reject still-held piles keep
counting for brief/append but never stand alone. (3) Silence
never ratifies: rows stay `suggested` + attribution-pending, no
ask charged by either rung, caps exact (cap 0 / attention off
suppress the standalone too).

## Semantic conflict found and fixed (`0ea15a5`)

One real defect, caught by the silence cross-wall: DE's named
lead only fired when `schedule_provisional_leads` was called
directly. In the real sweep flow, `sweep_inbox_escalations`
ensures a DB `commitment_acceptance` card first, and the card
entry (card confidence None, card stamp confidence None)
replaces DE's direct suggested entry for the same obligation —
so the c21-shape non-held row still never led, exactly the
actor-decision dependence DE was meant to remove. Fix, same DE
quantity on the card path: the acceptance-card preview
(`provisional_entries_for_items`) recomputes the reading from
the linked row (known interpretation governs, weak holds;
matched stamp >= 0.70 or strong column conclusion is a lower
bound on the reading; anything weaker is explicitly unknown —
digest hedged, no lead, never excluded on the attribution-cap
column), consequential reads only a matched stamp (preview
override wins over the card column, so neither an unmatched
stamp nor the sweep's priority flip launders stakes), and the
matched stamp rides the entry for tier ordering. Card mint
(`ensure_suggested_commitment_cards`) now stamps the same
confidence/consequential, so new cards are honest at the ask
surface; the preview rescues already-minted cards. No other
code defect; DE's own tests passed unchanged.

## Cross-walls pinned (all passing, `0ea15a5`)

New `server/tests/test_integration22_megaloop.py` (10 tests):

- **Held no title leak.** Sensitive and weak-interpretation held
  rows never inflate the standalone count (count 1,
  undecided_count 1 exact); payload count-only, no items, no
  held titles; areas-scoped grant (full + wake brief) gets no
  `held_due`, no "held item" text, no held titles. A tier-A
  eligible matched stamp never names a held row — no entry, no
  lead, count-only push (quarantine beats stamp).
- **Caps/quiet/night exact.** Weekly ceiling binds the
  standalone (daily cap 1, five proactive creations in the
  rolling week, today unspent: suppressed `weekly_cap`, no
  push). Custom daytime quiet 09:00–17:00 defers the standalone
  to 17:00 local same day; night sweep 23:00 local with quiet
  22:00–10:00 fires 10:00 next local day (quiet wins over the
  08:00 night floor, never at night). Cap-full standalone
  preempts only a pending non-P1 memory digest
  (`preempted_by_p1`), net pushes firing that day stay at cap.
  Dismissed standalone spends the slot: re-sweep
  `held_due_no_digest`, never resurrected or doubled. A named
  entry appearing after the standalone converts the same slot
  to named+count — one push total, standalone flag gone, held
  title still absent.
- **Stamp precision.** A stamp for another title, or the same
  title at another due date, confers neither confidence nor
  consequential — no lead directly or through the real sweep
  (cards minted unknown/non-consequential; the only
  consequential afterwards is the sweep's payload-stamped
  priority flip, kept out of lead eligibility by the preview
  override).
- **Silence no ratify.** Held standalone + non-held lead in one
  sweep (the lead now fires in-sweep, see conflict above),
  repeated same day and next day: rows stay `suggested`, held
  row still attribution-pending + quarantined, no further ask
  charges after the first sweep's card ensures, pushes bounded
  (2 standalone days + 1 lead), held title in none of them.

## Verification (borrowed `experiment` venv; uv absent in VM)

- Targeted DE+AT+DD+CZ2+CM+BW+DC+DA+DB+BY+CA+AR+AJ+AB+AD+AP +
  escalation_guard/inbox_trust/brief_quality/brief_completeness/
  attention_policy/amendments + integration17/18/19/20/21/22:
  **218 passed**.
- Full backend: **1903 passed, 29 skipped, 18 xfailed,
  2 warnings** — green, exact (1887 + DE 6 + cross-wall 10;
  1950 collected = 1903+29+18). Run in file-list halves
  (967/9/0 + 936/20/18xfail) per integration-21's SIGTERM
  precedent.
- Web: untouched (zero web/iOS files in DE + cross-wall diffs),
  not re-run; last web count stands at 21 files / 115 passed
  (integration-17).
- Ruff on touched Python files: clean.
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results
  stand (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): ignorer push-S1 recovery
  depends on the scorer crediting a count-only held push (it
  cannot title-match a held S1 by design) and/or attribution
  being decided; the named-push path is proven only for
  non-held suggested rows, now including through the real
  sweep. c21-ignorer push S1 0/4 and 0/3 must not be quoted as
  recovered until a re-smoke on the frozen candidate. Watch
  held-push precision under the 1/day bound (the c20 risk,
  now warranted: undecided only, due <= 48h only, only when
  no named digest exists — typical users who decide, or have
  any named digest that day, never see it; cap-full standalone
  may preempt a non-P1 digest, pinned above, panel judges).
- Held S1s still never push by name — that is the quarantine
  wall, not a gap; the standalone count is the maximum
  surfacing without a decision.
- Rows whose only confidence is a sub-0.70 conclusion stamp
  get digest/brief naming but no lead until an interpretation
  score or stronger stamp lands upstream. Acceptance-card
  previews now name such rows hedged-unknown where the legacy
  conclusion floor excluded them — same DE semantics as direct
  entries, watch brief/digest volume in re-smoke.
- Integration-21 residuals stand (ask-load cap+1/sequential
  panel call, structure ratification, Swift/APNs uncompiled,
  CM timer liveness sim-owed, CQ live poller, CX bootstrap
  trust, CP 18 BS xfails, cheap/live model unmeasured). Gate
  still 0/20; no sim or reviewer run here.
