"""Integration-15 cross-wall tests (BY/BZ/CA/CB/CC/CE/CH/CI/CJ/CK/CL).

Each test pins a semantic interaction between two lanes that merged
cleanly (or nearly) but could silently weaken each other:

- BY x CA: interpretation confidence earns hedged naming, never
  displacement rights (stamp/conclusion confidence governs cancelling
  another push); night-clamped digest carry-over + a dismissed
  proactive creation union-count against the one budget.
- CB x CI: a confirmed owner alias makes the attribution card ask
  the right direction; Right keeps the alias.
- CC x CE: sensitive-title phrasing skips are visible in the egress
  ledger as excluded-before-egress, count keys whitelisted.
- CE x CH: revoke-all drops the APNs token/opt-in.
- BY x CC: closure-announced work ships neither a model brief line
  nor the raw phrasing cache.
- BZ x CC: model-wiring brief entries carry stakes_tier (the key
  entry_tier reads) plus explicit-intent flags.
- CJ x CB: a welcome-draft capture (owner sign-in ingest) is not
  held by the cue-less unestablished-source sweep.
- CH x CA/CE: APNs sweep never pushes a cancelled (displaced or
  sealed-retired) notification; a due pending one pushes once.

Synthetic only; transport stubbed; nothing touches Apple/network.
"""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlmodel import select

from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.attention import set_attention_settings
from app.services.audit import record_audit
from app.services.brief_quality import entry_tier, named_in_brief
from app.services.egress_ledger import egress_summary
from app.services.escalation import (
    NOTIFICATION_KIND,
    pending_escalations,
    sweep_inbox_escalations,
)
from app.services.mcp_server import compile_context_brief
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)
from app.services.shared_device import (
    load_owner_labels,
    remember_owner_label,
    sweep_shared_sources,
)
from app.services.stakes_gate import plan_owner_pushes, stakes_hash

ZONE = "America/Vancouver"


async def _profile(session, user, *, zone=ZONE):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=zone, quiet_hours={}))
    await session.commit()


async def _by_item(session, user, *, title, due, interpretation=0.78,
                   stakes_tier=None):
    """c7 shape: conclusion = interpretation x 0.83 authority."""
    conclusion = round(interpretation * 0.83, 4)
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"Reminder: {title} is due {due.isoformat()}")
    session.add(capture)
    await session.flush()
    quote = capture.text_content
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        interpretation_confidence=interpretation,
        evidence_authority=0.83, authority_class="reported_third_party",
        conclusion_confidence=conclusion,
        modality="asserted", polarity="positive",
        data={"quote": quote, "grounding_exact": True,
              "observed_at": "2027-01-01T18:00:00", "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": due.isoformat(),
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    payload = {"claim_id": str(claim.id), "due_date": due.isoformat()}
    if stakes_tier:
        payload["stakes"] = {
            "tier": stakes_tier, "push": True,
            "hash": stakes_hash(title, due.isoformat())}
    item = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id, title=f"Track this obligation? {title}",
        summary=quote, payload=payload,
        consequential=True, confidence=conclusion)
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_by_interpretation_names_but_never_displaces(session, mock_user):
    # BY: interpretation 0.78 earns hedged digest naming. CA: only a
    # proven S1 (stamp/conclusion confidence >= 0.70) may cancel
    # another push. Conclusion here is 0.6474, so the tier-A digest
    # never displaces. FX (int36): a daily-full named digest with
    # no displacement coalesces onto the allocated push instead of
    # deferring counted -- one interruption, both named, host and
    # card untouched. GJ pin update at 8100a1f full suite.
    await _profile(session, mock_user, zone="UTC")
    now = datetime(2027, 1, 4, 15, 0)
    item = await _by_item(
        session, mock_user, title="Pay daycare invoice 4",
        due=date(2027, 1, 5), stakes_tier="A")
    entries = await pending_escalations(session, mock_user.id, now=now)
    assert [e["title"] for e in entries] == ["Pay daycare invoice 4"]
    assert entries[0]["confidence"] == pytest.approx(0.78)
    low = Notification(
        owner_user_id=mock_user.id, kind="commitment_due",
        title="Low main", status="pending",
        scheduled_for=datetime(2027, 1, 4, 9, 0),
        payload={"push_metadata": {"tier": "C", "push_kind": "main"}})
    session.add(low)
    await session.commit()

    plan = await plan_owner_pushes(
        session, mock_user.id, now=now, daily_cap=1, weekly_cap=5)
    assert plan.displaced == []
    assert not any(d["id"].startswith("digest:") for d in plan.deferred)
    # FX coalesce plan: digest rides the allocated push (the
    # scheduler sweep materializes the title line; planning alone
    # mutates no notification).
    assert any(p.get("coalesced") and p["id"].startswith("digest:")
               for p in plan.plans), plan.plans
    await session.refresh(low)
    assert low.status == "pending"  # never cancelled on interpretation
    assert low.title == "Low main"
    await session.refresh(item)
    assert item.status == "pending"  # naming ratifies nothing


@pytest.mark.asyncio
@pytest.mark.integration
async def test_carryover_digest_and_dismissed_proactive_union_count(
        session, mock_user):
    # Cap 2. A BY night-clamped digest firing this morning (allocated
    # today, audit row yesterday) plus a proactive push created and
    # dismissed this morning (audit today, no longer allocated) are
    # two distinct spends: union = 2, cap full. CA's max(audit,
    # allocated) alone would have read 1 and minted a third push.
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="interrupt_for_consequences",
        proactive_daily_cap=2)
    await _by_item(
        session, mock_user, title="Return library book bundle 3",
        due=date(2027, 1, 6), interpretation=0.85)
    carryover = Notification(
        owner_user_id=mock_user.id, kind=NOTIFICATION_KIND,
        title="Possible deadline (not confirmed): earlier item",
        status="pending",
        idempotency_key=f"inbox-escalation:{mock_user.id}:2027-01-04",
        scheduled_for=datetime(2027, 1, 5, 16, 0),  # Jan 5 08:00 local
        payload={"items": []})
    dismissed = Notification(
        owner_user_id=mock_user.id, kind="attention_consequence",
        title="Dismissed proactive", status="dismissed",
        scheduled_for=datetime(2027, 1, 5, 15, 30), payload={})
    session.add_all([carryover, dismissed])
    await session.flush()
    session.add(AgentAuditEvent(
        owner_user_id=mock_user.id, actor_type="proactive",
        action="proactive_created", target_type="notification",
        target_id=str(dismissed.id),
        created_at=datetime(2027, 1, 5, 15, 30)))
    await session.commit()

    morning = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 5, 17, 0))
    await session.commit()
    assert morning["notification_id"] is None
    assert morning["suppressed_reason"] == "proactive_cap"
    digests = list((await session.execute(select(Notification).where(
        Notification.kind == NOTIFICATION_KIND))).scalars())
    assert [d.id for d in digests] == [carryover.id]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_owner_alias_card_asks_right_direction(session):
    user = User(username="jaxfry", hashed_password="x")
    session.add(user)
    await session.commit()
    await remember_owner_label(session, user.id, "Jaxon")
    capture = Capture(
        user_id=user.id, kind="note",
        text_content="Hi Jaxon, renew the parking permit",
        captured_at=datetime(2027, 1, 4, 15, 0),
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55,
        context_hints={"attribution_proposal": {
            "actor_kind": "unknown", "guessed_label": "Jaxon",
            "reason": "textual_cue", "confidence": 0.55,
            "quarantined": True,
            "evidence": ["addressed to a named person"]}})
    session.add(capture)
    await session.commit()

    card = next(p for p in (await list_ratification_proposals(
        session, user))["proposals"] if p["kind"] == "attribution")
    # Confirmed alias = the owner: never "looks like Jaxon's, not yours".
    assert "not from you" not in card["sentence"]
    decided = await decide_ratification(
        session, user, kind="attribution",
        proposal_id=card["proposal_id"], decision="right")
    assert decided["state"] == "owner"
    await session.refresh(capture)
    assert capture.actor_kind == "owner"
    assert capture.subject_kind == "self"
    assert "Jaxon" in await load_owner_labels(session, user)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_egress_ledger_counts_cc_sensitive_skips(session, mock_user):
    await record_audit(
        session, owner_user_id=mock_user.id, actor_type="system",
        action="model_egress", target_type="brief_phrasing",
        detail={"purpose": "brief_phrasing", "provider": "fake",
                "model": "fake-1", "remote": True, "admitted": 2,
                "skipped_sensitive": 3,
                "secret_payload_text": "MUST-NOT-SURFACE"})
    await session.commit()
    body = await egress_summary(session, mock_user.id)
    assert body["excluded_before_egress"] == {"sensitive_title": 3}
    recent = body["recent"][0]["detail"]
    assert recent["skipped_sensitive"] == 3
    assert recent["admitted"] == 2
    assert "MUST-NOT-SURFACE" not in json.dumps(body)
    assert "APNs" in body["coverage"]["not_covered"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_revoke_all_clears_apns_token_and_opt_in(
        async_client, mock_user, session):
    device = Device(
        id=f"i15-device-{uuid.uuid4().hex[:8]}", user_id=mock_user.id,
        name="phone", device_type="phone", api_key_hash="hash",
        is_active=True, is_primary_alert_device=True, alerts_opt_in=True,
        push_token="ab" * 32, push_environment="production")
    session.add(device)
    await session.commit()
    resp = await async_client.post("/api/v1/revoke-all")
    assert resp.status_code == 200, resp.text
    await session.refresh(device)
    assert device.is_active is False
    assert device.is_primary_alert_device is False
    assert device.alerts_opt_in is False
    assert device.push_token is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_announced_ships_no_model_line_or_raw_cache(
        session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)
    due = (now.date() + timedelta(days=1)).isoformat()
    row = Commitment(
        owner_user_id=mock_user.id, title="Renew nursing licence payment 1",
        status="planned",
        data={"due_date": due, "deadline_timezone": ZONE,
              "date_status": "resolved",
              "capture_ids": [str(uuid.uuid4())],
              "brief_line": {
                  "text": "Licence renewal is due tomorrow, sorted.",
                  "source": "model", "for_date": now.date().isoformat(),
                  "title_hash": "x", "due_date": due}})
    session.add(row)
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Done? Stop tracking: Renew nursing licence payment 1",
        summary="Completed today.",
        payload={"cancellation": {"commitment_id": str(row.id)}},
        consequential=True, confidence=0.75))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=2000)
    blob = json.dumps(brief)
    assert "Licence renewal is due tomorrow" not in blob
    assert "_brief_cache" not in blob
    titles = [e.get("title") for e in brief.get("open_commitments") or []]
    assert "Renew nursing licence payment 1" not in titles


@pytest.mark.asyncio
@pytest.mark.integration
async def test_model_wiring_entries_carry_stakes_tier_key(session, mock_user):
    from app.services.model_wiring import _admitted_brief_entries

    due = date(2027, 1, 5)  # stale (>3d) overdue, not ancient
    row = Commitment(
        owner_user_id=mock_user.id, title="Submit payroll summary",
        status="planned",
        due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat(),
              "explicit_reminder_requested": True,
              "stakes": {"tier": "A", "push": True,
                         "hash": stakes_hash(
                             "Submit payroll summary", due.isoformat())}})
    session.add(row)
    await session.commit()
    entries = await _admitted_brief_entries(session, mock_user.id, today=date(2027, 1, 10))
    entry = next(e for e in entries if e["id"] == str(row.id))
    assert entry_tier(entry) == "A"  # BZ key, not the dead "tier"
    assert entry["explicit_reminder_requested"] is True
    assert named_in_brief(entry, date(2027, 1, 10)) is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_welcome_draft_capture_not_held_by_sweep(session, mock_user):
    capture = Capture(
        user_id=mock_user.id, kind="note",
        text_content="Dentist appointment next Tuesday",
        captured_at=datetime(2027, 1, 4, 15, 0),
        context_hints={"welcome_draft": True, "input": "typed",
                       "helper_assisted": False})
    session.add(capture)
    await session.commit()
    await sweep_shared_sources(
        session, mock_user.id, owner_labels=[mock_user.username])
    await session.refresh(capture)
    assert not (capture.context_hints or {}).get("attribution_proposal")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_apns_sweep_never_pushes_cancelled(session, mock_user):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from app.services.apns import APNsConfig, APNsSender, sweep_due_pushes

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    sent = []

    async def transport(url, headers, payload):
        sent.append(payload)
        return 200, {}

    sender = APNsSender(
        APNsConfig(enabled=True, key_id="KEY1234567",
                   team_id="TEAM123456", key_pem=pem),
        transport=transport)
    session.add(Device(
        id=f"i15-phone-{uuid.uuid4().hex[:8]}", user_id=mock_user.id,
        name="phone", device_type="phone", api_key_hash="hash",
        is_active=True, is_primary_alert_device=True,
        push_token="cd" * 32, push_environment="production"))
    now = datetime.now(UTC).replace(tzinfo=None)
    cancelled = Notification(
        owner_user_id=mock_user.id, kind="commitment_due",
        title="Displaced or sealed CANARY", status="cancelled",
        scheduled_for=now - timedelta(hours=1), payload={})
    due = Notification(
        owner_user_id=mock_user.id, kind="commitment_due",
        title="Return camera", status="pending",
        scheduled_for=now - timedelta(hours=1), payload={})
    session.add_all([cancelled, due])
    await session.commit()

    attempted = await sweep_due_pushes(session, sender=sender, now=now)
    await session.commit()
    assert attempted == 1
    assert len(sent) == 1
    assert "CANARY" not in json.dumps(sent)
    # Once per kind: a second sweep does not re-buzz.
    assert await sweep_due_pushes(session, sender=sender, now=now) == 0
