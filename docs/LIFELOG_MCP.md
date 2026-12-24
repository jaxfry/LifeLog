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

## Security & Trust Invariants

- **Hashed tokens only:** LifeLog stores a SHA-256 hash and a 12-character non-secret display prefix.
- **No silent mutations:** External clients cannot silently modify commitments, notifications, or existing memories; every proposed change requires explicit owner confirmation in Inbox or chat.
- **Zero LLM cost on reads:** `lifelog_context_brief` and all read tools query indexed projections directly with `Cache-Control: private, no-store`.
- **Instant revocation:** `DELETE /api/v1/clients/grants/{id}` (or **Revoke** in Settings) immediately blocks subsequent MCP calls with `HTTP 401`.
