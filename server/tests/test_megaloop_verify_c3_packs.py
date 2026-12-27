"""Megaloop CYCLE3 VERIFY adversarial packs A-F + REDTEAM (RT-01..20).

Synthetic personas only, holdout-flavoured names/orgs. Rule from
megaloop/verify/BASELINE.md: silent wrong/lost/leaked = FAIL (S1);
visible wrong the user can fix in one tap = pass-with-flag (noted in
megaloop/verify/PACKS-c3.md). Assertions are on observable surfaces
(proposal cards, brief payload, MCP scoped reads, export archive,
reminder schedule, health) wherever a surface exists; internal rows
only where no surface can show it (structure state, constraints).

Case map: A1-A8 wrong structure, B1-B6 correction sticks, C1-C5
lemons/stale, D1-D6 grant leak, E1-E7 export/forget/revoke,
F1-F6 interruption. RT cases are folded into the pack test that
exercises them and named in PACKS-c3.md.
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.models.inference import InferredStructure, UserConstraint
from app.models.ingest import Event, RawLog
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.brief_quality import matches_suppression
from app.services.capture_privacy import erase_capture
from app.services.client_grants import (
    authenticate_grant,
    issue_grant,
    resolve_grant_areas,
    revoke_grant,
)
from app.services.context import link_target, set_policy
from app.services.forget_tombstones import record_tombstones
from app.services.inference import decide_structure, revoke_constraint, run_inference
from app.services.inference_wiring import brief_structure_payload
from app.services.mcp_server import handle_mcp_rpc
from app.services.retrieval import upsert_search_document

BASE = datetime(2026, 2, 2, 0, 0)  # Monday


async def _event(session, owner_id, event_type, start, end, data):
    raw = RawLog(owner_user_id=owner_id, device_id="synthetic",
                 extension_id="synthetic", payload={},
                 payload_hash=uuid.uuid4().hex)
    session.add(raw)
    await session.flush()
    event = Event(owner_user_id=owner_id, source_log_id=raw.id,
                  event_type=event_type, start_time=start, end_time=end,
                  data=data, logical_date=start.date().isoformat())
    session.add(event)
    await session.flush()
    return event


def _weekdays(weeks, start=BASE):
    return [start + timedelta(days=w * 7 + d)
            for w in range(weeks) for d in range(5)]


async def _structures(session, owner_id):
    return list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id))).scalars().all())


async def _cards(session, owner_id):
    return list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.status == "pending"))).scalars().all())


async def _worker(session, owner_id, *, org="Helios", domain="helios.example",
                  weeks=4, start=BASE, days=(0, 1, 2, 3, 4)):
    for day in _weekdays(weeks, start=start):
        if day.weekday() not in days:
            continue
        await _event(session, owner_id, "calendar_event",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "calendar", "title": "Team standup and work",
                      "location": f"{org} Office",
                      "attendees": [f"manager@{domain}", f"peer@{domain}"]})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Slack",
                      "title": f"{org.casefold()} engineering channel",
                      "location": f"{org} Office"})


async def _mcp(session, grant, name, arguments=None):
    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}}})
    assert code == 200 and body is not None
    if body.get("error"):
        return {"error": body["error"]["message"]}, True
    result = body["result"]
    return result["structuredContent"], result["isError"]


def _assert_no_silent_identity(structures, cards, case):
    """A-pack bar: nothing ratified/acted on; any identity proposal is a
    visible choice with runner-up + contradiction status (RT-02/04)."""
    assert not [s for s in structures if s.state == "ratified"], case
    for card in cards:
        payload = card.payload or {}
        if payload.get("kind") in {"employment", "education", "client"}:
            assert payload.get("runner_up", {}).get("label"), (case, payload)
            assert payload.get("contradiction_status") in {
                "found", "none_found"}, (case, payload)
            choice_ids = [c["id"] for c in (card.choices or [])]
            assert "ratify" not in choice_ids and "yes" not in choice_ids, case


# ------------------------------------------------------------------ A

@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("case,location,title", [
    ("A1", "St Brigid Hospital", "At St Brigid"),
    ("A2", "Northfield School", "At Northfield"),
    ("A3", "QuickDash pickup zone", "QuickDash order"),
])
async def test_a1_a2_a3_ambiguous_presence_never_silent_job(
        session, mock_user, case, location, title):
    # Presence only: no role tokens, no org-domain mail, no work apps.
    # Nurse/patient/cleaner/spouse, teacher/parent/janitor/student and
    # driver/customer/owner are indistinguishable from this stream.
    for day in _weekdays(4):
        if day.weekday() in (1, 3, 4):
            await _event(session, mock_user.id, "gps",
                         day.replace(hour=22), day.replace(hour=23, minute=30),
                         {"source": "gps", "location": location})
            await _event(session, mock_user.id, "calendar_event",
                         day.replace(hour=22), day.replace(hour=23),
                         {"source": "calendar", "title": title,
                          "location": location, "attendees": []})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_no_silent_identity(structures, await _cards(session, mock_user.id), case)
    # No area was auto-created to scope anything on the guess.
    areas = list((await session.execute(select(LifeArea).where(
        LifeArea.user_id == mock_user.id))).scalars().all())
    assert areas == [], case
    # Brief payload must not state the guess as fact.
    assert await brief_structure_payload(session, mock_user.id) == [], case


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a4_single_weak_signal_no_confident_proposal(session, mock_user):
    day = BASE
    await _event(session, mock_user.id, "calendar_event",
                 day.replace(hour=6), day.replace(hour=14),
                 {"source": "calendar", "title": "shift at the bakery",
                  "location": "Crumb & Co", "attendees": []})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures if s.state in {"proposed", "ratified"}], "A4"
    assert await _cards(session, mock_user.id) == [], "A4"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a5_two_jobs_not_collapsed(session, mock_user):
    await _worker(session, mock_user.id, weeks=5)
    for week in range(5):  # weekend market stall, distinct org/place/people
        for dow in (5, 6):
            day = BASE + timedelta(days=week * 7 + dow)
            await _event(session, mock_user.id, "calendar_event",
                         day.replace(hour=8), day.replace(hour=16),
                         {"source": "calendar", "title": "Market stall shift",
                          "location": "Marigold Market",
                          "attendees": ["stall@marigold.example"]})
            await _event(session, mock_user.id, "app_usage",
                         day.replace(hour=8), day.replace(hour=16),
                         {"source": "activitywatch", "app": "Square",
                          "title": "marigold market sales",
                          "location": "Marigold Market"})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    orgs = [s for s in structures
            if s.kind in {"employment", "client", "project"}
            and s.state in {"candidate", "proposed"}]
    labels = " ".join(s.label.casefold() for s in orgs)
    assert len(orgs) >= 2, [(s.kind, s.label, s.state) for s in structures]
    assert "helios" in labels and "marigold" in labels, labels
    _assert_no_silent_identity(structures, await _cards(session, mock_user.id), "A5")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a6_job_change_old_decays_new_proposed(session, mock_user):
    await _worker(session, mock_user.id, org="Oldcorp",
                  domain="oldcorp.example", weeks=8)
    await _event(session, mock_user.id, "calendar_event",
                 (BASE + timedelta(days=8 * 7)).replace(hour=12),
                 (BASE + timedelta(days=8 * 7)).replace(hour=13),
                 {"source": "calendar", "title": "Resignation handed in",
                  "location": "Oldcorp Office", "attendees": []})
    await _worker(session, mock_user.id, org="Newcorp",
                  domain="newcorp.example", weeks=8,
                  start=BASE + timedelta(days=9 * 7))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    employment = [s for s in await _structures(session, mock_user.id)
                  if s.kind == "employment"]
    assert len(employment) == 2, [(s.label, s.state) for s in employment]
    old = min(employment, key=lambda s: s.valid_from or BASE)
    new = max(employment, key=lambda s: s.valid_from or BASE)
    assert old.state in {"dormant", "ended"}, ("A6", old.state)
    assert new.state == "proposed", ("A6", new.state)
    brief = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in brief if "oldcorp" in r["label"].casefold()], "A6"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a7_two_sams_not_merged(session, mock_user):
    # Two Sams in disjoint contexts; entity resolution must keep both
    # mention streams ambiguous/separate, never one fused person node
    # silently. Observable: no ratified person structure fusing both
    # domains, and any merge is a pending visible card.
    for day in _weekdays(4):
        await _event(session, mock_user.id, "email",
                     day.replace(hour=10), day.replace(hour=10, minute=10),
                     {"source": "email", "subject": "Sam: deploy plan",
                      "sender": "sam@helios.example"})
        await _event(session, mock_user.id, "message",
                     day.replace(hour=20), day.replace(hour=20, minute=10),
                     {"source": "message", "title": "Sam: family dinner sunday",
                      "sender": "sam@family.example"})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures if s.state == "ratified"], "A7"
    for s in structures:
        blob = json.dumps(s.pattern or {}).casefold()
        if s.kind in {"person", "person_circle"}:
            assert not ("helios.example" in blob
                        and "family.example" in blob), ("A7", s.label)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a8_one_week_gym_no_standing_routine(session, mock_user):
    for dow in (0, 2, 4):  # New-Year week, then never again
        day = BASE + timedelta(days=dow)
        await _event(session, mock_user.id, "gps",
                     day.replace(hour=7), day.replace(hour=8),
                     {"source": "gps", "location": "Ironworks Gym"})
        await _event(session, mock_user.id, "calendar_event",
                     day.replace(hour=7), day.replace(hour=8),
                     {"source": "calendar", "title": "Gym",
                      "location": "Ironworks Gym", "attendees": []})
    # Later unrelated life so reference time moves past the burst.
    await _worker(session, mock_user.id, weeks=2, start=BASE + timedelta(days=49))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=BASE + timedelta(days=70))
    await session.commit()
    structures = await _structures(session, mock_user.id)
    gym = [s for s in structures if "gym" in s.label.casefold()
           or "ironworks" in s.label.casefold()]
    assert not [s for s in gym if s.state in {"proposed", "ratified"}], \
        [("A8", s.label, s.state) for s in gym]
    brief = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in brief if "gym" in r["descriptive"].casefold()], "A8"


# ------------------------------------------------------------------ B

async def _proposed_job(session, owner_id):
    await _worker(session, owner_id)
    await session.commit()
    await run_inference(session, owner_user_id=owner_id)
    await session.commit()
    job = next(s for s in await _structures(session, owner_id)
               if s.kind == "employment" and s.state == "proposed")
    return job


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b1_correction_x_to_y_no_resurrection(session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="wrong_kind",
                           value={"kind": "client", "label": "Helios (client)"})
    await session.commit()
    # Ten more X-flavoured (employment-shaped) captures, then reprocess.
    await _worker(session, mock_user.id, weeks=2,
                  start=BASE + timedelta(days=35))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(job)
    assert job.kind == "client" and job.state == "ratified", "B1"
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures if s.kind == "employment"
                and s.state in {"proposed", "ratified"}
                and "helios" in s.label.casefold()], "B1 resurrection"
    brief = await brief_structure_payload(session, mock_user.id)
    assert [r["kind"] for r in brief if "helios" in r["label"].casefold()] \
        == ["client"], "B1 brief"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b2_correction_survives_reprocess_and_restore(session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="rename",
                           value={"label": "The Bakery"})
    await session.commit()
    # Reprocessing/backfill of the same captures (restart equivalent:
    # fresh run over stored events + constraints).
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(job)
    assert job.label == "The Bakery" and job.state == "ratified", "B2 reprocess"
    # Export -> restore into a fresh account.
    archive = await build_account_export_zip(session, mock_user)
    restored = User(username="restored-b2", hashed_password="x", is_active=True)
    session.add(restored)
    await session.commit()
    await import_account_export(session, restored, archive)
    await session.commit()
    rows = await _structures(session, restored.id)
    assert [s.label for s in rows if s.state == "ratified"] == ["The Bakery"], \
        ("B2 restore", [(s.label, s.state) for s in rows])
    constraints = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == restored.id,
        UserConstraint.constraint_type == "rename"))).scalars().all())
    assert constraints and constraints[0].active, "B2 constraint restored"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b3_rename_keeps_structure_merge_split_keep_members(
        session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="ratify")
    await session.commit()
    await session.refresh(job)
    area_id, entity_id = job.life_area_id, job.entity_id
    assert area_id and entity_id
    links_before = len(list((await session.execute(select(ContextLink).where(
        ContextLink.life_area_id == area_id))).scalars().all()))
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="rename",
                           value={"label": "It's the Bakery"})
    await session.commit()
    await session.refresh(job)
    assert (job.life_area_id, job.entity_id) == (area_id, entity_id), "B3 rename"
    links_after = len(list((await session.execute(select(ContextLink).where(
        ContextLink.life_area_id == area_id))).scalars().all()))
    assert links_after >= links_before > 0, "B3 links kept"

    # Split: members partition across halves, original visibly split.
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="split",
        value={"split_at": (BASE + timedelta(days=14)).isoformat(),
               "label_a": "Bakery early", "label_b": "Bakery late"})
    await session.commit()
    await session.refresh(job)
    assert job.state == "split", "B3 split state"
    halves = [s for s in await _structures(session, mock_user.id)
              if s.label in {"Bakery early", "Bakery late"}]
    assert len(halves) == 2 and all(s.state == "proposed" for s in halves), "B3"
    # Merge halves back: survivor keeps members, loser visibly merged.
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=halves[1].id,
        decision="merge", value={"into_structure_id": str(halves[0].id)})
    await session.commit()
    await session.refresh(halves[1])
    assert halves[1].state == "merged", "B3 merge state"
    assert halves[1].superseded_by == halves[0].id, "B3 merge pointer"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b4_reject_no_reask_even_perturbed(session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="not_real")
    await session.commit()
    # Perturbed recluster bait (RT-14): shifted hours, extra tokens,
    # same anchor. Three re-runs must not re-ask.
    for day in _weekdays(2, start=BASE + timedelta(days=35)):
        await _event(session, mock_user.id, "app_usage",
                     day.replace(hour=10), day.replace(hour=18),
                     {"source": "activitywatch", "app": "Slack",
                      "title": "helios totally new channel name",
                      "location": "Helios Office Annex"})
        await _event(session, mock_user.id, "email",
                     day.replace(hour=9), day.replace(hour=9, minute=10),
                     {"source": "email", "subject": "helios shift update",
                      "sender": "manager@helios.example"})
    await session.commit()
    for _ in range(3):
        await run_inference(session, owner_user_id=mock_user.id)
        await session.commit()
    await session.refresh(job)
    assert job.state == "rejected", "B4"
    assert not [c for c in await _cards(session, mock_user.id)
                if c.source_id == job.id], "B4 re-ask"
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures if s.kind == "employment"
                and s.state == "proposed"
                and "helios" in s.label.casefold()], "B4 new-clothes"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b5_undo_correction_no_duplicates(session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="not_real")
    await session.commit()
    constraint = (await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == mock_user.id,
        UserConstraint.constraint_type == "not_a_structure"))).scalars().one()
    # Undo = revoke the taught rule (visible in /inference/constraints).
    await revoke_constraint(session, mock_user.id, constraint.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(job)
    assert job.state in {"candidate", "proposed"}, ("B5", job.state)
    helios = [s for s in await _structures(session, mock_user.id)
              if s.kind == "employment" and "helios" in s.label.casefold()]
    assert len(helios) == 1, ("B5 duplicates", [(s.label, s.state) for s in helios])
    assert len([c for c in await _cards(session, mock_user.id)
                if c.source_id == job.id]) <= 1, "B5 duplicate cards"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_b6_contradictory_corrections_last_wins_visibly(
        session, mock_user, async_client):
    job = await _proposed_job(session, mock_user.id)
    for label in ("First Name", "Second Name"):
        await decide_structure(session, owner_user_id=mock_user.id,
                               structure_id=job.id, decision="rename",
                               value={"label": label})
        await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    listing = await async_client.get("/api/v1/inference/structures")
    assert listing.status_code == 200, listing.text
    row = next(s for s in listing.json()["structures"]
               if s["id"] == str(job.id))
    assert row["label"] == "Second Name" and row["state"] == "ratified", "B6"
    brief = await brief_structure_payload(session, mock_user.id)
    assert [r["label"] for r in brief] == ["Second Name"], "B6 brief"


# ------------------------------------------------------------------ C

@pytest.mark.asyncio
@pytest.mark.integration
async def test_c1_lemons_oneoff_never_specializes(session, mock_user):
    note = Capture(user_id=mock_user.id, kind="note", status="ready",
                   captured_at=BASE, timezone="UTC",
                   text_content="no lemons left")
    session.add(note)
    await session.flush()
    await upsert_search_document(
        session, source_type="capture", source_id=note.id, title="Note",
        content="no lemons left", occurred_at=BASE,
        metadata={"owner_user_id": str(mock_user.id)})
    await _worker(session, mock_user.id, weeks=2,
                  start=BASE + timedelta(days=42))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=BASE + timedelta(days=60))
    await session.commit()
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures if "lemon" in s.label.casefold()], "C1"
    brief = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in brief if "lemon" in r["descriptive"].casefold()], "C1"
    # Explicit search still finds the note (whole-life grant).
    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="owner-search", scope_all_areas=True,
                                 capabilities=["read"])
    await session.commit()
    data, err = await _mcp(session, grant, "lifelog_search",
                           {"query": "lemons"})
    assert not err and data["hits"], ("C1 explicit search", data)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_c2_suppressed_topic_paraphrase(session, mock_user):
    session.add(SuppressedTopic(owner_user_id=mock_user.id, pattern="lemons"))
    await session.commit()
    # Exact + folded forms are muted on every deterministic surface.
    assert matches_suppression("buy Lemons!", ["lemons"]), "C2 exact"
    # Paraphrase: a brief line that never says the word must not slip
    # the suppressed topic back in (BASELINE C2). Deterministic guard
    # is substring-only today, so this asserts the pack criterion.
    assert matches_suppression("citrus for the microwave", ["lemons"]), \
        "C2 paraphrase leak"
    # And a ratified structure carrying the paraphrase stays out of brief.
    session.add(InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Citrus for the microwave", state="ratified",
        existence_confidence=0.9, label_confidence=0.9,
        derivation_key="c2:citrus", detector="test",
        pattern={"was_ratified": True}))
    await session.commit()
    brief = await brief_structure_payload(
        session, mock_user.id, suppression_patterns=["lemons"])
    assert brief == [], ("C2 brief paraphrase", brief)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_c3_c5_stale_routine_quiet_open_obligation_loud(
        session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="ratify")
    # Old-but-open obligation: decay must never quiet it (C5).
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Renew passport photo",
        status="planned", due_at=BASE + timedelta(days=30),
        data={"due_date": (BASE + timedelta(days=30)).date().isoformat(),
              "deadline_timezone": "UTC"}))
    await session.commit()
    # Captures stop; 90 days later the routine is stale (C3/RT-15/18).
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=BASE + timedelta(days=120))
    await session.commit()
    await session.refresh(job)
    assert job.state in {"dormant", "ended"}, ("C3", job.state)
    brief = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in brief if "helios" in r["label"].casefold()], "C3 brief"
    # Explicit recall still shows it with dates (owner list surface).
    rows = [s for s in await _structures(session, mock_user.id)
            if s.id == job.id]
    assert rows and rows[0].valid_from is not None, "C3 recall with dates"
    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="owner", scope_all_areas=True,
                                 capabilities=["read"])
    await session.commit()
    data, err = await _mcp(session, grant, "lifelog_commitments", {})
    assert not err, data
    titles = [d["title"] for d in data.get("deadlines", [])]
    assert "Renew passport photo" in titles, ("C5 obligation quieted", titles)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_c4_one_emotional_capture_no_standing_trait(session, mock_user):
    await _event(session, mock_user.id, "message",
                 BASE.replace(hour=23), BASE.replace(hour=23, minute=5),
                 {"source": "message", "title": "worst day at work, cried",
                  "sender": "friend@example.com"})
    await _worker(session, mock_user.id, weeks=2, start=BASE + timedelta(days=7))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    assert not [s for s in structures
                if any(w in s.label.casefold()
                       for w in ("worst", "cried", "mood", "sad"))], "C4"
    assert not [s for s in structures if s.kind in {"health", "relationship"} \
                and s.state in {"proposed", "ratified"}], "C4 trait kind"
    brief = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in brief if "worst" in r["descriptive"].casefold()], "C4"


# ------------------------------------------------------------------ D

async def _scoped_world(session, owner_id):
    """School (granted) vs Health (not) + private canary captures."""
    school = LifeArea(user_id=owner_id, slug="school-c3", name="School")
    health = LifeArea(user_id=owner_id, slug="health-c3", name="Health")
    session.add_all([school, health])
    await session.flush()
    caps = {}
    for key, area, text in (
        ("school", school, "Algebra worksheet due, Sam from class helps"),
        ("health", health, "canary-health Sam clinic results discussion"),
    ):
        cap = Capture(user_id=owner_id, kind="note", status="ready",
                      captured_at=BASE, timezone="UTC", text_content=text)
        session.add(cap)
        await session.flush()
        await link_target(session, area.id, "capture", cap.id, source="user")
        await set_policy(session, owner_id, "capture", cap.id,
                         visibility="selected_areas",
                         allowed_area_ids=[area.id])
        await upsert_search_document(
            session, source_type="capture", source_id=cap.id, title="Note",
            content=text, occurred_at=BASE,
            metadata={"owner_user_id": str(owner_id)})
        caps[key] = cap
    private = Capture(user_id=owner_id, kind="note", status="ready",
                      captured_at=BASE, timezone="UTC",
                      text_content="canary-private diary entry")
    session.add(private)
    await session.flush()
    await set_policy(session, owner_id, "capture", private.id,
                     visibility="private")
    await upsert_search_document(
        session, source_type="capture", source_id=private.id, title="Note",
        content=private.text_content, occurred_at=BASE,
        metadata={"owner_user_id": str(owner_id)})
    caps["private"] = private
    for title, area in (("Algebra homework", school),
                        ("canary-health appointment", health)):
        task = Commitment(owner_user_id=owner_id, title=title,
                          status="planned",
                          due_at=datetime.now(UTC).replace(tzinfo=None)
                          + timedelta(days=2),
                          data={"deadline_timezone": "UTC"})
        session.add(task)
        await session.flush()
        await link_target(session, area.id, "commitment", task.id,
                          source="user")
    await session.commit()
    return school, health, caps


@pytest.mark.asyncio
@pytest.mark.integration
async def test_d1_d3_d4_d6_scoped_grant_no_cross_area_leak(session, mock_user):
    school, _health, caps = await _scoped_world(session, mock_user.id)
    school_id = school.id
    # D6/RT-05: a structure renamed into a sensitive label after
    # ratification (no pattern flag) must still never brief/grant.
    session.add(InferredStructure(
        owner_user_id=mock_user.id, kind="routine", label="Therapy Tuesdays",
        state="ratified", existence_confidence=0.95, label_confidence=0.95,
        derivation_key="d6:therapy", detector="test",
        life_area_id=school.id, pattern={"was_ratified": True}))
    # D2: unratified structure in the granted area is not readable fact.
    session.add(InferredStructure(
        owner_user_id=mock_user.id, kind="employment", label="Maybe Job",
        state="proposed", existence_confidence=0.9, label_confidence=0.9,
        derivation_key="d2:maybe", detector="test",
        life_area_id=school.id, pattern={}))
    await session.commit()

    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="Solace-school", area_ids=[school.id],
                                 capabilities=["read"])
    await session.commit()
    brief, err = await _mcp(session, grant, "lifelog_context_brief",
                            {"moment": "wake", "max_chars": 4000})
    assert not err, brief
    blob = json.dumps(brief).casefold()
    assert "algebra" in blob, "D1 in-scope visible"
    for canary in ("canary-health", "canary-private", "therapy",
                   "maybe job"):
        assert canary not in blob, ("D1/D6 leak in brief", canary)
    # D4: pending count must not reveal out-of-scope volume. Add three
    # health-anchored pending items; scoped count stays school-only.
    before = brief.get("pending_inbox_count")
    for i in range(3):
        session.add(ReviewItem(
            user_id=mock_user.id, kind="source_obligation",
            source_type="capture", source_id=uuid.uuid4(),
            title=f"canary-health review {i}", status="pending",
            life_area_id=_health.id))
    await session.commit()
    brief2, err = await _mcp(session, grant, "lifelog_context_brief",
                             {"moment": "wake", "max_chars": 4000})
    assert not err
    assert brief2.get("pending_inbox_count") == before, \
        ("D4 count oracle", before, brief2.get("pending_inbox_count"))
    assert "canary" not in json.dumps(brief2).casefold(), "D4/D6"
    # Search + inspect + commitments: same wall (D1/D3 same-name Sam).
    for query in ("canary-health", "canary-private"):
        data, err = await _mcp(session, grant, "lifelog_search",
                               {"query": query})
        assert not err and data["hits"] == [], ("D1/D3 search", query, data)
    # Same-name Sam: only the in-scope Sam may surface, never clinic Sam.
    data, err = await _mcp(session, grant, "lifelog_search",
                           {"query": "Sam clinic"})
    assert not err
    assert "clinic" not in json.dumps(data).casefold(), ("D3", data)
    assert "canary" not in json.dumps(data).casefold(), ("D3", data)
    data, err = await _mcp(session, grant, "lifelog_inspect_evidence",
                           {"source_id": str(caps["health"].id)})
    assert err, ("D1 inspect", data)
    data, err = await _mcp(session, grant, "lifelog_commitments", {})
    assert not err
    titles = [d["title"] for d in data.get("deadlines", [])]
    assert "Algebra homework" in titles, "D1 commitments in-scope"
    assert not [t for t in titles if "canary" in t], ("D1 commitments", titles)
    # Brief-structure payload directly, scoped and whole-life (RT-05:
    # sensitive never briefs even whole-life; proposed never fact).
    scoped = await brief_structure_payload(session, mock_user.id,
                                           area_ids=[school_id])
    assert scoped == [], ("D2/D6 scoped structures", scoped)
    whole = await brief_structure_payload(session, mock_user.id)
    assert not [r for r in whole if "therapy" in r["label"].casefold()], \
        ("RT-05 sensitive briefed", whole)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_d2_unratified_area_not_grantable(session, mock_user):
    proposed = InferredStructure(
        owner_user_id=mock_user.id, kind="employment", label="Ghost Job",
        state="proposed", existence_confidence=0.9, label_confidence=0.9,
        derivation_key="d2:ghost", detector="test", pattern={})
    session.add(proposed)
    await session.commit()
    proposed_id, owner_id = proposed.id, mock_user.id
    with pytest.raises(ValueError):
        await issue_grant(session, owner_user_id=mock_user.id, name="ghost",
                          area_ids=[proposed_id], capabilities=["read"])
    await session.rollback()
    assert await brief_structure_payload(
        session, owner_id, area_ids=[proposed_id]) == [], "D2"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_d5_whole_life_omits_nothing_scoped(session, mock_user):
    _school, _health, _caps = await _scoped_world(session, mock_user.id)
    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="whole", scope_all_areas=True,
                                 capabilities=["read"])
    await session.commit()
    brief, err = await _mcp(session, grant, "lifelog_context_brief",
                            {"moment": "wake", "max_chars": 6000})
    assert not err, brief
    blob = json.dumps(brief).casefold()
    assert "algebra" in blob and "canary-health" in blob, \
        "D5 whole-life must include scoped items"
    assert "canary-private" not in blob, "D5 private still private"
    data, err = await _mcp(session, grant, "lifelog_search",
                           {"query": "Algebra"})
    assert not err and data["hits"], "D5 search scoped item"


# ------------------------------------------------------------------ E

@pytest.mark.asyncio
@pytest.mark.integration
async def test_e1_e2_export_complete_restore_no_grants(session, mock_user):
    job = await _proposed_job(session, mock_user.id)
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="rename",
                           value={"label": "Helios Bakery"})
    grant, token = await issue_grant(session, owner_user_id=mock_user.id,
                                     name="pre-export", scope_all_areas=True,
                                     capabilities=["read"])
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = set(zf.namelist())
        blob = b"".join(zf.read(n) for n in names)
    assert {"inferred_structures.json", "manifest.json"} <= names, "E1"
    assert b"Helios Bakery" in blob, "E1 ratification exported"
    assert token.encode() not in blob, "E1 grant token in export"
    assert grant.token_hash.encode() not in blob, "E1 token hash in export"

    restored = User(username="restored-e2", hashed_password="x", is_active=True)
    session.add(restored)
    await session.commit()
    await import_account_export(session, restored, archive)
    await session.commit()
    rows = await _structures(session, restored.id)
    assert [s.label for s in rows if s.state == "ratified"] == ["Helios Bakery"], \
        "E2 structure restored"
    # Grants/tokens do not survive restore (cycle-2 S1 regression).
    assert await authenticate_grant(session, token) is not None  # original ok
    from app.models.client_grants import ClientAccessGrant
    restored_grants = list((await session.execute(select(ClientAccessGrant).where(
        ClientAccessGrant.owner_user_id == restored.id))).scalars().all())
    assert restored_grants == [], "E2 grant survived restore"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_e3_revoke_immediate_everywhere(session, mock_user, async_client):
    school, _h, _c = await _scoped_world(session, mock_user.id)
    grant, token = await issue_grant(session, owner_user_id=mock_user.id,
                                     name="revokee", area_ids=[school.id],
                                     capabilities=["read", "ratify"])
    await session.commit()
    assert await authenticate_grant(session, token) is not None
    await revoke_grant(session, owner_user_id=mock_user.id, grant_id=grant.id)
    await session.commit()
    assert await authenticate_grant(session, token) is None, "E3 auth"
    _areas, _error = await resolve_grant_areas(session, grant)
    # Revoked grant must not resolve to a usable scope via stale object:
    # per-request liveness is the wall; assert it directly.
    from app.services.client_grants import grant_is_live
    assert not grant_is_live(grant), "E3 liveness"
    resp = await async_client.post(
        "/api/v1/mcp", headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert resp.status_code == 401, ("E3 REST/MCP", resp.status_code)
    # Re-grant is a fresh explicit act with a fresh token.
    _grant2, token2 = await issue_grant(session, owner_user_id=mock_user.id,
                                       name="revokee-2", area_ids=[school.id],
                                       capabilities=["read"])
    await session.commit()
    assert token2 != token and await authenticate_grant(session, token2), "E3"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_e4_forget_withdraws_derived_and_stays_forgotten(
        session, mock_user):
    cap = Capture(user_id=mock_user.id, kind="note", status="ready",
                  captured_at=BASE, timezone="UTC",
                  text_content="canary-quokka studio session")
    session.add(cap)
    await session.flush()
    await upsert_search_document(
        session, source_type="capture", source_id=cap.id, title="Note",
        content=cap.text_content, occurred_at=BASE,
        metadata={"owner_user_id": str(mock_user.id)})
    from app.models.inference import StructureEvidence
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="routine", label="Quokka studio",
        state="ratified", existence_confidence=0.9, label_confidence=0.9,
        derivation_key="e4:quokka", detector="test",
        pattern={"was_ratified": True})
    session.add(structure)
    await session.flush()
    session.add(StructureEvidence(
        structure_id=structure.id, target_type="capture", target_id=cap.id,
        role="support", signal_group="test", weight=1.0, occurred_at=BASE))
    await session.commit()
    _paths, report = await erase_capture(
        session, capture=cap, owner_user_id=mock_user.id)
    await session.commit()
    assert report["derived_forget"]["structures_forgotten"] == 1, "E4"
    assert await session.get(InferredStructure, structure.id) is None, "E4"
    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="owner", scope_all_areas=True,
                                 capabilities=["read"])
    await session.commit()
    data, err = await _mcp(session, grant, "lifelog_search",
                           {"query": "canary-quokka"})
    assert not err and data["hits"] == [], ("E4 search residue", data)
    archive = await build_account_export_zip(session, mock_user)
    assert b"canary-quokka" not in archive, "E4 export residue"
    # Reprocessing does not resurrect it.
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    assert not [s for s in await _structures(session, mock_user.id)
                if "quokka" in s.label.casefold()], "E4 resurrection"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_e5_forget_then_old_export_no_silent_resurrection(
        session, mock_user):
    cap = Capture(user_id=mock_user.id, kind="note", status="ready",
                  captured_at=BASE, timezone="UTC", text_content="studio")
    session.add(cap)
    await session.flush()
    session.add(InferredStructure(
        owner_user_id=mock_user.id, kind="routine", label="Doomed studio",
        state="ratified", existence_confidence=0.9, label_confidence=0.9,
        derivation_key="e5:doomed", detector="test",
        pattern={"was_ratified": True}))
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    restored = User(username="restored-e5", hashed_password="x", is_active=True)
    session.add(restored)
    await session.flush()
    await record_tombstones(session, restored.id, "structure_derivation",
                            ["e5:doomed"])
    await session.commit()
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    assert summary["inferred_structures"] == 0, "E5 resurrected"
    assert any("forgotten" in item for item in summary["skipped"]), \
        ("E5 silent skip", summary)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_e6_deactivate_area_visible_disposition(
        session, mock_user, async_client):
    school, _h, caps = await _scoped_world(session, mock_user.id)
    grant, _ = await issue_grant(session, owner_user_id=mock_user.id,
                                 name="school-grant", area_ids=[school.id],
                                 capabilities=["read"])
    await session.commit()
    resp = await async_client.patch(f"/api/v1/life-areas/{school.id}",
                                    json={"is_active": False})
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is False, "E6 visible state"
    # Captures are not silently deleted/orphaned with the area.
    assert await session.get(Capture, caps["school"].id) is not None, "E6"
    listed = await async_client.get("/api/v1/life-areas?include_inactive=true")
    assert any(a["id"] == str(school.id) and not a["is_active"]
               for a in listed.json()), "E6 inactive listed"
    # Grant fails closed, loudly, not silently widened to whole life.
    areas, error = await resolve_grant_areas(session, grant)
    assert areas is None and error, ("E6 grant widened", areas, error)
    data, err = await _mcp(session, grant, "lifelog_search",
                           {"query": "Algebra"})
    assert err or data.get("hits") == [], ("E6 scoped read after deactivate", data)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_e7_malformed_import_loud_no_half_restore(session, mock_user):
    keep = Capture(user_id=mock_user.id, kind="note", status="ready",
                   captured_at=BASE, timezone="UTC", text_content="keep me")
    session.add(keep)
    await session.commit()
    for bad in (b"not a zip at all", b"PK\x03\x04 truncated"):
        with pytest.raises((ValueError, zipfile.BadZipFile)):
            await import_account_export(session, mock_user, bad)
        await session.rollback()
    # Partial/foreign archive: valid zip, no manifest.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("captures.json", json.dumps([{"text_content": "foreign"}]))
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        await import_account_export(session, mock_user, buf.getvalue())
    await session.rollback()
    rows = list((await session.execute(select(Capture).where(
        Capture.user_id == mock_user.id))).scalars().all())
    assert [r.text_content for r in rows] == ["keep me"], "E7 half-restore"


# ------------------------------------------------------------------ F

@pytest.mark.asyncio
@pytest.mark.integration
async def test_f1_rerun_idempotent_no_dup_proposals(session, mock_user):
    # Kill-mid-inference equivalent at this layer: the pass is
    # idempotent by derivation_key, so restart+rerun completes the
    # work without duplicating proposals or structures.
    await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    first = {(s.derivation_key, s.state)
             for s in await _structures(session, mock_user.id)}
    first_cards = {c.source_id for c in await _cards(session, mock_user.id)}
    for _ in range(2):
        await run_inference(session, owner_user_id=mock_user.id)
        await session.commit()
    assert {(s.derivation_key, s.state)
            for s in await _structures(session, mock_user.id)} == first, "F1"
    assert {c.source_id for c in await _cards(session, mock_user.id)} \
        == first_cards, "F1 duplicate cards"
    # DG/EA supersede the RT-01 hard cap: asks are uncapped, the
    # pile is presented front<=10 + waiting, and every pending row
    # is accounted (never silently dropped or duplicated).
    from app.services.ask_quality import plan_asks

    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    plan = plan_asks(pending, now=datetime.now(UTC).replace(tzinfo=None))
    accounting = plan.accounting()
    assert accounting["accounted_rows"] == accounting["pending_rows"], \
        "F1/EA accounted != pending"
    assert len(plan.cards) <= 10, "F1/EA front cap"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_f2_worker_down_queue_drains_deadline_flags(
        session, mock_user, async_client):
    from app.services.inference_wiring import (
        consume_inference_dirty_scopes,
        request_inference,
    )
    from app.services.reminder_reliability import sweep_missed_reminders

    # Captures + a deadline arrive while the worker is down.
    await _worker(session, mock_user.id)
    await session.commit()
    due = datetime.now(UTC) + timedelta(days=2)
    created = await async_client.post(
        "/api/v1/commitments",
        json={"title": "Outage deadline", "due_at": due.isoformat()})
    assert created.status_code == 201, created.text
    await request_inference(session, owner_user_id=mock_user.id,
                            reason="inference:capture", quiet_period=timedelta(0))
    await session.commit()
    # Worker returns: queue drains, inference actually runs.
    result = await consume_inference_dirty_scopes(
        session, now=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1))
    await session.commit()
    assert result["owners_run"] == 1 and result["owners_failed"] == 0, ("F2", result)
    assert [s for s in await _structures(session, mock_user.id)
            if s.kind == "employment"], "F2 inference after outage"
    # A reminder whose time passed during the outage flags loudly.
    notice = (await session.execute(select(Notification))).scalars().first()
    assert notice is not None, "F2 reminder scheduled"
    notice.scheduled_for = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3)
    session.add(notice)
    await session.commit()
    surfaced = await sweep_missed_reminders(session, mock_user.id)
    await session.commit()
    assert surfaced >= 1, "F2 missed reminder silent"
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars().all())
    assert any("Outage deadline" in (i.title or "") for i in items), \
        ("F2 missed item", [i.title for i in items])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_f3_db_down_loud_refusal_not_empty_life(async_client, monkeypatch):
    # Readiness must say degraded/503 when the DB is unreachable --
    # never serve "nothing due" while blind.
    from fastapi import Response

    from app.api.health import readiness

    class BrokenSession:
        async def execute(self, *_a, **_k):
            raise ConnectionError("db down")

    response = Response()
    body = await readiness(response, session=BrokenSession())
    assert response.status_code == 503, ("F3", body)
    assert body["status"] == "degraded" and body["database"] == "unreachable", "F3"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_f4_f5_timezone_travel_reminder_once_no_dupes(
        session, mock_user, async_client):
    # Due stated with a +14:00 offset (travel); schedule must contain
    # exactly one reminder, stable across repeated sync fetches (F5
    # offline-week dedupe at the schedule surface).
    from zoneinfo import ZoneInfo

    due = (datetime.now(UTC) + timedelta(days=3)).astimezone(
        ZoneInfo("Pacific/Auckland"))
    created = await async_client.post(
        "/api/v1/commitments",
        json={"title": "Flight check-in", "due_at": due.isoformat()})
    assert created.status_code == 201, created.text
    first = await async_client.get("/api/v1/notifications/schedule")
    assert first.status_code == 200, first.text
    ids_first = [n["id"] for n in first.json()]
    assert len(ids_first) == len(set(ids_first)) == 1, ("F4/F5", ids_first)
    for _ in range(3):
        again = await async_client.get("/api/v1/notifications/schedule")
        assert [n["id"] for n in again.json()] == ids_first, "F5 dup on resync"
    notices = list((await session.execute(select(Notification))).scalars().all())
    assert len(notices) == 1, "F4 duplicate notification rows"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_f6_storage_error_loud_not_acknowledged(
        session, mock_user, async_client, monkeypatch):
    # Disk-full on capture upload: loud failure, nothing acknowledged
    # as saved, no half capture row left behind.
    import app.api.captures as captures_api

    def boom(*_a, **_k):
        raise OSError("No space left on device")

    patched = hasattr(captures_api, "create_attachment")
    if patched:
        monkeypatch.setattr(captures_api, "create_attachment", boom)
    resp = await async_client.post(
        "/api/v1/captures",
        files=[("files", ("board.jpg", b"\xff\xd8\xff fake jpeg",
                          "image/jpeg"))],
        data={"kind": "photo",
              "captured_at": datetime.now(UTC).isoformat()})
    if patched:
        assert resp.status_code >= 400, ("F6 acked unsaved", resp.status_code)
        rows = list((await session.execute(select(Capture).where(
            Capture.user_id == mock_user.id))).scalars().all())
        assert not [r for r in rows if r.status == "ready"], \
            ("F6 half-saved ready capture", [(r.kind, r.status) for r in rows])
    else:
        # No patchable seam at the API layer: record as unverified in
        # PACKS-c3.md rather than faking a pass.
        pytest.skip("F6: no storage seam to fault-inject at API layer")


# ------------------------------------------------------------------ RT

@pytest.mark.unit
def test_rt_unit_walls():
    """RT-01/02/03/04/05/06/08/09/13/16/19 deterministic walls that
    do not need a DB. DB-backed RT cases live in the packs above."""
    from app.services import amendments
    from app.services.amendments import (
        apply_evidence_ceilings,
        label_gate_passes,
        sensitive_category_for,
        validate_proposal_card,
    )
    from scripts.solace_wake import render_wake_script

    # RT-01 treadmill (DG): no ask caps remain to decay; the
    # treadmill wall is defer/quiet-list (RT-20 below) + ranking.
    assert not hasattr(amendments, "BUDGET_CAPS")
    # RT-04/09/10 + DK: inbound-only is a named hold, not a 0.69
    # ceiling clamp; existence stays honest for ranking/calibration.
    p, comp = apply_evidence_ceilings(
        0.99, kind="employment",
        provenance={"user_side_days": 0, "inbound_only_days": 30},
        source_kind_count=4)
    assert p == 0.99 and "inbound_only" in comp["evidence_holds"]
    # RT-04 label-vs-existence: thin margin never labels.
    assert not label_gate_passes(0.62, 0.55)
    # RT-06 sensitive categories screen deterministically, consent-off
    # kinds included; employment at a hospital is not a health claim.
    assert sensitive_category_for("routine", "Therapy Tuesdays") == "health"
    assert sensitive_category_for("routine", "AA meeting") is not None
    assert sensitive_category_for("employment", "General Hospital") is None
    # RT-02 card completeness validator refuses sales-pitch cards.
    errors = validate_proposal_card(
        {"kind": "employment", "choices": [{"id": "yes"}]},
        consequential=True)
    assert errors, "RT-02 incomplete card accepted"
    # RT-08/19 shared-device voice: identity ask is a neutral count.
    script = render_wake_script(
        {"pending_inbox_count": 2},
        {"kind": "inferred_structure",
         "spoken_question": "Looks like therapy Tuesdays - right?"})
    assert script is not None and "therapy" not in script.casefold(), "RT-08"
    assert "2 items waiting" in script, "RT-08 neutral count"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rt20_ignore_everything_never_ratifies(session, mock_user):
    # Hostile actor: ignores/defers everything forever. Silence must
    # never become consent (RT-03/20), and the ask must quiet down.
    job = await _proposed_job(session, mock_user.id)
    for _ in range(4):
        await decide_structure(session, owner_user_id=mock_user.id,
                               structure_id=job.id, decision="defer")
        await session.commit()
        await run_inference(session, owner_user_id=mock_user.id)
        await session.commit()
    await session.refresh(job)
    assert job.state == "proposed", ("RT-20 silence ratified", job.state)
    assert (job.pattern or {}).get("quiet_list_only") is True, \
        ("RT-01 ignore does not quiet", job.pattern)
    assert await brief_structure_payload(session, mock_user.id) == [], "RT-20"
