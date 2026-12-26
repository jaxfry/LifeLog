# Megaloop INTEGRATION 7 — impl-ab × impl-ac × impl-ad × impl-ae

Branch `experiment/megaloop-2026-12-26`, base tip `5c416de`
(integration-6, Y×Z×AA). Local/synthetic only, nothing pushed.

Lane bases were not uniform: AB branched from integration-4
(`ed858e9`), AC/AD/AE from integration-5 (`a37bc28`) — all four
predate Y subject walls, Z language/cadence, and AA voice. Most
integration work was therefore AB/AD semantics meeting walls,
language, and each other, not the lanes' own logic.

## Merges

| Lane | Commit | Merge | Notes |
|---|---|---|---|
| AB ask reserve + ignorer provisional (`03912e3`) | `ebab797` | conflict in `mcp_server.py` | hedged wording through Z catalog (below) |
| AC inference precision (`803c20d`) | `8b4136b` | clean | |
| AD brief/closure/lemons (`fe23665`) | `37db9c3` | conflicts in `brief_quality.py`, `mcp_server.py` | Z overflow/language kept over AD's English labels |
| AE recall abstention (`483afa8`) | `5f6d78d` | clean | |
| Cross-lane fixes + walls | `c6b9a27` | — | decisions below |

AB: reserved structure ask slots (commitment flood cannot starve
ratification), hedged provisional obligations for the ignorer
(silence ≠ consent; identity/structure/merge/sensitive/conflicting
never provisional), pending-inbox count demoted from highlight.
AC: stable anchor identity, label-quality gate, calibration caps
(existence ≤0.95), dedupe/legacy merge, transit-stop people and
initial-client fixes. AD: obligations-first brief admission/trim
(ancient overdue counted not named, wake ≤1200 chars), statement
closure detection, structure lemons exclusion. AE: citation must
support the claim, empty ledger must abstain, voice-filler parity
in typed chat.

## Decisions the merges had to make

1. **Hedged wording in the owner's language (AB/AD × Z)** — AB's
   "Possible deadline (not confirmed)" and AD's ancient-overdue line
   were hardcoded English against Z's FR/EN catalog. Both now render
   through `language.py` (`not_accepted` EN/FR rewritten to the AB
   hedge, new `ancient_overdue` EN/FR); AD's `_OVERFLOW_LABELS`
   dropped for Z's `_OVERFLOW_KEYS` + localized `overflow_line`.
   AB's pending-inbox highlight removal kept (count stays in
   summary). Digest/wake hedge strings remain English — those
   surfaces were never language-aware; flagged below.
2. **Provisional obligations obey subject walls (AB × Y)** — the
   real leak: provisional entries carried no partition, so a sealed
   proxy's unaccepted deadline would be named in the owner's digest
   push, and the walled brief had no provisional section at all
   (putting up a wall silently dropped AB's ignorer value, the
   integration-6 language/cadence failure shape). Now entries are
   annotated with partition (suggested commitment, else source
   capture; unlinked legacy = self; unknown/other-unpartitioned =
   nobody's), the digest never names sealed/unknown partitions
   (open partitions the owner operates may digest, mirroring voice
   ask), and `compile_subject_brief` carries its own partition's
   provisional items — hedged highlight in the owner's language,
   exact count, other partitions never borrow in.
3. **Ancient provisional decays like ancient tracked work
   (AB × AD)** — most-urgent-first ordering let a >7d-overdue
   provisional item (the ignorer who never decided) fill shown
   slots and headline daily forever: exactly AD's lemons pile, in
   AB's new surface. Provisional admission now follows AD groups
   (today > tomorrow > 48h > recent overdue named; ancient counted
   in the exact total + overflow, never named in brief highlights/
   compact), and the digest stops naming it after its actionable
   window.
4. **Owner-self inference never learns a proxy's events
   (AC × Y, amplified by AB)** — `run_inference` loaded every event;
   explicitly partitioned non-self events (open or sealed) are now
   excluded, so AC's precision work plus AB's guaranteed structure
   ask slot cannot surface a proxy's patterns as the owner's
   ratification question. NULL-partition events (legacy self +
   unattributed ingestion, the normal stream) and self-subject
   events stay in. Per-subject inference is not built; partitioned
   events wait for it. Structures already derived from partitioned
   events before this fix are not retroactively withdrawn.
5. **Closure matching stays in its partition (AD × Y)** — a proxy
   capture saying "Cancelled: X" matched the owner's same-titled
   commitment (and a self capture could name a sealed partition's).
   `find_obligation_match` now scopes candidates to the source
   capture's partition (self-row ≡ NULL; unknown/other-unpartitioned
   matches nothing; no capture keeps legacy behaviour), and
   accepting a cancellation card re-checks the target partition is
   still open — sealing after the card surfaced refuses the cancel,
   mirroring shape/inbox accept.
6. **One abstention phrasing on every ask surface (AE × AA)** —
   voice ask's no-hit line now starts with AE's canonical
   "I don't have a record of that." instead of its own wording.
7. **Full brief shape-switches only to rescue protected work
   (AD × brief contract)** — AD's trim drops a far obligation the
   compact shape would keep, and the old any-drop rule then turned
   explicit `mode=full` (and general-moment default full) into
   compact, breaking `test_recall_brief_b14` (green at `5c416de`).
   Shape-switch now requires a dropped *protected*
   (today/tomorrow/recent-overdue) obligation; far drops are counted
   in overflow. Explicit `mode=full` additionally never
   shape-switches when trimming fits at all (`explicit_mode`
   threaded through REST + MCP tool callers).
8. **Cross-lane walls** (`tests/test_integration7_megaloop.py`, 5
   tests): provisional walls across walled brief (FR hedge) +
   digest + sealing; ancient provisional counted-not-named in brief
   and digest with due-today named; inference partitioned-proxy
   exclusion with unattributed control; closure partition matching
   + unknown no-match + sealed-target accept refusal; voice
   canonical abstention.

Checked and left alone: AD structure staleness (>7d evidence) vs Z
slow cadence — cadence highlights are commitment-shaped, not
inferred-structure-shaped, so AD's exclusion does not silence annual
rhythms; AC's quality cap (0.69 tentative) vs AB's reserve — junk
structures never mint ask cards, so the reserve reaches real
structures first, as AC predicted.

## Verification

- **Targeted**: lane suites (AB/AC/AD/AE) + integration-6 walls +
  subject walls: **52 passed**. Integration-7 walls: **5 passed**.
  Broader brief/escalation/inbox/inference/intelligence/voice batch:
  169 passed + the 1 shape-switch failure decision 7 fixed
  (re-run of the affected files green). Ruff clean on touched files.
- **Backend full suite**: **1336 passed, 29 skipped, 0 failed**
  (341.94s; experiment-worktree venv + `/tmp` uv shim per
  verify/BASELINE §6, so `test_lifelong_core`'s uv probe passes).
  Count check: 1291 (integration-6 with shim) + 6 (AB) + 10 (AC) +
  17 (AD) + 7 (AE) + 5 (integration-7 walls) = 1336.
- **Web full suite**: **7 files, 48 tests passed** (vitest;
  `node_modules` borrowed via symlink from the impl-t worktree,
  removed after).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.

## Caveats / remainders

- Synthetic/mock only as scoped: no Postgres run, no live model
  (AE validator unproven against a real LLM), no sim rerun — AB/AC/
  AD gate movement is predicted from c2 evidence shapes, not
  measured; cycle-3 sim is the proof.
- Digest notification and Solace wake hedge strings are English-only
  (pre-existing surface gap AB widened); brief highlights are FR/EN.
  A language-aware digest needs the owner's language threaded into
  escalation, which no lane owned.
- Claim signals feeding inference remain untagged derived data
  (Y's known remainder); partitioned *events* are excluded
  (decision 4) but a claim derived from a proxy capture can still
  corroborate an owner structure. Same for structures derived
  before decision 4.
- Pending provisional/cancellation cards from a partition sealed
  after surfacing still show their titles in the owner's Inbox;
  digest/brief/accept refuse them, but the cards are not
  auto-retired on seal (same remainder as integration-6 shape cards).
- AE's named-entity citation rule also catches general-knowledge
  answers (AE's own flagged tradeoff); watch sim correct counts.
- Nothing pushed; branch tip after this report is the
  integration-7 result.
