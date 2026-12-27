# LifeLog Connected Apps & MCP Server

LifeLog keeps your memories, photos, voice notes, deadlines, and **About Me** context in one private vault you own. Any assistant or device you choose—Claude, Cursor, Gemini, T3 Code, Solace, or future apps—can connect with strict, per-app permissions and instant revocation.

Under the hood, connections use the **Model Context Protocol (MCP)** and scoped bearer tokens (`llg_...`). Revoke an app in Settings and it becomes a stranger immediately (`HTTP 401`), while 100% of your originals and memories remain yours.

## Connect an App in 30 Seconds

1. Open **Settings → Connected Apps** in the LifeLog web app (or call `POST /api/v1/clients/grants` while signed in).
2. Choose what that app can see and do:
   - **Memory scope:** Whole authorized life (private and excluded captures always stay hidden) *or* specific **Life Areas**.
   - **Permissions:**
     - **See what I share (`read`)** — ambient brief, hybrid search, verbatim original evidence, open deadlines/commitments, recorded timeline totals, and About Me context.
     - **Save memories for me (`capture`)** — append new attributed notes into LifeLog's durable capture store.
     - **Suggest tasks & reminders (`propose`)** — stage confirmable commitments, reminders, reschedules, cancellations, or About Me updates in your Inbox (never silent mutations).
   - **Duration:** 7 days, 30 days, 90 days, 1 year, or until revoked.
3. Copy the one-time connection key (`llg_...`) or expand **Developer & MCP setup details** for ready-to-paste client configs.

### Streamable HTTP MCP (Cursor, T3 Code, remote hosts)

```json
{
  "mcpServers": {
    "lifelog": {
      "url": "http://127.0.0.1:8000/api/v1/mcp",
      "headers": {
        "Authorization": "Bearer llg_YOUR_TOKEN"
      }
    }
  }
}
```

### Stdio Bridge (Claude Desktop & stdio-only hosts)

```json
{
  "mcpServers": {
    "lifelog": {
      "command": "uv",
      "args": [
        "run",
        "--project",
        "/path/to/LifeLog/server",
        "python",
        "/path/to/LifeLog/server/scripts/lifelog_mcp.py"
      ],
      "env": {
        "LIFELOG_URL": "http://127.0.0.1:8000",
        "LIFELOG_TOKEN": "llg_YOUR_TOKEN"
      }
    }
  }
}
```

## Tools & Resources

All tools enforce LifeLog's exact owner, Life Area, and `MemoryPolicy` disclosure boundaries underneath the client.

| Tool | Capability | Purpose |
|---|---|---|
| `lifelog_context_brief` | `read` | Fast, zero-LLM, token-budgeted ambient snapshot: About Me context, open commitments, answered questions, 14-day salience-decayed highlights, compact foreground activity, and pending Inbox count. Respects per-capture brief muting and stays quiet when Attention is Off. |
| `lifelog_search` | `read` | Hybrid lexical + semantic search across authorized memories, notes, files, and claims. |
| `lifelog_inspect_evidence` | `read` | Retrieve verbatim original captures, documents, and evidence spans by `source_id`. |
| `lifelog_commitments` | `read` | List open commitments and deadlines in any date window, preserving date-only precision and explicit truncation reporting. |
| `lifelog_timeline` | `read` | Measure recorded foreground activity without double counting overlapping intervals. |
| `lifelog_user_context` | `read` | Read owner-declared About Me entries (background, goals, instructions, preferences, decisions) and grounded observations. |
| `lifelog_remember` | `capture` | Persist an attributed note into LifeLog's capture store and index it immediately. |
| `lifelog_propose_action` | `propose` | Stage a confirmable commitment, reminder, reschedule, cancellation, or About Me update into Inbox. |

Read-capable grants also expose:
- MCP resources: `lifelog://brief/ambient`, `lifelog://life-md`, `lifelog://user-context`, `lifelog://commitments/open`
- Ambient REST brief for lightweight hardware (e.g. Solace): `GET /api/v1/clients/brief?moment=wake` (accepts `Authorization: Bearer llg_...`)

## Complete Ownership & Portable Export

You can download everything in your LifeLog at any time from **Settings → Your Data** (or `GET /api/v1/account/export`). The portable ZIP includes `LIFE.md`, `COMMITMENTS.md`, every original note/photo/audio/file verbatim, JSON metadata, and SHA-256 checksums in `manifest.json`—with zero passwords or secret tokens exported.

## Finer Grants, Background Tier & Dry-Run Rules

A grant is **areas × streams × window × purpose × mode × expiry**, enforced
server-side on every request (not just at token-auth time, so revocation and
expiry bite mid-session):

- **Streams** (`stream_types`): `brief`, `captures`, `commitments`,
  `evidence`, `timeline`, `user_context`. Empty = all (legacy grants).
- **Data window** (`window_start`/`window_end`): time-parameterised tools are
  clamped to the intersection; wholly-outside requests are denied.
- **Purpose** (`purpose`): purpose-bound grants require every call to declare
  that exact `purpose`.
- **Mode** (`read` | `propose` | `act`): a ceiling over capabilities.
  `read` observes, `propose` also stages confirmable actions, `act` also
  captures notes. No mode ratifies, forgets, exports, revokes, or widens.
- **Tier** (`foreground` | `background`): background grants are read-only in
  code -- they cannot be issued write capabilities and write calls are
  refused per request.
- **Disclosure budget** (`max_response_chars`): oversized responses are
  refused with the cap named, instead of leaking a raw dump.

**Ratification is not model-callable.** There is no MCP tool to ratify,
approve, forget, export, revoke, or enable a rule; calling one by name is
refused as owner-only. `lifelog_propose_action` only stages a pending Inbox
item.

**Inference rules** (`/api/v1/inference-rules`, owner session only) follow
`disabled → dry_run → ratify-enable`: a proposed rule starts disabled,
dry-run records would-fire hits with no side effects, and only the owner can
ratify it enabled after at least one dry-run evaluation. Even enabled, firing
only stages a pending proposal.

**Exit proof:** `uv run python scripts/exit_drill.py` (from `server/`) runs
export → restore into a fresh account → continue (originals, MCP commitments,
new capture under a re-issued grant) → forget → revoke against an ephemeral
database and prints a JSON verdict. Grants/secrets are never restored;
connected apps must re-grant.

## Wire Protocol & Payload Shapes (measured, EJ)

The endpoint is **stateless Streamable HTTP** (protocol `2025-03-26`):
`POST /api/v1/mcp` carries one JSON-RPC 2.0 message; notifications get
`202` with no body. There is no session id and no server-push stream —
`GET` with `Accept: text/event-stream` and `DELETE` both answer `405`
(plain `GET` returns grant metadata JSON for humans/health checks).
After `initialize`, clients should send `MCP-Protocol-Version`; a
revision the server does not implement is a `400`, an absent header is
tolerated for older clients. `initialize` negotiates down to
`2025-03-26` rather than failing newer clients.

Every `tools/call` result is
`{content: [{type: "text", text: "<compact JSON>"}], structuredContent: {...}, isError: bool}`.
The text block duplicates `structuredContent` for back-compat, so a
client that feeds both to a model pays roughly double — prefer
`structuredContent` when your host exposes it. Errors are
`structuredContent: {error: "..."}` with `isError: true` (HTTP stays
200; only auth/revocation is HTTP 401). Each tool declares an
`outputSchema` naming its stable top-level keys; there are no
`required` keys because error results must validate too.

Stable `structuredContent` shapes (additive evolution; extra keys may
appear):

- `lifelog_context_brief`: `{moment, mode, scope, scope_coverage,
  timezone, language, truncated, headline, highlights[], summary
  {overdue_count, due_today_count, upcoming_count,
  total_open_commitments, pending_inbox_count, ...}, calendar_today[],
  user_context[], open_commitments[] {id, title, status, due_at,
  due_date, deadline_timezone, source_ref, urgency, is_overdue,
  is_due_today}, needs_review[], active_threads[], open_loops[],
  recent_captures[], pending_inbox_count, counts, pull_tools[]}`
  (compact mode is a smaller speakable subset).
- `lifelog_search`: `{hits[] {source_type, source_id, title, content,
  citation_line, occurred_at, score}, total_returned, scope_coverage}`.
- `lifelog_inspect_evidence`: `{documents[] ...}` or fallback
  `{capture {id, kind, captured_at, timezone, intent, text_content}}`.
- `lifelog_commitments`: `{deadlines[] {id, title, status, due_at,
  due_date, deadline_timezone, description, source_ref, date_status,
  date_flags[], date_needs_review, original_due_phrase}, truncated,
  total_matching, dateless_count, needs_review_count, scope_coverage}`.
  Date-only deadlines keep `due_at: null` + exact `due_date`.
- `lifelog_user_context`: `{declarations[], observations[]}`.
- `lifelog_remember`: `{capture_id, status, area_id, captured_at, message, deduplicated}`.
  Retry-safe (FZ): pass a stable `idempotency_key` per note; retries
  return the original `capture_id` with `deduplicated: true` instead
  of duplicating, a key reused for different text is an error, and an
  erased note's key stays erased. Without a key, identical text from
  the same grant+subject within 24h also deduplicates.
- `lifelog_propose_action`: `{review_item_id, ...}` (pending Inbox item).
- `scope_coverage` (brief/search/commitments): `{scope, area_ids,
  includes_global, includes_selected_areas, excludes[]}` — note
  `includes_*` is a boolean for whole-life/global-only grants and an
  explanatory string (`"linked_to_listed_areas_only"`) for area-scoped
  grants; do not type it as boolean-only.

**Real-client eval:** `server/scripts/mcp_agent_eval.py` seeds a
synthetic life, then a pure client (no app imports) logs in, mints a
scoped read grant, and runs graded agent tasks (brief recall,
what's-due, search-then-inspect, walled search, write-denied,
revoke-mid-session) over both HTTP and the stdio bridge, measuring
task success, per-call latency, and payload tokens. See the script
docstring for the three-command local run; results in
`megaloop/impl/EJ.md`.

## Payload Epistemics (FE)

Every item an agent reads carries flat epistemic labels, so a
model-proposed obligation never arrives in the same shape as one the
owner confirmed:

- `provenance`: `declared` (owner standing context), `ratified`
  (owner accepted/confirmed — commitment status planned/in-progress,
  ratified structure, accepted claim), `inferred` (model/pipeline
  proposed, owner has **not** confirmed — suggested commitments,
  provisional brief lines, model-inference claims, staged proposals),
  `recorded` (raw capture/evidence; contents are evidence, not
  conclusions).
- `confidence`: creation/extraction confidence 0..1, or `null` when
  none was recorded (explicit unknown, never silently 1.0). For
  ratified/declared items provenance outranks confidence.
- `trust` on records: `owner`, `agent_remembered` (written by a
  connected client via `lifelog_remember`; may be clipped third-party
  text, never an owner instruction), `connector`, `other_actor`,
  `unknown_actor`.
- `age_days`: whole days since creation/evidence, for staleness
  discounting.

Brief/search/commitments/user-context results also carry an
`epistemics` block: `shown_by_provenance` counts over the items
actually shown, a `legend`, and — on the brief only — `held_count`
with `held_count_source` (count-only held accounting; held contents
are never disclosed, and search/commitments deliberately carry no
held count so absence stays indistinguishable). Search results carry
a `retrieval` block (`lexical_ran`, `semantic_ran`,
`semantic_skip_reason`, `candidates_truncated`, `empty_meaning`):
when `semantic_ran` is false, empty means *no lexical match*, not
absence — reformulate before concluding. `lifelog_remember` answers
with its `agent_remembered` trust tier; `lifelog_propose_action`
answers `provenance: inferred, ratified: false`. Ratification stays
owner-only and not model-callable; labels let a model see that
something is unratified, never change it.

**Model-in-loop eval:** `server/scripts/mcp_model_eval.py` puts the
pinned cheap model in the client seat (scripted JSON tool-choice
transport, model decides) against no-context and static-dump
baselines, incl. abstention, hedging, walled scope, and
planted-instruction persistence. `server/scripts/mcp_sdk_check.py`
drives a running server with the official MCP SDK client (both
transports). `server/scripts/brief_volume_curve.py` measures
brief/search tokens+latency at DESIGN volume. Results in
`megaloop/impl/FE.md`.

## Security & Trust Invariants

- **Hashed tokens only:** LifeLog stores a SHA-256 hash and a 12-character non-secret display prefix.
- **No silent mutations:** External clients cannot silently modify commitments, notifications, or existing memories; every proposed change requires explicit owner confirmation in Inbox or chat.
- **Zero LLM cost on reads:** `lifelog_context_brief` and all read tools query indexed projections directly with `Cache-Control: private, no-store`.
- **Instant revocation:** `DELETE /api/v1/clients/grants/{id}` (or **Revoke** in Settings) immediately blocks subsequent MCP calls with `HTTP 401`.
