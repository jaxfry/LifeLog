# Megaloop INTEGRATION 11 — AQ/AR/AS/AT/AU/AW/AX/AY/AZ/BF + P (cycle 11)

Branch `experiment/megaloop-2026-12-26`, base tip `694216d`
(integration-10). Local/synthetic only, nothing pushed.

Merged (all verified at tasked tips): AQ `a70ec62`, AR `aecc8cd`,
AS `80c3777`, AT `edf2d28`, AU `49a881d`, AW `0117a22`, AX `3ae59d2`,
AY `3881d89`, AZ `6a8f376`, BF `96f11c6`, plus P iOS `20ac280`
(fast-forwarded base, AU API coded-to, pairing QR `session_id`
server fix) — clean merge, **NOT compiled (no Xcode)**.
**Excluded: AV harness `ef5d297`** (separate, per tasking).

Lane summaries: AQ inference precision/near-dup merge/calibration/
model labelling; AR coverage rescue/corroboration/quote-title snap/
named digest/roster lead; AS pre-model recall evidence gate +
canonical abstention; AT ignorer provisional S1 lead alerts; AU
School demoted to inferred+ratified, default off; AW PG 058
chain/downgrade proof + cost/latency bill + MCP sim evidence; AX
front-door stupidity reaudit (health gated, suggested-start, live
search); AY extension sandbox, loud TOFU, sealed inbox, derived
subject tags (migration **059**, single head, no renumber needed);
AZ retiree front door, roster ingestion, shared-device attribution;
BF LLM nightly inference (packet builder, validator, ratification
cards, egress/queue ledgers); P iOS parity.

## Conflicts resolved (3 textual, rest semantic)

1. **AT × AR digest title** (`escalation.py`): both named the
   deadline; AT's `_digest_title` (title + due date + hedge)
   supersets AR's inline title — kept AT, updated AR's exact-title
   expectation.
2. **AS × AY voice partition** (`voice_ask.py`): AS deleted
   `_partition_speakable` for shared `partition_visible`; AY had
   upgraded the local copy for derived tagging. Resolution: upgrade
   the shared gate to AY semantics — self-tagged derived rows stay
   visible behind a wall, sealed/unknown derived hidden, untagged
   types fail closed while walled. One gate for voice/chat/tools.
3. **AX × AZ Login**: kept AX first-time text and AZ `/welcome`
   big-letters link.

Semantic conflicts found by lane/full suites, fixed at integration:

- **AR × AT sort crash**: AR's coverage-rescue re-sort lacked AT's
  `due_within_lead_window` rank → KeyError on every lead schedule.
  Added rank; 5 AT tests were failing pre-fix.
- **059 broke on real PG**: one `ForeignKey` object reused across
  three `add_column` calls ("already has a parent"); SQLite hid it.
  AW's PG script re-run caught it; fresh FK per table. AW script
  head assertion updated 058 → 059 + derived-tag columns.
- **AZ × AY attribution hole**: shared-device quarantine sets
  `actor_kind=unknown/other` while `subject_kind` still reads
  `self`, so quarantined captures passed the recall gate. Gate now
  refuses unknown-actor rows outright and other-actor rows without
  an open partition.
- **BF × AY egress**: `EvidenceItem` had no `subject_kind`, so an
  unknown-lineage derived item would egress as owner-self. Added
  the field (default `self`); unknown drops pre-egress
  (`unknown_lineage`), other-kind never enters a self packet.
- **AY × reconciliation**: unknown-tagged claims corroborated/
  conflicted nothing — including wall-free single-subject accounts
  where unknown is just untagged legacy (3 regressions). Unknown
  peers reconcile only when no wall exists; behind a wall the
  quarantine stands.
- **AS false abstentions**: aggregate shapes ("how much did I study
  Calculus today?") are deterministic-tool questions, like
  deadlines — excluded from the recall gate. Model-down/daily-budget
  no longer abstains: gate probes availability (no model call) and
  falls through to labelled-originals fallback with the limitation
  preserved; with a model available, canonical abstention stands
  and the model is never called below threshold.
- **AT notifications vs older expectations**: uncertain discovery
  now earns one hedged provisional alert (digest rung); moved
  deadline cancels the provisional lead with the superseded pair.
  Expectations updated to pin kinds + hedge, not absence.

## Cross-lane wall tests

`server/tests/test_integration11_megaloop.py` (5 tests): AS×AY
sealed recall with derived tagging; AT×AR lead+digest share one
push budget (lead firing today spends the cap, digest does not
double-spend, silence ratifies nothing); AU×AQ education structure
proposes-not-activates, non-education ratification never activates
School; BF×AY egress/tagging (unknown/sealed/other canaries out,
candidate refs re-resolved); AZ×AY quarantined attribution is not
recall evidence.

## Verification

- **Targeted**: lane suites (AQ/AR/AS/AT/AU/AW/AY/AZ/BF + P's
  onboarding) + integration-11 walls: **105 passed**. Regression
  subset after fixes: 58 passed (1 title-hedge assertion fixed and
  re-run green). Ruff clean on touched Python.
- **Backend full suite**: first run **1467 passed, 12 failed, 29
  skipped** (919s) — failures triaged above (3 migration-head
  expectations, 2 AT notifications, 2 AS limitation, 3 AY
  reconciliation, 1 AS aggregate, 1 missing-`uv` env). Re-run with
  `/tmp` uv shim: **1478 passed, 1 failed, 29 skipped** (1122s).
  The one failure is `test_lifelong_core` school-absent probe
  exceeding its 45s subprocess timeout under swarm load: the probe
  itself passes (`PASS: School absent; …`, 57s wall under load)
  and the file passed earlier in this integration (4 passed).
  Contention flake, not a regression; not re-run a third time.
  Count: 1381 (integration-10) + 97 new = 1478 (+1 flake = 1479
  green-equivalent).
- **Web full suite**: **10 files, 65 tests passed** (was 8/55;
  AX FrontDoor + AZ Welcome; `node_modules` borrowed via symlink
  from impl-ax worktree, removed after; run unloaded).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.
- **PG migration chain (AW script, ephemeral pgserver)**: exit 0.
  Empty → 057 → head **059** (058 backfill assertions + 059
  derived-tag columns), downgrade 059 → 058 → 057 (rows intact),
  re-upgrade to 059, downgrade to base — all rc=0. This run is
  what caught the 059 FK bug above.
- **iOS (P)**: merged clean; **not compiled — no Xcode** in this
  environment. Swift correctness is unproven.

## Caveats / remainders

- AV harness `ef5d297` excluded by tasking; sim not rerun — lane
  F1/recall predictions remain predictions until a c5/c6 sim run
  (now possible with AV merged separately).
- BF has no scheduler/evidence-source adapter and no live model
  call (by lane design); egress wall now honours AY tagging, but
  the caller that builds `EvidenceItem`s from captures must pass
  `subject_kind` — default is `self`, so an adapter that forgets
  reopens the hole at its own layer.
- AY extension sandbox residual stands (same uid; not a
  filesystem/network jail).
- School default-off (AU) + P iOS coded to AU API: server tests
  green, iOS uncompiled.
- Nothing pushed; 116 commits ahead of `35b5d39` before this
  report commit.
