"""CC: model status surface, brief-line serve path, raw-boundary opt-in.

Synthetic only, fake clients, no key material anywhere in payloads.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.auth import User
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment
from app.models.ownership import AgentAuditEvent
from app.models.sources import SourceConnection
from app.services.mcp_server import compile_context_brief
from app.services.model_status import model_status
from app.services.model_wiring import run_brief_phrasing_for_owner
from app.services.stakes_gate import brief_line_hash, serve_brief_line

TODAY = date(2027, 1, 4)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _user(session) -> User:
    user = User(username=f"cc-{uuid.uuid4().hex[:8]}",
                email=f"cc-{uuid.uuid4().hex[:8]}@example.test",
                hashed_password="x")
    session.add(user)
    await session.flush()
    return user


def _cache(title, due, text, *, source="model", for_date=TODAY):
    return {"brief_line": {
        "text": text, "source": source, "for_date": for_date.isoformat(),
        "hash": brief_line_hash(title, due),
        "prompt_version": "bq-brief-phrase-v1"}}


# ------------------------------------------------------------- status

@pytest.mark.asyncio
async def test_status_all_off_is_honest(session: AsyncSession, monkeypatch):
    user = await _user(session)
    for flag in ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
                 "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
                 "MODEL_ASK_PIPELINE_ENABLED"):
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] == "all_off"
    assert all(lane["state"] == "off" for lane in status["lanes"])
    assert status["provider"]["key_configured"] is False
    assert status["egress"]["calls"] == 0
    assert "DEEPSEEK_API_KEY" in status["next_step"]


@pytest.mark.asyncio
async def test_status_enabled_no_key_never_reads_as_working(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "MODEL_BRIEF_PHRASING_ENABLED", True)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] == "enabled_no_key"
    lane = next(x for x in status["lanes"] if x["id"] == "brief_phrasing")
    assert lane["state"] == "on_no_key"
    assert lane["ever_succeeded"] is False
    assert "not working" in status["headline"]


@pytest.mark.asyncio
async def test_status_ready_unproven_and_egress_ledger(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "MODEL_STAKES_ENABLED", True)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "sk-test-not-real")
    session.add(AgentAuditEvent(
        owner_user_id=user.id, actor_type="system", action="model_egress",
        target_type="stakes_gate",
        detail={"purpose": "stakes_tier", "provider": "deepseek"}))
    await session.flush()
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] == "ready"
    assert "Not yet proven" in status["headline"]
    lane = next(x for x in status["lanes"] if x["id"] == "nightly_stakes")
    assert lane["state"] == "on_ready"
    assert lane["egress_calls_7d"] == 1
    # Key material never rides the payload.
    assert "sk-test-not-real" not in json.dumps(status)
    assert status["provider"]["egress_host"]


@pytest.mark.asyncio
async def test_status_paused_lane(session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "MODEL_NIGHTLY_ENABLED", True)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "sk-test-not-real")
    session.add(AgentAuditEvent(
        owner_user_id=user.id, actor_type="system", action="model_queue",
        target_type="nightly_inference",
        detail={"purpose": "nightly_inference", "reason": "down"}))
    await session.flush()
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] in {"paused", "stale"}
    lane = next(x for x in status["lanes"]
                if x["id"] == "nightly_adjudication")
    assert lane["pending"] == 1
    assert lane["state"] in {"on_paused", "on_stale"}


@pytest.mark.asyncio
async def test_model_status_api(async_client, mock_user):
    response = await async_client.get("/api/v1/model/status")
    assert response.status_code == 200
    body = response.json()
    assert body["overall"] in {
        "all_off", "enabled_no_key", "partial_no_key", "ready",
        "paused", "stale"}
    assert len(body["lanes"]) == 6  # DQ: + memory_synthesis


# --------------------------------------------------- brief-line serve

def test_serve_brief_line_validator():
    title, due = "Physics problem set 7", "2027-01-04"
    ok = serve_brief_line(
        _cache(title, due, "Physics problem set 7 is due today."),
        title=title, due_date=due, status="planned", today=TODAY)
    assert ok["source"] == "model"

    cases = [
        # rename invalidates hash
        (_cache(title, due, "Physics problem set 7 is due today."),
         "Physics problem set 8", due, "planned", [], "stale_hash"),
        # stale for_date
        (_cache(title, due, "Physics problem set 7 is due today.",
                for_date=TODAY - timedelta(days=3)),
         title, due, "planned", [], "stale_for_date"),
        # template cache never fakes model
        (_cache(title, due, "Physics problem set 7 — due 2027-01-04",
                source="template"),
         title, due, "planned", [], "not_model"),
        # novel number
        (_cache(title, due, "Physics problem set 7, chapter 99, due today."),
         title, due, "planned", [], "novel_number"),
        # suppression added after generation
        (_cache(title, due, "Physics problem set 7 is due today."),
         title, due, "planned", ["physics"], "suppressed"),
        # hedge stripped on suggested
        (_cache(title, due, "Physics problem set 7 is due today."),
         title, due, "suggested", [], "hedge_stripped"),
    ]
    for cache, t, d, st, patterns, reason in cases:
        served = serve_brief_line(
            cache, title=t, due_date=d, status=st, today=TODAY,
            suppression_patterns=patterns)
        assert served["source"] == "template", (reason, served)
        assert served["reason"] == reason, served
        assert served["text"]  # fallback is a line, never silence


async def _brief_setup(session, user, rows_spec):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    today = _now().date()
    for title, offset, cache_text in rows_spec:
        due = (today + timedelta(days=offset)).isoformat()
        data = {"due_date": due, "deadline_timezone": "America/Vancouver",
                "date_status": "resolved",
                "capture_ids": [str(uuid.uuid4())]}
        if cache_text:
            data.update(_cache(title, due, cache_text, for_date=today))
        session.add(Commitment(owner_user_id=user.id, title=title,
                               status="planned", data=data))
    await session.commit()
    return grant


@pytest.mark.asyncio
async def test_brief_serves_validated_model_line_and_template_fallback(
        session: AsyncSession, mock_user):
    grant = await _brief_setup(session, mock_user, [
        ("Physics problem set 7", 0, "Physics problem set 7 is due today."),
        ("Chemistry lab report", 0, None),
    ])
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=6000)
    by_title = {e["title"]: e for e in brief["open_commitments"]}
    physics = by_title["Physics problem set 7"]
    assert physics["brief_line"] == "Physics problem set 7 is due today."
    assert physics["brief_line_source"] == "model"
    chem = by_title["Chemistry lab report"]
    assert chem["brief_line_source"] == "template"
    assert "Chemistry lab report" in chem["brief_line"]
    # Highlight uses the model line, not template phrasing.
    assert "Physics problem set 7 is due today." in brief["highlights"]
    # Raw cache never ships.
    assert "_brief_cache" not in json.dumps(brief)

    compact = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, mode="compact")
    lines = [e.get("line") for e in compact["open_commitments"]]
    assert "Physics problem set 7 is due today." in lines


@pytest.mark.asyncio
async def test_brief_stale_cache_falls_back(session, mock_user):
    today = _now().date()
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    due = today.isoformat()
    data = {"due_date": due, "date_status": "resolved",
            "capture_ids": [str(uuid.uuid4())]}
    data.update(_cache("Essay draft", due, "Essay draft is due today.",
                       for_date=today - timedelta(days=5)))
    session.add(Commitment(owner_user_id=mock_user.id, title="Essay draft",
                           status="planned", data=data))
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=6000)
    entry = brief["open_commitments"][0]
    assert entry["brief_line_source"] == "template"
    assert "Essay draft is due today." not in brief["highlights"]


# ------------------------------------------- pre-gen walls (CC fixes)

class _RemotePhraseClient:
    provider = "fake-remote"
    model = "fake"
    remote = True

    def __init__(self):
        self.prompts = []

    async def complete(self, prompt):
        from app.services.model_layer import ModelResponse

        self.prompts.append(prompt)
        entries = json.loads(prompt.split("\n", 1)[1])
        return ModelResponse(
            raw_text=json.dumps({"lines": [
                {"id": e["id"], "text": f"{e['title']} is coming up."}
                for e in entries]}),
            provider=self.provider, model=self.model)


@pytest.mark.asyncio
async def test_phrasing_never_egresses_other_subject_or_sensitive(
        session: AsyncSession):
    user = await _user(session)
    due = TODAY.isoformat()
    session.add(Commitment(
        owner_user_id=user.id, title="Team lunch", status="planned",
        data={"due_date": due}))
    session.add(Commitment(
        owner_user_id=user.id, title="Proxy secret errand",
        status="planned", subject_id=uuid.uuid4(),
        data={"due_date": due}))
    session.add(Commitment(
        owner_user_id=user.id, title="Therapy appointment",
        status="planned", data={"due_date": due}))
    await session.flush()
    client = _RemotePhraseClient()
    result = await run_brief_phrasing_for_owner(
        session, user.id, client=client,
        now=datetime(2027, 1, 4, 3, 45))
    prompt = "\n".join(client.prompts)
    assert "Team lunch" in prompt
    assert "Proxy secret errand" not in prompt
    assert "Therapy appointment" not in prompt
    assert result["skipped_sensitive"] == 1
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    by_title = {r.title: (r.data or {}).get("brief_line") for r in rows}
    assert by_title["Proxy secret errand"] is None
    assert by_title["Therapy appointment"]["source"] == "template"
    assert by_title["Team lunch"]["source"] == "model"


# ------------------------------------------------------ raw boundary

async def _connection(session, user, extension_id, config=None):
    conn = SourceConnection(
        user_id=user.id, extension_id=extension_id, name="Src",
        config=config or {}, status="active", is_active=True)
    session.add(conn)
    await session.commit()
    return conn


@pytest.mark.asyncio
async def test_raw_boundary_opt_in_surface(async_client, session, mock_user):
    conn = await _connection(session, mock_user, "com.lifelog.spotify")
    got = await async_client.get(f"/api/v1/sources/{conn.id}/raw-boundary")
    assert got.status_code == 200
    assert got.json()["supported"] is True
    assert got.json()["enabled"] is False

    put = await async_client.put(
        f"/api/v1/sources/{conn.id}/raw-boundary",
        json={"enabled": True,
              "boundary_ctx": {"self_ids": {"spotify": "me123"}}})
    assert put.status_code == 200, put.text
    assert put.json()["enabled"] is True
    assert put.json()["state"]["totals"]["received"] == 0

    off = await async_client.put(
        f"/api/v1/sources/{conn.id}/raw-boundary", json={"enabled": False})
    assert off.json()["enabled"] is False


@pytest.mark.asyncio
async def test_raw_boundary_unsupported_and_missing_ctx_fail_loudly(
        async_client, session, mock_user):
    gmail = await _connection(session, mock_user, "com.lifelog.gmail")
    put = await async_client.put(
        f"/api/v1/sources/{gmail.id}/raw-boundary", json={"enabled": True})
    assert put.status_code == 400

    bank = await _connection(session, mock_user, "com.lifelog.banking")
    put = await async_client.put(
        f"/api/v1/sources/{bank.id}/raw-boundary", json={"enabled": True})
    assert put.status_code == 400
    assert "source_timezone" in put.json()["detail"]

    put = await async_client.put(
        f"/api/v1/sources/{bank.id}/raw-boundary",
        json={"enabled": True, "boundary_ctx": {
            "source_timezone": "America/Vancouver",
            "banking_date_format": "%m/%d/%Y", "currency": "CAD"}})
    assert put.status_code == 200, put.text
    assert put.json()["enabled"] is True

    bad_tz = await async_client.put(
        f"/api/v1/sources/{bank.id}/raw-boundary",
        json={"enabled": True, "boundary_ctx": {
            "source_timezone": "Not/AZone",
            "banking_date_format": "%m/%d/%Y"}})
    assert bad_tz.status_code == 400


@pytest.mark.asyncio
async def test_raw_boundary_malformed_stored_ctx_is_400_not_500(
        async_client, session, mock_user):
    conn = await _connection(
        session, mock_user, "com.lifelog.spotify",
        config={"boundary_ctx": {"bogus_field": 1}})
    put = await async_client.put(
        f"/api/v1/sources/{conn.id}/raw-boundary", json={"enabled": True})
    assert put.status_code == 400


@pytest.mark.asyncio
async def test_raw_boundary_other_owner_404(async_client, session, mock_user):
    other = await _user(session)
    conn = await _connection(session, other, "com.lifelog.spotify")
    got = await async_client.get(f"/api/v1/sources/{conn.id}/raw-boundary")
    assert got.status_code == 404
