"""Megaloop cycle 5 impl AA: voice ask, OAuth GET callback, shape inbox.

Synthetic only. Voice Ask quotes saved evidence or abstains (suppressed
topics never spoken); the OAuth browser callback needs no JWT but rests
on single-use state + PKCE and never echoes tokens; shape extraction
arrives in the Inbox from capture processing and dismissal leaves a
tombstone that rescan/reprocessing cannot resurrect.
"""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.voice_ask import normalize_question
from lifelog_sdk.oauth import OAuthHttpResponse


def test_normalize_question_strips_wake_phrase():
    assert normalize_question("Hey LifeLog, where is the recorder?") == \
        "where is the recorder?"
    assert normalize_question("  what   did Maya say ") == "what did Maya say"


@pytest.mark.asyncio
async def test_voice_ask_quotes_evidence_with_citation(
    async_client: AsyncClient, mock_user: User,
):
    created = await async_client.post("/api/v1/captures/notes", json={
        "text": "The blue recorder is in the top drawer of the desk. "
                "Return it to Maya on Friday."})
    assert created.status_code == 201, created.text

    response = await async_client.post("/api/v1/voice/ask", json={
        "question": "Hey LifeLog, where is the blue recorder?"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["abstained"] is False
    assert "blue recorder is in the top drawer" in body["spoken_text"]
    assert len(body["spoken_text"]) <= 480
    assert body["citations"] and body["citations"][0]["quote"]
    assert body["why_now"]["source_refs"]
    assert body["next_proposal"] is None  # never chains a question
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.asyncio
async def test_voice_ask_abstains_and_never_speaks_suppressed(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    await async_client.post("/api/v1/captures/notes", json={
        "text": "The blue recorder is in the top drawer of the desk."})

    unknown = await async_client.post("/api/v1/voice/ask", json={
        "question": "What is the wifi password at the cabin?"})
    assert unknown.json()["abstained"] is True
    assert unknown.json()["citations"] == []

    session.add(SuppressedTopic(owner_user_id=mock_user.id,
                                pattern="recorder"))
    await session.commit()
    suppressed = await async_client.post("/api/v1/voice/ask", json={
        "question": "Where is the blue recorder?"})
    assert suppressed.json()["abstained"] is True
    assert "drawer" not in suppressed.json()["spoken_text"]


class _MockTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, method, url, data, headers):
        self.calls.append((method, url, dict(data), dict(headers)))
        return self.responses.pop(0)


async def _connection(session, user):
    from app.models.config import Extension
    from app.models.sources import SourceConnection
    from app.services.source_secrets import set_source_secret

    if await session.get(Extension, "com.lifelog.gmail") is None:
        session.add(Extension(id="com.lifelog.gmail", version="0.1.0",
                              config={"id": "com.lifelog.gmail",
                                      "version": "0.1.0",
                                      "capabilities": ["collector"]}))
    connection = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.gmail",
        name="Gmail", config={"oauth_client_id": "byo-client-id"})
    session.add(connection)
    await session.flush()
    await set_source_secret(session, connection.id,
                            "oauth_client_secret", "byo-client-secret")
    await session.commit()
    return connection


async def _start(async_client, connection):
    start = await async_client.post(
        f"/api/v1/sources/{connection.id}/oauth/start",
        json={"redirect_uri":
              f"http://localhost:8000/api/v1/sources/{connection.id}"
              "/oauth/callback"})
    assert start.status_code == 200, start.text
    body = start.json()
    assert body["browser_callback_path"] == \
        f"/api/v1/sources/{connection.id}/oauth/callback"
    return parse_qs(urlparse(body["authorize_url"]).query)["state"][0]


@pytest.mark.asyncio
async def test_oauth_browser_get_callback_connects_and_blocks_replay(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    from app.main import app
    from app.services.source_secrets import get_source_secrets

    connection = await _connection(session, mock_user)
    state = await _start(async_client, connection)
    app.state.oauth_transport = _MockTransport([OAuthHttpResponse(200, {
        "access_token": "at-browser", "refresh_token": "rt-browser",
        "expires_in": 3600,
        "scope": "https://www.googleapis.com/auth/gmail.readonly"})])
    try:
        done = await async_client.get(
            f"/api/v1/sources/{connection.id}/oauth/callback",
            params={"code": "code-1", "state": state})
        assert done.status_code == 200, done.text
        assert "Connected" in done.text
        assert "at-browser" not in done.text
        assert "code-1" not in done.text and state not in done.text
        assert done.headers["referrer-policy"] == "no-referrer"
        secrets = await get_source_secrets(session, connection.id)
        assert secrets["access_token"] == "at-browser"
        assert "oauth_pending" not in secrets

        replay = await async_client.get(
            f"/api/v1/sources/{connection.id}/oauth/callback",
            params={"code": "code-1", "state": state})
        assert replay.status_code == 400
    finally:
        app.state.oauth_transport = None


@pytest.mark.asyncio
async def test_oauth_browser_denial_is_visible_and_state_gated(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    from app.models.sources import SourceConnection
    from app.services.source_secrets import list_source_secret_keys

    connection = await _connection(session, mock_user)
    state = await _start(async_client, connection)

    # Wrong state cannot cancel the legitimate in-flight flow.
    forged = await async_client.get(
        f"/api/v1/sources/{connection.id}/oauth/callback",
        params={"error": "access_denied", "state": "wrong-state"})
    assert forged.status_code == 400
    assert "oauth_pending" in await list_source_secret_keys(
        session, connection.id)

    denied = await async_client.get(
        f"/api/v1/sources/{connection.id}/oauth/callback",
        params={"error": "access_denied", "state": state})
    assert denied.status_code == 200
    assert "nothing was" in denied.text
    assert "oauth_pending" not in await list_source_secret_keys(
        session, connection.id)
    refreshed = await session.get(SourceConnection, connection.id)
    await session.refresh(refreshed)
    assert refreshed.status == "error"
    assert "access_denied" in (refreshed.last_sync_error or "")


async def _shape_cards(session, user):
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "shape_proposal",
    ))).scalars())


@pytest.mark.asyncio
async def test_shape_arrives_in_inbox_and_accept_tracks(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    created = await async_client.post("/api/v1/captures/notes", json={
        "text": "Water the plants every 2 days while I am away."})
    assert created.status_code == 201, created.text

    cards = await _shape_cards(session, mock_user)
    assert len(cards) == 1 and cards[0].status == "pending"
    assert cards[0].payload["shape"]["every_minutes"] == 2880
    inbox = await async_client.get("/api/v1/inbox")
    assert any(item["kind"] == "shape_proposal" for item in inbox.json())

    decided = await async_client.post(
        f"/api/v1/inbox/{cards[0].id}/decision",
        json={"decision": "accept", "value": {}})
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "accepted"
    commitments = list((await session.execute(
        select(Commitment))).scalars())
    assert len(commitments) == 1
    assert commitments[0].status == "planned"
    assert commitments[0].data["shape"]["type"] == "interval"

    # Reprocessing the same capture creates no second card/commitment.
    capture = await session.get(Capture, cards[0].capture_id)
    from app.services.intake import interpret_quick_note

    await interpret_quick_note(session, capture)
    await session.commit()
    assert len(await _shape_cards(session, mock_user)) == 1
    assert len(list((await session.execute(
        select(Commitment))).scalars())) == 1


@pytest.mark.asyncio
async def test_shape_dismiss_tombstone_blocks_rescan_and_reprocess(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    created = await async_client.post("/api/v1/captures/notes", json={
        "text": "Acme Studio owes me CAD 1,200 by 2026-02-01."})
    assert created.status_code == 201, created.text
    cards = await _shape_cards(session, mock_user)
    assert len(cards) == 1
    key = cards[0].payload["proposal_key"]
    capture_id = cards[0].capture_id

    decided = await async_client.post(
        f"/api/v1/inbox/{cards[0].id}/decision",
        json={"decision": "dismiss", "value": {}})
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "dismissed"

    scan = await async_client.post(
        "/api/v1/anylife/shape-proposals/scan", json={})
    assert scan.json()["proposals"] == []

    capture = await session.get(Capture, capture_id)
    from app.services.intake import interpret_quick_note

    await interpret_quick_note(session, capture)
    await session.commit()
    cards = await _shape_cards(session, mock_user)
    assert len(cards) == 1 and cards[0].status == "dismissed"

    # The tombstone also blocks accepting through the scan endpoint.
    accept = await async_client.post(
        "/api/v1/anylife/shape-proposals/accept",
        json={"capture_id": str(capture_id), "proposal_key": key})
    assert accept.status_code == 409
    assert list((await session.execute(select(Commitment))).scalars()) == []


@pytest.mark.asyncio
async def test_shape_dismiss_endpoint_and_other_actor_quarantine(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    # Direct DB capture: no processing ran, so no Inbox card exists yet.
    capture = Capture(
        user_id=mock_user.id, kind="note",
        text_content="Feed the cat every 4 hours.",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        actor_kind="owner", subject_kind="self")
    session.add(capture)
    await session.commit()
    scan = (await async_client.post(
        "/api/v1/anylife/shape-proposals/scan", json={})).json()
    proposal = scan["proposals"][0]

    dismissed = await async_client.post(
        "/api/v1/anylife/shape-proposals/dismiss",
        json={"capture_id": str(capture.id),
              "proposal_key": proposal["proposal_key"]})
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["tombstone"] is True
    rescan = (await async_client.post(
        "/api/v1/anylife/shape-proposals/scan", json={})).json()
    assert rescan["proposals"] == []

    # Someone else's words never mint a shape card for the owner.
    created = await async_client.post("/api/v1/captures/notes", json={
        "text": "Feed the dog every 6 hours.",
        "actor_kind": "other", "actor_label": "Partner",
        "subject_kind": "other", "subject_label": "Dog"})
    assert created.status_code == 201, created.text
    cards = await _shape_cards(session, mock_user)
    assert len(cards) == 1  # only the tombstone above
    assert cards[0].status == "dismissed"
