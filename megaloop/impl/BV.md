# BV — proving / merge pack refresh (integration-12 tip)

Base: `04a7d3b` (INTEGRATION-12, BN–BS). Branch `mega/impl-bv`.
Local/synthetic only; nothing pushed, no fetch performed. Inputs:
`megaloop/CLOSENESS.md` (workspace, not in repo),
`megaloop/impl/INTEGRATION-11.md`, `INTEGRATION-12.md`,
`docs/PROVING_RUN.md`, `docs/MERGE_EXPERIENCE_2026-12-24.md`.

## 1. One-command proving check — was broken at tip, fixed

Fresh-copy run (`git archive HEAD` → `/tmp/bv-fresh`, no `.pilot`,
no docker; interpreter borrowed via `LIFELOG_PYTHON` from
`loop-wt-c/server/.venv` because a fresh archive has no venv):

```
python3 scripts/proving.py check --mode local
```

First run at `04a7d3b`: **FAIL 9/10** — `POST /clients/grants`
returned 403. Cause: whole-life grants (`scope_all_areas`) and full
account export now require step-up password confirmation
(`X-LifeLog-Step-Up-Password` header; a session token alone must not
mint either), and `scripts/proving.py` predated that. The product
behavior is the intended one; the script was stale.

Fix in this lane (`scripts/proving.py`): send the step-up header on
grant creation and export; added four probes so the one command
covers the current surfaces — recall abstention
(`POST /voice/ask`, no-record question must answer "I don't have a
record of that"), ratify-card surface
(`GET /inference/structures`), notification ledger
(`GET /notifications/ledger`), and forget (synthetic commitment
create → DELETE → GET 404; note this leaves a content-free
tombstone + audit rows on a docker pilot account).

Re-run from the fresh copy with the fixed script: **PASS 18/18**
(local mode). Honest limits of local mode, unchanged: schema from
`create_all` (92 tables), **not** Alembic; no Redis/worker/web/iOS;
`/health/ready` degraded (redis unreachable, storage low_space on
tmpfs); `photo_reading_available=False`, `llm_configured=False` —
board photos would fail loudly in the Inbox in this configuration.
Local mode proves API seams boot and behave; it does not prove
migrations, worker, phone sync, OCR/vision, or any live model.

Also run: `server/scripts/exit_drill.py` → exit 0, `ok: true`
(export → restore → continue, forget + cascade, revoke,
source-erase all true; grants not restored = 1). Full backend/web
suites were not re-run in this lane; INTEGRATION-12 records
1598 passed green-equivalent (1 load-timeout flake, probe passes
direct) + web 65/65 at this same base tip.

## 2. Real-device checklist (<30 min) — `docs/PROVING_RUN.md` updated

Steps 0–9 budget 26 min; step 10 optional (+5). Changes from the
prior version:

- **iOS uncompiled warning up front**: Swift at this tip merged
  uncompiled (no Xcode in the build environment). First Xcode build
  may fail before step 1; that restarts the run from step 0, or the
  run proceeds web/API-only with step 4 (reminder/push on phone)
  marked NOT RUN and the run recorded as partial.
- Step 0: optional DeepSeek step — set `DEEPSEEK_API_KEY` in
  `.pilot/config.env` (default model `deepseek-flash`) to exercise
  nightly inference/adjudication; without a key those paths
  stub/abstain by design and the core loop still proves. A live
  cheap-model call is otherwise unmeasured; record usage, never the
  key.
- Step 4 unchanged in substance: reminder must reach the phone
  (`awaiting_phone_sync → synced_to_phone`, ledger shows sync). No
  APNs; phone must open/sync, and that limit must be visible, not
  silent.
- New step 6: recall abstention (no-record question abstains
  plainly; a real captured item still answers with source ref —
  false abstention also counts as a finding).
- New step 7: ratification card — choice format with
  evidence/runner-up; defer/dismiss must decide nothing (silence is
  not consent; brief must not state an unratified proposal as fact).
  NOT RUN is an acceptable recorded outcome on a fresh account with
  no card yet.
- Steps 8–9: revoke (204 then 401 immediately), export (step-up
  header now in the curl examples; grants/secrets absent from ZIP),
  then forget one item and confirm it leaves brief, workload,
  ledger, and a second export.
- Homework-photo core (steps 1–3, 5) unchanged: synthetic board,
  phone away 5 min, Inbox reading checked before accept (wrong date
  = FAIL even if correctable), brief lines traceable to the photo.

Not yet done by anyone: this run on a real phone/server with real
OCR/vision. That remains the open measurement.

## 3. Merge pack vs prod-refactor / experience

Measured at `04a7d3b` against local refs (no fetch; re-measure at
merge time):

| Base | Ref | Ahead | Behind | Diff |
|---|---|---|---|---|
| `origin/prod-refactor` | `c55602e` | 215 (140 non-merge, 75 merge) | 0 | 447 files, +99,633/−3,371 |
| `experiment/experience-2026-12-24` | `35b5d39` | 132 (80 non-merge, 52 merge) | 0 | 384 files, +73,063/−3,009 |
| local `prod-refactor` | `22d42d1` | 230 | 0 | 725 files, +169,079/−4,585 |

Both named bases are ancestors of HEAD, so either merge is a
fast-forward **if the target ref has not moved since these local
refs were recorded** — verify with a fetch first; the local
`prod-refactor` branch and `origin/prod-refactor` point at different
commits, so state explicitly which one is the merge target.
Diff vs `origin/prod-refactor` by area: server 335 files (incl.
106 test files, 19 alembic), web 40, megaloop 39 (reports), ios 14,
docs 14, scripts/README/AGENTS/.gitignore/.env.example 1 each.
`docs/MERGE_EXPERIENCE_2026-12-24.md` describes the experience-era
subset only (80 commits at pack time); it does not cover the
megaloop cycles and should not be reused as the PR description
without the INTEGRATION-4…12 reports.

### Migrations 044–059 (single linear chain, head 059)

044 primary alert device + ledger version · 045 inferred structure ·
046 FTS `english`→`simple` · 047 open loops · 048 actor/subject
attribution · 049 grant broker + inference rules · 050 ask ledger ·
051 forget tombstones · 052 pairing sessions · 053 cost controls ·
054 ask ledger map surface · 055 ask ledger snapshot · 056 lineage
perf (indexes + epoch triggers) · 057 subject partitions · 058
session revocation + device binding · 059 derived subject tags.
Every revision defines `downgrade()`. Chain evidence: AW script on
ephemeral PostgreSQL 16.2 — empty → 057 → 059 (058 backfill + 059
columns asserted), downgrade 059→058→057 with rows intact,
re-upgrade, downgrade-to-base, all rc=0 (INTEGRATION-11/12; this
run caught and fixed a 059 FK bug and a 056 downgrade bug that
SQLite hid). Not evidence: production compose image/version, or a
lived database at volume.

### Rollback

- Code: revert to the pre-merge ref (fast-forward merge ⇒ reset the
  target branch to its recorded pre-merge commit; nothing here is
  pushed yet, so this is still free).
- Data: **back up the pilot/prod DB before the first migrate to
  059**; rollback of a lived DB is restore-the-backup. Alembic
  downgrades exist and are chain-tested on seed-scale data, but
  several migrations drop columns/tables (045 structures, 051
  tombstones, 057 partitions, 059 tags) — downgrading discards
  data written under the new schema and is not a substitute for the
  backup. Export ZIPs taken pre-merge remain importable as a second
  path (grants/secrets are never in them, by design).
- Clients: iOS build is uncompiled at this tip; do not roll the
  phone client forward until it builds and step 4 passes. Web and
  API move together (step-up headers, grant shapes).

## 4. Reviewer evidence pack index

Paths are in-repo unless marked *(workspace)* = under
`~/workspace/lifelog/megaloop/`, not committed to this repo.
Numbers are as recorded in those documents; methods and limits are
in the documents themselves.

**Simulation**
- `sim/RESULTS-c5.md` *(workspace)* — 30d typical, seed 42, code
  `694216d` (integration-10). Recorded gate outcomes include facet
  F1 and brief-due-recall below their thresholds on most personas,
  push S1 recall below 1.0 on 3/5, unanswerable-question
  hallucinations 2/persona on 4/5; S1 silent failures 0 on 5/5.
  Ignorer/hostile not run in c5. This predates integration-11/12
  lanes (recall gate, ignorer lead alerts, extraction/adjudication
  changes); no sim at the current tip exists yet.
- `sim/RESULTS-c6-rigor.md` *(workspace)* — multi-seed, fluent-bad,
  ignorer/hostile/rubber-stamp/tired actors, shared-device faults,
  365d churn, same code tip as c5; labelled adversarial/directional
  (fallible stand-in models), not a precision measurement.
- c7: **not landed** as of this writing — run directories/logs
  exist under `sim/runs/c7-*` *(workspace)*, no `RESULTS-c7.md`.
  When it lands, it is the first sim covering integration-11/12
  behavior; until then, lane test suites are the only evidence for
  those changes. (Placeholder: add c7 code tip, matrix, and gate
  table reference here on landing; do not quote partial logs.)

**Experimental arms (agent-as-model, seed 42, 1 seed)**
- `experimental/BA.md`, `BC.md`, `BD.md`, `BE.md` *(workspace)* —
  arm A (event log + clusters): proposed precision 0.42–0.60 vs
  pipeline 0.17–0.28, QA 9/9, hallucinations 0. Arm B (A + cheap
  seed): mean F1 0.915, proposed precision 0.697, ~932 tok/day;
  causality vs worker variance not established (BD repeats moved
  precision +0.21–0.25 by verbosity alone). Arm D (cheap only):
  F1 0.847 at ~195 tok/day, QA 5/18. Workers were frontier-class
  agents; cheap-model quality is unmeasured in every arm.

**Audit**
- `experimental/LLM-AUDIT.md` *(workspace)* — 26 subsystems,
  verdicts from BH–BL + BC/BD/BE; BH/BJ/BK/BL are author-worker
  (ceilings), BC/BD fresh-worker. Cycle-12 lanes BN–BS implement
  its ranked list; INTEGRATION-12 records the cross-lane seams
  found and fixed, plus remainders (unwired schedulers for
  BN/BQ/BR/BP paths, 29 strict-xfail unmeasured-row packs in BS).
- `megaloop/verify/PACKS-c3.md` — adversarial packs A–F + redteam
  RT-01…20 at cycle 3; 3 S1s found and fixed in-lane, RT-17 not
  run, residuals listed.
- `megaloop/verify/AW.md` — PG migration proof, cost bill, MCP
  surface evidence (in-process ASGI, not a real MCP client).

**Front-door audit**
- `ux/REAUDIT-c11.md` *(workspace)* + `megaloop/impl/AX-front-door.md`:
  burned 6 · partial 21 · remaining 3 of 30 (c7 grading was
  4/19/7). Remaining: iOS School gate (4), timetable CRUD (19),
  iOS collector homework (21) — two of three phone-blocked.
  "Partial" means the front door changed and a tax remains
  elsewhere; 21 of 30 items are in that state.

**Costs** (shadow pricing; sim LLM spend was $0)
- AW cost bill (c5 artifacts): fixed interpretation overhead 9,497
  tokens/clip before evidence; cheap tier $0.080–0.117/persona-month
  at sim volumes, $0.007–0.011 per correct structure; brief tokens
  p50 196–255, latency p50 262–424ms under contention.
- BE pricing: lean off-peak $0.012–0.037/persona-day typical
  ($0.37–1.11/mo), power persona $0.078/day; prices
  secondary-sourced, provider latency/tokens unmeasured.
- No real-provider token ledger exists yet; a proving run with a
  key (step 0 optional) would produce the first one.

**Known unmeasured / unproven at this tip** (from INTEGRATION-11/12
and CLOSENESS): real OCR/vision, live cheap-model quality
(extraction, adjudication, stakes, mapping, paraphrase), iOS
compilation and phone sync, APNs, production-image PG migration,
lived-database volume, sim at integration-12 tip (c7 pending),
scheduler wiring for BN/BQ/BR/BP paths (defaults fail-closed).

## Files changed in this lane

- `scripts/proving.py` — step-up headers; abstain/ratify/ledger/
  forget probes.
- `docs/PROVING_RUN.md` — checklist refresh (§2 above).
- `megaloop/impl/BV.md` — this report.
