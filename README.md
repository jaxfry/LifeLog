# LifeLog

LifeLog is a self-hosted, owner-controlled **personal context system**—so every
device, AI assistant, and future version of you starts already knowing your life
instead of starting from zero. Save a thought, voice note, photo, or file, or let
connected sources bring in evidence across school, work, projects, and everyday
life. Come back to see what changed, inspect the exact original, confirm proposed
reminders or tasks with one click, and share scoped context with any MCP-capable
AI client under instant revocation.

- [The LifeLog experience](docs/LIFELOG_EXPERIENCE.md) — product direction, examples and limits.
- [Product model](docs/PRODUCT_MODEL.md) — how one memory serves projects, relationships, school and work without domain silos.
- [LifeLog MCP server & scoped clients](docs/LIFELOG_MCP.md) — plug Claude, Cursor, Gemini, T3 Code, or custom devices into your authorized LifeLog context over MCP with instant revocation.
- [Continuity pilots](docs/CONTINUITY_PILOTS.md) — end-to-end homework photo tracking (with reminders and clean erasure) and the Solace wake brief.

## Try LifeLog locally

**Local web pilot (canonical boot path):** start the full `pgvector/pgvector:pg16` + Redis + Alembic migrate + FastAPI + ARQ worker + built nginx web stack via `uv run --no-project python scripts/pilot.py start` (backed by [compose.pilot.yml](compose.pilot.yml) and `.pilot/config.env`), then open http://127.0.0.1:18080 and follow the [pilot quick start](docs/PILOT_QUICKSTART.md) for login, manual Teams assignments, start/stop commands, and backups. For hot-reload development, both root [docker-compose.yml](docker-compose.yml) and [server/docker-compose.yml](server/docker-compose.yml) run the same `pgvector/pgvector:pg16` + Redis + migrate + server + worker + web topology (plus the `testing` profile `test_db`).

## Current shape

- `server/` — FastAPI modular monolith, ARQ worker, Alembic migrations, and connector SDK.
- `web/` — React 19 + React Router 7 dashboard for captures, Life Areas, Inbox, sources, timeline, files, and AI insights.
- `lifelog_client/` — Python collection client and ActivityWatch adapter.
- `ios/` — native SwiftUI offline-first capture and School client.
- `docs/` — product model, architecture, assistant constraints, extension contract, and intelligence upgrade plan.

The current implementation and rollout are in [the reliability plan](docs/RELIABILITY_PLAN.md),
[quick capture runbook](docs/QUICK_CAPTURE_RUNBOOK.md) and
[verification audit](docs/RELIABILITY_VERIFICATION.md). The
[School system plan](docs/SCHOOL_SYSTEM_PLAN.md) describes the earlier module
checkpoint; its recording-first priorities do not define the current daily loop.

## Local development

LifeLog requires Python 3.12, Node 20+, `uv`, and Docker for PostgreSQL/pgvector and Redis. Copy `.env.example` to `.env` and set a non-default `SECRET_KEY`.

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

Run all non-destructive Grade 12 release checks together:

```bash
cd server
uv run python -m scripts.verify_school_release
```

Signed-phone offline/retry checks, real photo/dictation extraction, deployed
backup/restore and a controlled school-week pilot remain rollout gates. Validate
source accounts actually used; lesson recording is not a gate for text-first use.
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
