"""AZ: roster ingestion, rotation change, shared-device end to end.

Synthetic only. Nurse roster photo (OCR text) -> proposed shifts ->
ratification; rotation change supersedes future only; shared-device
weak signal -> quarantine -> batched correction, owner obligation
tracked throughout.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment
from app.services.roster import parse_roster_text, rotation_change

ROSTER = """Ward roster
D = 07:00-19:00
N = 19:00-07:00
2027-01-04 D
2027-01-05 D
2027-01-06 N
2027-01-07 N
2027-01-08 off
2027-01-09 off
2027-01-10 D
2027-01-11 D
2027-01-12 N
2027-01-13 N
2027-01-14 off
2027-01-15 off
"""


@pytest.mark.unit
def test_roster_legend_cycle_and_no_invented_times():
    proposal = parse_roster_text(ROSTER, reference=date(2027, 1, 1))
    assert len(proposal["shifts"]) == 8
    assert proposal["off_days"] == ["2027-01-08", "2027-01-09",
                                    "2027-01-14", "2027-01-15"]
    night = proposal["shifts"][2]
    assert night["start_at"] == "2027-01-06T19:00:00"
    assert night["end_at"] == "2027-01-07T07:00:00"  # overnight as written
    assert proposal["cycle"] == ["D", "D", "N", "N", None, None]
    assert proposal["projected_shifts"]
    assert all(s["projected"] for s in proposal["projected_shifts"])

    bare = parse_roster_text("2027-02-01 Q\n2027-02-02 Q",
                             reference=date(2027, 1, 1))
    assert bare["shifts"][0]["times_known"] is False
    assert bare["shifts"][0]["start_at"] is None  # never invented
    assert bare["shifts"][0]["confidence"] <= 0.45


@pytest.mark.unit
def test_roster_grid_rows_need_choice_not_definition():
    grid = ("Name 2027-03-01 2027-03-02 2027-03-03\n"
            "D = 07:00-19:00\nN = 19:00-07:00\n"
            "Sam D N off\nJo N D D\n")
    proposal = parse_roster_text(grid, reference=date(2027, 2, 1))
    assert proposal["needs_row_choice"] is True
    assert set(proposal["row_labels"]) == {"Sam", "Jo"}
    mine = parse_roster_text(grid, reference=date(2027, 2, 1),
                             owner_labels=["sam"])
    assert mine["selected_row"] == "Sam"
    assert [s["code"] for s in mine["shifts"]] == ["D", "N"]


@pytest.mark.asyncio
async def test_roster_photo_propose_ratify_then_rotation_change(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    photo = Capture(user_id=mock_user.id, kind="photo", text_content=ROSTER,
                    captured_at=datetime.now(UTC).replace(tzinfo=None))
    unread = Capture(user_id=mock_user.id, kind="photo", text_content=None,
                     captured_at=datetime.now(UTC).replace(tzinfo=None))
    session.add_all([photo, unread])
    await session.commit()

    refused = await async_client.post(
        "/api/v1/anylife/roster/propose", json={"capture_id": str(unread.id)})
    assert refused.status_code == 409  # unread photo: no guessed shifts

    proposed = (await async_client.post(
        "/api/v1/anylife/roster/propose",
        json={"capture_id": str(photo.id)})).json()
    assert proposed["applied"] is False
    assert len(proposed["shifts"]) == 8
    # Proposal alone created no commitments.
    assert (await session.execute(select(Commitment))).scalars().all() == []

    ratified = (await async_client.post(
        "/api/v1/anylife/roster/ratify",
        json={"proposal_id": proposed["proposal_id"]})).json()
    assert ratified["applied"] is True and ratified["created"] == 8
    assert ratified["personal_day_proposal"]["sleep_start"] == "08:00"

    # Rotation changes: nights become days. Old shifts stay until ratified.
    changed_text = ROSTER.replace(" N\n", " D\n")
    change = (await async_client.post(
        "/api/v1/anylife/roster/propose", json={"text": changed_text})).json()
    assert change["rotation_change"]["is_change"] is True
    assert change["rotation_change"]["changed_dates"]
    planned = list((await session.execute(select(Commitment).where(
        Commitment.status == "planned"))).scalars())
    assert any("19:00" in (c.mapping_key or "") for c in planned)

    applied = (await async_client.post(
        "/api/v1/anylife/roster/ratify",
        json={"proposal_id": change["proposal_id"]})).json()
    assert applied["superseded_future"] == 4
    planned = list((await session.execute(select(Commitment).where(
        Commitment.status == "planned"))).scalars())
    assert len(planned) == 8
    assert not any("T19:00" in (c.mapping_key or "") for c in planned)
    # Ratifying twice / stale proposal is refused, not double-applied.
    stale = await async_client.post(
        "/api/v1/anylife/roster/ratify",
        json={"proposal_id": change["proposal_id"]})
    assert stale.status_code == 409


@pytest.mark.unit
def test_rotation_change_ignores_the_past():
    old = {"shifts": [{"date": "2020-01-01", "code": "N",
                       "start_at": "2020-01-01T19:00:00"}]}
    new = {"shifts": [{"date": "2020-01-01", "code": "D",
                       "start_at": "2020-01-01T07:00:00"}]}
    assert rotation_change(new, old, today=date(2027, 1, 1))["is_change"] is False


@pytest.mark.asyncio
async def test_shared_device_quarantine_batch_correction_obligation(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    due = (now + timedelta(days=7)).date().isoformat()
    mine = Capture(
        user_id=mock_user.id, kind="note", captured_at=now,
        text_content=f"{mock_user.username} renew licence by {due}")
    theirs = Capture(user_id=mock_user.id, kind="note", captured_at=now,
                     text_content="buy oat milk")
    session.add_all([mine, theirs])
    await session.commit()

    for capture in (mine, theirs):
        body = (await async_client.post(
            "/api/v1/anylife/attribution/propose",
            json={"capture_id": str(capture.id),
                  "signals": {"device_shared": True,
                              "usual_actor_label": "Partner"}})).json()
        assert body["proposal"]["quarantined"] is True
        assert body["proposal"]["confidence"] <= 0.55  # weak stays weak
    await session.refresh(mine)
    assert mine.actor_kind == "unknown"
    assert mine.attribution_source == "inferred"

    # Quarantined from shape scan / surfaced in the attribution queue...
    surface = (await async_client.get("/api/v1/anylife/surface")).json()
    queued = {q["capture_id"] for q in surface["attribution_queue"]}
    assert str(mine.id) in queued and str(theirs.id) in queued
    # ...but the owner's obligation is already tracked, held not lost.
    held = list((await session.execute(select(Commitment))).scalars())
    assert len(held) == 1 and held[0].status == "suggested"
    assert held[0].data["attribution_pending"] is True

    # One batched correction: mine is mine, theirs is Partner's.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct",
        json={"capture_ids": [str(mine.id)], "actor_kind": "owner"})).json()
    assert fixed["corrected"] == 1 and fixed["obligations_promoted"] == 1
    other = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct",
        json={"capture_ids": [str(theirs.id), str(mine.id)],
              "actor_kind": "other", "actor_label": "Partner",
              "subject_kind": "other", "subject_label": "Partner"})).json()
    assert other["corrected"] == 2
    await session.refresh(mine)
    assert mine.attribution_source == "explicit"
    assert mine.attribution_confidence == 1.0
    # Explicit correction sticks: re-proposing weak signals is refused.
    again = await async_client.post(
        "/api/v1/anylife/attribution/propose",
        json={"capture_id": str(mine.id), "signals": {"device_shared": True}})
    assert again.status_code == 409
    # Obligation remains tracked either way.
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
