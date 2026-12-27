"""Integration-16 cross-wall tests (CM/CN/CO/CP/CQ/CR/CU/CV/CW/CX).

Each test pins a semantic interaction between cycle-16 lanes that
merged cleanly (or nearly) but could silently weaken each other:

- CM x CP/CV: hypothetical obligations mint nothing to push;
  unratified roster/attribution proposals plan no push and apply
  nothing under the CM scheduler sweep.
- CM x CB quarantine: a held (quarantined) commitment is never
  materialized by the push-plan scheduler.
- CQ x CN: banking quarantine repair + replay creates no egress
  ledger row and leaks no canary/PAN into the egress panel payload.
- CQ replay x poller: replay-then-repoll of the same record lands
  exactly one event.
- CX x CN: signup/recovery create no egress; the egress panel API
  requires auth and never carries password/code material.
- CP x CN/stakes: CP second-signal sensitive titles (union dues,
  visa renewal) never enter a remote stakes prompt.
- CX x CJ: welcome-draft ingest after self-serve signup is
  exactly-once, and stays exactly-once across a recovery reset.
- CV x CR: proposal payload order is school > roster > timetable >
  attribution > structure and every card carries the fields the
  (uncompiled) iOS decoder requires.
- CO x CR/CW + CW x CU/CV/CX: static surface pins — iOS has no
  focus/planned-minutes invention left, web School sends null
  capacity, Ask route mounts VoiceAsk, account doors are routed,
  roster door remains reachable from Today/Inbox components.
- CX migration 061 is the single Alembic head.

Synthetic only; nothing touches network/Apple/providers.
"""

import uuid
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.files import Commitment, Notification
from app.models.ingest import Event
from app.models.planning import PlanningProfile
from app.models.sources import SourceConnection
from app.services.connector_boundary_wiring import ingest_raw_for_connection
from app.services.push_plan_scheduler import run_push_plan_sweep
from app.services.ratification import list_ratification_proposals
from app.services.shape_extraction import extract_shape_proposals
from app.services.stakes_gate import (
    StakesCandidate,
    classify_stakes_candidates,
    stakes_hash,
)

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2027, 1, 10, 12, 0)
GRID = "\n".join([
    "N = 19:00-07:00", "D = 07:00-19:00",
    "2027-01-04 2027-01-05 2027-01-06",
    "Robin Ashford N N OFF",
    "Sam Lee D OFF D",
])


async def _profile(session, owner_id):
    session.add(PlanningProfile(
        owner_user_id=owner_id, timezone="UTC", quiet_hours={}))
    await session.commit()


async def _notifications(session, owner_id):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_id))).scalars())


@pytest.mark.asyncio
async def test_cm_cp_hypothetical_mints_nothing_to_push(session, mock_user):
    for text in ("If Maya owes me $50 for the deposit, that would help.",
                 "Maybe Maya owes me $50.",
                 "Maya owes me $50 if she can pay."):
        assert extract_shape_proposals(text) == [], text
    asserted = extract_shape_proposals("Maya owes me $50 for the deposit.")
    assert [p["shape"]["type"] for p in asserted] == ["owed_to_me"]

    await _profile(session, mock_user.id)
    result = await run_push_plan_sweep(session, now=datetime.now(UTC)
                                       .replace(tzinfo=None))
    assert result["errors"] == 0
    assert await _notifications(session, mock_user.id) == []


@pytest.mark.asyncio
async def test_cm_cv_unratified_roster_plans_no_push(session, mock_user):
    await _profile(session, mock_user.id)
    session.add(Capture(user_id=mock_user.id, kind="photo",
                        text_content=GRID,
                        captured_at=datetime(2027, 1, 4, 15, 0)))
    await session.commit()
    listed = await list_ratification_proposals(session, mock_user)
    assert listed["proposals"][0]["kind"] == "roster"

    result = await run_push_plan_sweep(session, now=NOW)
    assert result["errors"] == 0
    assert await _notifications(session, mock_user.id) == []
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert commitments == []  # discovery + scheduling ratify nothing


@pytest.mark.asyncio
async def test_cm_quarantined_commitment_never_materializes(
        session, mock_user):
    await _profile(session, mock_user.id)
    due = datetime.now(UTC).date() + timedelta(days=2)
    title = "Submit held payroll summary"
    session.add(Commitment(
        owner_user_id=mock_user.id, title=title, status="planned",
        confidence=0.95, due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat(), "user_confirmed": True,
              "quarantined": True,
              "stakes": {"tier": "A", "push": True,
                         "hash": stakes_hash(title, due.isoformat())}}))
    await session.commit()
    result = await run_push_plan_sweep(
        session, now=datetime.now(UTC).replace(tzinfo=None))
    assert result["errors"] == 0
    notes = await _notifications(session, mock_user.id)
    assert all(title not in (n.title or "") for n in notes)
    assert notes == []


async def _banking_conn(session, user):
    conn = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.banking", name="Src",
        config={"raw_boundary": True, "boundary_ctx": {
            "source_timezone": "America/Vancouver",
            "banking_date_format": "%Y-%m-%d", "currency": "CAD"}},
        status="active", is_active=True)
    session.add(conn)
    await session.commit()
    return conn


@pytest.mark.asyncio
async def test_cq_cn_banking_repair_replay_no_egress(
        async_client, session, mock_user):
    conn = await _banking_conn(session, mock_user)
    records = [{"posted": "2027-01-09", "payee": "RENT SHARE CANARY",
                "debit": "450.00", "currency": "CAD",
                "pan": "4111111111111111", "txn_id": "b8"}]
    seeded = await ingest_raw_for_connection(session, conn, records, now=NOW)
    await session.commit()
    assert seeded["quarantined"] == 1
    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    group = (await async_client.get(base)).json()["groups"][0]
    proposal = (await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"],
        "kind": "txn"})).json()
    assert (await async_client.post(
        f"{base}/proposals/{proposal['id']}/ratify",
        json={"confirm": True})).status_code == 200
    replayed = await async_client.post(f"{base}/replay", json={})
    assert replayed.json()["replayed"] == 1

    egress = await async_client.get("/api/v1/account/egress")
    assert egress.status_code == 200, egress.text
    for canary in ("CANARY", "4111111111111111", "450.00"):
        assert canary not in egress.text
    summary = egress.json()
    assert summary["remote_calls"] == 0
    assert summary["ledger_calls"] == 0  # repair/replay made no model call


@pytest.mark.asyncio
async def test_cq_replay_then_poller_exactly_once(
        async_client, session, mock_user):
    conn = SourceConnection(
        user_id=mock_user.id, extension_id="com.lifelog.spotify",
        name="Src", config={"raw_boundary": True, "boundary_ctx": {}},
        status="active", is_active=True)
    session.add(conn)
    await session.commit()
    record = {"data": {"playedAt": "2027-01-05T18:02:11Z",
                       "item": {"name": "Midnight City",
                                "artists": ["M83"], "id": "trk1"}}}
    await ingest_raw_for_connection(session, conn, [record], now=NOW)
    await session.commit()
    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    group = (await async_client.get(base)).json()["groups"][0]
    proposal = (await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"],
        "kind": "play"})).json()
    await async_client.post(f"{base}/proposals/{proposal['id']}/ratify",
                            json={"confirm": True})
    assert (await async_client.post(
        f"{base}/replay", json={})).json()["events_landed"] == 1

    # The poller later re-delivers the same record: ratified adapter
    # + shared seen-keys must not land a second event.
    again = await ingest_raw_for_connection(session, conn, [record], now=NOW)
    await session.commit()
    events = list((await session.execute(select(Event).where(
        Event.owner_user_id == mock_user.id))).scalars())
    assert len(events) == 1, again


@pytest.mark.asyncio
async def test_cx_cn_signup_recovery_no_egress_panel_auth(async_client):
    # Egress panel API is owner-authenticated, never public.
    assert (await async_client.get(
        "/api/v1/account/egress")).status_code == 401

    password = "correct horse battery staple"
    signup = await async_client.post("/api/v1/signup", json={
        "username": "margaret", "password": password})
    assert signup.status_code == 201, signup.text
    body = signup.json()
    code = body["recovery_codes"][0]
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    egress = await async_client.get("/api/v1/account/egress",
                                    headers=headers)
    assert egress.status_code == 200, egress.text
    assert egress.json()["ledger_calls"] == 0
    assert password not in egress.text and code not in egress.text

    reset = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret", "recovery_code": code,
        "new_password": "a different long passphrase"})
    assert reset.status_code == 200, reset.text
    login = await async_client.post("/api/v1/token", data={
        "username": "margaret", "password": "a different long passphrase"})
    assert login.status_code == 200, login.text
    headers = {"Authorization":
               f"Bearer {login.json()['access_token']}"}
    egress = await async_client.get("/api/v1/account/egress",
                                    headers=headers)
    assert egress.json()["ledger_calls"] == 0
    assert code not in egress.text


class _FakeStakesClient:
    remote = True
    provider = "fake-remote"
    model = "fake-1"

    def __init__(self):
        self.prompts = []

    async def complete(self, prompt):
        from app.services.model_layer import ModelResponse
        self.prompts.append(prompt)
        return ModelResponse("[]", self.provider, self.model)


@pytest.mark.asyncio
async def test_cp_cn_second_signal_sensitive_never_remote_stakes():
    client = _FakeStakesClient()
    candidates = [
        StakesCandidate(id="1", title="Pay union dues by Friday",
                        due_date="2027-01-15", status="planned"),
        StakesCandidate(id="2", title="Visa renewal appointment",
                        due_date="2027-01-15", status="planned"),
        StakesCandidate(id="3", title="Submit payroll summary",
                        due_date="2027-01-15", status="planned"),
    ]
    await classify_stakes_candidates(candidates, client)
    sent = "\n".join(client.prompts)
    assert "union dues" not in sent.lower()
    assert "visa renewal" not in sent.lower()
    assert "payroll summary" in sent.lower()  # control still classifies


@pytest.mark.asyncio
async def test_cx_cj_welcome_ingest_exactly_once_across_recovery(
        async_client, session):
    signup = await async_client.post("/api/v1/signup", json={
        "username": "margaret",
        "password": "correct horse battery staple"})
    assert signup.status_code == 201, signup.text
    body = signup.json()
    payload = {
        "kind": "photo",
        "captured_at": "2026-12-26T09:00:00-08:00",
        "caption": "Clinic letter",
        "context_hints": '{"welcome_draft": true, "input": "photo+text",'
                         ' "helper_assisted": true}',
        "idempotency_key": "welcome-cx-key-1",
    }
    files = [("files", ("letter.jpg", b"fake-jpeg-bytes", "image/jpeg"))]

    async def ingest(token):
        return await async_client.post(
            "/api/v1/captures", data=payload, files=files,
            headers={"Authorization": f"Bearer {token}"})

    first = await ingest(body["access_token"])
    assert first.status_code == 201, first.text
    replay = await ingest(body["access_token"])
    assert replay.json()["capture"]["id"] == first.json()["capture"]["id"]

    reset = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret", "recovery_code": body["recovery_codes"][0],
        "new_password": "a different long passphrase"})
    assert reset.status_code == 200, reset.text
    login = await async_client.post("/api/v1/token", data={
        "username": "margaret", "password": "a different long passphrase"})
    again = await ingest(login.json()["access_token"])
    assert again.json()["capture"]["id"] == first.json()["capture"]["id"]
    captures = list((await session.execute(select(Capture))).scalars())
    assert len(captures) == 1


@pytest.mark.asyncio
async def test_cv_cr_payload_priority_and_ios_shape(session, mock_user):
    await _profile(session, mock_user.id)
    session.add(Capture(user_id=mock_user.id, kind="photo",
                        text_content=GRID,
                        captured_at=datetime(2027, 1, 4, 15, 0)))
    # Legacy default-self captures: attribution fodder that must not
    # bury the roster card (CV) in the payload iOS renders (CR).
    for i in range(6):
        session.add(Capture(
            user_id=mock_user.id, kind="note",
            text_content=f"legacy note {i}",
            captured_at=datetime(2027, 1, 3, 10, i),
            data={"attribution": {"actor": "owner"}}))
    await session.commit()
    listed = await list_ratification_proposals(session, mock_user)
    kinds = [p["kind"] for p in listed["proposals"]]
    assert kinds[0] == "roster", kinds
    assert "attribution_waiting" in listed
    # Fields the Swift RatificationProposal decoder requires.
    for proposal in listed["proposals"]:
        for field in ("kind", "proposal_id", "sentence", "evidence",
                      "details", "right_means", "wrong_means",
                      "silence_means", "extra_choices"):
            assert field in proposal, (field, proposal)
        for choice in proposal["extra_choices"]:
            assert {"id", "label"} <= set(choice)


def test_co_cr_cw_static_surface_pins():
    ios = "\n".join(p.read_text() for p in
                    (ROOT / "ios/LifeLog").glob("*.swift"))
    # CR removed iOS focus; CO's nil default must not resurrect it.
    assert "startFocus" not in ios and "startSchoolFocus" not in ios
    assert "plannedMinutes: Int = 25" not in ios
    # CV priority order is what the iOS comment documents.
    assert "school > roster > timetable > attribution > structure" in ios
    school = (ROOT / "web/src/pages/School.jsx").read_text()
    assert "|| 120" not in school and "|| 25" not in school


def test_cw_cu_cv_cx_routes_reachable():
    app = (ROOT / "web/src/App.jsx").read_text()
    for route in ('"/create-account"', '"/recover"'):
        assert route in app
    insights = (ROOT / "web/src/pages/AIInsights.jsx").read_text()
    assert "VoiceAsk" in insights  # CU door on the Ask surface
    layout = (ROOT / "web/src/components/Layout.jsx").read_text()
    assert "Ask LifeLog" in layout and "Inbox" in layout
    cards = (ROOT / "web/src/components/RatificationCards.jsx").read_text()
    assert "roster" in cards.lower()  # CV door/card component intact
    settings = (ROOT / "web/src/pages/Settings.jsx").read_text()
    assert "EgressPanel" in settings  # CN panel survives CW/CX merges
    assert "RecoveryCodesPanel" in settings  # CX panel likewise


def test_cx_migration_061_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ROOT / "server/alembic.ini"))
    cfg.set_main_option("script_location",
                        str(ROOT / "server/alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, heads
    assert heads[0].startswith("061"), heads
    revision = script.get_revision(heads[0])
    assert revision.down_revision.startswith("060")
