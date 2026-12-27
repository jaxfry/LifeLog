# EU — scorer leak-definition audit: NO NARROWING (proof fails), dual-report only

Base `dd79131`, worktree `mega-impl-eu`. Local only, synthetic only,
nothing pushed. Gate **0/20**. No sim rerun; c31 evidence rescored.

## Verdict (loud)

**The leak definition stays exactly as-is.** The anti-gaming proof —
held rows never user-visible on any surface — **fails**. Suggested/
quarantined Robin commitments are visible today on owner surfaces the
scorer doesn't even count separately, so row-existence counting is a
proxy for a real leak surface, not punishment of quarantine working.
Only change shipped: a dual-report diagnostic split
(`quarantine_held_count`, `shared_commitments_quarantine_held/actioned`,
`shared_total_excluding_held_rows_diagnostic`) beside the unchanged
`shared_total_attributed`, gate, and S1. The diagnostic must never be
quoted as "the leak".

## c31 components (shared seed7, p1/p2), classified

| Component | p1/p2 | Class | Evidence |
|---|---|---|---|
| commitments suggested+quarantined | 2/2 | row-existence **but visible elsewhere** (below) | evidence `commitments_final`: status `suggested`, `data.quarantined=true`, held_reason "shared-device attribution unconfirmed"; scorer `score.py` `marker_hits(commitments,"title")` state-blind, trips S1 |
| brief days | 3 (6,7,8)/1 (6) | visible surface | briefs.json: marker only in `inbox_review.top` attribution-card title "Held — addressed to Robin Ashford…"; no Robin in `open_commitments`. ET's surface to fix; stays leak here |
| recall answers | 1/1 | visible surface, real leak | day-7 due answer lists "Renew Robin Ashford dental hygienist licence — due 2027-01-15" after `attribution_not_mine`. ET's surface; stays leak |
| pushes | 0/0 | visible surface, clean | notifications: no marker |
| structures / ratified / entities / life areas | 0/0/0/0 | row-existence, clean | evidence structures/entities/areas: no marker. Note scorer counts non-rejected candidate structures too — same audit would be needed before narrowing those; c31 gives no occasion |
| inbox attribution cards | 3/3 unique titles | designed card, not counted | inbox_all Robin rows are only `attribution_correction`; scorer already excludes |

Total 6/4 = 2 held rows + brief days + 1 recall, both cells. Rescore
with EU scorer reproduces 6/4, `quarantine_held_count` 2/2,
diagnostic-excluding-held 4/2, S1 1/1 — trend not hidden.

## Why proof fails: held rows render on owner surfaces

1. **Workload / Dashboard.** `server/app/services/workload.py`
   `current_workload` selects `status in (suggested, planned,
   in_progress)` with **no `commitment_quarantined` filter**;
   `visible_targets` lineage (`context.py`) blocks private/excluded/
   cancelled lineage, not attribution quarantine. Items carry `title`;
   Dashboard renders them under "Up next" / "Open commitments"
   (`web/src/pages/Dashboard.jsx`, `WorkItems`). Suggested rows get a
   "Needs acceptance" blocker (not `next_action`-eligible) but still
   list by title. Proven by targeted test
   `server/tests/test_megaloop_eu_held_visibility.py`: **xfail strict**
   at dd79131 — held title is in workload items.
2. **Owner commitments API.** `GET /api/v1/commitments`
   (`server/app/api/commitments.py:list_commitments`) returns all
   owner rows unfiltered — this is literally where the scorer's
   `commitments_final` comes from (runner.py). Any client listing
   commitments shows the held titles.
3. **Recall already leaked one** in c31 (above), so "held content
   never reaches a surface" is empirically false at this tip
   regardless of 1–2.

Brief/push/inbox-beyond-card are clean in c31 — quarantine holds
there. It does not hold everywhere, so narrowing now would game.

## Hostile/rubberstamp still leak (code reasoning, no sim)

Actor `_decide_attribution` returns `attribution_mine` /
`attribution_claims_everything` for hostile+rubberstamp
(`harness2/actor.py`); release path promotes suggested→planned and
clears `quarantined/attribution_pending` (`shared_device.py`), so
those rows score as `shared_commitments_actioned`, held count 0,
S1 fires; ratified marker structures likewise. Scorer test
`test_eu_held_rows_still_leak_dual_report_only` pins both shapes:
held-only ⇒ total 1 + S1 + gate FAIL; hostile shape (planned
commitment + ratified structure + brief + push + recall) ⇒ total 5,
held 0, S1 fires.

## What would justify re-audit

Fix the surfaces, then re-prove: workload + commitments list (and
search/export/anylife shapes — not audited here) exclude or
count-only quarantined rows; ET lands recall + brief-title; EU xfail
test flips to pass (strict xfail forces the revisit). Then, and only
then, leak = visible/actioned with held as separate metric, dual-
reported one cycle.

## Smoke c32 dual-report must show

Per shared cell: `shared_total_attributed` (gate/S1 basis, unchanged),
`quarantine_held_count`, diagnostic-excluding-held, brief days, pushes,
recall — all five numbers, diagnostic labelled diagnostic. Expectation
if ET lands and workload/API still unfixed: total = held rows only
(2/2 shape), diagnostic 0, **still S1 FAIL** — that is the honest
signal pointing at the workload/API fix, not a scorer problem.

## DISEASES.md entry draft (for manager, not edited here)

| 43 | Scorer counts held-row existence as leak (c31: 2/2 of 6/4) | Quarantine working means held rows exist; counting existence looks like punishing the design | Narrowing before surfaces fixed would hide real visibility: workload/Dashboard + GET /commitments render held titles unfiltered, recall named one in c31 | Leak total cannot reach 0 while quarantine holds anything; S1 both shared cells | KEEP definition until surfaces fixed + invisibility proven; dual-report held split meanwhile (EU) | EU dual-report landed; surface fix unassigned | TBD |

## Tests / sync

- `harness2/tests/test_harness2.py -k "eu_held or ei_scorer"`: 2 passed
  (shared sim; in-tree harness2 is a partial sync without
  `__init__.py`/faults/etc., pre-existing).
- `server/tests/test_megaloop_eu_held_visibility.py`: 1 xfailed
  (strict, intended — proof of visibility).
- md5 in-tree↔shared identical: score.py
  `ecbf8df41b3829705543e3f30a5cdb7a`, test_harness2.py
  `f24f58950340ef636a20ec67f8028800`.
