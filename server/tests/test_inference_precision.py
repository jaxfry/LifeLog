"""Inference precision: dedupe, label quality, calibration (megaloop c2).

Cycle-2 sim finding 3: 14-59 structures/persona, 11-34 duplicate
labels, existence saturating at 0.99-1.0, junk labels ("Playlist",
"Robot", "Place DC52", person="Alder St Stop", client="C"), proposed
precision 0.07-0.36. These synthetic personas reproduce each failure
mode — transit from/to as people, display names as org domains,
generic window-title tokens as projects, seed drift minting duplicate
rows across nightly runs — and assert the fixes hold for a student,
nurse, freelancer, parent, and retiree.
"""

import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.inference import InferredStructure
from app.models.ingest import Event, RawLog
from app.services.inference import (
    EXISTENCE_CAP,
    Candidate,
    label_text_quality,
    run_inference,
    score_confidence,
)
from app.services.inference_signals import domain_of

BASE = datetime(2026, 1, 5, 0, 0)  # Monday
ACTIVE_STATES = {"candidate", "proposed", "ratified", "dormant"}


async def _event(session, owner_id, event_type, start, end, data):
    raw = RawLog(
        owner_user_id=owner_id, device_id="synthetic",
        extension_id="synthetic", payload={}, payload_hash=uuid.uuid4().hex,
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
    return [
        start + timedelta(days=week * 7 + dow)
        for week in range(weeks) for dow in range(5)
    ]


async def _structures(session, owner_id):
    return list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_id)
        )
    ).scalars().all())


def _active(structures):
    return [s for s in structures if s.state in ACTIVE_STATES]


def _assert_precision_invariants(structures):
    active = _active(structures)
    # No duplicate labels among live structures (c2: 11-34/persona).
    labels = Counter(
        (s.kind, " ".join(s.label.casefold().split())) for s in active
    )
    duplicates = {k: n for k, n in labels.items() if n > 1}
    assert not duplicates, duplicates
    # Confidence never saturates at 0.99 (c2: duplicates and garbage
    # alike at 0.99-1.0).
    for structure in active:
        assert structure.existence_confidence <= EXISTENCE_CAP, (
            structure.kind, structure.label, structure.existence_confidence)
    # No place-shaped people, no single-initial orgs among askable
    # structures (DK: below-floor junk persists as held candidate).
    for structure in active:
        if structure.state == "candidate":
            continue
        if structure.kind == "person":
            assert not structure.label.casefold().endswith(
                ("stop", "station", "terminal")), structure.label
        if structure.kind in {"client", "employment", "education"}:
            assert len(structure.label.replace(" ", "")) > 2, structure.label
    # Generic window-title tokens are never proposed projects.
    proposed_projects = {
        s.label.casefold() for s in active
        if s.kind == "project" and s.state == "proposed"
    }
    assert not proposed_projects & {
        "playlist", "notes", "shift", "update", "site", "guidelines",
        "payroll", "robot", "rubric",
    }, proposed_projects


async def _transit(session, owner_id, day, origin, destination):
    await _event(session, owner_id, "trip", day.replace(hour=7, minute=40),
                 day.replace(hour=8, minute=15),
                 {"source": "sim.transit", "from": origin, "to": destination})
    await _event(session, owner_id, "trip", day.replace(hour=17, minute=20),
                 day.replace(hour=17, minute=55),
                 {"source": "sim.transit", "from": destination, "to": origin})


async def _student(session, owner_id, weeks=4, start=BASE):
    for day in _weekdays(weeks, start):
        await _transit(session, owner_id, day,
                       "Alder St stop", "Westbrook station")
        await _event(session, owner_id, "calendar_event",
                     day.replace(hour=8, minute=30), day.replace(hour=15),
                     {"source": "calendar", "title": "Physics 12 class",
                      "location": "Westbrook Secondary",
                      "attendees": ["teacher@westbrook.edu",
                                    "maya@westbrook.edu"]})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=9), day.replace(hour=15),
                     {"source": "activitywatch", "app": "Chrome",
                      "title": "Physics rubric notes - Canvas",
                      "url": "https://westbrook.instructure.com/courses/physics",
                      "location": "Westbrook Secondary"})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=15, minute=30), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Code",
                      "title": "robot arm notes",
                      "location": "Community Gym"})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=19), day.replace(hour=21),
                     {"source": "sim.spotify", "app": "Spotify",
                      "title": "Focus Playlist",
                      "location": "Home"})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=21), day.replace(hour=22),
                     {"source": "activitywatch", "app": "Code",
                      "title": "physics homework",
                      "path": "/home/student/physics-homework/set.py",
                      "location": "Home"})


async def _nurse(session, owner_id):
    shift_days = [0, 1, 3, 5, 7, 8, 10, 12, 14, 15, 17, 19, 21, 22, 24, 26]
    for index, offset in enumerate(shift_days):
        day = BASE + timedelta(days=offset)
        await _transit(session, owner_id, day,
                       "Queen St stop", "St Mary station")
        start = day.replace(hour=19) if index % 3 == 2 else day.replace(hour=7)
        end = start + timedelta(hours=12)
        await _event(session, owner_id, "calendar_event", start, end,
                     {"source": "calendar", "title": "Shift handover update",
                      "location": "St. Mary Hospital",
                      "attendees": ["j.whitfield@stmary.org",
                                    "f.hassan@stmary.org"]})
        await _event(session, owner_id, "app_usage",
                     start + timedelta(hours=1), end - timedelta(hours=1),
                     {"source": "activitywatch", "app": "Epic",
                      "title": "shift schedule update",
                      "location": "St. Mary Hospital"})
        await _event(session, owner_id, "email",
                     start + timedelta(hours=2),
                     start + timedelta(hours=2, minutes=10),
                     {"source": "email", "subject": "shift update",
                      "sender": "j.whitfield@stmary.org"})


async def _freelancer(session, owner_id):
    for week in range(5):
        for dow in range(5):
            day = BASE + timedelta(days=week * 7 + dow)
            await _transit(session, owner_id, day,
                           "Ossington stop", "Maker station")
            await _event(session, owner_id, "app_usage",
                         day.replace(hour=10), day.replace(hour=14),
                         {"source": "activitywatch", "app": "Figma",
                          "title": "Acme rebrand site guidelines",
                          "path": "/work/acme/rebrand.fig",
                          "location": "Maker Coworking Space"})
            await _event(session, owner_id, "email",
                         day.replace(hour=14), day.replace(hour=14, minute=10),
                         {"source": "email", "subject": "Acme rebrand",
                          "sender": "maya.rivera@acme.com"})
            await _event(session, owner_id, "app_usage",
                         day.replace(hour=19), day.replace(hour=21),
                         {"source": "sim.spotify", "app": "Spotify",
                          "title": "Evening Playlist", "location": "Home"})


async def _parent(session, owner_id):
    for day in _weekdays(4):
        await _transit(session, owner_id, day,
                       "Birchwood stop", "Willow Creek station")
        await _event(session, owner_id, "calendar_event",
                     day.replace(hour=8), day.replace(hour=15),
                     {"source": "calendar", "title": "Willow Creek classes",
                      "location": "Willow Creek Elementary",
                      "attendees": ["c.delaney@willowcreek.edu",
                                    "m.kowalski@willowcreek.edu"]})
        await _event(session, owner_id, "app_usage",
                     day.replace(hour=9), day.replace(hour=14),
                     {"source": "activitywatch", "app": "Excel",
                      "title": "payroll renovation quote",
                      "location": "Willow Creek Elementary"})
        # Display-name sender, no @: must not become org domain
        # "c. delaney" / client "C".
        await _event(session, owner_id, "email",
                     day.replace(hour=16), day.replace(hour=16, minute=10),
                     {"source": "email", "subject": "renovation quote",
                      "sender": "C. Delaney"})


async def _retiree(session, owner_id):
    for week in range(8):
        tuesday = BASE + timedelta(days=week * 7 + 1)
        await _transit(session, owner_id, tuesday,
                       "Maple Crescent stop", "Harbourview station")
        await _event(session, owner_id, "calendar_event",
                     tuesday.replace(hour=13), tuesday.replace(hour=15),
                     {"source": "calendar", "title": "Museum committee",
                      "location": "Harbourview Museum",
                      "attendees": ["joan@gmail.com", "bob@gmail.com",
                                    "ruth@gmail.com"]})
        await _event(session, owner_id, "app_usage",
                     tuesday.replace(hour=19), tuesday.replace(hour=20),
                     {"source": "sim.spotify", "app": "Spotify",
                      "title": "Garden Playlist", "location": "Home"})
        saturday = BASE + timedelta(days=week * 7 + 5)
        await _event(session, owner_id, "calendar_event",
                     saturday.replace(hour=10), saturday.replace(hour=12),
                     {"source": "calendar", "title": "Community garden plots",
                      "location": "Community Garden Plots",
                      "attendees": ["joan@gmail.com", "ruth@gmail.com"]})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_student_no_duplicates_junk_or_saturation(session, mock_user):
    await _student(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    # Nightly rerun after another week of (drifting) evidence: the
    # same anchors must reuse rows, not mint duplicates.
    await _student(session, mock_user.id, weeks=1,
                   start=BASE + timedelta(days=28))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_precision_invariants(structures)
    education = [s for s in _active(structures) if s.kind == "education"]
    assert len(education) == 1, [(s.label, s.state) for s in education]
    assert education[0].state == "proposed"
    assert not [s for s in _active(structures)
                if s.label.casefold() in {"playlist", "notes"}]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nurse_employment_once_no_shift_project(session, mock_user):
    await _nurse(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_precision_invariants(structures)
    employment = [s for s in _active(structures) if s.kind == "employment"]
    assert len(employment) == 1, [(s.label, s.state) for s in employment]
    assert employment[0].state == "proposed"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_freelancer_real_project_once_no_site_guidelines(
    session, mock_user
):
    await _freelancer(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_precision_invariants(structures)
    projects = [s for s in _active(structures) if s.kind == "project"]
    assert [s.label for s in projects].count("Acme") == 1
    people = [s.label for s in _active(structures) if s.kind == "person"]
    assert people.count("Maya Rivera") <= 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_parent_no_initial_client_or_payroll_project(session, mock_user):
    await _parent(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_precision_invariants(structures)
    assert not [s for s in _active(structures) if s.label in {"C", "M"}]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_retiree_no_station_person_no_invented_job(session, mock_user):
    await _retiree(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    _assert_precision_invariants(structures)
    kinds = {s.kind for s in _active(structures)}
    assert "employment" not in kinds
    labels = {s.label.casefold() for s in _active(structures)}
    assert labels & {"museum", "garden", "community garden plots"} or kinds & {
        "routine", "person_circle", "person", "place"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_duplicates_merged_and_junk_swept(session, mock_user):
    # Pre-v3 rows exactly as c2 left them: seed-drift duplicates at
    # 0.99, a stop as a person, an initial as a client.
    legacy = [
        ("project", "Playlist", "project", {"anchor_token": "playlist"}),
        ("project", "Playlist", "project", {"anchor_token": "playlist"}),
        ("project", "Playlist", "project", {"anchor_token": "playlist"}),
        ("person", "Alder St Stop", "person", {"person": "alder st stop"}),
        ("person", "Alder St Stop", "person", {"person": "alder st stop"}),
        ("client", "C", "org_role", {"anchor_domain": "c. delaney"}),
        ("project", "Acme", "project", {"anchor_token": "acme"}),
        ("project", "Acme", "project", {"anchor_token": "acme"}),
    ]
    for kind, label, detector, pattern in legacy:
        session.add(InferredStructure(
            owner_user_id=mock_user.id, kind=kind, label=label,
            state="proposed", existence_confidence=0.99,
            label_confidence=0.6, pattern=pattern,
            evidence_day_count=20, source_kinds=["activitywatch"],
            derivation_key=f"legacy:{uuid.uuid4().hex}",
            detector=detector, detector_version=2,
        ))
    await session.commit()
    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    assert result["merged_duplicates"] >= 4, result
    merged = [s for s in structures if s.state == "merged"]
    assert merged and all(s.superseded_by for s in merged)
    active = _active(structures)
    # DK: junk keepers are swept to tentative with named holds --
    # never proposed/asked, never silently withdrawn/deleted; the
    # real duplicate collapses to one recalibrated row.
    junk = [s for s in structures
            if s.label in {"Playlist", "Alder St Stop", "C"}
            and s.state != "merged"]
    assert junk and all(s.state == "candidate" for s in junk), [
        (s.label, s.state) for s in junk]
    assert not [s for s in active
                if s.label in {"Playlist", "Alder St Stop", "C"}
                and s.state == "proposed"]
    acme = [s for s in active if s.label == "Acme"]
    assert len(acme) == 1
    assert acme[0].existence_confidence <= EXISTENCE_CAP
    _assert_precision_invariants(structures)


@pytest.mark.unit
def test_domain_of_rejects_display_names():
    assert domain_of("c. delaney") is None
    assert domain_of("C. Delaney") is None
    assert domain_of("maya.rivera@acme.com") == "acme.com"
    assert domain_of("https://westbrook.instructure.com/courses") == (
        "westbrook.instructure.com")


@pytest.mark.unit
def test_confidence_cap_and_texture_group_cap():
    p, components = score_confidence(
        "project",
        {group: 1.0 for group in (
            "schedule", "place_dwell", "calendar", "email_domain",
            "people", "app_domain", "lexical", "claims")},
        source_kind_count=7,
    )
    assert p <= EXISTENCE_CAP
    assert components["existence_cap"] == EXISTENCE_CAP
    # app_domain + lexical are one texture signal, capped combined.
    texture = components.get("app_domain", 0) + components.get("lexical", 0)
    assert texture <= 0.8 + 1e-9


@pytest.mark.unit
def test_label_text_quality_gate():
    assert label_text_quality("project", "Playlist") < 0.35
    assert label_text_quality("person", "Alder St Stop") == 0.0
    assert label_text_quality("person", "Harbourview Station") == 0.0
    assert label_text_quality("client", "C") == 0.0
    assert label_text_quality("person", "Maya Rivera") >= 0.55
    assert label_text_quality("project", "Acme") >= 0.55


@pytest.mark.unit
def test_candidate_identity_ignores_seed_drift():
    def candidate(seed):
        return Candidate(
            detector="project", kind="project", label="Playlist",
            label_confidence=0.6, units=[], seed_features=seed,
            pattern_extra={"anchor_token": "playlist"},
        )

    first = candidate({"detector:project", "token:focus", "place:place:gym"})
    drifted = candidate(
        {"detector:project", "token:calculus", "place:place:school"})
    assert first.identity_key == drifted.identity_key
    assert first.derivation_key == drifted.derivation_key
