"""INTEGRATION-30 cross-walls: EK x EL x EO, EM x EO, EN x EG.

EK title-evidence/numeral completion, EL identity/merge gates and
EO subject-card ownership must agree on one subject; EM's
attribution wall must hold against EO corroboration/bulk repeat
assertions; EN egress_kind must round-trip EG export/import
without inventing kind on withheld rows. Synthetic only.
"""

import json
import uuid
from datetime import date, datetime

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.egress_ledger import (
    EGRESS_LEDGER_ACTIONS,
    egress_summary,
    record_model_egress,
    record_model_withheld,
)
from app.services.inbox import (
    bulk_accept_confident,
    decide_review_item,
    obligation_previews,
    review_source_obligation_claim,
)
from app.services.merge_adjudication import commitment_candidate_pairs
from app.services.obligation_extraction import (
    ExtractionProposal,
    gate_proposals,
    surface_uncertain_cards,
)
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

NOW = datetime(2027, 1, 4, 12, 0)
ZONE = "America/Vancouver"


async def _claim(session, user, *, title, due=None, capture=True):
    quote = (f"Reminder: {title} is due {due.isoformat()}" if due
             else f"Reminder: {title}")
    cap = None
    if capture:
        cap = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=quote, timezone="UTC")
        session.add(cap)
        await session.flush()
    action = {"title": title, "intent": "obligation", "operation": "track"}
    if due:
        action.update(due_expression=due.isoformat(), deadline_quote=quote)
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9, interpretation_confidence=0.9,
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": "UTC",
              **({"capture_id": str(cap.id)} if cap else {}),
              "observation_kind": "commitment",
              "proposed_action": action})
    session.add(claim)
    await session.commit()
    return claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ek_el_eo_one_subject_one_ask(session, mock_user):
    """EK completes the stripped title from its quote; EL identity
    sees the same subject; EO accounts the repeat on the owning
    card. Invoice 2 stays a distinct subject everywhere (EL merge
    gate + EO owner), and an EK uncertain card minted first does
    not leave a second pending ask beside the resolved source
    card for the same subject."""
    # EK: numeral-stripped title completed from evidence, not invented.
    source = ("Reminder: Pay daycare invoice 1 is due 2027-01-08 "
              "(Friday). Please plan accordingly.\n")
    gated = gate_proposals(
        [ExtractionProposal(
            title="Pay daycare invoice", status="active",
            date_phrase="[phone] (Friday)",
            date_candidates=["2027-01-08"], uncertain=False,
            quote="Reminder: Pay daycare invoice 1 is due [phone] "
                  "(Friday). Please plan accordingly.",
            responsible_party="self", confidence="likely")],
        source_text=source, observed_at=NOW, timezone_name=ZONE)[0]
    assert gated.disposition == "commit"
    assert gated.proposal.title == "Pay daycare invoice 1"

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"note_action_policy": "review"}))
    await session.commit()
    due = date(2027, 1, 8)
    owner = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Pay daycare invoice 1", due=due))
    await session.commit()
    assert owner is not None and owner.status == "pending"

    # EO x EL: stripped-title repeat at the same due is the same
    # subject -- accounted on the owner, no twin, no corroboration
    # track under review policy.
    repeat = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Pay daycare invoice", due=due,
                           capture=False))
    await session.commit()
    assert repeat is not None and repeat.id == owner.id
    assert repeat.status == "pending"
    assert len((repeat.payload or {}).get(
        "duplicate_assertions") or []) == 1

    # Numbered sibling is a distinct subject: own card, and EL
    # never offers invoice 1 x invoice 2 as a merge pair.
    sibling = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Pay daycare invoice 2",
                           due=date(2027, 1, 15)))
    await session.commit()
    assert sibling is not None and sibling.id != owner.id
    session.add_all([
        Commitment(owner_user_id=mock_user.id,
                   title="Pay daycare invoice 1", status="planned",
                   data={"due_date": "2027-01-08"}),
        Commitment(owner_user_id=mock_user.id,
                   title="Pay daycare invoice 2", status="planned",
                   data={"due_date": "2027-01-15"}),
    ])
    await session.commit()
    pairs = await commitment_candidate_pairs(session, mock_user.id)
    assert not any("daycare" in pair.left["title"] + pair.right["title"]
                   for _, pair, _ in pairs)

    # EK uncertain-first: a routine/invented-title card is already
    # pending when a resolved source claim for the same subject
    # arrives. One subject, one pending ask: the uncertain card
    # is retired as superseded, not left beside the source card.
    uncertain = gate_proposals(
        [ExtractionProposal(
            title="Submit Physics lab report 1", status="uncertain",
            date_phrase="[phone] (Saturday)",
            date_candidates=["2027-01-09"], uncertain=True,
            flag_reason="date phrase is redacted/illegible ([phone])",
            quote="Reminder: Submit invented quarterly report is due "
                  "[phone] (Saturday). Please plan accordingly.",
            responsible_party="self", confidence="likely")],
        source_text=("Reminder: Submit invented quarterly report is "
                     "due 2027-01-09 (Saturday). Please plan "
                     "accordingly.\n"),
        observed_at=NOW, timezone_name=ZONE)
    assert uncertain[0].disposition == "card_uncertain"
    cards = await surface_uncertain_cards(
        session, mock_user.id, uncertain)
    await session.commit()
    assert len(cards) == 1
    resolved = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Submit Physics lab report 1",
                           due=date(2027, 1, 9)))
    await session.commit()
    assert resolved is not None and resolved.status == "pending"
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    lab = [c for c in pending if "Physics lab report" in (c.title or "")]
    assert [c.id for c in lab] == [resolved.id]
    stale = await session.get(ReviewItem, cards[0].id)
    assert stale.status == "dismissed"
    assert (stale.payload or {}).get("superseded_by_review_item") == \
        str(resolved.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_em_wall_holds_against_eo_corroboration_and_bulk(
        session, mock_user):
    """EO repeat assertion corroborates the owning card -- but
    while attribution is pending, corroboration and bulk must
    not commit the other person's obligation. One card, held,
    accounted; release only via attribution_mine."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW, timezone=ZONE,
        intent="Renew Robin Ashford dental hygienist licence",
        text_content="Hi Robin Ashford,\n\nReminder: Renew Robin "
                     "Ashford dental hygienist licence is due "
                     "2027-01-15.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(
        session, capture, mock_user.username)
    await session.commit()
    pile = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(pile) == 1

    due = date(2027, 1, 20)
    title = "Pay Robin Ashford car insurance premium"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert first is not None and first.status == "pending"
    # EO corroboration shape: second independent assertion.
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert second is not None and second.id == first.id
    assert second.status == "pending"  # EM wall: no corroboration track
    assert len((second.payload or {}).get(
        "duplicate_assertions") or []) == 1
    preview = (await obligation_previews(session, [second]))[second.id]
    assert "attribution_quarantined" in preview["blockers"]
    result = await bulk_accept_confident(
        session, user_id=mock_user.id, item_ids=[second.id])
    assert result["accepted"] == []
    assert "attribution_quarantined" in result["skipped"][0]["reasons"]
    rows = list((await session.execute(select(Commitment))).scalars())
    assert [r.title for r in rows] == [held.title]

    # Explicit attribution is the only release door; then the
    # same card may accept.
    await decide_review_item(session, pile[0], "attribution_mine",
                             {"claim_confirmation": "Robin Ashford"})  # FJ
    await session.commit()
    card = await session.get(ReviewItem, second.id)
    await decide_review_item(session, card, "accept")
    await session.commit()
    assert card.status == "accepted"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_en_egress_kind_round_trips_eg_export(session, mock_user):
    """EN kind split survives EG exit/restore exact: standin /
    local / remote / unknown model_egress rows keep their kind,
    and a withheld row gains no egress_kind it never had (kind
    describes egress that happened, not a blocked attempt)."""
    owner = mock_user
    await record_model_egress(
        session, owner.id, purpose="incremental_interpretation",
        provider="test", model="standin-reader", remote=False,
        payload=b"synthetic")
    await record_model_egress(
        session, owner.id, purpose="legacy_embedding",
        provider="local", model="local-embed", remote=False,
        payload=b"synthetic")
    await record_model_egress(
        session, owner.id, purpose="nightly_inference",
        provider="fireworks", model="pinned", remote=True,
        payload=b"synthetic")
    from app.services.audit import record_audit
    await record_audit(
        session, owner_user_id=owner.id, actor_type="system",
        action="model_egress", target_type="ask_pipeline",
        detail={"purpose": "ask_pipeline", "candidates": 2})
    await record_model_withheld(
        session, owner.id, purpose="transcription",
        provider="remote-provider", model="remote-model", remote=True,
        sensitive_categories=["health"], fallback="local_or_none",
        media_kind="audio", screening="unscreenable_media_blocked",
        reason="audio cannot be screened; nothing was sent")
    await session.commit()

    async def rows(owner_id):
        found = list((await session.execute(
            select(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_id,
                AgentAuditEvent.action.in_(
                    list(EGRESS_LEDGER_ACTIONS))))).scalars())
        return sorted(
            (r.action, json.dumps(r.detail, sort_keys=True))
            for r in found)

    before = await rows(owner.id)
    assert len(before) == 5
    archive = await build_account_export_zip(session, owner)
    target = User(username=f"i30-{uuid.uuid4().hex[:8]}",
                  hashed_password="x")
    session.add(target)
    await session.flush()
    summary = await import_account_export(session, target, archive)
    await session.commit()
    assert summary["egress_ledger_entries"] == 5
    assert await rows(target.id) == before
    restored = await egress_summary(session, target.id)
    assert restored["by_kind"] == {
        "standin": 1, "local": 1, "remote": 1, "unknown": 1}
    assert restored["withheld_media_calls"] == 1
    assert restored["media_remote_calls"] == 0
