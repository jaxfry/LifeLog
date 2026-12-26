# AW — proof debts (cycle 11, lane AW)

Code: `mega/impl-aw` on integration-10 `694216d`. Local/synthetic only.
Closes CLOSENESS blockers: PG 058 "SQLite only", evidence-rigor
(no cost bill, MCP zero sim). Scripts/tests committed in this lane;
numbers below are measured, assumptions labelled.

## 1. PG migration 058 re-proof — PROVEN on real Postgres

Ephemeral PostgreSQL **16.2 + pgvector** via `pgserver` pip package
(no docker/system PG in VM; script also accepts `AW_PG_URL`).
`server/scripts/aw_pg_migration_proof.py`, 24/24 assertions pass:

| Step | Result |
|---|---|
| upgrade empty → 057 (full 60-revision chain) | rc=0 |
| seed data-bearing rows (2 users, 3 devices, 2 refresh tokens, 4 raw_logs incl. multi-extension + duplicate ext rows + no-history device) | ok |
| upgrade 057 → 058 head | rc=0; `token_version=0` all users, `revoked_reason` NULL, multi device backfilled `["ext-alpha","ext-zeta"]` (sorted, deduped), single `["ext-alpha"]`, no-history `[]`, column type **jsonb**, post-upgrade insert gets server_default `[]` |
| downgrade 058 → 057 | rc=0; all three columns gone, all rows intact (2/4/2/4) |
| re-upgrade → 058 | rc=0; backfill re-derived identically |
| downgrade head → base (full chain down) | rc=0 **after fix below** |

**Bug found by this proof (PG-only, SQLite-invisible):** 056's downgrade
dropped functions as `DROP FUNCTION IF EXISTS name() CASCADE`, but
`lifelog_capture_unprocessable(captures)` and
`lifelog_bump_lineage_epoch(uuid)` take arguments, so the drops silently
no-opped and 006's `DROP TABLE captures` failed on the dependent
function. Full-chain PG downgrade was broken before this lane. Fixed
downgrade-only in `056_lineage_perf.py` (full signatures; upgrade path
untouched, safe for already-applied DBs). A second failure during the
run was a seed artifact (duplicate `payload_hash` vs a re-created unique
index), fixed in the script, not a migration bug.

Timings (wall, import-dominated, contended VM): chain up ~41–66s,
058 up ~21–30s, 058 down ~14–29s, full down ~46s. Re-run:
`cd server && uv pip install pgserver && python scripts/aw_pg_migration_proof.py`

## 2. Cost/latency bill (sim c5, 30d typical, seed 42)

`server/scripts/aw_cost_latency_bill.py <run-dir>` over
`megaloop/sim/runs/c5-30d-typical` artifacts. Brief tokens/latency are
harness-measured (3 streams contended, so latency is an upper bound).
Sim LLM is a deterministic stand-in → actual LLM spend in-sim **$0**;
interpretation is shadow-priced at repo tier anchors
(`cost_controls.TIER_RATES`: cheap $0.10/$0.40, mid $0.50/$2,
frontier $2/$10 per 1M in/out).

Measured fixed interpretation overhead per clip (tiktoken via
`app.services.ai.count_tokens`, 2026-12-26): instructions **2,056** +
Interpretation schema **3,345** + tool allowance **4,096** (the code's
own `estimated_input` formula) = **9,497 tokens before any evidence**.
Assumptions (flags, sensitivity below): evidence 600 tok/clip, output
800 tok/clip, 1 interpretation run per accepted clip (upper bound;
coalescing lowers it).

| Persona | Brief tok p50/p95/max | Brief lat ms p50/p95/p99 | Clips/d | Events/d | Correct/proposed (prec.) | Cheap $/mo | Mid $/mo | Frontier $/mo | Cheap $/correct | Frontier $/correct |
|---|---|---|---|---|---|---|---|---|---|---|
| p1 student | 255/297/297 | 424/810/821 | 2.90 | 19.9 | 12/49 (0.18) | 0.117 | 0.587 | 2.49 | 0.0096 | 0.204 |
| p2 nurse | 212/296/298 | 386/841/1000 | 2.47 | 24.2 | 9/29 (0.17) | 0.100 | 0.499 | 2.12 | 0.0109 | 0.232 |
| p3 freelancer | 208/272/285 | 321/576/582 | 2.20 | 26.6 | 11/39 (0.21) | 0.089 | 0.445 | 1.89 | 0.0080 | 0.169 |
| p4 parent | 203/218/239 | 288/476/487 | 1.97 | 25.5 | 11/25 (0.28) | 0.080 | 0.398 | 1.69 | 0.0071 | 0.151 |
| p5 retiree | 196/223/236 | 262/394/472 | 2.23 | 15.1 | 11/34 (0.24) | 0.090 | 0.452 | 1.92 | 0.0081 | 0.172 |

Sensitivity: evidence 2,000 + output 2,000 tok/clip → cheap
$0.12–0.17/mo, $/correct $0.011–0.016. Even 10× clip volume at cheap
tier ≈ $1/mo. **Cost is not the constraint at sim volumes; the fixed
9.5k-token overhead is 94% of input** — prompt/schema slimming or
prefix caching is the only lever that matters, and cost-per-correct is
dominated by proposed precision (0.17–0.28), not price: fixing
precision halves $/correct, halving tokens saves ~6% of input cost.
Brief latency p50 262–424ms contended; brief tokens brush the 300 gate
for student/nurse (p95 296–297) as c5 already flagged.
Not measured: real provider latency/tokens, embedding, STT/vision,
recall/voice interactive spend, synthesis. Interpretation runs for
non-clip dirty scopes would raise the clip-based bound.

## 3. MCP surface sim evidence — PASS at persona scale

`server/tests/test_aw_mcp_sim_evidence.py` (1 passed, 193s under
contention): 90 captures across family/work/health areas + private
diary, per-area canaries, commitments per area.

- Family read grant: `tools/list` advertises brief/search, **not**
  remember/propose; brief contains family canary+commitment, **zero**
  work/health/private canaries; search "family plan" hits, search for
  each walled canary = **0 hits**; `lifelog_remember` call denied
  (`isError`); no token → 401, garbage token → 401.
- Revoke → brief, search, and tools/list all **401 immediately**.
- Independent work grant unaffected by family revoke; its brief sees
  work only, no family/private.
- Latency in-process (SQLite, contended, first call): brief 4,085ms,
  search 602ms at 90 captures. Brief latency at scale is a watch item —
  c5 harness brief p50 was 262–424ms on PG-backed sim, so this is
  likely SQLite+contention, but nobody has measured MCP brief latency
  uncontended on PG. Named debt, not hidden.

## Remaining debts (honest)

- PG proof is ephemeral 16.2, not the production compose image/version;
  data volume is seed-scale, not a lived DB.
- Cost bill is shadow pricing on stand-in sim; no real-provider token
  ledger exists yet (AIUsage rows would close this on a proving run).
- MCP evidence is in-process ASGI, not a real MCP client over HTTP.
