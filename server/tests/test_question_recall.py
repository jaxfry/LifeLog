"""From an open question to two inspectable originals."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.attention import QuestionLinkDecision
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.context import LifeArea
from app.models.evidence import EvidenceDocument
from app.models.ingest import Event, RawLog
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.attention import set_attention_settings
from app.services.context import link_target, set_policy
from app.services.incremental import record_evidence_change
from tests.reader_fixtures import observation, read_batch
from tests.test_return_experience import note

pytestmark = pytest.mark.integration
URL = "/api/v1/experience/question-links"
ASK = "Where did I put the spare mailbox key?"
ANSWER = "I tucked the spare mailbox key inside the blue tea tin."


async def links(client: AsyncClient, capture: str | None = None, area: uuid.UUID | None = None) -> list[dict]:
    params = {}
    if capture:
        params["capture_id"] = capture
    if area:
        params["area_id"] = str(area)
    response = await client.get(URL, params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def decide(client: AsyncClient, link: dict, choice: str, area: uuid.UUID | None = None) -> int:
    data = {key: link[key] for key in ["source_id", "kind", "token"]}
    response = await client.post(f"{URL}/{link['question_id']}", json={**data, "choice": choice},
                                 params={"area_id": str(area)} if area else {})
    return response.status_code


async def test_interrupted_question_and_reversible_feedback(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    question = await note(async_client, f"Moving house. {ASK}")
    original = await session.get(Capture, uuid.UUID(question))
    original.captured_at = original.created_at = datetime(2022, 1, 1)
    await session.commit()
    assert not await links(async_client)
    await read_batch(session, questions=(ASK,))
    assert (await async_client.get(URL, params={"capture_id": question})).json()["open_question"] == ASK
    answer = await note(async_client, f"Boxes finally unpacked. {ANSWER} Go for a walk.")
    assert not await links(async_client, answer)
    await read_batch(session, pairs=((ASK, ANSWER),))
    item, = await links(async_client, answer)
    assert item["question_id"] == question and item["quote"] == ANSWER and item["question"] == ASK
    assert item["capture_id"] == answer and item["choice"] is None
    assert await links(async_client) == await links(async_client, question) == [item]
    assert await decide(async_client, {**item, "token": "0" * 64}, "keep") == 404
    assert await decide(async_client, item, "keep") == 200
    assert not await links(async_client)
    assert (await links(async_client, question))[0]["choice"] == "keep"
    assert await decide(async_client, item, "undo") == 200
    assert await links(async_client) == [item]
    assert await decide(async_client, item, "dismiss") == 200
    assert not await links(async_client, question)
    assert await decide(async_client, item, "undo") == 200
    assert await links(async_client) == [item]
    await set_attention_settings(session, mock_user.id, level="off")
    await session.commit()
    assert not await links(async_client)
    assert await links(async_client, question) == [item]


async def test_look_back_beyond_recent_notes_and_compare(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    original = await note(async_client, ANSWER)
    row = await session.get(Capture, uuid.UUID(original))
    row.captured_at = row.created_at = datetime(2020, 6, 1)
    await session.commit()
    recent = await note(async_client, "The spare mailbox key is under the flowerpot.")
    question = await note(async_client, ASK)
    await read_batch(session, questions=(ASK,), pairs=(
        (ASK, ANSWER), (ASK, "The spare mailbox key is under the flowerpot."),
    ))
    results = await links(async_client, question)
    assert [r["capture_id"] for r in results] == [recent, original]
    assert await decide(async_client, results[0], "dismiss") == 200
    assert await links(async_client, question) == results[1:]


async def test_private_scope_and_stale_decision(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    qid = await note(async_client, ASK)
    aid = await note(async_client, ANSWER)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    area = LifeArea(user_id=mock_user.id, slug="home", name="Home")
    session.add(area)
    await session.flush()
    await link_target(session, area.id, "capture", uuid.UUID(aid))
    await set_policy(session, mock_user.id, "capture", uuid.UUID(aid), visibility="selected_areas",
                     allowed_area_ids=[area.id])
    await session.commit()
    assert not await links(async_client) and not await links(async_client, qid, area.id)
    await link_target(session, area.id, "capture", uuid.UUID(qid))
    from app.services.intake import ensure_capture_text_evidence

    for identifier in (qid, aid):
        row = await session.get(Capture, uuid.UUID(identifier))
        await link_target(session, area.id, "evidence_span",
                          (await ensure_capture_text_evidence(session, row, row.text_content)).id)
    await session.commit()
    item, = await links(async_client, aid, area.id)
    assert await decide(async_client, item, "keep") == 404
    assert await decide(async_client, item, "keep", area.id) == 200
    assert not await links(async_client, qid)
    await set_policy(session, mock_user.id, "capture", uuid.UUID(qid), visibility="private")
    await session.commit()
    assert not await links(async_client, aid, area.id)
    assert await decide(async_client, item, "undo", area.id) == 404


async def test_quiet_for_uncertainty_and_word_collisions(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    await note(async_client, ASK)
    for line in ("Is the spare mailbox key in the closet?", "Maybe the spare mailbox key is in the drawer.",
                 "The spare mailbox keyboard is in the drawer.", "The spare key is under the welcome mat.",
                 "I don't know where the spare mailbox key is.", "Order a spare mailbox key. It's inside the bin."):
        await note(async_client, line)
    private = await note(async_client, ANSWER)
    hidden = await session.get(Capture, uuid.UUID(private))
    hidden.privacy = {"process": False}
    await session.commit()
    calls = await read_batch(session, questions=(ASK,))
    assert all(ANSWER not in str(call) for call in calls)
    assert not await links(async_client)


async def test_calendar_is_a_schedule_and_corrections_retire_old_links(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    qid = await note(async_client, "When is the pottery studio induction?")
    await note(async_client, "I saw the pottery studio induction flyer.")
    log = RawLog(owner_user_id=mock_user.id, device_id="test", extension_id="calendar", payload_hash="calendar")
    session.add(log)
    await session.flush()
    scheduled = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=5)
    event = Event(owner_user_id=mock_user.id, event_type="calendar", start_time=scheduled,
                  data={"title": "Pottery studio induction"}, source_log_id=log.id)
    session.add(event)
    await session.flush()
    await record_evidence_change(session, immediate=True, owner=mock_user.id, kind="event",
                                 identifier=event.id, occurred_at=scheduled)
    await session.commit()
    q = "When is the pottery studio induction?"
    calls = await read_batch(session, questions=(q,), pairs=((q, "Pottery studio induction"),))
    assert any("Pottery studio induction" in str(call["evidence"]) and q in str(call) for call in calls), calls
    item, = await links(async_client, qid)
    assert item["kind"] == "calendar" and item["occurred_at"] == scheduled.isoformat()
    assert await links(async_client) == [item]
    event.start_time += timedelta(days=1)
    await session.commit()
    assert await decide(async_client, item, "keep") == 404
    assert not await links(async_client)  # A changed source needs a fresh reading.
    event.is_superseded = True
    await session.commit()
    assert not await links(async_client, qid)


async def test_file_supplies_answer_only_after_extraction(
    async_client: AsyncClient, mock_user: User, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ["app.core.files", "app.services.artifacts", "app.services.artifact_workflow", "app.api.captures"]:
        monkeypatch.setattr(module + ".UPLOAD_DIR", tmp_path, raising=False)
    result = await async_client.post("/api/v1/captures", data={
        "kind": "file", "captured_at": datetime.now(UTC).isoformat(), "timezone": "America/Vancouver",
        "caption": "How much was the kiln rental?",
    }, files=[("files", ("invoice.txt", b"Thanks for visiting. Kiln rental $48.00 including tax.", "text/plain"))])
    assert result.status_code == 201, result.text
    identifier = result.json()["capture"]["id"]
    assert not await links(async_client, identifier)
    job = await session.scalar(select(ProcessingJob).where(ProcessingJob.stage == "content_extraction"))
    await run_artifact_workflow_job(session, job)
    await session.commit()
    q = "How much was the kiln rental?"
    await read_batch(session, questions=(q,), pairs=((q, "Kiln rental $48.00 including tax."),))
    item, = await links(async_client, identifier)
    assert item["kind"] == "file" and item["quote"] == "Kiln rental $48.00 including tax."
    selection = "/api/v1/experience/selection/evidence_span/" + item["source_id"]
    assert item["quote"] in (await async_client.get(selection)).json()["content"]
    assert await decide(async_client, item, "keep") == 200
    doc = await session.scalar(select(EvidenceDocument).where(EvidenceDocument.source_file_id.is_not(None)))
    doc.is_superseded = True
    await session.commit()
    assert not await links(async_client)
    assert await decide(async_client, item, "keep") == 404

    assert (await async_client.get(selection)).status_code == 404
    assert (await async_client.get(URL, params={"kept": True})).json()["items"] == []


async def test_kept_answer_survives_distractors_without_copying_text(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    qid = await note(async_client, ASK)
    aid = await note(async_client, ANSWER)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    item, = await links(async_client)
    assert await decide(async_client, item, "keep") == 200
    assert await decide(async_client, item, "keep") == 200
    saved, = (await session.scalars(select(QuestionLinkDecision))).all()
    assert saved.note_id == uuid.UUID(aid) and "mailbox" not in str(saved.model_dump())
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add_all([Capture(user_id=mock_user.id, captured_at=now, kind="note",
                             text_content=f"Mailbox catalogue {n}.") for n in range(120)])
    await session.commit()
    kept, = (await async_client.get(URL, params={"kept": True})).json()["items"]
    assert kept["token"] == item["token"] and kept["choice"] == "keep" and kept["kept_at"]
    assert await links(async_client, qid) == [kept]
    await set_policy(session, mock_user.id, "capture", uuid.UUID(aid), visibility="private")
    await session.commit()
    assert (await async_client.get(URL, params={"kept": True})).json()["items"] == []
    assert not await links(async_client, qid)


async def test_other_accounts_answers_are_invisible(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    qid = await note(async_client, ASK)
    another = User(username="someone-else", hashed_password="test")
    session.add(another)
    await session.flush()
    hidden = Capture(user_id=another.id, captured_at=datetime(2026, 9, 1), kind="note", text_content=ANSWER)
    session.add(hidden)
    await session.commit()
    calls = await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    assert all(ANSWER not in str(call) for call in calls)
    assert not await links(async_client, qid)
    assert not await links(async_client, str(hidden.id))
    assert not await links(async_client)


async def test_moving_the_passport_reopens_a_question_but_a_late_import_does_not(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    qid = await note(async_client, "Where did I put my passport?")
    await note(async_client, "My passport renewal appointment is at the library.")
    assert not await links(async_client)
    original = await note(async_client, "My passport is in the blue drawer.")
    q = "Where did I put my passport?"
    await read_batch(session, questions=(q,), pairs=((q, "My passport is in the blue drawer."),))
    first, = await links(async_client)
    assert await decide(async_client, first, "keep") == 200
    late = "My passport is in the filing cabinet."
    await async_client.post("/api/v1/input", json={"text": late, "captured_at": "2021-01-01T00:00:00Z"})
    await read_batch(session, pairs=((q, late),))
    assert not await links(async_client)
    replacement = await note(async_client, "I moved my passport to the red suitcase.")
    await read_batch(session, pairs=((q, "I moved my passport to the red suitcase."),))
    page = (await async_client.get(URL)).json()
    assert page["previous"]["capture_id"] == original
    item, = page["items"]
    assert item["capture_id"] == replacement
    assert await decide(async_client, item, "keep") == 200
    assert not await links(async_client)
    assert (await links(async_client, qid))[0]["capture_id"] == replacement
    assert await decide(async_client, item, "undo") == 200
    assert await decide(async_client, item, "dismiss") == 200
    assert (await links(async_client, qid))[0]["capture_id"] == original
    assert not await links(async_client)


@pytest.mark.parametrize(("question", "near_miss", "answer"), [
    ("Where did I put the spare mailbox key?", "I bought a spare mailbox key at the hardware store.", ANSWER),
    ("When is the chemistry lab report due?", "We discussed the chemistry lab report due date on Monday.",
     "Chemistry lab report deadline extended to Friday."),
    ("Who has the cabin keys?", "We talked about the cabin keys over lunch.", "Nina has the cabin keys."),
    ("How many prints do we need for the gallery?", "The gallery took our prints.", "The gallery requires six prints."),
    ("What did we decide about the balcony prototype?", "We sketched a balcony prototype.",
     "We agreed to build the balcony prototype in cedar."),
    ("Did I submit the biology essay?", "I finished the biology essay yesterday.",
     "I submitted the biology essay yesterday."),
    ("Where are the car keys?", "The car keys are missing from the shelf by the stairs.",
     "I left the car keys inside the bag."),
    ("When is the music recital?", "The music recital might be tomorrow.",
     "Our music recital starts Wednesday at 6 pm."),
    ("Who borrowed the garden tools?", "I cleaned the garden tools before lunch.",
     "Mei borrowed the garden tools after lunch."),
])
async def test_only_reader_selected_pairs_appear(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, question: str, near_miss: str, answer: str,
) -> None:
    await note(async_client, question)
    await note(async_client, near_miss)
    await read_batch(session, questions=(question,))
    assert not await links(async_client)
    await note(async_client, answer)
    assert not await links(async_client)
    await read_batch(session, pairs=((question, answer),))
    result, = await links(async_client)
    assert result["quote"] == answer and result["question"] == question


@pytest.mark.parametrize("question_first", [True, False])
async def test_recall_across_a_busy_year_in_either_order(
    async_client: AsyncClient, mock_user: User, session: AsyncSession, question_first: bool,
) -> None:
    old = await note(async_client, ASK if question_first else ANSWER)
    original = await session.get(Capture, uuid.UUID(old))
    original.created_at = original.captured_at = datetime(2023, 3, 1)
    session.add_all([Capture(user_id=mock_user.id, kind="note", text_content=f"When is the garden tour {i}?",
                             created_at=datetime(2024, 4, 1), captured_at=datetime(2024, 4, 1)) for i in range(120)])
    await session.commit()
    await read_batch(session, observation(ANSWER), questions=(ASK,))
    new = await note(async_client, ANSWER if question_first else ASK)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    item, = await links(async_client)
    assert item["question"] == ASK and item["quote"] == ANSWER
    assert await links(async_client, new) == [item]


async def test_fabricated_undisclosed_and_reflexive_citations_are_rejected(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    from app.models.attention import QuestionEvidence
    from app.models.evidence import EvidenceSpan
    from app.models.intelligence import DerivationRun
    from app.services.intake import ensure_capture_text_evidence

    async def span_for(text: str) -> str:
        identifier = await note(async_client, text)
        span = await session.scalar(select(EvidenceSpan).join(EvidenceDocument).where(
            EvidenceDocument.capture_id == uuid.UUID(identifier),
        ))
        return str(span.id)

    qid = await span_for(ASK)
    aid = await span_for(ANSWER)
    # Another real, owner-visible original that was never sent to this run.
    unrelated = Capture(user_id=mock_user.id, kind="note", text_content=ANSWER, captured_at=datetime(2018, 1, 1))
    session.add(unrelated)
    await session.flush()
    unseen = await ensure_capture_text_evidence(session, unrelated, ANSWER)
    valid = {"question_span_id": qid, "question_quote": ASK, "answer_span_id": aid, "answer_quote": ANSWER}
    await read_batch(session, questions=(ASK,), invalid=(
        {**valid, "answer_quote": "Invented answer"},
        {**valid, "question_span_id": str(uuid.uuid4())},
        {**valid, "answer_span_id": str(unseen.id)},
        {**valid, "answer_span_id": qid, "answer_quote": ASK},
    ))
    assert not await links(async_client)
    assert not await session.scalar(select(QuestionEvidence).where(QuestionEvidence.answer_span_id.is_not(None)))
    run = await session.scalar(select(DerivationRun).where(DerivationRun.purpose == "incremental_interpretation"))
    assert run.output_refs["discarded_links"] == 4


async def test_no_implicit_english_rule_when_reader_abstains(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    from app.models.files import Commitment

    original = await note(async_client, ASK)
    await note(async_client, ANSWER)
    await note(async_client, "Remind me to renew passport due Monday")
    await read_batch(session)
    assert not await links(async_client, original)
    assert not await session.scalar(select(Commitment))
    processing = (await async_client.get(f"/api/v1/captures/{original}")).json()["processing"]
    assert processing["actions"] == "completed", processing
    assert processing["action_result"]["commitment_ids"] == []


@pytest.mark.parametrize("billing", [True, False])
async def test_refused_or_invalid_reading_keeps_original_and_exposes_recovery(
    async_client: AsyncClient, mock_user: User, session: AsyncSession, monkeypatch: pytest.MonkeyPatch, billing: bool,
) -> None:
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.models.accounting import AIUsage
    from app.models.files import Commitment
    from tests.test_incremental_intelligence import process_pending

    identifier = await note(async_client, ASK)

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        if billing:
            raise ModelHTTPError(402, "test", {"message": "private provider details"})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"proposals": [{}]})])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "scripted"))
    job, = await process_pending(session)
    assert job.status == "failed" and job.output_refs["coverage"] == "incomplete"
    assert len((await session.scalars(select(AIUsage))).all()) == (1 if billing else 2)
    detail = await async_client.get(f"/api/v1/captures/{identifier}")
    assert detail.status_code == 200 and "private provider details" not in detail.text
    assert detail.json()["capture"]["text_content"] == ASK
    status = detail.json()["processing"]
    assert status["preservation"] == "saved" and status["understanding"] == "failed"
    assert status.get("understanding_reason") == ("provider_billing" if billing else None)
    assert not await session.scalar(select(Commitment))
    retry = await async_client.post(f"/api/v1/captures/{identifier}/retry")
    assert retry.status_code == 200 and retry.json()["processing"]["understanding"] == "pending"


async def test_inspecting_an_older_answer_does_not_replay_its_tasks(
    async_client: AsyncClient, mock_user: User, session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.models.files import Commitment
    from app.services.intake import ensure_capture_text_evidence
    from tests.reader_fixtures import obligation
    from tests.test_incremental_intelligence import process_pending

    old = "I need to pick up the gallery passes from Simone."
    original = Capture(user_id=mock_user.id, kind="note", captured_at=datetime.now(UTC).replace(tzinfo=None),
                       text_content=old, status="ready")
    session.add(original)
    await session.flush()
    prior = await ensure_capture_text_evidence(session, original, old)
    await session.commit()
    question = "Who has our gallery passes?"
    identifier = await note(async_client, question)

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        if not any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
            return ModelResponse(parts=[ToolCallPart("inspect_span", {"span_id": str(prior.id)})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Found a related note",
            "answers": [{"question_span_id": json.loads(prompt)["evidence"][0]["span_id"],
                         "question_quote": question, "answer_span_id": str(prior.id), "answer_quote": old}],
            "proposals": [{"span_id": str(prior.id), "observation": obligation(old, "Pick up gallery passes")}],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "scripted"))
    job, = await process_pending(session)
    assert job.output_refs["rejected_proposals"] == 1
    assert job.output_refs["coverage"] == "incomplete"
    assert (await links(async_client, identifier))[0]["quote"] == old
    assert not await session.scalar(select(Commitment))
