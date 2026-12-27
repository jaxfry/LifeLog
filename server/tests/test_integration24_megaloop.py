"""INTEGRATION-24 cross-walls: DG x DH x DI x DK x DL composition.

Disease-fix lanes merged sequentially; these pin the seams where one
lane's verdict could silently undo another's:

1. DH x DL: sensitive held item names hedged on the owner tier
   (signal + attribution card), count-only/no-category on
   broadcast/grant/model tiers.
2. DG x DK: clean S1 (reading 0.78, conclusion 0.647) gets own
   card + top rank with no cap-exemption machinery left; proposal
   surfacing uncapped while labeller spend stays bounded.
3. DI x DL: ratified default-on never overrides sensitive consent;
   cost caps bind before egress even when consent allows it.
4. DG x DH: quarantine is the only invisible-pending reason;
   uncapped ranked inbox incl. attribution + structure; silence
   ratifies nothing.
5. DG brief count+top never names quarantined/sensitive/structure
   titles (grant brief), while DH owner held naming works on the
   owner surface.
6. DK x DH: weak/conditional/ungrounded held readings are held
   (not counted, not named) on every audience tier.

Synthetic only; fake clients, no network.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services import amendments
from app.services.amendments import (
    ask_rank_key,
    charge_review_item_ask,
    set_sensitive_consent,
)
from app.services.anylife_surface import anylife_surface
from app.services.mcp_server import compile_context_brief
from app.services.model_lanes import set_ratification
from app.services.model_layer import FakeModelClient
from app.services.model_wiring import run_capture_extraction
from app.services.shared_device import (
    ensure_attribution_review_cards,
    held_due_signal,
)
from app.services.stakes_gate import stakes_hash

SENSITIVE = "Therapy appointment booking"
HELD = "Submit Physics lab report"


def _tomorrow() -> date:
    return datetime.now(UTC).date() + timedelta(days=1)


def _held(user, title, **data):
    due = _tomorrow()
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        confidence=0.55,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "date_status": "resolved",
              "attribution_pending": True, "quarantined": True, **data})


def _grant(user):
    return ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_i24",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])


def _card(user, kind, title, *, priority="normal", confidence=0.9,
          payload=None, source_id=None):
    return ReviewItem(
        user_id=getattr(user, 'id', user), kind=kind, source_type="test",
        source_id=source_id or uuid.uuid4(), title=title,
        priority=priority, confidence=confidence, consequential=True,
        payload=payload or {}, status="pending")


# ---------------------------------------------------------- 1. DH x DL

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dh_dl_sensitive_held_owner_names_others_count_only(
        session, mock_user, async_client):
    session.add(_held(mock_user, SENSITIVE))
    await session.commit()
    today = datetime.now(UTC).date()

    owner = await held_due_signal(
        session, mock_user.id, today=today, audience="owner")
    assert owner["count"] == 1
    item = owner["items"][0]
    assert item["title"] == SENSITIVE
    assert item["hedged_line"].startswith(f"might be yours: {SENSITIVE}")
    # Owner tier carries the DL annotation, labelled not banned.
    assert item["sensitive_category"] == "health"
    assert item["broadcast_safe"] is False
    assert item["owner_only"] is True

    for tier in ("broadcast", "grant", "model", "bogus", None):
        signal = await held_due_signal(
            session, mock_user.id, today=today,
            audience=tier or "broadcast")
        blob = json.dumps(signal)
        assert signal["count"] == 1, tier
        assert SENSITIVE not in blob and "Therapy" not in blob, tier
        assert "health" not in blob, tier  # no category leak tier-0
        assert "items" not in signal and "owner_message" not in signal

    # Attribution card (owner inbox) names the sensitive held item
    # hedged too, so the owner can recognise the pile.
    response = await async_client.post("/api/v1/captures/clip", json={
        "title": "Union meeting paperwork",
        "text": "Hi Robin Ashford,\n\nReminder: Union meeting "
                f"paperwork is due {_tomorrow().isoformat()}. "
                "This is for Robin Ashford, not for you."})
    assert response.status_code in (200, 201), response.text
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    assert "Union meeting paperwork" not in cards[0].title
    assert "addressed to Robin Ashford: Union meeting paperwork" \
        in cards[0].summary  # ER evidence wording, no hedge
    shown = cards[0].payload["owner_held_items"]
    assert shown and shown[0]["title"] == "Union meeting paperwork"
    assert shown[0]["sensitive_category"] == "politics_union"
    assert shown[0]["broadcast_safe"] is False


# ---------------------------------------------------------- 2. DG x DK

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dg_dk_clean_s1_own_card_top_rank_no_exemption(
        session, mock_user):
    # No cap-exemption machinery remains to be exempt from.
    assert not hasattr(amendments, "BUDGET_CAPS")
    assert not hasattr(amendments, "S1_MIN_CONFIDENCE")

    due = _tomorrow()
    commitment = Commitment(
        owner_user_id=mock_user.id,
        title="Renew nursing licence payment", status="suggested",
        confidence=0.647,  # conclusion: reading 0.78 x 0.83 authority
        due_at=datetime.combine(due, datetime.min.time()),
        data={"due_date": due.isoformat(),
              "interpretation_confidence": 0.78,
              "stakes": {"tier": "A", "push": True, "hash": stakes_hash(
                  "Renew nursing licence payment", due.isoformat())}})
    session.add(commitment)
    await session.flush()
    card = _card(
        mock_user.id, "commitment_acceptance",
        "Review discovered work: Renew nursing licence payment",
        confidence=0.647,
        payload={"commitment_id": str(commitment.id)},
        source_id=commitment.id)
    rival = _card(mock_user.id, "entity_merge", "Merge person?",
                  priority="high", confidence=0.99)
    session.add_all([card, rival])
    await session.commit()

    entry, reason = await charge_review_item_ask(session, card)
    await session.commit()
    assert entry is not None and reason is None
    assert card.payload["ask_ledger"]["s1_named"] is True
    assert entry.batch_id is None  # own card, not digest-batched
    assert card.payload["s1_metadata"]["eligible_named_s1"] is True
    # Top rank beats a high-priority, higher-confidence rival.
    assert ask_rank_key(card) < ask_rank_key(rival)
    # No exemption stamps minted anywhere on the card/ledger.
    blob = json.dumps(card.payload) + json.dumps(entry.snapshot or {})
    assert "exempt" not in blob


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dg_dk_proposals_uncapped_labeller_spend_bounded(
        session, mock_user):
    from app.services.inference import surface_proposals
    from app.services.structure_labelling import LabellingResult

    pattern = {
        "label_quality": 0.6, "session_count": 9,
        "dow_histogram": {"0": 2, "1": 2, "2": 2, "3": 2, "4": 1},
        "weekday_fraction": 1.0,
        "kind_distribution": {"project": 0.5, "routine": 0.3},
        "runner_up_kind": "routine",
        "provenance": {"user_side_days": 8, "inbound_only_days": 1,
                       "source_kinds": ["capture"], "one_sided": False},
    }
    structures = [InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label=f"Harbour Project {index}", state="proposed",
        existence_confidence=0.9, label_confidence=0.6,
        derivation_key=f"i24:{index}", detector="project",
        evidence_day_count=9, source_kinds=["capture", "activitywatch"],
        pattern=dict(pattern)) for index in range(15)]
    session.add_all(structures)
    await session.commit()

    calls = []

    async def fake_labeller(request):
        calls.append(request)
        return LabellingResult(
            kind="project", label="Harbour Project",
            label_confidence=0.85, rationale="synthetic")

    await surface_proposals(session, mock_user.id, labeller=fake_labeller)
    await session.commit()
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "inferred_structure",
        ReviewItem.status == "pending"))).scalars())
    # DG: visibility uncapped -- all 15 quality-gated proposals card.
    assert len(cards) == 15
    # DK: labeller spend bounded per run (old 4x3 examination ceiling).
    assert 0 < len(calls) <= 12


# ---------------------------------------------------------- 3. DI x DL

@pytest.mark.asyncio
@pytest.mark.integration
async def test_di_dl_default_on_never_overrides_sensitive_consent(
        session, mock_user, monkeypatch):
    for flag in ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
                 "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
                 "MODEL_ASK_PIPELINE_ENABLED"):
        monkeypatch.setattr(settings, flag, None)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    await set_ratification(session, mock_user.id, ratified=True)

    class RemoteFake(FakeModelClient):
        provider = "deepseek"
        remote = True

    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="Therapy appointment booking due Jan 13")
    session.add(capture)
    await session.commit()

    # Ratified + key + remote client, but no sensitive consent:
    # withheld, zero calls, zero egress rows.
    client = RemoteFake("{}")
    result = await run_capture_extraction(
        session, capture, client=client, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "withheld", result
    assert client.calls == []
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    assert [a for a in audits if a.action == "model_egress"] == []
    assert [a for a in audits if a.action == "model_withheld"]

    # Consent on restores egress, and the ledger row says what
    # screening happened and which category left (closed vocab).
    await set_sensitive_consent(session, mock_user.id, {"health": True})
    await session.commit()
    client2 = RemoteFake(json.dumps({"obligations": []}))
    result = await run_capture_extraction(
        session, capture, client=client2, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "complete", result
    assert len(client2.calls) == 1
    egress = [a for a in (await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == mock_user.id))).scalars()
        if a.action == "model_egress"]
    assert len(egress) == 1
    assert egress[0].detail["sensitive_screening"] == "consent_checked"
    assert egress[0].detail["sensitive_categories"] == ["health"]
    assert "Therapy" not in json.dumps(egress[0].detail)

    # Caps bind before egress even when consent allows it: spend
    # past the background cap, fresh capture, no call, no new row.
    session.add(AIUsage(
        owner_user_id=mock_user.id, operation="seed", purpose="extract",
        surface="background", provider="deepseek",
        model="deepseek-flash", cost=0.30, shadow_cost=0.30))
    capture2 = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="Therapy session notes due Jan 20")
    session.add(capture2)
    await session.commit()
    client3 = RemoteFake("{}")
    result = await run_capture_extraction(
        session, capture2, client=client3, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "budget_capped", result
    assert client3.calls == []
    egress = [a for a in (await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == mock_user.id))).scalars()
        if a.action == "model_egress"]
    assert len(egress) == 1  # unchanged: cap refused pre-egress


# ---------------------------------------------------------- 4. DG x DH

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dg_dh_quarantine_only_invisible_uncapped_ranked_inbox(
        session, mock_user, async_client):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    # Held pile -> attribution card (ranks first).
    response = await async_client.post("/api/v1/captures/clip", json={
        "title": HELD,
        "text": f"Hi Robin Ashford,\n\nReminder: {HELD} is due "
                f"{_tomorrow().isoformat()}. "
                "This is for Robin Ashford, not for you."})
    assert response.status_code in (200, 201), response.text
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    assert len(cards) == 1
    # Structure + merge asks well past every old cap.
    for index in range(6):
        session.add(_card(
            mock_user.id, "inferred_structure",
            f"Looks like Project {index} -- right?",
            confidence=0.9 - index * 0.05))
        session.add(_card(
            mock_user.id, "entity_merge", f"Merge person {index}?",
            confidence=0.95 - index * 0.05))
    # One quarantined card: the only invisible pending reason.
    held = _held(mock_user, "Secret held deadline")
    session.add(held)
    await session.flush()
    session.add(_card(
        mock_user.id, "commitment_acceptance",
        "Review discovered work: Secret held deadline",
        priority="high",
        payload={"commitment_id": str(held.id),
                 "attribution_pending": True, "quarantined": True},
        source_id=held.id))
    await session.commit()

    for _ in range(2):  # silence: listing twice decides nothing
        # EA contract: default listing is the sized front (<=10 +
        # exempt attribution first); the ranked remainder waits
        # visibly and pull-expands whole -- accounted, never denied.
        response = await async_client.get(
            "/api/v1/inbox", params={"limit": 100})
        assert response.status_code == 200, response.text
        rows = response.json()
        titles = [r["title"] for r in rows]
        assert titles[0].startswith("Held — addressed to"), titles
        assert "Secret held deadline" not in json.dumps(rows)
        assert len(rows) <= 11, titles
        assert int(response.headers["x-inbox-waiting"]) > 0
        response = await async_client.get(
            "/api/v1/inbox",
            params={"limit": 100, "include_waiting": "true"})
        assert response.status_code == 200, response.text
        rows = response.json()
        titles = [r["title"] for r in rows]
        assert titles[0].startswith("Held — addressed to"), titles
        assert "Secret held deadline" not in json.dumps(rows)
        for index in range(6):
            assert f"Looks like Project {index} -- right?" in titles
            assert f"Merge person {index}?" in titles
        assert int(response.headers["x-inbox-total"]) == len(rows)

    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    assert len(pending) >= 13  # nothing auto-decided
    held_rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert held_rows and all(
        (c.data or {}).get("attribution_pending") for c in held_rows)
    assert all(c.status == "suggested" for c in held_rows)


# ---------------------------------------------------------- 5. DG brief

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dg_brief_top_never_names_walled_titles_owner_surface_does(
        session, mock_user):
    session.add(_held(mock_user, SENSITIVE))
    held = _held(mock_user, "Held grant deadline")
    session.add(held)
    await session.flush()
    session.add_all([
        # Sensitive title, unannotated payload (legacy mint shape),
        # highest priority: must not become the brief's top.
        _card(mock_user.id, "commitment_acceptance",
              f"Review discovered work: {SENSITIVE}", priority="high",
              confidence=0.99),
        # Quarantined held title behind an unflagged card.
        _card(mock_user.id, "commitment_acceptance",
              "Review discovered work: Held grant deadline",
              priority="high", confidence=0.98,
              payload={"commitment_id": str(held.id)},
              source_id=held.id),
        _card(mock_user.id, "inferred_structure",
              "Looks like Secret Project -- right?", priority="high",
              confidence=0.97),
        _card(mock_user.id, "entity_merge", "Merge person?",
              confidence=0.5),
    ])
    grant = _grant(mock_user)
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(session, grant, max_chars=8000)
    review = brief.get("inbox_review") or {}
    assert review.get("count", 0) >= 4, review
    top = review.get("top") or {}
    assert top.get("title") == "Merge person?", review
    blob = json.dumps(brief)
    assert SENSITIVE not in blob and "Therapy" not in blob
    assert "Held grant deadline" not in blob
    assert "Secret Project" not in blob
    assert brief.get("held_due", {}).get("count") == 2
    compact = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000)
    cblob = json.dumps(compact)
    assert "Therapy" not in cblob and "Held grant deadline" not in cblob
    assert "Secret Project" not in cblob

    # Owner surface still names held items hedged (DH), sensitive
    # included and labelled (DL).
    surface = await anylife_surface(session, mock_user.id)
    items = surface["held_due"]["items"]
    by_title = {i["title"]: i for i in items}
    assert SENSITIVE in by_title and "Held grant deadline" in by_title
    assert by_title[SENSITIVE]["sensitive_category"] == "health"
    assert "might be yours" in surface["held_due"]["owner_message"]


# ---------------------------------------------------------- 6. DK x DH

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dk_dh_weak_conditional_ungrounded_held_every_tier(
        session, mock_user):
    session.add_all([
        _held(mock_user, "Weak reading deadline",
              interpretation_confidence=0.4),
        _held(mock_user, "Conditional deadline", modality="possible",
              interpretation_confidence=0.95),
        _held(mock_user, "Ungrounded deadline",
              interpretation_confidence=0.95,
              flags=["title_ungrounded"]),
        _held(mock_user, HELD, interpretation_confidence=0.78),
    ])
    grant = _grant(mock_user)
    session.add(grant)
    await session.commit()
    today = datetime.now(UTC).date()

    # Only the clean reading counts, on every tier.
    for tier in ("owner", "broadcast", "grant", "model"):
        signal = await held_due_signal(
            session, mock_user.id, today=today, audience=tier)
        assert signal["count"] == 1, (tier, signal)
        blob = json.dumps(signal)
        for walled in ("Weak reading", "Conditional deadline",
                       "Ungrounded deadline"):
            assert walled not in blob, (tier, walled)
        if tier == "owner":
            assert [i["title"] for i in signal["items"]] == [HELD]
        else:
            assert HELD not in blob, tier

    brief = await compile_context_brief(session, grant, max_chars=8000)
    blob = json.dumps(brief)
    for walled in ("Weak reading", "Conditional deadline",
                   "Ungrounded deadline", HELD):
        assert walled not in blob, walled
    assert brief.get("held_due", {}).get("count") == 1
