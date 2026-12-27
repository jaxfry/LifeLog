import json
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from sqlmodel import select

from app.loader.contracts import ExtensionManifest
from app.loader.runner import _load_extension_module
from app.models.auth import User
from app.models.config import Extension
from app.models.context import ReviewItem
from app.models.files import Commitment, PlanBlock
from app.models.kernel import Entity, Relation
from app.models.sources import SourceCheckpoint, SourceConnection
from app.services.extension_runtime import poll_source_connection
from app.services.source_secrets import set_source_secret
from lifelog_sdk import PollContext
from lifelog_sdk.testing import assert_no_secret_echo, run_poller_contract, validate_normalizer

SAMPLE_ICS_V1 = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//LifeLog Test//EN\r
X-WR-CALNAME:School Schedule\r
X-WR-TIMEZONE:America/Vancouver\r
BEGIN:VEVENT\r
UID:evt-100@example.com\r
SUMMARY:Calculus Midterm\r
DESCRIPTION:Covers chapters 1\\, 2\\, and 3\\nBring calculator\r
LOCATION:Room 204\r
DTSTART:20261015T160000Z\r
DTEND:20261015T173000Z\r
LAST-MODIFIED:20261001T120000Z\r
SEQUENCE:0\r
BEGIN:VALARM\r
TRIGGER:-PT15M\r
ACTION:DISPLAY\r
SUMMARY:Alarm should not overwrite event summary\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:evt-allday@example.com\r
SUMMARY:Reading Break\r
DTSTART;VALUE=DATE:20261110\r
DTEND;VALUE=DATE:20261111\r
END:VEVENT\r
END:VCALENDAR\r
"""

SAMPLE_ICS_V2 = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//LifeLog Test//EN\r
X-WR-CALNAME:School Schedule\r
BEGIN:VEVENT\r
UID:evt-100@example.com\r
SUMMARY:Calculus Midterm\r
DESCRIPTION:Moved to Friday\r
LOCATION:Room 204\r
DTSTART:20261016T160000Z\r
DTEND:20261016T180000Z\r
LAST-MODIFIED:20261005T120000Z\r
SEQUENCE:1\r
END:VEVENT\r
END:VCALENDAR\r
"""


class _MockIcsClient:
    responses: list[httpx.Response] = []
    requests: list[tuple[str, dict]] = []

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, *, headers):
        self.requests.append((str(url), dict(headers)))
        return self.responses.pop(0)


def _ics_response(status_code: int, text: str = "", headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code,
        text=text,
        headers=headers or {},
        request=httpx.Request("GET", "https://calendar.example/private/basic.ics"),
    )


@pytest.mark.unit
def test_ics_manifest_is_valid_server_poller():
    raw = json.loads(
        (Path(__file__).parents[1] / "extensions/com.lifelog.ics/manifest.json").read_text()
    )
    manifest = ExtensionManifest.model_validate(raw)
    assert manifest.is_server_poller() is True
    assert manifest.is_client_collector() is False
    assert manifest.collection_mode == "server_poll"
    assert len(manifest.entity_mappings) == 2
    assert len(manifest.relation_mappings) == 2
    assert len(manifest.commitment_mappings) == 1
    assert manifest.life_areas[0].slug == "schedule"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_ics_poller_and_normalizer_pass_sdk_contracts(monkeypatch):
    poller = _load_extension_module("com.lifelog.ics", "poller.py")
    processor = _load_extension_module("com.lifelog.ics", "processor.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _MockIcsClient)
    _MockIcsClient.requests = []
    _MockIcsClient.responses = [
        _ics_response(200, SAMPLE_ICS_V1, headers={"ETag": '"v1"', "Last-Modified": "Thu, 01 Oct 2026 12:00:00 GMT"}),
        _ics_response(304),
    ]

    secret_url = "webcal://calendar.example/private/top-secret-token-xyz/basic.ics"
    context = PollContext(
        connection_id="00000000-0000-0000-0000-000000000002",
        config={"timezone": "America/Vancouver"},
        secrets={"feed_url": secret_url},
        checkpoint={},
    )

    page = await run_poller_contract(poller.poll, context)
    assert_no_secret_echo(page, context)
    assert len(page.records) == 2
    assert page.records[0].external_key == "ics:event:evt-100@example.com"
    assert page.records[0].payload["summary"] == "Calculus Midterm"
    assert page.records[0].payload["description"] == "Covers chapters 1, 2, and 3\nBring calculator"
    assert page.records[0].payload["location"] == "Room 204"
    assert page.records[0].payload["calendar_name"] == "School Schedule"
    assert page.records[1].payload["all_day"] is True
    assert page.next_checkpoint["etag"] == '"v1"'
    assert _MockIcsClient.requests[0][0].startswith("https://")

    envelopes = validate_normalizer(processor.normalize, page.records[0].payload)
    assert len(envelopes) == 1
    assert envelopes[0].type == "calendar_event"
    assert envelopes[0].data["uid"] == "evt-100@example.com"

    # Second poll with ETag receives 304 Not Modified
    not_modified_ctx = PollContext(
        connection_id=context.connection_id,
        config=context.config,
        secrets=context.secrets,
        checkpoint=page.next_checkpoint,
    )
    second_page = await run_poller_contract(poller.poll, not_modified_ctx)
    assert_no_secret_echo(second_page, not_modified_ctx)
    assert second_page.records == []
    assert _MockIcsClient.requests[1][1]["If-None-Match"] == '"v1"'


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ics_poll_source_connection_creates_entities_commitments_and_supersedes_due_dates(
    session,
    monkeypatch,
):
    manifest_data = json.loads(
        (Path(__file__).parents[1] / "extensions/com.lifelog.ics/manifest.json").read_text()
    )
    user = User(username="ics-owner", hashed_password="x")
    extension = Extension(
        id="com.lifelog.ics",
        version=manifest_data["version"],
        api_version=manifest_data["api_version"],
        config=manifest_data,
        is_active=True,
    )
    session.add(user)
    session.add(extension)
    await session.flush()

    connection = SourceConnection(
        user_id=user.id,
        extension_id="com.lifelog.ics",
        name="School Calendar Feed",
        config={"timezone": "America/Vancouver"},
    )
    session.add(connection)
    await session.flush()
    await set_source_secret(
        session,
        connection.id,
        "feed_url",
        "https://calendar.example/private/secret-feed/basic.ics",
    )
    await session.commit()

    @asynccontextmanager
    async def session_factory():
        yield session

    poller = _load_extension_module("com.lifelog.ics", "poller.py")
    monkeypatch.setattr("app.services.extension_runtime.async_session_factory", session_factory)
    monkeypatch.setattr(poller.httpx, "AsyncClient", _MockIcsClient)
    _MockIcsClient.requests = []
    _MockIcsClient.responses = [
        _ics_response(200, SAMPLE_ICS_V1, headers={"ETag": '"v1"'}),
    ]

    first_counts = await poll_source_connection(connection.id)
    assert first_counts == {"received": 2, "created": 2}

    checkpoint = (
        await session.execute(
            select(SourceCheckpoint).where(SourceCheckpoint.connection_id == connection.id)
        )
    ).scalars().one()
    assert checkpoint.value["etag"] == '"v1"'
    assert "secret-feed" not in json.dumps(checkpoint.value)

    entities = (
        await session.execute(select(Entity).where(Entity.owner_user_id == user.id))
    ).scalars().all()
    assert {e.name for e in entities} >= {"Calculus Midterm", "Room 204", "Reading Break"}
    relations = (await session.execute(select(Relation))).scalars().all()
    assert any(r.predicate == "located_at" for r in relations)

    midterm = (
        await session.execute(
            select(Commitment).where(
                Commitment.owner_user_id == user.id,
                Commitment.title == "Calculus Midterm",
            )
        )
    ).scalars().one()
    assert midterm.due_at == datetime(2026, 10, 15, 17, 30)

    plan = PlanBlock(
        owner_user_id=user.id,
        commitment_id=midterm.id,
        start_at=datetime(2026, 10, 14, 10, 0),
        end_at=datetime(2026, 10, 14, 12, 0),
        status="accepted",
    )
    session.add(plan)
    await session.commit()

    # Second poll: midterm moved to Oct 16
    _MockIcsClient.responses = [
        _ics_response(200, SAMPLE_ICS_V2, headers={"ETag": '"v2"'}),
    ]
    second_counts = await poll_source_connection(connection.id)
    assert second_counts == {"received": 1, "created": 1}

    await session.refresh(midterm)
    await session.refresh(plan)
    assert midterm.status == "cancelled"
    assert midterm.superseded_by is not None
    assert plan.status == "cancelled"

    updated_midterm = await session.get(Commitment, midterm.superseded_by)
    assert updated_midterm is not None
    assert updated_midterm.due_at == datetime(2026, 10, 16, 18, 0)

    reviews = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == user.id,
                ReviewItem.kind == "commitment_revision",
            )
        )
    ).scalars().all()
    assert len(reviews) == 1
    assert "Calculus Midterm" in reviews[0].title
