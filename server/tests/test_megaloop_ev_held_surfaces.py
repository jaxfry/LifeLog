"""EV: held/quarantined exclusion at workload + commitments surfaces.

EU proved held rows rendered on Dashboard/workload and
GET /commitments (xfail-strict there; flipped here, no xfail).
Held = attribution_pending/quarantined flags, a title naming a
pending-attribution person, a quarantined linked capture, or a
plain identity twin of a held row. Own suggested rows stay.
Attribution card + bare held count are the only exceptions.
Search/anylife audited here; export retains by design (step-up
whole-archive portability -- the quarantined capture text itself
is in the archive, so dropping the row would be theatre and would
lose the not-mine tombstone on restore).
"""

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment, Notification, PlanBlock
from app.services.account_export import build_account_export_zip
from app.services.retrieval import upsert_search_document
from app.services.shared_device import batch_correct
from app.services.workload import current_workload

HELD_TITLE = "Renew Robin Ashford dental hygienist licence"
OWN_TITLE = "Renew my library card"


def _held(user: User, **over) -> Commitment:
    data = {"quarantined": True, "attribution_pending": True,
            "held_reason": "shared-device attribution unconfirmed",
            "subject": {"kind": "other", "label": "Robin Ashford"}}
    data.update(over.pop("data", {}))
    return Commitment(owner_user_id=user.id, title=HELD_TITLE,
                      status="suggested", data=data, **over)


def _own_suggested(user: User) -> Commitment:
    return Commitment(owner_user_id=user.id, title=OWN_TITLE,
                      status="suggested", data={})


@pytest.mark.asyncio
async def test_held_commitment_not_in_workload_own_suggested_stays(
    session: AsyncSession, mock_user: User,
):
    """EU's xfail test, flipped: held title out, count honest."""
    session.add_all([_held(mock_user), _own_suggested(mock_user)])
    await session.commit()
    result = await current_workload(session, owner_user_id=mock_user.id)
    titles = [i["title"] for i in result["items"]]
    assert HELD_TITLE not in titles
    assert OWN_TITLE in titles  # suggested != quarantined
    assert result["held_commitments_count"] == 1
    assert result["attribution_pending_count"] == 1
    assert (result["next_action"] or {}).get("title") != HELD_TITLE


@pytest.mark.asyncio
async def test_commitments_list_and_siblings_exclude_held(
    async_client, session: AsyncSession, mock_user: User,
):
    held, own = _held(mock_user), _own_suggested(mock_user)
    session.add_all([held, own])
    await session.commit()

    listed = await async_client.get("/api/v1/commitments?limit=1000")
    assert listed.status_code == 200
    titles = [row["title"] for row in listed.json()]
    assert HELD_TITLE not in titles and OWN_TITLE in titles
    assert listed.headers["x-held-commitments-count"] == "1"

    # Detail + every sibling mutation: 404, no title, no promotion
    # around the attribution decision.
    assert (await async_client.get(
        f"/api/v1/commitments/{held.id}")).status_code == 404
    patched = await async_client.patch(
        f"/api/v1/commitments/{held.id}", json={"status": "planned"})
    assert patched.status_code == 404
    assert HELD_TITLE not in patched.text
    for method, path, body in [
        ("POST", f"/api/v1/commitments/{held.id}/outcome",
         {"state": "finished"}),
        ("POST", f"/api/v1/commitments/{held.id}/keep-memory", None),
        ("GET", f"/api/v1/commitments/{held.id}/reminder", None),
        ("GET", f"/api/v1/commitments/{held.id}/progress", None),
        ("GET", f"/api/v1/commitments/{held.id}/breakdown", None),
    ]:
        resp = await async_client.request(method, path, json=body)
        assert resp.status_code == 404, (method, path, resp.status_code)
    # Own suggested detail still works.
    assert (await async_client.get(
        f"/api/v1/commitments/{own.id}")).status_code == 200
    # Forget stays available: deleting held work is the owner's call.
    assert (await async_client.delete(
        f"/api/v1/commitments/{held.id}")).status_code == 200


async def _pile(session: AsyncSession, user: User):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        text_content=f"Hi Robin Ashford, {HELD_TITLE} by 2027-01-15",
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55,
        context_hints={"attribution_proposal": {
            "guessed_label": "Robin Ashford", "reason": "textual_cue"}})
    session.add(capture)
    await session.flush()
    held = _held(user, data={"source_capture_id": str(capture.id)})
    session.add(held)
    await session.commit()
    return capture, held


@pytest.mark.asyncio
async def test_post_mine_included_post_not_mine_excluded_forever(
    async_client, session: AsyncSession, mock_user: User,
):
    capture, _held_row = await _pile(session, mock_user)
    await batch_correct(session, mock_user.id, [capture.id],
                        actor_kind="other", actor_label="Robin Ashford",
                        subject_kind="other", subject_label="Robin Ashford")
    result = await current_workload(session, owner_user_id=mock_user.id)
    assert HELD_TITLE not in [i["title"] for i in result["items"]]
    assert result["held_commitments_count"] == 1
    assert result["attribution_pending_count"] == 0  # decided
    listed = await async_client.get("/api/v1/commitments?limit=1000")
    assert HELD_TITLE not in [r["title"] for r in listed.json()]


@pytest.mark.asyncio
async def test_post_mine_becomes_users_normally(
    async_client, session: AsyncSession, mock_user: User,
):
    capture, _held_row = await _pile(session, mock_user)
    await batch_correct(session, mock_user.id, [capture.id],
                        actor_kind="owner",
                        claim_confirmation="Robin Ashford")  # FJ
    result = await current_workload(session, owner_user_id=mock_user.id)
    assert HELD_TITLE in [i["title"] for i in result["items"]]
    assert result["held_commitments_count"] == 0
    listed = await async_client.get("/api/v1/commitments?limit=1000")
    assert HELD_TITLE in [r["title"] for r in listed.json()]
    assert listed.headers["x-held-commitments-count"] == "0"


@pytest.mark.asyncio
async def test_plain_twin_of_held_row_excluded(
    session: AsyncSession, mock_user: User,
):
    due = datetime(2027, 1, 15, 23, 59)
    session.add_all([
        _held(mock_user, due_at=due),
        # Plain copy, no flags, planned: must not leak the held work.
        Commitment(owner_user_id=mock_user.id, title=HELD_TITLE,
                   status="planned", due_at=due, data={}),
        _own_suggested(mock_user),
    ])
    await session.commit()
    result = await current_workload(session, owner_user_id=mock_user.id)
    titles = [i["title"] for i in result["items"]]
    assert HELD_TITLE not in titles and OWN_TITLE in titles
    assert result["held_commitments_count"] == 2


@pytest.mark.asyncio
async def test_anylife_shaped_excludes_held(
    async_client, session: AsyncSession, mock_user: User,
):
    shape = {"shape": {"type": "interval", "every_minutes": 180,
                       "tolerance_minutes": 30, "last_done_at": None}}
    session.add_all([
        _held(mock_user, data=shape),
        Commitment(owner_user_id=mock_user.id, title="Feed the baby",
                   status="planned", data={**shape, "subject": {
                       "kind": "other", "label": "Baby"}}),
    ])
    await session.commit()
    body = (await async_client.get("/api/v1/anylife/surface")).json()
    shaped = body["commitments"]["shaped"]
    titles = [row["title"] for row in shaped]
    assert HELD_TITLE not in titles and "Feed the baby" in titles
    assert body["commitments"]["held_commitments_count"] == 1


@pytest.mark.asyncio
async def test_search_excludes_held_commitment_and_capture_hits(
    async_client, session: AsyncSession, mock_user: User,
):
    capture, held = await _pile(session, mock_user)
    own = _own_suggested(mock_user)
    session.add(own)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    for source_type, source_id, title in [
            ("commitment", held.id, HELD_TITLE),
            ("capture", capture.id, HELD_TITLE),
            ("commitment", own.id, OWN_TITLE)]:
        await upsert_search_document(
            session, source_type=source_type, source_id=source_id,
            title=title, content=f"{title} renewal",
            occurred_at=now,
            metadata={"owner_user_id": str(mock_user.id)})
    await session.commit()
    body = (await async_client.get(
        "/api/v1/search", params={"q": "renewal"})).json()
    hit_titles = [hit["title"] for hit in body["hits"]]
    assert HELD_TITLE not in hit_titles
    assert OWN_TITLE in hit_titles


@pytest.mark.asyncio
async def test_plan_and_notifications_exclude_held(
    async_client, session: AsyncSession, mock_user: User,
):
    held = _held(mock_user)
    session.add(held)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add_all([
        PlanBlock(owner_user_id=mock_user.id, commitment_id=held.id,
                  start_at=now, end_at=now + timedelta(hours=1),
                  status="accepted", rationale=f"Work on {HELD_TITLE}"),
        Notification(owner_user_id=mock_user.id, commitment_id=held.id,
                     kind="reminder", title=HELD_TITLE,
                     scheduled_for=now + timedelta(hours=1),
                     status="pending"),
    ])
    await session.commit()
    plan = await async_client.get("/api/v1/plan")
    assert HELD_TITLE not in plan.text
    assert all(b["commitment_id"] != str(held.id) for b in plan.json())
    notes = await async_client.get("/api/v1/notifications")
    assert HELD_TITLE not in notes.text


@pytest.mark.asyncio
async def test_export_retains_held_row_for_restore(
    session: AsyncSession, mock_user: User,
):
    """Audit pin: step-up whole-archive export is portability, not a
    surface asserting ownership; the quarantined capture text is in
    the archive regardless, and the held row (incl. not-mine
    tombstone) must survive restore."""
    session.add(_held(mock_user, data={
        "attribution_pending": False,
        "subject": {"kind": "other", "label": "Robin Ashford"}}))
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        payload = json.loads(zf.read("commitments.json"))
    titles = [row["title"] for row in payload["commitments"]]
    assert HELD_TITLE in titles
