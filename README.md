# LifeLog

LifeLog is a self-hosted, evidence-first personal memory platform: FastAPI and
PostgreSQL/pgvector on the server, a React/Vite web app, a Python collector,
and an iOS capture client. It preserves source evidence first, then derives
owner-scoped timelines, claims, retrieval projections, and inspectable AI help.

The current release candidate includes a first-party Grade 12 School experience:
offline-first class bundles, recording/photo/scan/note capture, exact transcript
and page citations, reviewed assignment extraction, one authoritative workload,
constraint-based daily planning, focus sessions, conservative progress, local
notifications, and a bounded School-aware assistant. Canvas and Google Classroom
are narrow sources; School remains shared, typed LifeLog state.

## Current shape

- `server/` — FastAPI modular monolith, ARQ worker, Alembic migrations, and connector SDK.
- `web/` — React 19 + React Router 7 dashboard for captures, Life Areas, Inbox, sources, timeline, files, and AI insights.
- `lifelog_client/` — Python collection client and ActivityWatch adapter.
- `ios/` — native SwiftUI offline-first capture and School client.
- `docs/` — product model, architecture, assistant constraints, extension contract, and intelligence upgrade plan.

The authoritative School implementation and remaining real-world release gates
are in [the School system plan](docs/SCHOOL_SYSTEM_PLAN.md).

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

The signed-device recording matrix, actual school provider sync, and controlled
real-week pilot remain deployment gates; see the [operations runbook](docs/OPERATIONS_RUNBOOK.md).

## Security and data boundaries

- Runtime uploads, databases, captures, and secrets are not committed to Git.
- All new evidence, claims, recall candidates, and assistant tools are owner-scoped.
- Source credentials are encrypted independently of public source configuration.
- During key rotation, set `SOURCE_SECRET_KEY` to the replacement, retain old material temporarily in `SOURCE_SECRET_PREVIOUS_KEYS`, invoke source-secret rotation, then remove retired keys.
- The interactive assistant is read-only and must ground personal claims in inspectable evidence.

For product boundaries, see [PRODUCT_MODEL.md](docs/PRODUCT_MODEL.md), [INTELLIGENCE_LAYER.md](docs/INTELLIGENCE_LAYER.md), and [architecture.md](docs/architecture.md). The finished Grade 12 experience and its implementation/release sequence are defined in [SCHOOL_SYSTEM_PLAN.md](docs/SCHOOL_SYSTEM_PLAN.md).
