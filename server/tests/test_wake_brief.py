"""Run with pytest -s to see the synthetic owner-to-Solace handoff."""

import io
import json
import os
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from time import perf_counter

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.auth import User
from app.models.brief import BriefGrant
from app.models.captures import Capture
from app.models.context import LifeArea
from app.services.attention import set_attention_settings
from app.services.brief import MAX_BYTES
from app.services.context import link_target, set_policy
from app.services.intake import ensure_capture_text_evidence
from scripts.solace_wake import wake
from tests.reader_fixtures import read_batch
from tests.test_question_recall import decide, links

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ASK = "Who has the cabin keys?"
ANSWER = "Nina has the cabin keys."
URL = "/api/v1/brief?moment=wake"
GRANTS = "/api/v1/brief/grants"
QUIET = {"moment": "wake", "possible_answer": None}


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def save(client: AsyncClient, area: LifeArea, text: str, age: float) -> str:
    result = await client.post("/api/v1/input", json={
        "text": text, "life_area_ids": [str(area.id)],
        "captured_at": (datetime.now(UTC) - timedelta(hours=age)).isoformat(),
    })
    assert result.status_code == 201, result.text
    return result.json()["capture"]["id"]


async def grant_for(client: AsyncClient, area: LifeArea, question: str) -> dict:
    response = await client.post(GRANTS, json={"area_id": str(area.id), "question_id": question})
    assert response.status_code == 201, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


@pytest_asyncio.fixture
async def home(session: AsyncSession, mock_user: User) -> LifeArea:
    area = LifeArea(user_id=mock_user.id, slug="home", name="Home")
    session.add(area)
    await session.commit()
    return area


async def test_solace_handoff_and_revocation(session: AsyncSession, async_client: AsyncClient) -> None:
    from app.main import app

    owner = User(username="owner", hashed_password="unused")
    other = User(username="other", hashed_password="unused")
    session.add_all([owner, other])
    await session.flush()
    area = LifeArea(user_id=owner.id, slug="home", name="Home")
    session.add(area)
    await session.commit()
    async_client.headers.update(auth(create_access_token(owner.id)))
    question = await save(async_client, area, ASK, 72)
    await read_batch(session, questions=(ASK,))
    grant = await grant_for(async_client, area, question)
    token = grant["token"]
    record = await session.get(BriefGrant, uuid.UUID(grant["id"]))
    assert record.token_hash != token
    assert token not in (await async_client.get(GRANTS)).text
    other_auth = auth(create_access_token(other.id))
    assert (await async_client.get(GRANTS, headers=other_auth)).json() == []
    revoke = f"{GRANTS}/{grant['id']}"
    assert (await async_client.delete(revoke, headers=other_auth)).status_code == 404
    assert (await async_client.post(GRANTS, headers=other_auth, json={
        "area_id": str(area.id), "question_id": question,
    })).status_code == 404
    assert (await async_client.get(URL)).status_code == 401
    async with AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as clock:
        assert (await clock.get(URL)).status_code == 401
        assert (await clock.get("/api/v1/me", headers=auth(token))).status_code == 401
        assert (await clock.get(GRANTS, headers=auth(token))).status_code == 401
        assert (await clock.get("/api/v1/brief?moment=other", headers=auth(token))).status_code == 422
        assert await wake(clock, token) is None
        answer = await save(async_client, area, f"Do not show this. {ANSWER} Or this.", 2)
        await read_batch(session, pairs=((ASK, ANSWER),))
        start = perf_counter()
        response = await clock.get(URL, headers=auth(token))
        elapsed = (perf_counter() - start) * 1000
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        assert len(response.content) <= MAX_BYTES
        # Loading an uncached tokenizer can require a download. The byte bound is always checked offline.
        if os.getenv("LIFELOG_MEASURE_BRIEF") == "1":
            import tiktoken

            count = len(tiktoken.get_encoding("cl100k_base").encode_ordinary(response.text))
            assert count <= 512
            print(f"{count} cl100k_base tokens including IDs and JSON")
        item = response.json()["possible_answer"]
        assert item and item["question_id"] == question and item["answer_id"] == answer
        assert item["quote"] == ANSWER and item["question"] == ASK
        assert "show this" not in response.text and "token" not in response.text
        display = await wake(clock, token)
        assert display and ASK in display and ANSWER in display
        print(f"\n{display}\n{len(response.content)} bytes, {elapsed:.1f} ms in-process")
        assert (await async_client.delete(revoke)).status_code == 204
        with pytest.raises(httpx.HTTPStatusError) as error:
            await wake(clock, token)
        assert error.value.response.status_code == 401
        print("After revocation the same client received HTTP 401.")


async def test_silence_and_erasure(
    session: AsyncSession, async_client: AsyncClient, home: LifeArea, mock_user: User,
) -> None:
    question = await save(async_client, home, ASK, 36)
    answer = await save(async_client, home, ANSWER, 1)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    grant = await grant_for(async_client, home, question)
    headers = auth(grant["token"])

    async def read() -> dict:
        return (await async_client.get(URL, headers=headers)).json()

    assert (await read())["possible_answer"]
    item, = await links(async_client, question, home.id)
    assert await decide(async_client, item, "dismiss", home.id) == 200
    assert await read() == QUIET
    assert await decide(async_client, item, "undo", home.id) == 200
    await set_attention_settings(session, mock_user.id, level="off")
    await session.commit()
    assert await read() == QUIET
    await set_attention_settings(session, mock_user.id, level="digest")
    await session.commit()
    assert (await read())["possible_answer"]
    path = f"/api/v1/captures/{answer}"
    exported = await async_client.get(f"{path}/export")
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        assert json.loads(archive.read("manifest.json"))["capture"]["text_content"] == ANSWER
    assert (await async_client.delete(path)).status_code == 200
    assert await read() == QUIET
    assert (await async_client.get(f"{path}/export")).status_code == 404
    deleted = await async_client.delete(f"/api/v1/captures/{question}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_capture_id"] == str(question)
    assert (await async_client.get(URL, headers=headers)).status_code == 401


async def test_scope_is_live_and_cannot_be_overridden(
    session: AsyncSession, async_client: AsyncClient, home: LifeArea, mock_user: User,
) -> None:
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(work)
    await session.commit()
    question = await save(async_client, home, ASK, 36)
    answer = await save(async_client, work, ANSWER, 1)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER),))
    assert (await async_client.post(GRANTS, json={"area_id": str(work.id), "question_id": question})).status_code == 404
    grant = await grant_for(async_client, home, question)
    headers = auth(grant["token"])
    assert (await async_client.get(f"{URL}&area_id={work.id}", headers=headers)).json() == QUIET
    original = await session.get(Capture, uuid.UUID(answer))
    span = await ensure_capture_text_evidence(session, original, ANSWER)
    await link_target(session, home.id, "evidence_span", span.id)
    await link_target(session, home.id, "capture", original.id, source="recognition_rule")
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).json() == QUIET
    await link_target(session, home.id, "capture", original.id)
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).json()["possible_answer"]["quote"] == ANSWER
    for kind, identifier in [("capture", original.id), ("evidence_span", span.id), ("capture", uuid.UUID(question))]:
        await set_policy(session, mock_user.id, kind, identifier,
                         visibility="selected_areas", allowed_area_ids=[work.id])
        await session.commit()
        assert (await async_client.get(URL, headers=headers)).json() == QUIET
        await set_policy(session, mock_user.id, kind, identifier, visibility="global")
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).json()["possible_answer"]
    await set_policy(session, mock_user.id, "capture", original.id, visibility="private")
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).json() == QUIET
    home.is_active = False
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).status_code == 401
    home.is_active = True
    record = await session.get(BriefGrant, uuid.UUID(grant["id"]))
    record.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    await session.commit()
    assert (await async_client.get(URL, headers=headers)).status_code == 401


@pytest.mark.parametrize(("quote", "age"), [
    (ANSWER, 25), (ANSWER, -1), (ANSWER, 73), ("🔑" * 100, 1), ('"\\' * 100, 1),
])
async def test_old_future_out_of_order_or_oversize_is_quiet(
    session: AsyncSession, async_client: AsyncClient, home: LifeArea, quote: str, age: int,
) -> None:
    question = await save(async_client, home, ASK, 72)
    await save(async_client, home, quote, age)
    await read_batch(session, questions=(ASK,), pairs=((ASK, quote),))
    assert (await links(async_client, question, home.id))[0]["quote"] == quote
    grant = await grant_for(async_client, home, question)
    response = await async_client.get(URL, headers=auth(grant["token"]))
    assert response.json() == QUIET
    assert len(response.content) <= MAX_BYTES


async def test_competing_answers_and_kept_decisions_stay_quiet(
    session: AsyncSession, async_client: AsyncClient, home: LifeArea,
) -> None:
    question = await save(async_client, home, ASK, 36)
    await save(async_client, home, ANSWER, 2)
    alternative = "Sam took the cabin keys."
    await save(async_client, home, alternative, 1)
    await read_batch(session, questions=(ASK,), pairs=((ASK, ANSWER), (ASK, alternative)))
    grant = await grant_for(async_client, home, question)
    headers = auth(grant["token"])
    first, second = await links(async_client, question, home.id)
    assert (await async_client.get(URL, headers=headers)).json() == QUIET
    assert await decide(async_client, first, "keep", home.id) == 200
    assert (await async_client.get(URL, headers=headers)).json() == QUIET
    assert await decide(async_client, first, "dismiss", home.id) == 200
    assert (await async_client.get(URL, headers=headers)).json()["possible_answer"]["quote"] == second["quote"]
