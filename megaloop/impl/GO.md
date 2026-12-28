# GO — aged c37 regression: evidence refresh / override / cadence (cycle39)

Base `81e350b` (integration-37), worktree mega-impl-go, branch
`mega/impl-go`. Local/synthetic/no-push. Privacy never weakens,
silence never ratifies. No smoke/aged rerun (exclusive later);
aged fixture + targeted ≤2min only. Read GH/GC/FY + GD and
RESULTS-aged-c37 (raw p1/p2 vs c36) first.

## Trace: not GC/GH — GD weak-tag × DT seeding × FI maintenance

Task hypothesis was a GC/GH interaction. Evidence refutes it:
`judge_verdict` null and `judge_drop_overridden` false at every
checkpoint both personas (GC sticky-keep / GH override never
engaged), structures_total collapsed 7→2 (p1) and 9→1 (p2) —
only triage-accepted model-minted rows remain, conf 0.9,
`evidence_day_count` 0, `last_evidence_at` frozen 2027-01-14,
plus one "Held — no source info" card pending throughout.
That is the GD signature, and GD.md predicted it verbatim
("Sim own clips currently arrive on the shared-unknown
channel… own brief/push named will tax until the own adapter
asserts its account"):

1. Aged clips are unstamped (clip API, `source_app=Mail`, no
   provenance/device/connection) → GD `shared_unknown`:
   consequential clip held (the generic card), every
   non-consequential clip weak-tagged `attribution_weak`.
2. DT seeding excludes weak units (`seeding_units` empty) →
   zero detector candidates → St Mary never structures (FY
   glue fix unreachable), no detector touch ever sets
   `evidence_day_count`/`last_evidence_at` on the model-minted
   ratified rows (0 / frozen Jan 14), GH override guard
   (existence ≥0.70, ≥4 evidence days, ≤21d) can never fire.
3. FI evidence-clock maintenance explicitly skips
   weak-tagged captures → Robotics refresh clips d21–88 never
   land (A7 dormant d75), mention-day cadence never derives
   → flat threshold → Chess/pottery ratified to d60, dormant
   d75 (A1, c36 dormant d45).
4. Decay bucket 0/0/0 is downstream, not a GH bucket defect:
   no proposed structures exist to age; pending person/place
   cards sit answered/suppressed beside the held card. GH's
   bucket unit fixture still passes (below); aged must
   re-prove it visibly once structures exist again.

FY/GH fixtures could not see this: they insert captures
directly into the DB, bypassing clip ingest and GD tagging.

## Fix: aged adapter contract (the integration-37 reading aged missed)

Integration-37 pre-registered both GD readings for smoke:
adapter-contract (own renderer stamps own-account provenance,
zero-prov pile strips all) and as-is measured-cost (own clips
unstamped, tax labelled). It stamped the smoke fault arm but
not `aged_driver`. Aged is an own-life longitudinal scenario
with no shared pile — its mailbox adapter asserts its account
exactly as the faults adapter arm does:

- `aged_driver.clip()` stamps
  `provenance={account_id: own-mailbox, source_kind: email}`
  (copy per clip); evidence out-block labels
  `adapter_provenance: own_mailbox_stamped` so aged numbers
  never compare silently across the stamp. Runner already
  forwards batch provenance to the clip API.
- No product wall moves: unstamped texture still weak-tags,
  seeds nothing, and never refreshes a ratified clock — that
  measured-cost reading stays pinned as a fixture neighbour
  and in the smoke zero-provenance arm. Weakening DT/FI to
  make aged pass would let a housemate's recurring texture
  seed/refresh owner structure; refused.

## Aged fixture scenario (real ingest, no model)

`server/tests/test_megaloop_go_aged_regression.py` 2 passed
(21.9s, borrowed ev venv): clips go through
`POST /captures/clip` (GD tagging included), `captured_at`
set to sim day, then `run_inference` checkpoints.

- Stamped p2 sparse shape (job/routine/live/decoy d0–10):
  no weak tags; St Mary structures by d14 with
  `evidence_day_count ≥4`, existence ≥0.70, last evidence
  d10. Judge-drop stamp + refresh clips d21/35 → d45
  checkpoint: last evidence d35, days ≥6, GH override stamp
  present, state proposed/candidate (owner decides, silence
  ratifies nothing). Triage-ratified pottery silent since
  d10 → dormant by d45 on derived cadence, was_ratified kept.
- Unstamped neighbour (discriminator): identical live clips
  all weak-tagged; ratified row clock frozen at d10,
  `evidence_day_count` 0, no cadence, no second St Mary
  structure seeds. Reproduces c37 exactly and proves the
  stamp — not a product change — is the discriminating fix.

Neighbours, each ≤2min: GH+FY 12 passed (16.5s; decay bucket
+ override + cadence units intact), GC+integration-37
9 passed (18.1s). `py_compile` clean (aged_driver + test);
in-tree harness import of aged_driver needs shared
`megaloop/sim/` sync (clock module), as prior cycles — sync
md5 before exclusive rerun. Ruff unavailable in borrowed
venv, not claimed.

## Aged rerun must-prove (exclusive, not run here)

- Evidence carries `adapter_provenance: own_mailbox_stamped`;
  no held generic card; structures_total back to c36 shape
  (≥7 p1 / ≥9 p2), matched `evidence_day_count >0`.
- A7 p1 Robotics ratified/alive d90, last_evidence → Apr 2;
  p2 St Mary structured by d14 and alive d90 — via GH
  override stamp or GC review/uncertain-ask, mechanism named
  in evidence either way.
- A1 routine dormant by d45–60 both personas, never
  withdrawn d90.
- Decay bucket visibly fires (`decayed_waiting_rows` or
  `decay_fired_rows >0` at some checkpoint), not moot stamps
  alone; pending bound + FY attribution + decoy/cancelled
  zero hold from c37.
- Residual product question (not aged's to settle): a real
  adapter that asserts nothing still taxes own structure
  evidence to zero silently. Mitigations remain adapter
  stamping / channel establishment; surfacing that tax to
  the owner is a separate lane, not a wall weakening.
