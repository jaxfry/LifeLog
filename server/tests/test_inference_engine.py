"""Inference engine: any-life personas, corrections stick, honest numbers.

Synthetic personas only. The headline assertions: a student gets school
(not a job), a nurse gets employment despite rotating shifts, a freelancer
gets clients at home, a retiree gets NO invented job, and a job transition
closes the old anchor instead of merging it into the new one.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    UserConstraint,
)
from app.models.ingest import Event, RawLog
from app.models.kernel import Entity, Relation
from app.services.inference import (
    decide_structure,
    pin_membership,
    run_inference,
    score_confidence,
)
from app.services.inference_calc import structure_time

BASE = datetime(2026, 1, 5, 0, 0)  # Monday


async def _event(session, owner_id, event_type, start, end, data):
    raw = RawLog(
        owner_user_id=owner_id, device_id="synthetic", extension_id="synthetic",
        payload={}, payload_hash=uuid.uuid4().hex,
    )
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=owner_id, source_log_id=raw.id, event_type=event_type,
        start_time=start, end_time=end, data=data,
        logical_date=start.date().isoformat(),
    )
    session.add(event)
    await session.flush()
    return event


def _weekdays(weeks, start=BASE):
    days = []
    for week in range(weeks):
        for dow in range(5):
            days.append(start + timedelta(days=week * 7 + dow))
    return days


async def _student(session, owner_id):
    for day in _weekdays(6):
        await _event(session, owner_id, "calendar_event",
                     day.replace(hour=8, minute=30), day.replace(hour=15),
                     {"source": "calendar", "title": "Physics 12 class",
                      "location": "Alpha Secondary",
                      "attendees": ["teacher@alphaschool.ca",
                                    "maya@alphaschool.ca", "sam@alphaschool.ca"]})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=9), day.replace(hour=15),
                     {"source": "activitywatch", "app": "Chrome",
                      "title": "Physics 12 - Canvas",
                      "url": "https://alphaschool.instructure.com/courses/physics",
                      "location": "Alpha Secondary"})
        if day.weekday() < 4:  # homework routine evenings
            await _event(session, owner_id, "app_usage",
                         day.replace(hour=19), day.replace(hour=21),
                         {"source": "activitywatch", "app": "VS Code",
                          "title": "physics homework problem set",
                          "path": "/home/student/physics-homework/set.py",
                          "location": "Home"})
    for week in range(6):
        day = BASE + timedelta(days=week * 7)
        await _event(session, owner_id, "email",
                     day.replace(hour=16), day.replace(hour=16, minute=10),
                     {"source": "email", "subject": "Physics 12 lab report",
                      "sender": "teacher@alphaschool.ca"})


async def _nurse(session, owner_id):
    # Rotating shifts: no weekday regularity, day/night starts.
    shift_days = [0, 1, 3, 5, 7, 8, 10, 12, 14, 15, 17, 19,
                  21, 22, 24, 26, 28, 29, 31, 33, 35, 36, 38, 40]
    for index, offset in enumerate(shift_days):
        day = BASE + timedelta(days=offset)
        night = index % 3 == 2
        start = day.replace(hour=19) if night else day.replace(hour=7)
        end = start + timedelta(hours=12)
        await _event(session, owner_id, "calendar_event", start, end,
                     {"source": "calendar", "title": "Shift handover",
                      "location": "General Hospital",
                      "attendees": ["charge@hospital.org", "pat@hospital.org"]})
        await _event(session, owner_id, "app_usage",
                     start + timedelta(hours=1), end - timedelta(hours=1),
                     {"source": "activitywatch", "app": "Epic",
                      "title": "patient chart rounds",
                      "location": "General Hospital"})


async def _freelancer(session, owner_id):
    clients = ["clientone.com", "clienttwo.io", "clientthree.co"]
    for week in range(6):
        for index, domain in enumerate(clients):
            for extra in (0, 2):
                day = BASE + timedelta(days=week * 7 + (index + extra) % 5)
                start = day.replace(hour=10 + index)
                await _event(session, owner_id, "calendar_event",
                             start, start + timedelta(hours=1),
                             {"source": "calendar",
                              "title": f"{domain.split('.')[0]} project meeting",
                              "location": "Home",
                              "attendees": [f"lead@{domain}"]})
                await _event(session, owner_id, "app_usage",
                             start + timedelta(hours=1), start + timedelta(hours=4),
                             {"source": "activitywatch", "app": "VS Code",
                              "title": f"{domain.split('.')[0]} invoice build",
                              "path": f"/work/{domain.split('.')[0]}/app.py",
                              "location": "Home"})
                await _event(session, owner_id, "email",
                             start + timedelta(hours=4),
                             start + timedelta(hours=4, minutes=15),
                             {"source": "email", "subject": "invoice and update",
                              "sender": f"lead@{domain}"})
    for day in _weekdays(6):  # overnight at home -> home place
        await _event(session, owner_id, "gps",
                     day.replace(hour=23), day.replace(hour=23) + timedelta(hours=7),
                     {"source": "gps", "location": "Home"})


async def _retiree(session, owner_id):
    for week in range(8):
        tuesday = BASE + timedelta(days=week * 7 + 1)
        await _event(session, owner_id, "calendar_event",
                     tuesday.replace(hour=13), tuesday.replace(hour=15),
                     {"source": "calendar", "title": "Bridge club",
                      "location": "Community Hall",
                      "attendees": ["joan@gmail.com", "bob@gmail.com",
                                    "ruth@gmail.com"]})
        await _event(session, owner_id, "message",
                     tuesday.replace(hour=12), tuesday.replace(hour=12, minute=10),
                     {"source": "message", "title": "bridge club today",
                      "sender": "joan@gmail.com"})
        sunday = BASE + timedelta(days=week * 7 + 6)
        await _event(session, owner_id, "calendar_event",
                     sunday.replace(hour=17), sunday.replace(hour=20),
                     {"source": "calendar", "title": "Family dinner",
                      "location": "Home",
                      "attendees": ["daughter@gmail.com", "son@gmail.com"]})


async def _worker(session, owner_id, weeks=4):
    evening_event = None
    for day in _weekdays(weeks):
        await _event(session, owner_id, "calendar_event",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "calendar", "title": "Team standup and work",
                      "location": "Acme Office",
                      "attendees": ["manager@acme.com", "peer@acme.com"]})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Slack",
                      "title": "acme engineering channel",
                      "location": "Acme Office"})
        await _event(session, owner_id, "device_status",
                     day.replace(hour=12, minute=30), day.replace(hour=13, minute=5),
                     {"source": "activitywatch", "status": "afk"})
    monday = BASE + timedelta(days=7)
    evening_event = await _event(
        session, owner_id, "app_usage",
        monday.replace(hour=20), monday.replace(hour=21, minute=50),
        {"source": "activitywatch", "app": "Slack",
         "title": "acme engineering channel", "location": "Home"})
    await _event(session, owner_id, "email",
                 monday.replace(hour=20, minute=5), monday.replace(hour=20, minute=15),
                 {"source": "email", "subject": "acme launch",
                  "sender": "manager@acme.com"})
    return evening_event


async def _structures(session, owner_id):
    return list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_id)
        )
    ).scalars().all())


def _by_kind(structures, kind):
    return [s for s in structures if s.kind == kind]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_student_gets_school_not_a_job(session, mock_user):
    await _student(session, mock_user.id)
    await session.commit()
    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    education = _by_kind(structures, "education")
    assert education, result
    assert education[0].state == "proposed"
    distribution = education[0].pattern["kind_distribution"]
    assert next(iter(distribution)) == "education"
    assert distribution["education"] > distribution["employment"]
    assert not _by_kind(structures, "employment")
    assert _by_kind(structures, "place")
    assert _by_kind(structures, "routine") or _by_kind(structures, "project")
    pending = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == mock_user.id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending",
            )
        )
    ).scalars().all())
    assert len(pending) >= 1  # DG: uncapped ranked inbox, no <=3 cap


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nurse_rotating_shifts_still_employment(session, mock_user):
    await _nurse(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    employment = _by_kind(structures, "employment")
    assert employment
    assert employment[0].state == "proposed"
    assert employment[0].pattern["kind_distribution"]["employment"] > 0.4


@pytest.mark.asyncio
@pytest.mark.integration
async def test_freelancer_gets_clients_at_home(session, mock_user):
    await _freelancer(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    clients = _by_kind(structures, "client")
    assert len(clients) >= 2, [(s.kind, s.label, s.pattern.get("kind_distribution"))
                               for s in structures]
    assert not _by_kind(structures, "employment")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_retiree_must_not_invent_a_job(session, mock_user):
    await _retiree(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    kinds = {s.kind for s in structures}
    assert "employment" not in kinds
    assert "education" not in kinds
    assert "client" not in kinds
    # But real structure is still found.
    assert kinds & {"routine", "place", "person_circle", "person"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_job_transition_closes_old_anchor(session, mock_user):
    for day in _weekdays(12, start=datetime(2026, 1, 5)):
        await _event(session, mock_user.id, "calendar_event",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "calendar", "title": "Shift standup",
                      "location": "Old Office",
                      "attendees": ["boss@oldcorp.com"]})
        await _event(session, mock_user.id, "app_usage",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Slack",
                      "title": "oldcorp work", "location": "Old Office"})
    for day in _weekdays(12, start=datetime(2026, 4, 6)):
        await _event(session, mock_user.id, "calendar_event",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "calendar", "title": "Shift standup",
                      "location": "New Office",
                      "attendees": ["boss@newcorp.com"]})
        await _event(session, mock_user.id, "app_usage",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Slack",
                      "title": "newcorp work", "location": "New Office"})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    employment = _by_kind(await _structures(session, mock_user.id), "employment")
    assert len(employment) == 2
    old = min(employment, key=lambda s: s.valid_from)
    new = max(employment, key=lambda s: s.valid_from)
    assert old.state == "dormant"
    assert old.valid_until is not None and old.valid_until.month == 3
    assert new.state == "proposed"
    assert new.valid_from.month == 4


@pytest.mark.asyncio
@pytest.mark.integration
async def test_job_hours_certain_plus_ambiguous_and_pin_moves_exactly(
    session, mock_user
):
    evening = await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    employment = _by_kind(await _structures(session, mock_user.id), "employment")
    assert employment
    job = employment[0]
    week_start = BASE + timedelta(days=7)
    week_end = week_start + timedelta(days=7)
    result = await structure_time(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        start=week_start, end=week_end)
    # 5 days x (8h - 35m AFK lunch) certain; evening Slack ambiguous.
    assert result["certain_seconds"] == pytest.approx(5 * (8 * 3600 - 35 * 60))
    assert result["ambiguous_seconds"] == pytest.approx(110 * 60)
    assert "ambiguous" in result["display"]
    assert result["coverage"] > 0
    assert result["breakdown"]

    membership = (
        await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.structure_id == job.id,
                MembershipAssignment.target_id == evening.id,
            )
        )
    ).scalars().first()
    assert membership is not None and membership.band == "ambiguous"
    await pin_membership(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        target_id=evening.id, p=1.0)
    await session.commit()
    pinned = await structure_time(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        start=week_start, end=week_end)
    assert pinned["certain_seconds"] == pytest.approx(
        result["certain_seconds"] + 110 * 60)
    assert pinned["ambiguous_seconds"] == pytest.approx(0)

    # Pin survives re-inference.
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(membership)
    assert membership.p == 1.0 and membership.origin == "user_pin"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rejection_sticks_and_silence_never_ratifies(session, mock_user):
    await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    job = _by_kind(await _structures(session, mock_user.id), "employment")[0]
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="not_real")
    await session.commit()
    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(job)
    assert job.state == "rejected"
    assert result["suppressed_by_correction"] >= 1
    pending = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == mock_user.id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.source_id == job.id,
                ReviewItem.status == "pending",
            )
        )
    ).scalars().all())
    assert pending == []
    constraints = list((
        await session.execute(
            select(UserConstraint).where(
                UserConstraint.owner_user_id == mock_user.id,
                UserConstraint.constraint_type == "not_a_structure",
            )
        )
    ).scalars().all())
    assert constraints and constraints[0].active


@pytest.mark.asyncio
@pytest.mark.integration
async def test_defer_twice_stays_proposed_not_ratified(session, mock_user):
    await _student(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    school = _by_kind(await _structures(session, mock_user.id), "education")[0]
    for _ in range(2):
        await decide_structure(
            session, owner_user_id=mock_user.id, structure_id=school.id,
            decision="defer")
        await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(school)
    assert school.state == "proposed"  # silence/deferral != ratification
    assert school.pattern["defer_count"] == 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratify_projects_and_corrections_survive_rerun(
    async_client, session, mock_user
):
    await _student(session, mock_user.id)
    await session.commit()
    run = await async_client.post("/api/v1/inference/run")
    assert run.status_code == 200, run.text
    listing = await async_client.get("/api/v1/inference/structures")
    assert listing.status_code == 200
    school = next(s for s in listing.json()["structures"] if s["kind"] == "education")
    # Wrong-kind correction to the runner-up is one tap; rename sticks too.
    decided = await async_client.post(
        f"/api/v1/inference/structures/{school['id']}/decision",
        json={"decision": "rename", "value": {"label": "Alpha Secondary School"}},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["state"] == "ratified"
    assert decided.json()["label"] == "Alpha Secondary School"
    assert decided.json()["entity_id"] and decided.json()["life_area_id"]
    entity = await session.get(Entity, uuid.UUID(decided.json()["entity_id"]))
    assert entity is not None and entity.entity_type == "organization"
    area = await session.get(LifeArea, uuid.UUID(decided.json()["life_area_id"]))
    assert area is not None and area.is_active
    relations = list((
        await session.execute(
            select(Relation).where(Relation.object_id == entity.id)
        )
    ).scalars().all())
    assert relations and relations[0].predicate == "attends"
    links = list((
        await session.execute(
            select(ContextLink).where(ContextLink.life_area_id == area.id)
        )
    ).scalars().all())
    assert links
    # Re-inference must not overwrite the user's label or un-ratify.
    await async_client.post("/api/v1/inference/run")
    detail = await async_client.get(f"/api/v1/inference/structures/{school['id']}")
    assert detail.json()["label"] == "Alpha Secondary School"
    assert detail.json()["state"] == "ratified"
    assert detail.json()["evidence"]
    constraints = await async_client.get("/api/v1/inference/constraints")
    assert any(c["constraint_type"] == "rename"
               for c in constraints.json()["constraints"])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_decision_ratifies_structure(async_client, session, mock_user):
    await _worker(session, mock_user.id)
    await session.commit()
    await async_client.post("/api/v1/inference/run")
    inbox = await async_client.get("/api/v1/inbox")
    cards = [i for i in inbox.json() if i["kind"] == "inferred_structure"]
    assert cards  # DG: uncapped; presentation ranks, never hides
    card = next(c for c in cards if c["payload"]["kind"] == "employment")
    assert card["consequential"] is True
    assert "days" in card["summary"]
    # Consequential cards are choice-format (AMENDMENTS-1 §6.3): tap the
    # label, never Yes. The card carries counter-evidence + runner-up.
    assert card["payload"]["contradiction_status"] in {"found", "none_found"}
    assert card["payload"]["runner_up"]["label"]
    assert card["payload"]["provenance"]["user_side_days"] >= 3
    choice_ids = [c["id"] for c in card["choices"]]
    assert "ratify" not in choice_ids and "cluster_only" in choice_ids
    assert "dont_infer_kind" in choice_ids
    decided = await async_client.post(
        f"/api/v1/inbox/{card['id']}/decision",
        json={"decision": "choose:employment"})
    assert decided.status_code == 200, decided.text
    job = _by_kind(await _structures(session, mock_user.id), "employment")[0]
    assert job.state == "ratified"
    assert job.entity_id and job.life_area_id


@pytest.mark.asyncio
@pytest.mark.unit
async def test_confidence_caps_no_single_source_clamp():
    p, components = score_confidence(
        "employment",
        {group: 10.0 for group in
         ("schedule", "place_dwell", "calendar", "email_domain", "people",
          "app_domain", "lexical", "claims")},
        source_kind_count=1,
    )
    # DK: no 0.84 single-source clamp (named hold instead); the
    # 0.95 honesty cap still bounds unratified certainty.
    assert p == 0.95
    assert "single_source_ceiling" not in components
    assert components["schedule"] == 2.2
    assert components["claims"] == 2.5
    p_multi, _ = score_confidence(
        "employment", {"schedule": 1.0, "place_dwell": 1.0},
        source_kind_count=3)
    assert p_multi > 0.65
    p_thin, components_thin = score_confidence(
        "employment", {"schedule": 0.2}, source_kind_count=2)
    assert p_thin < 0.45
    assert components_thin["band"] == "forming"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_ontology_v2_structure_vocabulary():
    from app.services.ontology import (
        UNKNOWN_PREDICATE_COUNTS,
        ontology_registry,
    )

    assert ontology_registry.version == "2"
    assert ontology_registry.normalize_predicate("works_at") == ("works_at", True)
    assert ontology_registry.normalize_predicate("attends") == ("attends", True)
    assert ontology_registry.normalize_entity_type("routine") == ("routine", True)
    before = UNKNOWN_PREDICATE_COUNTS["teleports_to"]
    assert ontology_registry.normalize_predicate("teleports_to") == (
        "relates_to", False)
    assert UNKNOWN_PREDICATE_COUNTS["teleports_to"] == before + 1
