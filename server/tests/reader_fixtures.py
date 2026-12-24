"""Explicit model responses for testing the real background worker and its effects."""

import json
from unittest.mock import AsyncMock, patch

from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.captures import Capture
from tests.test_incremental_intelligence import process_pending


def observation(quote: str, kind: str = "statement", **details: object) -> dict:
    return {"kind": kind, "confidence": 0.99, "statement": quote, "quote": quote, **details}


def obligation(quote: str, title: str, due: str | None = None, *, remind: bool = False,
               review: bool = False, finished: bool = False) -> dict:
    return observation(quote, "commitment", requires_review=review, action={
        "title": title, "intent": "completed" if finished else "obligation",
        "operation": "finished" if finished else "track",
        "due_expression": due, "deadline_quote": quote if due else None,
        "reminder_quote": quote if remind else None,
    })


async def read_batch(
    session: AsyncSession, *observations: dict, questions: tuple[str, ...] = (),
    pairs: tuple[tuple[str, str], ...] = (), invalid: tuple[dict, ...] = (),
) -> list[dict]:
    """Replay only specified proposals. Resolve dynamic IDs solely from the model's input."""
    calls = []
    proposed = [*observations, *(observation(q, "question", information_gap={
        "quote": q, "question": q, "resolution_mode": "authorized_records",
    }) for q in questions)]

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for m in messages if isinstance(m, ModelRequest)
                      for part in m.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        calls.append(payload)
        evidence = payload["evidence"]
        sources = [*evidence, *payload.get("prior_questions", []), *payload.get("known_context", [])]

        def span_id(quote: str) -> str | None:
            return next((item["span_id"] for item in sources if item.get("span_id") and
                         quote in (item.get("text") or item.get("quote") or "")), None)

        answers = [{"question_span_id": span_id(q), "question_quote": q,
                    "answer_span_id": span_id(a), "answer_quote": a}
                   for q, a in pairs if span_id(q) and span_id(a)]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Scripted reading", "answers": [*answers, *invalid],
            "proposals": [{"span_id": item["span_id"], "observation": proposal}
                          for item in evidence for proposal in proposed if proposal["quote"] in item["text"]],
        })])

    with (patch("app.services.intelligence._configured_model", return_value=(FunctionModel(model), "test", "scripted")),
          patch.object(settings, "INTELLIGENCE_QUIET_SECONDS", 0),
          patch("app.services.retrieval.embedding_with_fallback", AsyncMock(side_effect=RuntimeError("offline")))):
        jobs = await process_pending(session)
        assert jobs and all(job.status == "completed" for job in jobs), [(j.status, j.output_refs) for j in jobs]
    return calls


async def existing_capture_task(session: AsyncSession, capture: "Capture", title: str, phrase: str) -> None:
    """Seed a pre-reader task for backwards-compatibility and correction tests."""
    from app.models.files import Commitment
    from app.services.commitments import ensure_due_reminder
    from app.services.date_phrases import resolve_obligation_deadline
    from app.services.intake import ensure_capture_text_evidence

    span = await ensure_capture_text_evidence(session, capture, capture.text_content)
    due, day, precision = resolve_obligation_deadline(
        phrase, observed_at=capture.captured_at, timezone_name=capture.timezone or "UTC",
    )
    record = Commitment(owner_user_id=capture.user_id, title=title, status="planned", due_at=due, data={
        "capture_ids": [str(capture.id)], "observed_at": capture.captured_at.isoformat(),
        "deadline_observed_at": capture.captured_at.isoformat(), "deadline_timezone": capture.timezone or "UTC",
        "due_date": day, "date_precision": precision, "source": "user_capture", "evidence_span_id": str(span.id),
    })
    session.add(record)
    await ensure_due_reminder(session, record)
