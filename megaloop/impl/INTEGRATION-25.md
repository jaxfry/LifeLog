# INTEGRATION-25 — panel-c24 lanes DO–DT

Local only, nothing pushed, synthetic only. Base `935a1f0`
(integration-24). DR lane left an uncommitted diff in
`mega-impl-dr` (brief_quality fix + 4 tests + DR.md, verified
against DR report) — committed there as `431ebaa` on
`mega/impl-dr`, then merged. Merged `--no-ff` sequentially:
DO `b27cb91`, DP `c6b8f03`, DQ `4dfeb8e`, DR `431ebaa`,
DS `66492be`, DT `83ec70f`; all textual merges clean
(inference.py DO/DQ/DT and amendments.py DP/DT auto-merged).
Cross-wall fix commit on top; code tip plus this report commit.
Gate **0/20 honest** — no sim, no reviewers, no full suite
(D7 diet, targeted only); manager freezes candidate next.

DQ harness synced to shared `megaloop/sim/` tree per DQ.md
(`runner.py` + `model_on.py` + `tests/test_harness2.py`;
shared copies were exactly base `935a1f0`, so DQ delta only):
harness tests **18/18** in shared tree.

## Cross-walls (`test_integration25_megaloop.py`, 7 tests, 4 red pre-fix)

1. DO×DT: weak-only person circle demoted to candidate, capped
   ≤0.69, unasked, production labeller egresses nothing for it;
   explicit owner ratification keeps members distinct
   (`person_circle`, `identity_merge:false`, nobody superseded,
   unknown handle mints no person). Green pre-fix (pin).
2. DP×DG: 40 distinct fresh asks = 40 front cards (no cap
   returns); decayed waiting was invisible in the compact brief
   when front count was 0 — `render_compact` now carries
   `waiting` and shows waiting-only piles.
3. DQ×DS: synthesis consent scope did not round-trip — DS export
   dropped ratified-lane scope and import replayed every
   ratification with today's six lanes, so an old five-lane
   ratification silently gained `memory_synthesis` on restore.
   Export now carries per-decision `lanes` + `ratified_lanes`
   snapshot; import validates scope, replays it exactly
   (pre-scope archives = original five), and the corrective pass
   closes scope gaps against a pre-consented target. Explicit
   synthesis switch-off and switch-on both round-trip.
4. DR×DP: compact trim rewrote planned count 17 → 40 raw pending
   rows and dropped waiting; count/waiting now never yield, only
   top does. Brief top could name a suppressed
   (answered-by-data) row absent from the planned count — top is
   now the best-ranked nameable planned front-card
   representative (walls unchanged). Both due-tomorrow
   provisionals still named hedged under the same budget (DR).
5. DQ labeller caps/egress: production labeller ≤12 calls/run,
   one `structure_labelling` egress row per call, sensitive
   structure never in a prompt; spending-provider cap refuses
   before egress (0 calls, 0 rows, deterministic label stands).
   Green pre-fix (pins).

## Verification (D7 diet: targeted only, no full suite)

- Cross-walls: **7 passed** (4 red pre-fix: waiting invisible,
  synthesis scope widened, count 17→40, top = suppressed row).
- Targeted touched-surface batch (lane tests DO–DT,
  integration24/25, DG/DH/DK/DL/DI, kernel/BO/AQ/nurse-people,
  brief/wake/AP/AD/AB/BY, inbox/attention/escalation,
  exit/export/grant-broker, BX shared-device, amendments,
  egress/stakes): **321 passed, 1 failed**
  (first run 319+3: AB top pin seed lacked production
  `due_date` payload DP urgency ranks on — seed fixed to mint
  shape; DR early trim popped a sole within-48h `later_soon`
  provisional before ambient yielded — most-urgent provisional
  floor restored in compact/full trim; both rerun green).
- Harness (shared sim tree, DQ sync): **18/18**.
- Web/iOS: 0 files touched. Ruff unavailable in sibling venv;
  `py_compile` clean on fix files, `git diff --check` clean.
- The 1 failure is pre-existing on base `935a1f0` (verified in
  a base worktree): AB
  `test_provisional_safety_excludes_identity_sensitive_conflict_lowconf`
  (DK 0.50 floor / DL sensitive narrowing vs old AB pin),
  untouched by DO–DT.

## Smoke must prove (frozen candidate)

Wrong merges 0/0 typical (DO circle shape) with people
recall/precision re-measured (exact-identity joins may dip
recall); ask cards front/waiting/suppressed accounting in situ
(DP: front down, waiting visible in brief, top is a front card)
and push ≤1/day incl. named-S1 tier exemption; model-on fake
cell labelled `MODEL-ON-RATIFIED/FAKE-CLIENT` with labeller
`label_source=llm` >0 and egress ledgered, then cheap cell for
actual quality (DQ path, `--model-on fake|cheap`); ignorer
brief named ≥0.98 p3 (DR due-soon naming, tokens ≤300);
weak captures seed no structure in situ (DT) without losing
owner hedged naming; synthesis lane state honest in status.
Exit/consent round-trip is unit-proven incl. synthesis scope;
freeze-verify changed surfaces only. Then fresh 20-reviewer
panel. Gate 0/20.
