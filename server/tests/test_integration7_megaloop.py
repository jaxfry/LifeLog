"""Megaloop INTEGRATION 7: impl-ab ask/ignorer x impl-ac inference
precision x impl-ad brief/closure/lemons x impl-ae recall abstention,
on top of integration-6 (Y subject walls x Z language/cadence x AA
voice).

Synthetic only. Pins the semantic decisions the merges had to make:
provisional obligations obey subject walls (digest never names sealed/
unknown partitions; the walled brief carries its own partition's
hedged provisional items in the owner's language) and AD's ancient
decay (counted, not named, in brief and digest); owner-self inference
never learns a partitioned proxy's events (AB's reserved ask slot must
not surface them as the owner's structure question); closure matching
stays inside the source capture's partition and a sealed target cannot
be cancelled by accepting a stale card; voice ask abstains in AE's
canonical phrasing.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.ingest import Event, RawLog
from app.models.planning import PlanningProfile
from app.models.subjects import Subject
from app.services import subjects as subj
from app.services.client_grants import issue_grant
from app.services.escalation import pending_escalations, sweep_inbox_escalations
from app.services.inbox import decide_review_item, review_source_obligation_claim
from app.services.inference import run_inference
from app.services.mcp_server import compile_context_brief
from app.services.voice_ask import voice_ask

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local 2027-01-04


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _owner(session: AsyncSession, name: str) -> User:
    user = User(username=name, hashed_password="x" * 60, is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _baby(session: AsyncSession, owner: User) -> Subject:
    return await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Baby",
        kind="household", consent_basis="guardian",
        consent_note="parent recorded")


async def _seed_provisional(session, user, *, title, due, subject=None,
                            subject_kind="self"):
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"{title} due {due.strftime('%B')} {due.day}, {due.year}",
        subject_id=subject.id if subject else None,
        subject_kind=subject_kind,
        subject_label=subject.display_name if subject else None,
        attribution_source="explicit" if subject else None,
    )
    session.add(capture)
    await session.flush()
    quote = f"{title} due {due.strftime('%B')} {due.day}, {due.year}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": "2027-01-01T18:00:00", "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "intent": "obligation", "operation": "track",
                "due_expression": f"due {due.strftime('%B')} {due.day}, {due.year}",
                "deadline_quote": quote,
            },
        },
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        confidence=0.95,
    )
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_provisional_walls_digest_and_walled_brief(
        session: AsyncSession) -> None:
    owner = await _owner(session, "prov-walls")
    baby = await _baby(session, owner)
    session.add(PlanningProfile(
        owner_user_id=owner.id, timezone=ZONE, data={"language": "fr"}))
    await session.commit()
    await _seed_provisional(
        session, owner, title="Physics problem set 7", due=date(2027, 1, 5))
    await _seed_provisional(
        session, owner, title="Baby vaccine appointment",
        due=date(2027, 1, 5), subject=baby, subject_kind="other")
    await _seed_provisional(
        session, owner, title="Mystery form", due=date(2027, 1, 5),
        subject_kind="unknown")

    # Walled brief for the baby partition: its own provisional item,
    # hedged in the owner's FR; self/unknown items never borrow in.
    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="baby-app",
        scope_all_areas=True, subject_ids=[baby.id], capabilities=["read"])
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=8000, now=NOW)
    assert [e["title"] for e in brief["unaccepted_due"]] == [
        "Baby vaccine appointment"]
    assert brief["provisional_obligation_count"] == 1
    assert any("Échéance possible (non confirmée)" in line
               and "Baby vaccine appointment" in line
               for line in brief["highlights"]), brief["highlights"]

    # Digest (push): open partitions the owner operates may digest;
    # unknown-attribution never does.
    entries = await pending_escalations(session, owner.id, now=NOW)
    assert {e["title"] for e in entries} == {
        "Physics problem set 7", "Baby vaccine appointment"}

    # Seal the partition: the digest stops naming it even to the owner,
    # mirroring voice ask; the self item is unaffected.
    await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    await session.commit()
    entries = await pending_escalations(session, owner.id, now=NOW)
    assert [e["title"] for e in entries] == ["Physics problem set 7"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ancient_provisional_counted_not_named(
        session: AsyncSession) -> None:
    owner = await _owner(session, "prov-ancient")
    session.add(PlanningProfile(owner_user_id=owner.id, timezone=ZONE))
    await session.commit()
    # Ignorer pile: ancient provisional + one due today.
    await _seed_provisional(
        session, owner, title="Send Acme logo pack", due=date(2026, 12, 20))
    await _seed_provisional(
        session, owner, title="Physics problem set 7", due=date(2027, 1, 4))

    grant = ClientAccessGrant(
        owner_user_id=owner.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, max_chars=8000, now=NOW)
    # Exact count stays honest; only the actionable one is named.
    assert brief["provisional_obligation_count"] == 2
    assert [e["title"] for e in brief["unaccepted_due"]] == [
        "Physics problem set 7"]
    assert brief["overflow"]["unaccepted_due"] == 1
    assert not any("Acme" in line for line in brief["highlights"])

    result = await sweep_inbox_escalations(session, owner.id, now=NOW)
    await session.commit()
    assert [e["title"] for e in result["escalated"]] == [
        "Physics problem set 7"]


async def _event(session, owner_id, event_type, start, data, subject_id=None):
    raw = RawLog(
        owner_user_id=owner_id, device_id="synthetic",
        extension_id="synthetic", payload={}, payload_hash=uuid.uuid4().hex)
    session.add(raw)
    await session.flush()
    session.add(Event(
        owner_user_id=owner_id, source_log_id=raw.id, event_type=event_type,
        start_time=start, end_time=start + timedelta(hours=1), data=data,
        logical_date=start.date().isoformat(), subject_id=subject_id,
        subject_kind="other" if subject_id else "unknown"))
    await session.flush()


async def _acme_stream(session, owner, subject_id=None):
    base = datetime(2026, 1, 5, 9, 0)  # Monday
    for week in range(3):
        for dow in range(5):
            day = base + timedelta(days=week * 7 + dow)
            await _event(
                session, owner.id, "app_usage", day,
                {"source": "activitywatch", "app": "Figma",
                 "title": "Acme rebrand site guidelines",
                 "path": "/work/acme/rebrand.fig"},
                subject_id=subject_id)
            await _event(
                session, owner.id, "email", day.replace(hour=11),
                {"source": "email", "subject": "Acme rebrand",
                 "sender": "maya.rivera@acme.com"},
                subject_id=subject_id)
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inference_never_learns_partitioned_proxy_events(
        session: AsyncSession) -> None:
    # Control: the same stream unattributed (normal ingestion) infers.
    control = await _owner(session, "infer-control")
    await _acme_stream(session, control)
    await run_inference(session, owner_user_id=control.id)
    await session.commit()
    control_structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == control.id))).scalars())
    assert any("acme" in s.label.casefold() for s in control_structures)

    # Partitioned to a proxy subject: owner-self inference sees none
    # of it, so AB's reserved structure slot can never surface the
    # proxy's patterns as the owner's ratification question.
    owner = await _owner(session, "infer-walls")
    baby = await _baby(session, owner)
    await _acme_stream(session, owner, subject_id=baby.id)
    await run_inference(session, owner_user_id=owner.id)
    await session.commit()
    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner.id))).scalars())
    assert structures == []


async def _closure_claim(session, user, *, capture):
    quote = "Cancelled: Dentist appointment"
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9,
        data={
            "statement": quote, "quote": quote, "grounding_exact": True,
            "observed_at": NOW.isoformat(), "timezone": "UTC",
            "capture_id": str(capture.id), "observation_kind": "statement",
            "proposed_action": None,
        },
    )
    session.add(claim)
    await session.commit()
    return claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_matching_stays_in_partition(
        session: AsyncSession) -> None:
    owner = await _owner(session, "closure-walls")
    baby = await _baby(session, owner)
    self_commitment = Commitment(
        owner_user_id=owner.id, title="Dentist appointment",
        status="planned", data={})
    baby_commitment = Commitment(
        owner_user_id=owner.id, title="Dentist appointment",
        status="planned", subject_id=baby.id, data={})
    session.add_all([self_commitment, baby_commitment])
    await session.commit()
    self_id, baby_id = self_commitment.id, baby_commitment.id

    # Proxy capture cancels only the proxy partition's same-titled work.
    baby_capture = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=NOW,
        text_content="Cancelled: Dentist appointment",
        subject_id=baby.id, subject_kind="other", subject_label="Baby",
        attribution_source="explicit")
    session.add(baby_capture)
    await session.commit()
    claim = await _closure_claim(session, owner, capture=baby_capture)
    item = await review_source_obligation_claim(
        session, owner=owner.id, claim=claim, capture_id=baby_capture.id)
    await session.commit()
    assert item is not None
    assert item.payload["cancellation"]["commitment_id"] == str(baby_id)

    # Unknown-attribution capture belongs to nobody: matches nothing.
    unknown_capture = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=NOW,
        text_content="Cancelled: Dentist appointment",
        subject_kind="unknown", attribution_source="explicit")
    session.add(unknown_capture)
    await session.commit()
    claim = await _closure_claim(session, owner, capture=unknown_capture)
    assert await review_source_obligation_claim(
        session, owner=owner.id, claim=claim,
        capture_id=unknown_capture.id) is None

    # Seal the partition after the card surfaced: accepting the stale
    # card must not cancel sealed work. FD contract update: the card
    # is sealed-retired/dismissed at revoke and ED idempotent decide
    # makes the stale accept a no-op (was ValueError pre-int29);
    # safety is the sealed commitment staying planned below.
    await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    await session.commit()
    await decide_review_item(session, item, "accept")
    await session.commit()
    await session.refresh(item)
    assert item.status == "dismissed"
    refreshed = await session.get(Commitment, baby_id)
    assert refreshed.status == "planned"
    refreshed_self = await session.get(Commitment, self_id)
    assert refreshed_self.status == "planned"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_voice_ask_abstains_in_canonical_phrasing(
        session: AsyncSession) -> None:
    owner = await _owner(session, "voice-abstain")
    result = await voice_ask(
        session, owner_user_id=owner.id,
        question="What is my dentist's phone number?")
    assert result["abstained"] is True
    assert result["spoken_text"].startswith(
        "I don't have a record of that.")
