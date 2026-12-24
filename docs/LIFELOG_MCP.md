# LifeLog MCP Server & Scoped Personal Context

LifeLog is built on a simple principle: **thick substrate, thin ontology, wide agency, hard edges**.

Your memories, photos, recordings, passive device context, deadlines, and standing preferences live in one owner-controlled store. Any AI assistant or device you authorize—Claude, Cursor, Gemini, T3 Code, Solace, or future agents—can plug into that context through the **Model Context Protocol (MCP)** behind scoped, revocable bearer tokens (`llg_...`). Revoke a token and that client is immediately a stranger again (`HTTP 401`), while 100% of your memories, provenance, and files remain yours.

## Connect an MCP Client in 30 Seconds

1. Open **Settings → Connected AI (MCP)** in the LifeLog web app (or call `POST /api/v1/clients/grants` while signed in).
2. Choose:
   - **Memory scope:** Whole authorized life (private and excluded captures always stay hidden) *or* specific **Life Areas**.
   - **Capabilities:**
     - `read` — ambient brief, hybrid search, verbatim original evidence, open deadlines/commitments, recorded timeline totals, and owner-declared context.
     - `capture` — append new attributed notes into LifeLog's durable capture pipeline.
     - `propose` — stage confirmable commitments, reminders, reschedules, cancellations, or standing preferences in your Inbox (never silent mutations).
   - **Expiration:** 7 days, 30 days, 90 days, 1 year, or no expiration.
3. Copy the one-time token (`llg_...`) and paste either config below.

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
| `lifelog_context_brief` | `read` | Fast, zero-LLM, token-budgeted ambient snapshot: owner-declared context, open commitments, active return threads, recent captures, and pending Inbox count. Stays quiet when Attention is Off. |
| `lifelog_search` | `read` | Hybrid lexical + semantic search across authorized memories, notes, files, and claims. |
| `lifelog_inspect_evidence` | `read` | Retrieve verbatim original captures, documents, and evidence spans by `source_id`. |
| `lifelog_commitments` | `read` | List open commitments and deadlines in any date window, preserving date-only precision and explicit truncation reporting. |
| `lifelog_timeline` | `read` | Measure recorded foreground activity without double counting overlapping intervals. |
| `lifelog_user_context` | `read` | Read owner-declared goals, preferences, decisions, and grounded observations. |
| `lifelog_remember` | `capture` | Persist an attributed note into LifeLog's capture store and index it immediately. |
| `lifelog_propose_action` | `propose` | Stage a confirmable commitment, reminder, reschedule, cancellation, or preference into Inbox. |

Read-capable grants also expose MCP resources:
- `lifelog://brief/ambient`
- `lifelog://user-context`
- `lifelog://commitments/open`

## Security & Trust Invariants

- **Hashed tokens only:** LifeLog stores a SHA-256 hash and a 12-character non-secret display prefix.
- **No silent mutations:** External clients cannot silently modify commitments, notifications, or existing memories; every proposed change requires explicit owner confirmation in Inbox or chat.
- **Zero LLM cost on reads:** `lifelog_context_brief` and all read tools query indexed projections directly with `Cache-Control: private, no-store`.
- **Instant revocation:** `DELETE /api/v1/clients/grants/{id}` (or **Revoke** in Settings) immediately blocks subsequent MCP calls with `HTTP 401`.
