# EJ — MCP real client + agent-task metric (panel R18)

Worktree `~/workspace/lifelog/mega-impl-ej`, branch `mega/impl-ej`,
base `56c3169` (integration-28). Local/synthetic, nothing pushed.
Gate **0/20** (no sim/reviewers/full suite, per lane scope).

**Board one-liner:** EJ: real MCP client over HTTP+stdio vs local
uvicorn (synthetic 61-capture/3-area life, scoped read grant):
16/16 agent tasks pass incl. walled search + revoke-mid-session on
both transports, median call 25.8ms/p95 105ms, wire tokens −14%
after conformance fixes (SSE GET 405, protocol-version 400,
outputSchema, compact text); gate 0/20.

Context: R18 scored MCP "in-process ASGI only, no real
client/agent-task metric". AW proved walls through
`httpx.ASGITransport` in the test process — no socket, no separate
server, no client handshake, no task-level success/latency/token
numbers an external agent would actually pay.

## What shipped

- **`server/scripts/mcp_agent_eval.py`** — three-process wire eval.
  `seed` (only subcommand importing app code; fresh SQLite only,
  refuses existing DB, state file 0600) builds a synthetic life:
  61 captures across family/work/health + private, canaries per
  area, a shared term (`quokka`) present in granted + walled +
  private records, one due-tomorrow commitment per area. `run` is a
  pure client (no app imports): owner login + scoped read-only grant
  mint over HTTP, then a deterministic tool-using agent over **both**
  transports — Streamable HTTP JSON-RPC over TCP with spec headers
  (`Accept: application/json, text/event-stream`,
  `MCP-Protocol-Version` after negotiate-down from client-offered
  2025-06-18) and the stdio bridge subprocess
  (`scripts/lifelog_mcp.py`, NDJSON, Claude Desktop shape).
  Graded tasks (repeat ×3 HTTP): brief recall, what's-due
  (exact title + date-only `due_date`), search-then-inspect-evidence
  (2-step chain, verbatim check), walled search (3 canaries → 0
  hits), write-denied on read grant, stdio brief + what's-due, and
  **revoke-mid-session** (owner DELETE while both transports live →
  HTTP 401 and stdio `-32001` immediately). Every call measured:
  wall latency, bytes, payload tokens (tiktoken cl100k_base, labelled;
  chars/4 fallback), split wire-total vs structuredContent-only.
  No LLM in the loop: "agent" = scripted planner, "tokens" = payload
  tokens an agent would ingest. Secrets never printed.
- **Wire conformance fixes the baseline probe exposed**
  (`app/api/mcp.py`, `app/services/mcp_server.py`,
  `scripts/lifelog_mcp.py`):
  1. `GET /mcp` with `Accept: text/event-stream` returned **200
     metadata JSON** to a client opening the server-push stream;
     stateless spec answer is **405** (auth first, plain GET keeps
     metadata). DELETE already 405.
  2. `MCP-Protocol-Version` header was ignored; unimplemented
     revision now **400** JSON-RPC error, absent header tolerated.
  3. No `outputSchema` on any tool → declared for all 8, naming
     stable top-level keys, **no `required`** (error results are
     `{error}` and strict clients validate structuredContent even
     for isError — required success keys would fail honest refusals).
     `scope_coverage.includes_*` typed `boolean|string` (measured
     polymorphic: bool whole-life, `"linked_to_listed_areas_only"`
     scoped — a boolean-only client type would break).
  4. Text block duplicated structuredContent pretty-printed
     (`indent=2`) and the stdio bridge re-serialized with spaces:
     brief cost 2,960 wire tokens vs 1,375 structured (2.15×), stdio
     3,197 for the identical payload. Both now compact.
- **`docs/LIFELOG_MCP.md`** — new "Wire Protocol & Payload Shapes
  (measured, EJ)" section: stateless transport contract, result
  envelope, error shape, per-tool stable structuredContent keys,
  scope_coverage polymorphism, eval how-to.
- **`server/tests/test_ej_mcp_real_client.py`** — subprocess test
  (seed → uvicorn on ephemeral port → eval run, repeat ×2) asserting
  12/12 tasks, revoke checks exact, conformance probes
  (405/405/400, negotiate-down, outputSchema, write tools hidden),
  measured fields sane, wire > structured tokens (duplication
  pinned), no secrets on stdout; plus estimator/shape unit test.
  Absolute latency deliberately not asserted (shared-VM load).

## Measured (synthetic, repeat ×3, 31 calls, 16 tasks)

| Metric | Baseline (pre-fix) | Final |
|---|---|---|
| Task success | 16/16 | **16/16** |
| Call latency median / p95 / max | 104 / 600 / 1798 ms | **25.8 / 105 / 230 ms** |
| Wire tokens (all calls) | 21,607 | **18,555 (−14%)** |
| Structured tokens | 8,236 | 8,260 |
| Brief wire tok (http / stdio) | 2,960 / 3,197 | **2,413 / 2,413** |
| What's-due wire tok | 561 | 460 |
| Search wire tok | 502 | 416 |
| tools/list tok (6 read tools) | 1,050 | 1,522 (+outputSchema) |
| GET SSE / DELETE / bad-version | 200 / 405 / ignored | **405 / 405 / 400** |

Latency caveat: baseline ran under heavier shared-VM load (server
boot alone took ~33s of polling); treat latency as order-of-magnitude
(tens of ms median warm, brief ~106ms median — the expensive tool),
not a speedup claim. Token counts are deterministic and comparable.
Per-task final (median of repeats): brief recall ~126ms/2,413 tok,
what's-due ~38ms/460, search+inspect ~75ms/616, walled search
~74ms/564, write-denied 11ms/59, revoke-mid-session 29ms/42.
Wire still ≈2.2× structured on tool calls (text+structured
duplication is spec back-compat); clients should ingest
structuredContent only — now documented. tools/list +472 tok/session
is the outputSchema price; it amortizes after ~1 brief call.

## Tests (targeted, D7)

Runner `experiment/server/.venv/bin/python -m pytest` from `server/`.

- New `tests/test_ej_mcp_real_client.py`: **2 passed** (33s;
  three real processes).
- Neighbours AW + grant-broker: passed within
  `test_aw_mcp_sim_evidence + test_mcp_and_agency +
  test_grant_broker_exit` = **13 passed, 1 failed** — the failure
  (`test_scoped_mcp_server_enforces_privacy_capabilities_and_revocation`,
  "Junebug" trimmed from a 3000-char wake brief) **reproduces
  identically on clean base 56c3169** (verified in a throwaway
  worktree): pre-existing date-dependent brief-trim, not EJ.
- Ruff on touched files: clean.

No sim, no reviewers, no full suite. Gate remains **0/20**.

## Residuals

- No official MCP SDK client tested (package not in the venv;
  adding a dependency for the harness was out of lane scope). The
  client is spec-shaped (headers, negotiate-down, notifications
  202, NDJSON stdio) and now returns the 405s SDK stream handling
  expects, but a Cursor/Claude Desktop smoke against a real install
  is still owed before claiming third-party-host proof.
- Agent is a scripted planner, not a model: task success measures
  the surface (can the right facts be retrieved, walls hold, revoke
  bites), not model tool-choice quality. A model-in-loop variant
  can reuse the same tasks/grader; token accounting already splits
  wire vs structured for that bill.
- Batch JSON-RPC (pre-2025-06-18 clients) still 422s (payload typed
  dict); Origin-header DNS-rebinding validation not added (would
  need a web-client compatibility pass). Both noted, neither probed
  by a real client yet.
- Brief is the latency/token whale (~106ms, 1,384 structured tok at
  max_chars=4000 on a 61-capture life); compact/wake mode exists —
  agent hosts should default to it for ambient use.
- Pre-existing base failure above (Junebug brief trim) wants its
  own lane; it will also bite any integration run today.
