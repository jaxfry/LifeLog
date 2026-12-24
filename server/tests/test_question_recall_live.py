"""Opt-in end-to-end check with synthetic originals and the configured extraction model."""

import os

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.files import Commitment
from app.models.intelligence import MemoryReading
from tests.test_incremental_intelligence import process_pending
from tests.test_question_recall import decide, links
from tests.test_return_experience import note

pytestmark = [pytest.mark.live, pytest.mark.integration,
              pytest.mark.skipif(os.environ.get("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Opt-in model evaluation")]


async def read_originals(session: AsyncSession) -> None:
    jobs = await process_pending(session)
    for job in jobs:
        print({"status": job.status, "error": job.error_type, **{
            key: job.output_refs.get(key) for key in (
                "coverage", "requests", "tool_calls", "rejections", "question_links", "discarded_links",
            )
        }})
    assert jobs and all(job.status == "completed" for job in jobs)
    readings = await session.scalars(select(MemoryReading))
    print([(item["kind"], item["quote"]) for row in readings for item in row.observations])


async def test_real_reader_connects_different_wording_across_batches(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    question = "¿Qué material eligió Inés para las cortinas del faro?"
    receipt = await note(async_client, question)
    await note(async_client, "I still wonder which constellation was engraved on Rowan's locket.")
    await note(async_client, "I owe Priya a sketch of the courtyard before tomorrow.")
    assert not await links(async_client)
    assert not (await session.scalars(select(Commitment))).all()
    await read_originals(session)
    source = "Inés finally picked unbleached linen for the lighthouse drapes."
    evidence = await note(async_client, source)
    await note(async_client, "Rowan and I talked about constellations over lunch. The locket is still a mystery.")
    await read_originals(session)
    page = await links(async_client)
    usages = list(await session.scalars(select(AIUsage)))
    work = list(await session.scalars(select(Commitment)))
    print({"requests": len(usages), "usd": sum(row.cost for row in usages),
           "pairs": [(item["question"], item["quote"]) for item in page], "tasks": [r.title for r in work]})
    assert usages and all(not row.data.get("simulated") for row in usages)
    item, = page
    assert item["question_id"] == receipt and item["capture_id"] == evidence
    assert item["quote"] in source and item["question"] in question
    assert len(work) == 1 and "sketch" in work[0].title.casefold()
    assert await decide(async_client, item, "keep") == 200
    assert not await links(async_client)
    assert (await links(async_client, receipt))[0]["choice"] == "keep"
    assert len((await session.scalars(select(AIUsage))).all()) == len(usages)


async def test_real_reader_finds_an_earlier_answer_and_ignores_other_peoples_work(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    answer = "For the encore we settled on E-flat major so the altos can reach it."
    original = await note(async_client, answer)
    await note(async_client, "Theo has to pick up the posters after lunch. He asked whether I liked the design.")
    await read_originals(session)
    question = "Trying to remember which key we agreed on for the encore"
    later = await note(async_client, question)
    await note(async_client, "We haven't picked a key for the opening number yet.")
    await read_originals(session)
    items = await links(async_client, later)
    assert {item["capture_id"] for item in items} == {original}
    assert "E-flat" in items[0]["quote"] and items[0]["quote"] in answer
    assert not await session.scalar(select(Commitment))
    assert await session.scalar(select(AIUsage))
