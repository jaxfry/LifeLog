# GB — tip-current verification + exit (panel c35 stale-at-tip)

Worktree `mega-impl-gb`, branch `mega/impl-gb` from frozen
`d69464b` (integration-35). Local/synthetic, nothing pushed.
Verification below is of **d69464b exactly**; fixes land on this
branch only. Gate 0/20 (no sim/reviewers in lane).

**Board one-liner:** full suite at d69464b: **2344 passed, 2
failed, 29 skipped, 18 xfailed, pytest 937s / wall 949s** (-n2
loadfile, parallel-lane load 2–8.6; still >5min target). Both
reds diagnosed + fixed on-branch (FJ alias export drop = product
bug; FA local-protection audit row = int13 pin drift). Exit drill
PASS, PG061 PASS (31 assertions), web 116/116. Claims cap
resolved by pagination-to-completeness; subject export now
carries its partition's egress rows.

## Full suite at frozen d69464b

`-n 2 --dist loadfile`, borrowed ev venv, nice 10: **2 failed,
2344 passed, 29 skipped, 18 xfailed; pytest 937.55s, wall 949s**
(FD c32+fixes: 2211 green, pytest 639s at load ~1–3 — not a clean
wall comparison under swarm load; >5min target either way).
Slowest: recall_brief_b14 bulk-accept 100.4s, ej_mcp 42.4s,
lifelong_core 40.6s, cost_controls 35.6s. No trivially-safe
parallel win: loadfile pins files to workers by design (module
state), -n4 on a 1.5-CPU cell under parallel lanes is neither
polite nor faster; ≤5min still needs splitting top files/tests
or collection diet (DISEASES #40), unchanged from FD.

Reds (both reproduced serially, 9.6s):

1. **Product bug (FJ int34):** `test_consent_state_round_trip_diff`
   — owner aliases `['Sammy']` lost on export→restore. FJ scoped
   alias records ({label, scope, …}) replaced plain strings;
   export's `isinstance(str)` filter dropped every record.
   Fixed: export labels via `load_owner_alias_records`. Residual:
   alias scope/decision provenance does not ride the archive;
   restored aliases land legacy-scoped, still removable.
2. **Pin drift (FA int33):**
   `test_defaults_off_zero_egress_even_with_key` — FA local
   protection deliberately serves defaults-off owners
   deterministically on-machine (panel-credited cold tier) and
   leaves one content-free `local_protection` audit row
   (egress none, model_calls 0, minted 1). Int13 pin predated it
   ("zero ledger rows of any kind"). Pin updated to egress-kind
   truth: zero model_egress/withheld/queue rows; any audit row
   must be local_protection with egress none + model_calls 0.

Post-fix targeted: gb+fd+ds+int13 **15 passed**; exit/egress/
subject neighbours **119 passed + 1 pin** (subject_walls exact
counts dict, updated for new egress count) then subject_walls+
int13+gb **17 passed**. Ruff clean on touched files (uvx).
Full suite NOT re-run post-fix (diet; fixes are export/subject/
pin-scoped and neighbour-covered) — freeze should quote
"d69464b full: 2344+2 red, both fixed on mega/impl-gb" until an
integration full run.

## Exit drill at tip (+GB fixes)

`scripts/exit_drill.py` rc=0, 13s, ok=true: export 8621B,
destroyed 19 rows, restore commitments 2 (held not-mine
tombstone restored + excluded from workload/MCP), egress ledger
3/3 equivalence, forget tombstone + cascade, revoke,
source-erase, consent ledger equivalence all true.

## Claims cap 5000 — decision: paginate to completeness

Export now pages through **all** eligible claims (5000/page,
learned_at desc + id tiebreak); `truncated`/`claims_dropped`
kept in archive shape, always False/0; import unchanged (legacy
truncated archives still report their loss). FD pin rewritten:
page=3, 7 seeded → 7 exported + 7 restored, no loss. Residual:
archive payload still built in memory like captures/conversations;
streaming archive owed at DESIGN volume.

## Subject-export egress rows (EG residual closed)

`build_subject_export_zip` now carries `egress_ledger` rows
attributable to exactly that partition: recorded packet scope
(`detail.scope_subject_id`) equals the subject id, or explicit
None for self (NULL=self, wall rule 1). Detail re-whitelisted
content-free (`safe_egress_detail`); manifest count +
excluded-line for legacy no-scope rows (unknown lineage never
widens a partition export). New `test_megaloop_gb_exit.py` (2):
proxy gets only its 2 rows (other/self/legacy/local excluded,
planted content key stripped); self gets explicit-None + own-id.

## PG / web

PG surface unchanged since c32 (`git diff c1531e4..d69464b --
server/alembic server/app/models` = 0 files; head still 061) —
proof re-run anyway at tip: ephemeral pgserver PG, rc=0,
**31 PASS assertions**, empty→057→061, downgrade 057 data
intact, re-upgrade, downgrade base; 13s; instance deleted.
Web suite at tip (borrowed ah node_modules, removed after):
**21 files, 116 passed**, vitest 58.8s / wall 61s.

## Residuals (ranked)

1. Suite wall >5min (949s under load; 937s pytest); top-file
   split/collection diet owed, no safe parallel shortcut.
2. Full suite post-GB-fix not re-run; integration owns it.
3. Alias scope provenance lost on restore (labels exact).
4. Legacy egress rows without packet scope ride account export
   but no subject export (named in manifest; attribution
   unrecoverable retroactively).
5. Merge-pack counts still int12/14 (not this lane's surface);
   18 strict-xfail BS fixtures unchanged.
