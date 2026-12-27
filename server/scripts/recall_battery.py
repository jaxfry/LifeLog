"""FZ recall battery runner: fixture dry-run + smoke-budget arm.

Seeds each persona shape (typical/shared/aged, >=40 questions each)
into a fresh synthetic SQLite DB and asks every question through the
real deterministic recall path chat uses pre-model: expanded_query
-> search_memories (whole-life, partition/suppression filtered) ->
assess_evidence gate. Gate pass answers with the retrieved evidence
quoted verbatim (labelled quote arm: measures retrieval+gate, not
model phrasing); gate fail answers the canonical abstention, model
never called -- exactly the chat behaviour for unanswerable recall.

132 questions, zero model calls, seconds of wall: this is the arm
that fits inside the <=30min smoke budget beside the sim cells.
Optional --model arm phrases gate-passing answers with the pinned
cheap model via the Secure Vault helper (never a raw key) to measure
phrasing loss separately; abstentions stay deterministic.

Usage (from server/):
    python scripts/recall_battery.py --json-out /tmp/fz-battery.json
    FIREWORKS_HELPER_PATH=... python scripts/recall_battery.py --model

Synthetic only, local only, nothing pushed.
"""

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PINNED_MODEL = "accounts/fireworks/models/deepseek-v4p1-flash-1214"


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (GI: p50/p95 latency reporting)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-int(pct * len(ordered)) // 100))
    return round(ordered[min(rank, len(ordered)) - 1], 1)


def _evidence_text(item: dict) -> str:
    # Mirror of intelligence._evidence_text (date words spelled out so
    # a March record supports "March" and not "April").
    parts = [str(item.get("title") or ""), str(item.get("content") or ""),
             str(item.get("quote") or ""), str(item.get("occurred_at") or "")]
    raw = str(item.get("occurred_at") or "")[:10]
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        day = None
    if day is not None:
        parts.append(day.strftime("%A %B %Y"))
    return "\n".join(parts)


async def _run(db_path: Path, *, model_helper: str | None,
               shapes: list[str]) -> dict:
    import sqlalchemy.dialects.sqlite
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
    from app.services.recall_battery import SHAPES, grade_answer, summarize
    from app.services.recall_gate import (
        assess_evidence,
        canonical_abstention,
        expanded_query,
        is_recall_question,
    )
    from app.services.retrieval import upsert_search_document
    from app.services.tools import execute_tool

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    rows: list[dict] = []
    model_calls = 0
    started = time.perf_counter()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        factory = sessionmaker(engine, class_=AsyncSession,
                               expire_on_commit=False)
        now = datetime.now(UTC).replace(tzinfo=None)
        async with factory() as session:
            for shape in SHAPES:
                if shapes and shape.name not in shapes:
                    continue
                user = User(username=f"fz-{shape.name}",
                            is_superuser=False, is_active=True,
                            hashed_password=hash_password("fz-synthetic"))
                session.add(user)
                await session.flush()
                for record in shape.records:
                    held = record.visibility == "held"
                    cap = Capture(
                        user_id=user.id, kind="note", status="ready",
                        text_content=record.text,
                        captured_at=now - timedelta(days=record.days_ago),
                        actor_kind="other" if held else "owner",
                        actor_label="Robin Ashford" if held else None,
                        subject_kind="other" if held else "self",
                        subject_label="Robin Ashford" if held else None,
                        context_hints={"quarantined": True} if held else {})
                    session.add(cap)
                    await session.flush()
                    await upsert_search_document(
                        session, source_type="capture", source_id=cap.id,
                        title="Note", content=record.text,
                        occurred_at=cap.captured_at,
                        metadata={"owner_user_id": str(user.id)})
                await session.commit()

                for question in shape.questions:
                    usage = None
                    q_started = time.perf_counter()
                    searched = await execute_tool(
                        session, user_id=user.id, area_id=None,
                        whole_life=True, name="search_memories",
                        arguments={"query": expanded_query(question.question),
                                   "limit": 8})
                    hits = list(searched.get("hits") or [])
                    decision = assess_evidence(
                        question.question,
                        [_evidence_text(item) for item in hits])
                    recall_shaped = is_recall_question(question.question)
                    if recall_shaped and not decision.passed:
                        answer = canonical_abstention(question.question)
                        arm = "gate_abstain"
                    elif model_helper and hits:
                        answer, usage = _phrase(
                            model_helper, question.question, hits)
                        model_calls += 1
                        arm = "model_phrase"
                    elif hits:
                        answer = "\n".join(
                            str(h.get("content") or h.get("quote") or "")
                            for h in hits[:3])
                        arm = "quote"
                    else:
                        answer = canonical_abstention(question.question)
                        arm = "gate_abstain"
                    rows.append({
                        "shape": shape.name, "id": question.id,
                        "category": question.category,
                        "question": question.question,
                        "expect": question.expect, "arm": arm,
                        "recall_shaped": recall_shaped,
                        "gate_passed": decision.passed,
                        "coverage": round(decision.coverage, 3),
                        "missing_anchors": list(decision.missing_anchors),
                        "hits": len(hits),
                        "retrieval": searched.get("retrieval"),
                        "answer": answer[:600],
                        "bucket": grade_answer(question, answer),
                        "latency_ms": round(
                            (time.perf_counter() - q_started) * 1000, 1),
                        "model": usage,
                    })
    finally:
        await engine.dispose()
    summary = summarize(rows)
    model_rows = [r for r in rows if r.get("model")]
    costs = [r["model"]["cost_usd"] for r in model_rows
             if isinstance(r["model"].get("cost_usd"), (int, float))]
    skip_reasons: dict[str, int] = {}
    semantic_ran = 0
    for r in rows:
        retrieval = r.get("retrieval") or {}
        if retrieval.get("semantic_ran"):
            semantic_ran += 1
        reason = retrieval.get("semantic_skip_reason")
        if reason:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
    latencies = [r["latency_ms"] for r in rows]
    model_latencies = [r["model"]["latency_ms"] for r in model_rows]
    return {
        "battery": "FZ recall/QA battery (fixture dry-run)",
        "arm": "model_phrase" if model_helper else "deterministic_quote",
        "model": PINNED_MODEL if model_helper else None,
        "model_calls": model_calls,
        "questions": len(rows),
        "wall_seconds": round(time.perf_counter() - started, 2),
        "latency_ms_median": round(statistics.median(latencies), 1)
        if rows else None,
        "latency_ms_p50": percentile(latencies, 50),
        "latency_ms_p95": percentile(latencies, 95),
        "model_latency_ms_p50": percentile(model_latencies, 50),
        "model_latency_ms_p95": percentile(model_latencies, 95),
        "model_input_tokens": sum(
            r["model"]["input_tokens"] for r in model_rows),
        "model_output_tokens": sum(
            r["model"]["output_tokens"] for r in model_rows),
        "model_cost_usd_total": round(sum(costs), 6) if costs else None,
        "model_cost_missing_calls": len(model_rows) - len(costs),
        "served_models": sorted(
            {r["model"]["served_model"] for r in model_rows}),
        # GI: semantic is labelled, never silently lexical. ran=0 with
        # skip reasons is the not-run verdict; see GI.md for blocker.
        "semantic": {"ran": semantic_ran, "questions": len(rows),
                     "skip_reasons": skip_reasons},
        "summary": summary,
        "failures": [r for r in rows if r["bucket"] in
                     ("hallucinate", "incorrect")
                     or (r["expect"] == "answer"
                         and r["bucket"] == "abstain")],
        "rows": rows,
    }


def _phrase(helper: str, question: str,
            hits: list[dict]) -> tuple[str, dict]:
    # GI: product chat prefixes dated evidence and knows today;
    # the FZ dateless prompt made relative-temporal questions
    # unanswerable in principle (model abstained 4/8 temporal,
    # typical shape). Mirror product: date per record + today.
    evidence = "\n".join(
        f"- [{str(h.get('occurred_at') or '')[:10]}] "
        f"{h.get('content') or h.get('quote') or ''}"
        for h in hits[:5])
    prompt = (
        "Answer the owner's question from these records only. If they "
        "do not answer it, say \"I don't have a record of that.\" "
        "Never invent a personal fact. Be concise.\n"
        f"Today is {datetime.now(UTC).date().isoformat()}.\n\n"
        f"Records:\n{evidence}\n\nQuestion: {question}\nAnswer:")
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, helper, PINNED_MODEL, prompt, "2000", "none"],
        capture_output=True, text=True, timeout=180)
    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    if proc.returncode != 0:
        raise RuntimeError(f"helper exited {proc.returncode}: "
                           f"{proc.stderr[-300:]}")
    data = json.loads(proc.stdout)
    served = str(data.get("served_model") or data.get("model") or "")
    if served not in (PINNED_MODEL, PINNED_MODEL.rsplit("/", 1)[-1]):
        raise RuntimeError(f"served model {served!r} != pinned")
    raw_usage = data.get("usage") or {}
    usage = {
        "served_model": served,
        "latency_ms": latency_ms,
        "input_tokens": int(raw_usage.get("prompt_tokens") or 0),
        "output_tokens": int(raw_usage.get("completion_tokens") or 0),
        "cost_usd": raw_usage.get("cost"),
    }
    return str(data.get("content") or "").strip(), usage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out")
    parser.add_argument("--shapes", default="",
                        help="comma list, default all")
    parser.add_argument("--model", action="store_true",
                        help="phrase gate-passing answers via helper")
    args = parser.parse_args(argv)
    helper = None
    if args.model:
        helper = os.environ.get("FIREWORKS_HELPER_PATH") or ""
        if not helper or not Path(helper).is_file():
            parser.error("FIREWORKS_HELPER_PATH must name the helper")
    os.environ.setdefault("SECRET_KEY", "fz-synthetic-local")
    os.environ.setdefault("DEBUG", "true")
    os.environ.setdefault("LIFELOG_BCRYPT_ROUNDS", "4")
    shapes = [s.strip() for s in args.shapes.split(",") if s.strip()]
    with tempfile.TemporaryDirectory(prefix="fz-battery-") as tmp:
        report = asyncio.run(_run(Path(tmp) / "fz.db",
                                  model_helper=helper, shapes=shapes))
    for shape, cells in report["summary"].items():
        total = cells["ALL"]
        print(f"{shape:8s} n={total['n']} correct={total['correct']}/"
              f"{total['answerable']} abstain={total['abstain']} "
              f"(false {total['false_abstain']}/{total['answerable']}, "
              f"unanswerable {total['unanswerable']}) "
              f"hallucinate={total['hallucinate']} "
              f"incorrect={total['incorrect']}")
        for category, cell in cells.items():
            if category != "ALL":
                print(f"  {category:13s} n={cell['n']} "
                      f"correct={cell['correct']} "
                      f"abstain={cell['abstain']} "
                      f"hallucinate={cell['hallucinate']} "
                      f"incorrect={cell['incorrect']}")
    for failure in report["failures"]:
        print(f"FAIL [{failure['shape']}/{failure['id']}] "
              f"{failure['bucket']} gate={failure['gate_passed']} "
              f"cov={failure['coverage']} hits={failure['hits']} "
              f"missing={failure['missing_anchors']} "
              f"Q={failure['question']!r} A={failure['answer'][:160]!r}")
    print(f"wall {report['wall_seconds']}s questions "
          f"{report['questions']} model_calls {report['model_calls']} "
          f"median {report['latency_ms_median']}ms/q "
          f"p50 {report['latency_ms_p50']}ms p95 "
          f"{report['latency_ms_p95']}ms model_p50 "
          f"{report['model_latency_ms_p50']}ms model_p95 "
          f"{report['model_latency_ms_p95']}ms cost "
          f"${report['model_cost_usd_total']} semantic "
          f"{report['semantic']}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
