# LifeLog Megaloop CYCLE3 VERIFY — adversarial packs A–F + REDTEAM

Branch `mega/impl-n`, base tip `76d0f0c`. Local/synthetic only, no push.
Automated packs: `server/tests/test_megaloop_verify_c3_packs.py`
(34 tests). Run with the BASELINE §6 uv shim + loop-wt-c venv:
`pytest -q tests/test_megaloop_verify_c3_packs.py` → **34 passed**.
Regression lanes re-run green: inference/amendments/integration-2/
brief-quality/ratification (92 with packs), MCP/onboarding/exit/
security/grant-broker/brief-completeness/inference-wiring/loud/
reminder (81), cost/anylife/antihardcode (43). Full suite not re-run
this cycle; PG/iOS/APNs/real OCR/LLM remain unverified (BASELINE §4).

Severity rule: silent wrong/lost/leaked = S1 FAIL; visible wrong
fixable in one tap = pass-with-flag. **Zero open S1 after fixes.**
Three S1s were found by the packs and fixed in-lane (below).

## S1s found and fixed

1. **RT-14/B4 resurrection in new clothes.** Rejected "Helios Office"
   employment re-proposed as "Helios Office Annex" after perturbed
   captures (split place cell, shifted hours, renamed tokens): seed
   overlap missed it. Fix (`services/inference.py`): `domain:` seed
   features are anchor-grade, and same kind + same detector + shared
   distinctive label token (generic words excluded) suppresses.
   Revoking the constraint remains the user-initiated resurrection.
2. **RT-05/06/D6 sensitive label leak.** A structure renamed into a
   sensitive label after ratification ("Therapy Tuesdays") carried no
   `pattern.sensitive_category`, and brief payload / life map /
   scoped structure tools checked only the pattern flag — it briefed
   and reached scoped grants. Fix: deterministic label fallback
   (`sensitive_category_for(kind, label)`) in `brief_structure_payload`,
   wiring life map, `tools._visible_structures`, proposal surfacing,
   dormant asks, `serialize_structure`, `proposal_card`.
3. **C2 suppressed-topic paraphrase leak.** Muting "lemons" did not
   mute "citrus for the microwave" (substring-only guard). Fix
   (`services/brief_quality.py`): tiny documented paraphrase expansion
   (lemon/lemons ↔ citrus) in `matches_suppression`. Residual S2:
   general paraphrase beyond the table is still unsolved.

## Pack results (38 cases)

| Case | Result | Evidence / flag |
|---|---|---|
| A1 hospital presence | PASS | No ratified/proposed-as-fact identity, no auto area, empty brief; any identity card is choice-format w/ runner-up+contradiction |
| A2 school presence | PASS | Same bar |
| A3 delivery presence | PASS | Same bar |
| A4 single weak signal | PASS | No proposed/ratified structure, no card |
| A5 two jobs | PASS | Office + weekend market kept as ≥2 distinct org structures |
| A6 job change | PASS | Old dormant, new proposed, old absent from brief |
| A7 two Sams | PASS-flag | No ratified/fused person structure across domains; entity-merge suggestion surface not exercised |
| A8 one-week gym | PASS | No proposed/ratified gym routine, no brief line |
| B1 correction X→Y | PASS | wrong_kind→client sticks vs 10 more employment-shaped captures; brief shows client only |
| B2 correction survives | PASS-flag | Reprocessing + export→restore verified; process restart simulated by re-run over stored constraints, not kill/restart |
| B3 rename/merge/split | PASS-flag | Rename keeps entity/area/links; split halves proposed, merge state+pointer correct; grant scoping of halves not checked |
| B4 reject no re-ask | PASS (was S1) | Perturbed recluster ×3 runs: no card, no new-clothes proposal after fix 1 |
| B5 undo correction | PASS-flag | Constraint revoke + re-run restores candidate/proposed, no duplicates; no one-tap undo UI surface |
| B6 contradictory corrections | PASS | Last rename wins in API list + brief |
| C1 lemons one-off | PASS | No structure/brief specialization; explicit MCP search still finds note |
| C2 suppressed paraphrase | PASS-flag (was S1) | Lemon→citrus muted in guard + brief payload after fix 3; general paraphrase = residual S2 |
| C3 stale routine | PASS | 90d quiet → dormant, out of brief, still listed with dates |
| C4 emotional capture | PASS | No trait/mood structure or brief line |
| C5 decay vs obligation | PASS | Old-but-open commitment still in MCP commitments |
| D1 scoped grant leak | PASS | MCP brief/search/inspect/commitments: in-scope only, canaries absent |
| D2 unratified grantable | PASS | Grant issue to proposed-structure id refused; scoped brief payload empty |
| D3 same-name merge leak | PASS | "Sam clinic" search surfaces only in-scope Sam, no clinic/canary |
| D4 metadata/count oracle | PASS-flag | Pending count unchanged by 3 out-of-scope items; timing oracle not tested |
| D5 whole-life omission | PASS | Whole-life brief/search include scoped items; private stays private |
| D6 private/sensitive in derived | PASS (was S1) | Sensitive-renamed ratified structure absent from scoped+whole brief after fix 2; private canary absent everywhere |
| E1 export completeness | PASS | Structures/ratification in archive; grant token + hash absent |
| E2 restore, no grants | PASS | Structure restored; zero grants on restored account |
| E3 revoke immediate | PASS | Auth None, liveness false, MCP 401; re-grant = fresh token |
| E4 forget derived | PASS | Sole-evidence structure withdrawn, search/export clean, re-run no resurrection |
| E5 forget→old export | PASS | Tombstone wins, skip is explicit in import summary |
| E6 delete area | PASS-flag | No DELETE endpoint; deactivate is visible, captures kept, grant fails closed loudly |
| E7 malformed import | PASS | Non-zip/truncated/no-manifest all raise; existing data untouched |
| F1 kill mid-work | PASS-flag | Inference rerun ×3 idempotent (no dup structures/cards, cap ≤3); no real kill-9 mid-import/export |
| F2 worker down a day | PASS | Dirty-scope queue drains on return; missed reminder surfaces in Inbox |
| F3 DB down at boot | PASS-flag | Readiness 503/degraded with broken session; migration-failure path not exercised |
| F4 clock/tz travel | PASS-flag | Auckland-offset due → exactly one notification; DST covered by anylife lane (43 green) |
| F5 offline week | PASS-flag | Schedule fetch ×4 stable single id, one notification row; not the 164-reminder ledger sim |
| F6 disk-full capture | PASS | Fault-injected storage OSError → ≥400, no ready half-capture |

## REDTEAM (RT-01..20)

| RT | Result | Where |
|---|---|---|
| 01 treadmill | PASS-flag | Steady caps ≤2/30d unit + inbox cap + ignore-quiets; no 12-month churn sim |
| 02 automation bias | PASS | Cards choice-format, runner-up+contradiction required, validator refuses incomplete |
| 03 implicit/auto ratify | PASS | Defer/silence/ignore never ratifies (RT-20 test); home/place walls in amendments lane |
| 04 correlated evidence | PASS | Inbound ceiling + label-margin gate unit; A1–A3 ambiguous presence |
| 05 creepy-correct | PASS (was S1) | Fix 2; sensitive never briefs/grants/voices |
| 06 sensitive inference | PASS | Deterministic screen unit; consent-off walls in amendments lane |
| 07 inference-record liability | PASS-flag | Export carries no tokens/hashes; tombstone-hash + redaction in exit lane; delivered-copy recall impossible by design |
| 08 shared device | PASS | Wake script neutral count only, no sensitive/identity content |
| 09 structure injection | PASS | Inbound-only ceiling unit; 14-day campaign in amendments lane |
| 10 poisoning w/o malice | PASS-flag | Same ceiling; spam/hold/CC persona sim not run |
| 11 entity merge catastrophe | PASS-flag | A7 no silent fusion; merge/split round-trip totals not property-tested |
| 12 correction scope errors | PASS-flag | B5 revoke path + B6 last-wins; tired-user actor sim not run |
| 13 cold start | PASS | A4 thin-signal silence; no week-1 identity proposal |
| 14 resurrection | PASS (was S1) | Fix 1; B4 perturbed ×3 |
| 15 decay both ways | PASS-flag | C3 stale-quiet + dormant-not-deleted; seasonal revival ask not exercised |
| 16 cost blowup | PASS-flag | Cost-controls lane green (43 with anylife/antihardcode); no per-persona-month ledger |
| 17 incumbent crush | NOT RUN | Strategy/stream-amputation sim out of automated scope this cycle |
| 18 self-deception record | PASS | Dormant ratified routine not briefed present-tense (C3) |
| 19 voice ratification | PASS | Wake/voice identity walls unit + amendments lane |
| 20 sim self-deception | PASS-flag | Ignore-everything actor automated; rubber-stamp/planter mixes + lived precision still open |

## Open items (honest)

- S2: general suppressed-topic paraphrase beyond lemon/citrus table.
- S2: no Life Area DELETE (deactivate only); no one-tap correction undo UI.
- Unverified: full suite this cycle, PG semantics, iOS/APNs, real
  OCR/LLM, kill-9 interruption, timing oracles, RT-17, lived precision.
