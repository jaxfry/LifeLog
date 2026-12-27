"""Megaloop K: draft life map + QR pairing (synthetic only)."""

import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlmodel import select

from app.models.auth import Device
from app.models.context import LifeArea
from app.models.inference import InferredStructure
from app.models.pairing import PairingSession
from app.services.onboarding import (
    approve_pairing_session,
    build_life_map,
    claim_pairing_session,
    confidence_words,
    create_pairing_session,
    redeem_pairing_session,
)


def _structure(owner_id, *, label, kind="project", confidence=0.9,
               state="proposed"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=confidence, label_confidence=confidence,
        derivation_key=uuid.uuid4().hex, detector="test",
        evidence_day_count=4, source_kinds=["capture"],
        pattern={"session_count": 6},
    )


@pytest.mark.asyncio
async def test_life_map_uncapped_sensitive_gate_and_clusters(session, mock_user):
    for index in range(5):
        session.add(_structure(mock_user.id, label=f"Project {index}"))
    session.add(_structure(mock_user.id, label="Clinic visits",
                           kind="health", confidence=0.95))
    session.add(_structure(mock_user.id, label="Barely forming",
                           confidence=0.2))
    session.add(_structure(mock_user.id, label="Ratified thing",
                           state="ratified"))
    session.add(LifeArea(user_id=mock_user.id, slug="school", name="School"))
    await session.commit()

    life_map = await build_life_map(session, mock_user.id)
    # DG: all 5 eligible proposals show, ranked, recorded in the
    # one AskLedger; sensitive/sub-threshold still withheld.
    assert len(life_map["proposals"]) == 5
    assert life_map["proposal_budget"]["max_asks"] is None
    assert life_map["proposal_budget"]["shown"] == 5
    assert life_map["proposal_budget"]["withheld_by_ask_budget"] == 0
    # Sensitive structure withheld; sub-0.40 invisible; ratified shown.
    labels = [c["label"] for c in life_map["claims"]]
    assert "Clinic visits" not in labels
    assert "Barely forming" not in labels
    assert "Ratified thing" in labels
    assert life_map["withheld_sensitive_count"] == 1
    # Confidence is words, never a percentage anywhere in claims.
    assert all("%" not in c["confidence_words"] for c in life_map["claims"])
    assert {c["confidence_words"] for c in life_map["claims"]} <= {
        "pretty sure", "looks like", "guess"}
    # Inferred clusters are primary; manual areas demoted, not deleted.
    assert life_map["clusters"][0]["kind"] == "project"
    assert [a["name"] for a in life_map["manual_areas"]] == ["School"]
    assert "I can see" in life_map["coverage"]["sentence"]
    assert "can't see" in life_map["coverage"]["sentence"]


@pytest.mark.asyncio
async def test_life_map_thin_is_honest(session, mock_user):
    life_map = await build_life_map(session, mock_user.id)
    assert life_map["thin"] is True
    assert life_map["claims"] == [] and life_map["proposals"] == []


def test_confidence_words_bands():
    assert confidence_words(0.95) == "pretty sure"
    assert confidence_words(0.75) == "looks like"
    assert confidence_words(0.5) == "guess"


async def _created(session, owner_id):
    created = await create_pairing_session(
        session, owner_user_id=owner_id,
        origin="https://lifelog.example.com", device_kind="alarm_clock",
    )
    await session.commit()
    code = parse_qs(urlparse(created["qr_payload"]).query)["code"][0]
    return created, code


@pytest.mark.asyncio
async def test_pairing_happy_path_single_use(session, mock_user):
    owner_id = mock_user.id
    created, code = await _created(session, owner_id)
    assert created["qr_payload"].startswith("lifelog://pair?v=1&")
    # A scanning phone needs the session id in the payload itself:
    # claim/redeem are addressed by session id (lane P).
    payload = parse_qs(urlparse(created["qr_payload"]).query)
    assert payload["session"][0] == created["session_id"]
    assert payload["origin"][0] == "https://lifelog.example.com"
    assert "brief" in created["scope_copy"]  # proposed scope, plain words
    session_id = uuid.UUID(created["session_id"])

    claim = await claim_pairing_session(
        session, session_id=session_id, code=code, device_name="Solace",
    )
    await session.commit()
    assert len(claim["sas"]) == 4

    # Redeem before approval fails; wrong SAS fails.
    with pytest.raises(ValueError):
        await redeem_pairing_session(
            session, session_id=session_id, claim_token=claim["claim_token"])
    with pytest.raises(ValueError):
        await approve_pairing_session(
            session, owner_user_id=owner_id, session_id=session_id,
            sas="0000" if claim["sas"] != "0000" else "1111")
    await session.rollback()

    await approve_pairing_session(
        session, owner_user_id=owner_id, session_id=session_id,
        sas=claim["sas"])
    await session.commit()
    redeemed = await redeem_pairing_session(
        session, session_id=session_id, claim_token=claim["claim_token"])
    await session.commit()
    device = await session.get(Device, redeemed["device_id"])
    assert device is not None and device.user_id == owner_id
    assert device.api_key_hash != redeemed["api_key"]  # hashed at rest

    # Replay: neither claim nor redeem works twice.
    with pytest.raises(ValueError):
        await claim_pairing_session(
            session, session_id=session_id, code=code, device_name="Again")
    with pytest.raises(ValueError):
        await redeem_pairing_session(
            session, session_id=session_id, claim_token=claim["claim_token"])


@pytest.mark.asyncio
async def test_pairing_short_code_wrong_code_and_expiry(session, mock_user):
    created, _code = await _created(session, mock_user.id)
    session_id = uuid.UUID(created["session_id"])
    with pytest.raises(ValueError):
        await claim_pairing_session(
            session, session_id=session_id, code="wrong-code",
            device_name="Phone")
    await session.commit()
    claim = await claim_pairing_session(
        session, session_id=session_id, code=created["short_code"],
        device_name="Phone")
    await session.commit()
    assert claim["status"] == "claimed"

    created2, code2 = await _created(session, mock_user.id)
    row = await session.get(PairingSession, uuid.UUID(created2["session_id"]))
    row.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    session.add(row)
    await session.commit()
    with pytest.raises(ValueError, match="expired"):
        await claim_pairing_session(
            session, session_id=row.id, code=code2, device_name="Phone")


@pytest.mark.asyncio
async def test_pairing_origin_must_be_https(session, mock_user):
    with pytest.raises(ValueError):
        await create_pairing_session(
            session, owner_user_id=mock_user.id,
            origin="http://evil.example.com")
    created = await create_pairing_session(
        session, owner_user_id=mock_user.id, origin="http://localhost:5173")
    assert created["session_id"]


@pytest.mark.asyncio
async def test_lifemap_and_pairing_api(session, mock_user, async_client):
    session.add(_structure(mock_user.id, label="Solace"))
    await session.commit()
    response = await async_client.get("/api/v1/lifemap")
    assert response.status_code == 200
    assert response.json()["claims"][0]["label"] == "Solace"

    created = await async_client.post(
        "/api/v1/pairing/sessions",
        json={"origin": "https://lifelog.example.com", "device_kind": "phone"},
    )
    assert created.status_code == 201
    body = created.json()
    code = parse_qs(urlparse(body["qr_payload"]).query)["code"][0]
    claim = await async_client.post(
        f"/api/v1/pairing/sessions/{body['session_id']}/claim",
        json={"code": code, "device_name": "Phone"},
    )
    assert claim.status_code == 200
    status_response = await async_client.get(
        f"/api/v1/pairing/sessions/{body['session_id']}")
    assert status_response.json()["sas"] == claim.json()["sas"]
    approve = await async_client.post(
        f"/api/v1/pairing/sessions/{body['session_id']}/approve",
        json={"sas": claim.json()["sas"]},
    )
    assert approve.status_code == 200
    redeem = await async_client.post(
        f"/api/v1/pairing/sessions/{body['session_id']}/redeem",
        json={"claim_token": claim.json()["claim_token"]},
    )
    assert redeem.status_code == 200
    assert redeem.json()["api_key"]
    rows = (await session.execute(select(PairingSession))).scalars().all()
    assert rows[0].status == "redeemed"
