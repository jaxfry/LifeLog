"""FE: brief/search token+latency curve at DESIGN volume (R09 obj.5).

EJ measured the brief at 61 captures: 2,413 wire tokens, ~106ms --
"the latency/token whale" -- with no measurement at years-of-life
volume. This script seeds synthetic lives at escalating scale
(captures 61 / 1k / 10k / 50k, open commitments 10 / 100 / 500 /
2,000) in fresh SQLite files and measures, in-process against the
real compile/search paths under a whole-life grant:

  * full brief (default general, max_chars=6000) tokens + latency
  * compact brief (wake) tokens + latency
  * search (lexical; SQLite has no vector half -- labelled) tokens
    + latency
  * commitments list tokens + latency

Tokens are tiktoken cl100k_base when available (labelled), wire
estimate = 2x structured for the text+structuredContent duplication
hosts may ingest (EJ). SQLite, not Postgres: absolute latency is a
floor-shape indicator, token counts are exact for the payloads.
Synthetic only, temp DBs, nothing pushed.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def estimate_tokens(text: str) -> tuple[int, str]:
    try:
        import tiktoken

        return (len(tiktoken.get_encoding("cl100k_base").encode(text)),
                "tiktoken:cl100k_base")
    except Exception:
        return max(1, len(text) // 4), "chars/4"


async def _seed(db_path: Path, captures: int, commitments: int) -> Any:
    import sqlalchemy.dialects.sqlite
    from sqlalchemy import insert
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from sqlmodel import SQLModel

    compiler = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
    compiler.visit_JSONB = compiler.visit_JSON
    try:
        from pgvector.sqlalchemy import Vector  # noqa: F401

        compiler.visit_VECTOR = compiler.visit_JSON
    except ImportError:
        pass
    import app.models  # noqa: F401
    from app.core.security import hash_password
    from app.models.auth import User
    from app.models.captures import Capture
    from app.models.client_grants import ClientAccessGrant
    from app.models.files import Commitment
    from app.models.retrieval import SearchDocument

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession,
                           expire_on_commit=False)
    now = datetime.now(UTC).replace(tzinfo=None)
    async with factory() as session:
        user = User(username="fe-volume-owner", is_superuser=False,
                    is_active=True,
                    hashed_password=hash_password("fe-volume-synthetic"))
        session.add(user)
        await session.flush()
        cap_rows, doc_rows = [], []
        topics = ("harborlight", "dentist", "groceries", "book club",
                  "physics homework", "garden", "passport renewal",
                  "team standup")
        for i in range(captures):
            cap_id = uuid.uuid4()
            topic = topics[i % len(topics)]
            text = (f"Note {i} about {topic}: details for {topic} "
                    f"item {i}, follow up next week with the group.")
            captured = now - timedelta(days=(i * 7) % 1500, hours=i % 12)
            cap_rows.append({
                "id": cap_id, "user_id": user.id, "kind": "note",
                "captured_at": captured, "text_content": text,
                "context_hints": {}, "privacy": {}, "classification": {},
                "actor_kind": "owner", "subject_kind": "self",
                "attribution_source": "default", "status": "ready",
                "created_at": captured, "updated_at": captured})
            doc_rows.append({
                "id": uuid.uuid4(), "source_type": "capture",
                "source_id": cap_id, "title": "Note", "content": text,
                "occurred_at": captured, "owner_user_id": user.id,
                "metadata_": {"owner_user_id": str(user.id)},
                "is_superseded": False, "created_at": captured})
        for chunk_start in range(0, len(cap_rows), 2000):
            await session.execute(
                insert(Capture), cap_rows[chunk_start:chunk_start + 2000])
            await session.execute(
                insert(SearchDocument),
                doc_rows[chunk_start:chunk_start + 2000])
        com_rows = []
        for i in range(commitments):
            due = (now.date() + timedelta(days=(i % 60) - 10)).isoformat()
            com_rows.append({
                "id": uuid.uuid4(), "owner_user_id": user.id,
                "title": f"Commitment {i}: {topics[i % len(topics)]} "
                         f"follow-up {i}",
                "status": "planned" if i % 3 else "suggested",
                "confidence": 0.9 if i % 3 else 0.4,
                "data": {"due_date": due, "deadline_timezone": "UTC"},
                "created_at": now - timedelta(days=i % 90),
                "updated_at": now})
        for chunk_start in range(0, len(com_rows), 2000):
            await session.execute(
                insert(Commitment), com_rows[chunk_start:chunk_start + 2000])
        grant = ClientAccessGrant(
            owner_user_id=user.id, name="FE volume", token_prefix="llg_v",
            token_hash=uuid.uuid4().hex, scope_all_areas=True,
            area_ids=[], capabilities=["read"])
        session.add(grant)
        await session.commit()
        return engine, factory, grant.id


async def _measure(db_path: Path, captures: int,
                   commitments: int) -> dict[str, Any]:
    from app.models.client_grants import ClientAccessGrant
    from app.services.mcp_server import _call_tool, compile_context_brief

    engine, factory, grant_id = await _seed(db_path, captures, commitments)
    try:
        async with factory() as session:
            grant = await session.get(ClientAccessGrant, grant_id)

            async def timed(fn: Any) -> tuple[Any, float]:
                started = time.perf_counter()
                out = await fn()
                return out, (time.perf_counter() - started) * 1000

            async def repeat(fn: Any, n: int = 3) -> tuple[Any, float]:
                out, times = None, []
                for _ in range(n):
                    out, ms = await timed(fn)
                    times.append(ms)
                return out, round(statistics.median(times), 1)

            brief, brief_ms = await repeat(lambda: compile_context_brief(
                session, grant, moment="general", max_chars=6000,
                mode="full", explicit_mode=True))
            compact, compact_ms = await repeat(
                lambda: compile_context_brief(
                    session, grant, moment="wake", max_chars=900,
                    mode="compact", explicit_mode=True))
            search, search_ms = await repeat(lambda: _call_tool(
                session, grant, "lifelog_search",
                {"query": "harborlight", "limit": 8}))
            deadlines, deadlines_ms = await repeat(lambda: _call_tool(
                session, grant, "lifelog_commitments", {"limit": 25}))

            def tokens(payload: Any) -> int:
                return estimate_tokens(json.dumps(payload, default=str))[0]

            return {
                "captures": captures, "open_commitments": commitments,
                "brief_full": {
                    "structured_tokens": tokens(brief),
                    "wire_tokens_est": 2 * tokens(brief),
                    "latency_ms_median": brief_ms,
                    "mode": brief.get("mode"),
                    "open_commitments_shown": len(
                        brief.get("open_commitments") or []),
                    "epistemics": brief.get("epistemics"),
                },
                "brief_compact": {
                    "structured_tokens": tokens(compact),
                    "wire_tokens_est": 2 * tokens(compact),
                    "latency_ms_median": compact_ms,
                    "mode": compact.get("mode"),
                },
                "search": {
                    "structured_tokens": tokens(search[0]),
                    "latency_ms_median": search_ms,
                    "hits": len(search[0].get("hits") or []),
                    "retrieval": search[0].get("retrieval"),
                },
                "commitments": {
                    "structured_tokens": tokens(deadlines[0]),
                    "latency_ms_median": deadlines_ms,
                    "total_matching": deadlines[0].get("total_matching"),
                },
            }
    finally:
        await engine.dispose()


async def _run(workdir: Path, scales: list[tuple[int, int]]) -> dict:
    rows = []
    for captures, commitments in scales:
        db_path = workdir / f"vol-{captures}-{commitments}.db"
        if db_path.exists():
            db_path.unlink()
        started = time.perf_counter()
        row = await _measure(db_path, captures, commitments)
        row["seed_plus_measure_seconds"] = round(
            time.perf_counter() - started, 1)
        rows.append(row)
        print(f"captures={captures:6d} commitments={commitments:5d} "
              f"brief {row['brief_full']['structured_tokens']}tok/"
              f"{row['brief_full']['latency_ms_median']}ms "
              f"compact {row['brief_compact']['structured_tokens']}tok/"
              f"{row['brief_compact']['latency_ms_median']}ms "
              f"search {row['search']['structured_tokens']}tok/"
              f"{row['search']['latency_ms_median']}ms", flush=True)
    return {"eval": "FE brief/search volume curve", "synthetic": True,
            "db": "sqlite (not postgres; latency is shape, tokens exact)",
            "token_method": estimate_tokens("x")[1], "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--json-out")
    args = parser.parse_args(argv)
    os.environ.setdefault("SECRET_KEY", "fe-volume-synthetic")
    os.environ.setdefault("DEBUG", "true")
    os.environ.setdefault("LIFELOG_BCRYPT_ROUNDS", "4")
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    scales = [(61, 10), (1000, 100), (10000, 500), (50000, 2000)]
    report = asyncio.run(_run(workdir, scales))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
