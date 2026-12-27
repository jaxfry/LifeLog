# INTEGRATION-24 — disease-fix lanes DG–DL

Local only, nothing pushed, synthetic only. Base `8e6a41d`
(integration-23). Merged `--no-ff` sequentially: DG `c845854`,
DH `d0b50a1`, DI `9a6e933`, DJ `2f2dbfd`, DK `31957a2`,
DL `dd1afd9`; cross-wall fix `d3ea976`; code tip `d3ea976` plus
this report commit. Gate **0/20 honest** — no sim, no reviewers;
manager freezes candidate next. DISEASES.md DG–DL fix commits
filled (pending/calibration/DN rows stay TBD).

## Conflicts resolved (each lane's verdict preserved)

- DK (5 files): DG uncapped visibility + DK quality holds;
  labeller adjudicates before the gate with spend bounded at
  DK's old ceiling (12 calls/run), examination/visibility
  uncapped; no day-1 slice, no 0.70 proposal bar.
- DL (escalation, stakes): sensitive titles name hedged for the
  owner under DK's one predicate (conditional/weak still hold);
  sensitive entries never become named leads (tier-0).
- DG/DH/DI/DJ merged clean textually.

## Cross-walls (`test_integration24_megaloop.py`, 7 tests, 5 red pre-fix)

1. DH×DL: sensitive held names hedged+labelled on owner signal
   and attribution card (was: card excluded, signal unannotated);
   broadcast/grant/model/bogus count-only, no title/category.
2. DG×DK: clean S1 (reading 0.78, conclusion 0.647) own card +
   top rank — `S1_MIN_CONFIDENCE` 0.70 conclusion gate deleted,
   stamp proves reading at coin-flip floor; displacement keeps
   ≥0.70. 15 proposals card uncapped, labeller calls ≤12.
3. DI×DL: ratified default-on + key + remote client still
   withholds sensitive capture without consent (0 calls/egress);
   consent-on egress ledgers `sensitive_screening`+categories
   (extraction + nightly rows fixed); caps refuse pre-egress
   even with consent.
4. DG×DH: quarantine only invisible-pending; attribution first,
   structure+merge uncapped ranked, silence ratifies nothing.
5. DG brief: grant brief count+top never names
   quarantined/sensitive/structure titles — walls now checked on
   title/linkage, not only payload annotations (legacy
   unannotated sensitive card was top: real leak, fixed);
   owner surface names held hedged incl. sensitive.
6. DK×DH: weak/conditional/ungrounded held rows neither count
   nor name on any tier (ungrounded flag was slipping through).

Disease-pins updated to lane verdicts (8): sensitive held counts
count-only (DD/DE/DF), weak stamp proves reading at floor
(DE/CA), inbox ≤3 cap gone (inference engine).

## Verification (D7 diet: targeted only, no full suite)

- Targeted touched-surface batch (lane tests DG–DL,
  integration17–24, amendments/CA/BX/CB/CO/DA–DF/BW/CZ2/AT/BY,
  stakes/model/egress/ai, inference, onboarding, ratification,
  brief/wake/inbox/attention/escalation/subject/recall/note/
  ledger/open-loops): **552 passed, 18 xfailed** (first run
  544+8 pin failures, updated pins + cross-walls rerun green).
- DJ harness (shared sim tree, copies identical to repo):
  **15/15**. Web targeted ModelStatusPanel: **3 passed**.
- Ruff touched app files: 3 pre-existing only (UP035, SIM201,
  SIM102 — all on base lines, verified).
- No migration/model/export/forget surface touched: exit/
  proving/PG skipped per D7, reserved for freeze candidate
  (manager, changed surfaces only). DI ratification state lives
  in audit events; export/import of it unchecked (DI residual).

## Smoke must prove (frozen candidate)

Structure ratified >0 under uncapped ranked inbox + brief
count/top; ignorer brief named-only (DJ scorer: counted ≠ named,
gate ≥0.98 named) and counted-timely >0 (c22 was 0); proposal
volume/precision from DK stack + DG uncapping (inference cards
12 vs old ≤3 in engine fixture); model lanes actually on in
smoke config (ratified) or labelled OFF-BY-DEFAULT, cheap-model
F1 measured; sensitive/held naming never reaches push/grant
payloads in situ. Then fresh 20-reviewer panel. Gate 0/20.
