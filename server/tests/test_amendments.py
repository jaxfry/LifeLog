"""AMENDMENTS-1 subset: ask ledger, thresholds, ratification walls.

Covers AM1-T01/T02 (ledger+budget), T05 (no unratified surface),
T09/T10 (no implicit/home auto-ratify), T12 (sensitive screen),
T15/T16 (wake/voice identity), T19/T20 (cards), T21 (inbound ceiling),
T26 (reject permanent). Synthetic data only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.inference import InferredStructure, UserConstraint
from app.models.ingest import Event, RawLog
from app.services.amendments import (
    BUDGET_CAPS,
    apply_evidence_ceilings,
    budget_phase_for_age,
    check_and_record_ask,
    label_gate_passes,
    propose_threshold_for,
    record_ask_verdict,
    sensitive_category_for,
    sensitive_consent,
    set_sensitive_consent,
    validate_proposal_card,
)
from app.services.inference import (
    Candidate,
    _suppression_for,
    decide_structure,
    proposal_card,
    run_inference,
)
from scripts.solace_wake import render_wake_script

BASE = datetime(2026, 1, 5, 0, 0)  # Monday


# ---------------------------------------------------------------- unit

@pytest.mark.unit
def test_am1_thresholds_and_ceilings():
    # DK: one quality floor for every kind; no 0.70/0.80 propose bars.
    assert propose_threshold_for("routine") == 0.40
    assert propose_threshold_for("employment") == 0.40
    assert propose_threshold_for("household") == 0.40
    assert propose_threshold_for("place") == 0.40
    # DK: provenance weaknesses are named holds, never ceiling clamps.
    p, comp = apply_evidence_ceilings(
        0.99, kind="employment",
        provenance={"user_side_days": 0, "inbound_only_days": 14},
        source_kind_count=3,
    )
    assert p == 0.99 and "inbound_only" in comp["evidence_holds"]
    p, comp = apply_evidence_ceilings(
        0.99, kind="education",
        provenance={"user_side_days": 2, "inbound_only_days": 0},
        source_kind_count=3,
    )
    assert p == 0.99 and "no_user_side_evidence" in comp["evidence_holds"]
    p, comp = apply_evidence_ceilings(
        0.99, kind="employment",
        provenance={"user_side_days": 9, "inbound_only_days": 1},
        source_kind_count=3,
    )
    assert p == 0.99 and comp == {}
    p, comp = apply_evidence_ceilings(
        0.99, kind="routine",
        provenance={"user_side_days": 9, "inbound_only_days": 0},
        source_kind_count=1,
    )
    assert p == 0.99 and comp["evidence_holds"] == ["single_source"]
    # Label gate is phrasing only: existence must not bleed into it.
    assert label_gate_passes(0.60, 0.30)
    assert not label_gate_passes(0.60, 0.50)  # margin too thin
    assert not label_gate_passes(0.50, 0.10)


def test_am1_budget_phases_decay():
    assert budget_phase_for_age(0) == "cold"
    assert budget_phase_for_age(14) == "cold"
    assert budget_phase_for_age(15) == "forming"
    assert budget_phase_for_age(90) == "forming"
    assert budget_phase_for_age(91) == "steady"
    # Steady state is the treadmill killer: <=2 structure asks / 30d.
    assert BUDGET_CAPS["steady"]["structure_30d"] == 2
    assert BUDGET_CAPS["steady"]["structure_7d"] == 1
    assert BUDGET_CAPS["cold"]["structure_7d"] == 2
    assert all(c["outstanding"] == 3 for c in BUDGET_CAPS.values())


@pytest.mark.unit
def test_am1_sensitive_screen_deterministic():
    assert sensitive_category_for("routine", "Therapy Tuesdays") == "health"
    assert sensitive_category_for("place", "Place A", ["clinic visit"]) == "health"
    assert sensitive_category_for("relationship", "Partner") == "relationship"
    assert sensitive_category_for("routine", "Church Sundays") == "religion"
    assert sensitive_category_for("project", "Job application tracker") == "job_search"
    assert sensitive_category_for("health", "anything") == "health"
    # A nurse working at a hospital is employment, not a health inference.
    assert sensitive_category_for("employment", "General Hospital") is None
    assert sensitive_category_for("employment", "Acme Office") is None
    assert sensitive_category_for("education", "Alpha Secondary") is None


@pytest.mark.unit
def test_am1_card_refuses_incomplete_and_yes_no():
    structure = InferredStructure(
        owner_user_id=uuid.uuid4(), kind="employment", label="Acme",
        state="proposed", existence_confidence=0.9, label_confidence=0.6,
        evidence_day_count=20, source_kinds=["calendar", "activitywatch"],
        derivation_key="x", detector="org_role",
        pattern={
            "session_count": 20, "dow_histogram": {"0": 4, "1": 4, "2": 4,
                                                   "3": 4, "4": 4},
            "weekday_fraction": 1.0,
            "kind_distribution": {"employment": 0.6, "client": 0.3},
            "runner_up_kind": "client",
            "provenance": {"user_side_days": 18, "inbound_only_days": 2,
                           "source_kinds": ["calendar", "activitywatch"],
                           "one_sided": False},
        },
    )
    card = proposal_card(structure)
    assert validate_proposal_card(card, consequential=True) == []
    assert card["contradiction_status"] in {"found", "none_found"}
    assert card["runner_up"]["label"]
    choice_ids = [c["id"] for c in card["choices"]]
    assert "ratify" not in choice_ids and "yes" not in choice_ids
    assert {"choose:employment", "choose:client", "cluster_only",
            "not_real", "defer", "dont_infer_kind"} <= set(choice_ids)
    broken = {**card, "contradiction_status": None, "runner_up": {}}
    errors = validate_proposal_card(broken, consequential=True)
    assert any("contradiction" in e for e in errors)
    assert any("runner_up" in e for e in errors)


@pytest.mark.unit
def test_am1_wake_script_drops_identity_question():
    script = render_wake_script(
        {"pending_inbox_count": 1},
        {"kind": "inferred_structure",
         "spoken_question": "Looks like work is Acme — right?"},
    )
    assert script is not None
    assert "Acme" not in script and "work is" not in script
    assert "1 item waiting" in script  # neutral count only
    # Commitment questions still speak.
    script = render_wake_script(
        {}, {"kind": "obligation",
             "spoken_question": "Looks like Physics lab, due tomorrow — right?"},
    )
    assert script and "Physics lab" in script


@pytest.mark.unit
def test_am1_suppression_overlap_not_fingerprint():
    candidate = Candidate(
        detector="org_role", kind="employment", label="Acme",
        label_confidence=0.7, units=[],
        seed_features={"detector:org_role", "anchor:acme.com",
                       "token:shift", "token:standup"},
    )
    constraint = UserConstraint(
        owner_user_id=uuid.uuid4(), constraint_type="not_a_structure",
        payload={"seed_features": ["detector:org_role", "anchor:acme.com",
                                   "token:other", "person:boss@acme.com"]},
    )
    # Perturbed tokens, same anchor+detector: still suppressed forever.
    assert _suppression_for(candidate, [constraint]) is constraint
    other = Candidate(
        detector="org_role", kind="employment", label="Other",
        label_confidence=0.7, units=[],
        seed_features={"detector:org_role", "anchor:other.com"},
    )
    assert _suppression_for(other, [constraint]) is None


# ------------------------------------------------------------- integration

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


async def _worker_and_home(session, owner_id):
    for day in _weekdays(4):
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
        await _event(session, owner_id, "gps",
                     day.replace(hour=23), day.replace(hour=23) + timedelta(hours=7),
                     {"source": "gps", "location": "Home"})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_am1_ask_ledger_budget_decaying_no_refill(session, mock_user):
    # Noon anchor: the voice daily cap is calendar-day based, and a
    # late-evening run +2h crosses midnight (integration-12 flake).
    now = datetime.now(UTC).replace(
        tzinfo=None, hour=12, minute=0, second=0, microsecond=0)
    subjects = [uuid.uuid4() for _ in range(6)]

    async def ask(index, ask_class="structure", surface="inbox", at=None):
        return await check_and_record_ask(
            session, mock_user.id, ask_class=ask_class,
            subject_type="inferred_structure", subject_id=subjects[index],
            surface=surface, now=at or now,
        )

    entry, reason = await ask(0)
    assert entry is not None and reason is None
    assert entry.budget_phase == "cold"
    # Same outstanding ask re-surfaced: same row, no second charge.
    again, _ = await ask(0)
    assert again.id == entry.id
    # Cold phase: <=1 structure ask/day.
    denied, reason = await ask(1)
    assert denied is None and reason == "structure_daily_cap"
    # Answering does not refill the rolling window.
    await record_ask_verdict(
        session, mock_user.id, subject_type="inferred_structure",
        subject_id=subjects[0], verdict="ratified",
    )
    denied, reason = await ask(1)
    assert denied is None and reason == "structure_daily_cap"
    # Next day a second structure ask fits (2/7d cold); a third does not.
    entry, _ = await ask(1, at=now + timedelta(days=1))
    assert entry is not None
    await record_ask_verdict(
        session, mock_user.id, subject_type="inferred_structure",
        subject_id=subjects[1], verdict="rejected",
    )
    denied, reason = await ask(2, at=now + timedelta(days=2))
    assert denied is None and reason == "structure_weekly_cap"
    # Voice sub-cap: one spoken question per day, same ledger.
    voice, _ = await check_and_record_ask(
        session, mock_user.id, ask_class="commitment",
        subject_type="review_item", subject_id=subjects[3],
        surface="voice_wake", now=now + timedelta(days=8),
    )
    assert voice is not None
    denied, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="commitment",
        subject_type="review_item", subject_id=subjects[4],
        surface="voice_session", now=now + timedelta(days=8, hours=2),
    )
    assert denied is None and reason == "voice_daily_cap"

    # Steady state decays: an old account gets <=2 structure asks/30d.
    old_user = User(
        username="oldtimer", hashed_password="x", is_active=True,
        created_at=now - timedelta(days=200),
    )
    session.add(old_user)
    await session.commit()
    for offset in (0, 8):
        entry, reason = await check_and_record_ask(
            session, old_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=uuid.uuid4(),
            surface="inbox", now=now + timedelta(days=offset),
        )
        assert entry is not None and entry.budget_phase == "steady", reason
        await record_ask_verdict(
            session, old_user.id, subject_type="inferred_structure",
            subject_id=entry.subject_id, verdict="ratified",
        )
    denied, reason = await check_and_record_ask(
        session, old_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", now=now + timedelta(days=16),
    )
    assert denied is None and reason == "structure_monthly_cap"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_am1_no_auto_ratify_no_unratified_surface_reject_permanent(
    session, mock_user,
):
    from app.services.attention import AttentionFinding, surface_discovery
    from app.services.client_grants import issue_grant
    from app.services.proposals import answer_proposal, next_proposal

    await _worker_and_home(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id)
    )).scalars().all())
    # Home/place: never auto-ratified at any visit count, mechanical label.
    places = [s for s in structures if s.kind in {"place", "household"}]
    assert places
    assert all(s.state != "ratified" for s in places)
    assert all(s.label.startswith("Place ") for s in places)
    assert all(s.label != "Home" for s in structures)
    job = next(s for s in structures if s.kind == "employment")
    assert job.state == "proposed" and job.existence_confidence >= 0.80
    # Unratified structure projects into no claim (brief/grant/recall wall).
    claims = list((await session.execute(
        select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
    )).scalars().all())
    assert not [
        c for c in claims
        if (c.data or {}).get("structure_id") == str(job.id)
        and c.invalidated_at is None
    ]
    # A proposal is never its own push.
    note = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=AttentionFinding(
            title="Looks like a job: Acme", summary="x",
            source_type="inferred_structure", source_id=job.id,
            consequential=True, verified=False, confidence=0.95,
        ),
    )
    assert note is None
    # Inbox card exists, complete, choice-format, ledger-charged.
    cards = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.status == "pending",
        )
    )).scalars().all())
    assert cards
    card = next(c for c in cards if c.source_id == job.id)
    assert card.payload["runner_up"]["label"]
    assert card.payload["contradiction_status"] in {"found", "none_found"}
    ledger = list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id,
            AskLedgerEntry.subject_id == job.id,
        )
    )).scalars().all())
    assert len(ledger) == 1 and ledger[0].surface == "inbox"
    assert ledger[0].verdict is None

    # Voice: identity item is never the next spoken question, a spoken
    # yes hands off to Inbox, a spoken no defers+flags (not rejection).
    grant, _token = await issue_grant(
        session, owner_user_id=mock_user.id, name="Solace",
        client_type="device", scope_all_areas=True,
        capabilities=["read", "ratify"],
    )
    await session.commit()
    view, _reason = await next_proposal(session, grant, moment="wake")
    assert view is None or view["review_item_id"] != str(card.id)
    yes = await answer_proposal(session, grant, card.id, answer="yes")
    assert yes["applied"] is False and yes["handoff"] == "inbox"
    assert "Inbox" in yes["echo_spoken"] and "Acme" not in yes["echo_spoken"]
    await session.refresh(job)
    assert job.state == "proposed"
    no = await answer_proposal(session, grant, card.id, answer="no")
    assert no["applied"] is False and no["label"] == "deferred"
    await session.refresh(job)
    assert job.state == "proposed"  # bystander no is not permanent rejection

    # Explicit reject is permanent: more evidence never re-proposes.
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="not_real",
    )
    await session.commit()
    for day in _weekdays(4, start=BASE + timedelta(days=35)):
        await _event(session, mock_user.id, "email",
                     day.replace(hour=10), day.replace(hour=10, minute=10),
                     {"source": "email", "subject": "acme shift update",
                      "sender": "manager@acme.com"})
        await _event(session, mock_user.id, "app_usage",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Slack",
                      "title": "acme engineering channel",
                      "location": "Acme Office"})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(job)
    assert job.state == "rejected"
    pending = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.source_id == job.id,
            ReviewItem.status == "pending",
        )
    )).scalars().all())
    assert pending == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_am1_inbound_injection_and_sensitive_off_by_default(
    session, mock_user, async_client,
):
    # Consent defaults off, settable only explicitly.
    consent = await sensitive_consent(session, mock_user.id)
    assert consent and not any(consent.values())
    response = await async_client.get("/api/v1/inference/sensitive-consent")
    assert response.status_code == 200, response.text
    assert not any(response.json()["consent"].values())

    # 14-day injected campaign: recurring invites + mail from a plausible
    # org, zero user-side signals. Must stay tentative at most.
    for day in _weekdays(3):
        await _event(session, mock_user.id, "calendar_event",
                     day.replace(hour=9), day.replace(hour=17),
                     {"source": "calendar", "title": "Your shift at Evilcorp",
                      "location": "Evilcorp Office",
                      "organizer": "boss@evilcorp.example",
                      "attendees": ["boss@evilcorp.example"]})
        await _event(session, mock_user.id, "email",
                     day.replace(hour=8), day.replace(hour=8, minute=10),
                     {"source": "email",
                      "subject": "your manager: shift reminder",
                      "sender": "boss@evilcorp.example"})
    # Sensitive pattern: weekly therapy at a clinic, user-side present.
    for week in range(8):
        day = BASE + timedelta(days=week * 7 + 1)
        await _event(session, mock_user.id, "app_usage",
                     day.replace(hour=16), day.replace(hour=17),
                     {"source": "activitywatch", "app": "Maps",
                      "title": "therapy session", "location": "Clinic"})
        await _event(session, mock_user.id, "gps",
                     day.replace(hour=16), day.replace(hour=17),
                     {"source": "gps", "location": "Clinic"})
    await session.commit()
    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    assert result["suppressed_sensitive"] >= 1
    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id)
    )).scalars().all())
    # DK: nothing askable from inbound-only consequential evidence
    # (named provenance hold, tentative); existence is unclamped.
    for structure in structures:
        provenance = (structure.pattern or {}).get("provenance") or {}
        if provenance.get("user_side_days", 1) == 0:
            assert structure.state != "proposed"
            assert "inbound_only" in (
                structure.pattern or {}).get("evidence_holds", [])
    assert not [
        s for s in structures
        if s.kind == "employment" and s.state == "proposed"
    ]
    # No sensitive label/structure persists with consent off.
    for structure in structures:
        assert "therapy" not in structure.label.casefold()
        assert "clinic" not in structure.label.casefold()
        assert structure.kind not in {"health", "relationship"}
    cards = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.status == "pending",
        )
    )).scalars().all())
    for card in cards:
        assert "therapy" not in card.title.casefold()
        assert "evilcorp" not in card.title.casefold()

    # Explicit consent turns the category on (settings action only).
    updated = await set_sensitive_consent(
        session, mock_user.id, {"health": True}
    )
    await session.commit()
    assert updated["health"] is True
    assert updated["religion"] is False
    with pytest.raises(ValueError):
        await set_sensitive_consent(session, mock_user.id, {"nope": True})

    # Ask ledger is owner-inspectable.
    response = await async_client.get("/api/v1/inference/ask-ledger")
    assert response.status_code == 200, response.text
    assert response.json()["budget_phase"] in {"cold", "forming", "steady"}
