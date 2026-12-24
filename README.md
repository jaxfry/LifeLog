# LifeLog

LifeLog is a self-hosted personal memory that helps you **pick up where you
left off**. Save a thought or a file, or let connected sources bring in the
evidence. Come back to see what changed, check the original and ask a question
without reconstructing the whole story. You can correct a connection or keep a
memory without carrying an unwanted task. Save a question now and a later
note, document or calendar entry can bring a possible answer back to Today.

Start with [the LifeLog experience](docs/LIFELOG_EXPERIENCE.md) for the product
direction, examples and limits. The [product model](docs/PRODUCT_MODEL.md)
explains how one memory serves projects, relationships, school and work.

Try the [homework photo and Solace pilots](docs/CONTINUITY_PILOTS.md).
One checks whether you can track a deadline and get back to the photo.
The other lets a separate, read-only client show a possible answer to one
question, then lose access when you revoke its grant. Both demos run locally
with synthetic data.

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
