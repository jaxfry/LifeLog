"""Megaloop INTEGRATION 8: impl-af inference x impl-ah web x impl-ai
security x impl-aj push/closure, on top of integration-7.

Synthetic only. Pins the cross-lane decisions: AC's label gate credits
AF's anchor_phrase projects and institution anchors (and only when the
phrase really recurs in the units); descriptive-only routines stay
tentative between floor and gate while semantic routines are credited;
AH reminder feedback retires AJ's lead companion (explicit timing is a
single alert) and "never" clears both; AJ's quote-governs closure does
not fall back to an unrelated reader title when the quote names work
that matches nothing in the partition; migration 058 is the single
alembic head on 057.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.files import Commitment, Notification
from app.services.commitments import ensure_due_reminder
from app.services.inbox import review_source_obligation_claim
from app.services.inference import Candidate, label_quality
from app.services.inference_signals import UnitFeatures

NOW = datetime(2027, 1, 29, 15, 0)


def _unit(day: int, title: str, kind: str = "calendar") -> UnitFeatures:
    start = datetime(2027, 1, day, 10, 0)
    return UnitFeatures(
        target_type="event", target_id=uuid.uuid4(),
        start=start, end=start + timedelta(hours=1),
        source_kinds={kind}, titles=[title],
        tokens=Counter(title.casefold().split()),
        token_source_kinds={w: {kind} for w in title.casefold().split()},
    )


@pytest.mark.unit
def test_ac_label_gate_credits_af_phrase_and_institution_anchors():
    units = [
        _unit(4, "Community Garden plots", "calendar"),
        _unit(11, "Community Garden rota", "email"),
        _unit(18, "Community Garden harvest", "calendar"),
    ]
    phrase = Candidate(
        detector="project", kind="project", label="Community Garden",
        label_confidence=0.79, units=units, seed_features=set(),
        pattern_extra={"anchor_phrase": "community garden",
                       "label_quality": 0.79},
    )
    quality, reasons = label_quality(phrase)
    assert quality >= 0.55, (quality, reasons)
    assert "anchor_phrase_recurs_in_titles" in reasons

    # A phrase that does not recur in the units earns no credit: the
    # declared quality alone is not evidence.
    forged = Candidate(
        detector="project", kind="project", label="Community Garden",
        label_confidence=0.9,
        units=[_unit(4, "Dentist appointment")],
        seed_features=set(),
        pattern_extra={"anchor_phrase": "community garden",
                       "label_quality": 0.9},
    )
    quality, _ = label_quality(forged)
    assert quality < 0.55

    # Distinct phrases are distinct identities (no anchor_token=None
    # collision collapsing every phrase project into one row).
    other = Candidate(
        detector="project", kind="project", label="Robotics Club",
        label_confidence=0.7, units=units, seed_features=set(),
        pattern_extra={"anchor_phrase": "robotics club",
                       "label_quality": 0.7},
    )
    assert phrase.identity_key != other.identity_key
    assert phrase.derivation_key != other.derivation_key

    institution = Candidate(
        detector="org_role", kind="education", label="Northgate Secondary",
        label_confidence=0.8, units=units, seed_features=set(),
        pattern_extra={"anchor_domain": None,
                       "place_key": "place:northgate secondary",
                       "institution_anchor": True},
    )
    quality, reasons = label_quality(institution)
    assert quality >= 0.8 and "institution_anchor" in reasons

    # A mechanical geo anchor still earns no name credit.
    geo = Candidate(
        detector="org_role", kind="employment", label="Place 066A",
        label_confidence=0.5, units=units, seed_features=set(),
        pattern_extra={"anchor_domain": None, "place_key": "geo:1,2"},
    )
    assert label_quality(geo)[0] == 0.4

    descriptive = Candidate(
        detector="routine", kind="routine",
        label="Tue 15:39-20:00 · Place 066A · Spotify",
        label_confidence=0.4, units=units, seed_features=set(),
        pattern_extra={"descriptive_only": True, "label_quality": 0.2},
    )
    quality, _ = label_quality(descriptive)
    assert 0.35 <= quality < 0.55  # persists tentative, never proposed

    semantic = Candidate(
        detector="routine", kind="routine",
        label="Community Choir Rehearsal · Wed 19:00-21:00",
        label_confidence=0.72, units=units, seed_features=set(),
        pattern_extra={"semantic_phrase": "community choir rehearsal",
                       "label_quality": 0.8},
    )
    assert label_quality(semantic)[0] >= 0.55


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ah_feedback_retires_aj_lead_and_never_clears_both(
    async_client, session: AsyncSession, mock_user,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=6)
    row = Commitment(
        owner_user_id=mock_user.id, title="File quarterly tax instalment",
        status="planned",
        data={"due_date": due.isoformat(), "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard"},
    )
    session.add(row)
    await session.commit()
    await ensure_due_reminder(session, row)
    await session.commit()

    async def pending_kinds() -> list[str]:
        return [n.kind for n in (await session.execute(select(Notification)
                .where(Notification.commitment_id == row.id,
                       Notification.status == "pending")
                .order_by(Notification.scheduled_for))).scalars()]

    assert await pending_kinds() == ["commitment_lead", "commitment_due"]

    # Too late: explicit rung timing is the single alert the owner
    # asked for; the lead companion retires instead of double-buzzing.
    response = await async_client.post(
        f"/api/v1/commitments/{row.id}/reminder-feedback",
        json={"label": "too_late"})
    assert response.status_code == 200, response.text
    assert await pending_kinds() == ["commitment_due"]

    response = await async_client.post(
        f"/api/v1/commitments/{row.id}/reminder-feedback",
        json={"label": "never"})
    assert response.status_code == 200, response.text
    assert await pending_kinds() == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_aj_quote_governs_no_unrelated_title_fallback(
    session: AsyncSession, mock_user,
) -> None:
    other = Commitment(
        owner_user_id=mock_user.id,
        title="Submit invented quarterly report", status="planned",
        data={"due_date": "2027-02-02", "deadline_timezone": "UTC",
              "user_confirmed": True})
    session.add(other)
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW,
        text_content="cancelled and no longer required: "
                     "Attend vendor webinar.")
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        reconciliation_status="accepted", conclusion_confidence=0.9,
        data={
            "statement": capture.text_content,
            "quote": capture.text_content, "grounding_exact": True,
            "observed_at": NOW.isoformat(), "timezone": "UTC",
            "capture_id": str(capture.id),
            "observation_kind": "commitment",
            "proposed_action": {
                "title": "Submit invented quarterly report",
                "intent": "completed", "operation": "cancelled"},
        },
    )
    session.add(claim)
    await session.commit()
    # The quote names an untracked webinar; the reader title matches
    # tracked work. No closure card may cancel the report.
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    assert item is None


@pytest.mark.unit
def test_migration_058_is_single_head_on_057():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    server = Path(__file__).resolve().parents[1]
    config = Config(str(server / "alembic.ini"))
    config.set_main_option("script_location", str(server / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["061"]  # CX recovery codes on 060
    assert script.get_revision("059").down_revision == "058"
    assert script.get_revision("060").down_revision == "059"
    assert script.get_revision("061").down_revision == "060"
    revision = script.get_revision("058")
    assert revision.down_revision == "057"
