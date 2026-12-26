# LifeLog

LifeLog exists so you can **stop remembering things without worrying
that they'll be forgotten**. Photograph the board, put your phone away.
LifeLog keeps the original safe, reads what matters, shows you its
reading before it tracks anything, reminds you when it matters — and
says so plainly when a reminder can't reach your phone or a photo
couldn't be read. Silence is the one unforgivable failure: anything
LifeLog couldn't do becomes a visible Inbox item with a way out, never
limbo. Apps, devices, and AIs you choose (Solace, MCP clients) can start
already knowing what's due, under scoped, revocable grants — the vault
and the dashboard serve that trust, not the other way round.

- [The experience contract (2026-12-24)](docs/EXPERIENCE_2026-12-24.md) — the thesis, the guarantees, required config, known limits.
- [Real-device proving run](docs/PROVING_RUN.md) — <30 min, pass/fail per step: photograph a board, phone away, accept, reminder, brief + source, revoke, export. Boot-check any checkout first with `python3 scripts/proving.py check`.
- [Merge pack](docs/MERGE_EXPERIENCE_2026-12-24.md) — PR-description summary of this branch vs `prod-refactor`: themes, migrations, test evidence, risks, rollback.
- [The LifeLog experience](docs/LIFELOG_EXPERIENCE.md) — product direction, examples and limits.
- [Product model](docs/PRODUCT_MODEL.md) — how one memory serves projects, relationships, school, health, and work without silos.
- [Connected apps & MCP](docs/LIFELOG_MCP.md) — how scoped, revocable per-app access works under the hood (including MCP for Claude, Cursor, T3 Code, and Solace).
- [Continuity pilots](docs/CONTINUITY_PILOTS.md) — end-to-end homework photo tracking (with reminders and clean erasure) and the Solace wake brief.

## Try LifeLog locally

**Local web pilot (canonical boot path):** start the full `pgvector/pgvector:pg16` + Redis + Alembic migrate + FastAPI + ARQ worker + built nginx web stack via `uv run --no-project python scripts/pilot.py start` (backed by [compose.pilot.yml](compose.pilot.yml) and `.pilot/config.env`), then open http://127.0.0.1:18080 and follow the [pilot quick start](docs/PILOT_QUICKSTART.md) for login, manual Teams assignments, start/stop commands, and backups. For hot-reload development, both root [docker-compose.yml](docker-compose.yml) and [server/docker-compose.yml](server/docker-compose.yml) run the same `pgvector/pgvector:pg16` + Redis + migrate + server + worker + web topology (plus the `testing` profile `test_db`).

## Current shape

- `server/` — FastAPI modular monolith, ARQ worker, Alembic migrations, and connector SDK.
- `web/` — React 19 + React Router 7 web app: Today, the Inbox trust surface, captures, Life Areas, sources, timeline, files, and AI insights.
- `lifelog_client/` — Python collection client and ActivityWatch adapter.
- `ios/` — native SwiftUI offline-first capture and School client.
- `docs/` — product model, architecture, assistant constraints, extension contract, and intelligence upgrade plan.

The current implementation and rollout are in [the reliability plan](docs/RELIABILITY_PLAN.md),
[quick capture runbook](docs/QUICK_CAPTURE_RUNBOOK.md) and
[verification audit](docs/RELIABILITY_VERIFICATION.md). The
[School system plan](docs/SCHOOL_SYSTEM_PLAN.md) describes the earlier module
checkpoint; its recording-first priorities do not define the current daily loop.

## Local development

LifeLog requires Python 3.12, Node 20+, `uv`, and Docker for PostgreSQL/pgvector and Redis. Copy `.env.example` to `.env` and set a non-default `SECRET_KEY`. Set `VISION_MODEL` (plus a provider key such as `OPENROUTER_API_KEY`) or photos are never read — that failure is loud (Inbox item + `GET /api/v1/health/processing`), but the board-photo loop needs a vision model. See the [experience contract](docs/EXPERIENCE_2026-12-24.md#configuration-required) for required config and known limits (no APNs yet; iOS compile unverified; Postgres migrations 041/042 verified on PostgreSQL 16.16 on 2026-12-25).

```bash
cd server
uv pip install -r requirements.txt
docker compose up -d db redis
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

In another terminal, run the worker:

```bash
cd server
uv run arq app.workers.main.WorkerSettings --watch /app
```

Run the backend suite and lint:

```bash
cd server
uv run pytest
uv run --with ruff ruff check .
```

Run the dashboard:

```bash
cd web
npm ci
npm run dev
```

Run optional School workflow verification checks:

```bash
cd server
uv run python -m scripts.verify_school_release
```

Signed-phone offline/retry checks, real photo/dictation extraction, and deployed
backup/restore checks remain operational release gates.
See the [quick capture runbook](docs/QUICK_CAPTURE_RUNBOOK.md) and
[operations runbook](docs/OPERATIONS_RUNBOOK.md).

## Security and data boundaries

- Runtime uploads, databases, captures, and secrets are not committed to Git.
- All new evidence, claims, recall candidates, and assistant tools are owner-scoped.
- Source credentials are encrypted independently of public source configuration.
- During key rotation, set `SOURCE_SECRET_KEY` to the replacement, retain old material temporarily in `SOURCE_SECRET_PREVIOUS_KEYS`, invoke source-secret rotation, then remove retired keys.
- The interactive assistant is read-only and must ground personal claims in inspectable evidence.

For product boundaries, see [PRODUCT_MODEL.md](docs/PRODUCT_MODEL.md),
[INTELLIGENCE_LAYER.md](docs/INTELLIGENCE_LAYER.md) and [architecture.md](docs/architecture.md).
The [reliability plan](docs/RELIABILITY_PLAN.md) defines the current work and
remaining real-use checks. The [wake brief](docs/CONTINUITY_PILOTS.md#try-the-wake-brief)
exposes only two permitted note excerpts and their references. General
assistant tools remain behind owner authentication.
