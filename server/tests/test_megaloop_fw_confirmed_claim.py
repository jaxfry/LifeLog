"""Megaloop FW: confirmed-claim lifecycle (panel c35 §2.6).

FJ proved friction refuses bare tappers; no actor ever completed
the type-the-name step-up, so release scope, alias/context-trust
learning, joint ownership and undo/retraction were UNMEASURED in
every arm. These tests are the completing actors at product
level: (a) correct owner claim, (b) mistaken household claim,
(c) rubber-stamper who types whatever the card prompts,
(d) claim then undo -- including items absorbed *after* the
claim by the learned alias / trusted context, which undo must
also re-quarantine. Post-claim leak is counted honestly: a
completed mistaken claim releases the pile (that is the leak),
and undo must restore held 2/2-style state, not redefine it.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    batch_correct,
    capture_quarantined,
    claim_confirmation_kind,
    ensure_attribution_review_cards,
    load_attribution_decisions,
    load_owner_alias_records,
    quarantine_proposal,
    shared_context_claim_kind,
    textual_cues,
    track_owner_obligation,
    undo_attribution_decision,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)
MAIL_PROV = {"account_id": "household-mailbox",
             "shared_account": True, "source_kind": "email"}


def _due(days=9):
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _held_capture(session, user, *, greeting, title,
                        app="Mail", provenance=None, extra=""):
    hints = {"source": "clip", "source_app": app}
    if provenance:
        hints["source_provenance"] = provenance
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
        text_content=(f"Hi {greeting},\n\nReminder: {title} "
                      f"is due 2027-01-15. {extra}"),
        context_hints=hints)
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=greeting,
        evidence=["addressed to a named person"],
        reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture,
                                        user.username)
    await session.commit()
    return capture, held


async def _clip(client, title, text, *, app="Mail",
                provenance=None):
    body = {"title": title, "text": text, "source_app": app}
    if provenance is not None:
        body["provenance"] = provenance
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["capture"]["id"])


def test_ack_negation_and_alias_match_scope():
    # A negated ack is a refusal, not a step-up completion.
    for text in ("do not release Robin Ashford",
                 "Robin Ashford is not treated as me",
                 "never learn Robin Ashford as my alias"):
        assert claim_confirmation_kind("Robin Ashford", text) is None
    assert claim_confirmation_kind(
        "Robin Ashford",
        "I understand Robin Ashford will be treated as me") \
        == "consequence_ack"
    for text in ("These are not mine, release them",
                 "not mine and deadlines tracked as mine"):
        assert shared_context_claim_kind(text) is None
    # Alias scope: exact full name or first name alone is the
    # owner; surname alone, same-surname and same-first-name
    # strangers are other people, never silently absorbed.
    labels = ["regular", "Robin Ashford"]
    for greeting in ("Robin Ashford", "Robin"):
        cues = textual_cues(f"Hi {greeting},\n\nReminder: x.",
                            owner_labels=labels, external=True)
        assert cues["owner_named"] and not cues["other"], greeting
    for greeting in ("Ashford", "Maya Ashford", "Robin Chen"):
        cues = textual_cues(f"Hi {greeting},\n\nReminder: x.",
                            owner_labels=labels, external=True)
        assert [n for n, _ in cues["other"]] == [greeting], greeting


@pytest.mark.asyncio
@pytest.mark.integration
async def test_correct_owner_claim_release_scope_and_future(
        async_client, session, mock_user):
    """(a) Owner's real name is not the username: typed claim
    releases the pile + same-context expansion only; a
    different-context same-name item and a joint item stay held
    for their own decision; future exact/first-name mail is
    absorbed under the decision, similar strangers quarantine."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, main_held = await _held_capture(
        session, mock_user, greeting="Maya Chen",
        title="Renew Maya Chen passport")
    same_ctx, _ = await _held_capture(
        session, mock_user, greeting="Maya Chen",
        title="Pay Maya Chen tuition deposit")
    other_ctx, other_held = await _held_capture(
        session, mock_user, greeting="Maya Chen", app="Calendar",
        title="Book Maya Chen dentist appointment")
    joint, joint_held = await _held_capture(
        session, mock_user, greeting="Maya Chen",
        title="Submit Maya Chen and regular joint tax form",
        extra="This is for Maya Chen and regular jointly.")
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    # Card snapshot is the whole pile; claim only the Mail items
    # the owner was shown in this decision scope by claiming via
    # batch door on the main capture (expansion is measured).
    result = await batch_correct(
        session, mock_user.id, [main.id], actor_kind="owner",
        claim_confirmation="Maya Chen")
    assert result["confirmation_kinds"] == {"Maya Chen": "typed_name"}
    assert result["expanded_capture_ids"] == [str(same_ctx.id)]
    assert result["expansion_withheld"] >= 2  # other-ctx + joint
    for row in (main, same_ctx):
        await session.refresh(row)
        assert not capture_quarantined(row)
    for row in (other_ctx, joint):
        await session.refresh(row)
        assert capture_quarantined(row), row.intent
    await session.refresh(main_held)
    assert main_held.status == "planned"
    for row in (other_held, joint_held):
        await session.refresh(row)
        assert row.status == "suggested"
        assert (row.data or {}).get("quarantined") is True
    records = await load_owner_alias_records(session, mock_user.id)
    assert [(r["label"], r["scope"], r["decision_id"])
            for r in records] == [
                ("Maya Chen", "attribution_claim",
                 result["decision_id"])]
    # Future mail: exact + first-name absorbed and stamped with
    # the decision that absorbed it; similar strangers held.
    exact = await _clip(
        async_client, "Pay Maya Chen library fine",
        f"Hi Maya Chen,\n\nReminder: Pay Maya Chen library fine "
        f"is due {_due()}.")
    first = await _clip(
        async_client, "Submit Maya expense report",
        f"Hi Maya,\n\nReminder: Submit Maya expense report "
        f"is due {_due()}.")
    for cid in (exact, first):
        row = await session.get(Capture, cid)
        await session.refresh(row)
        assert not capture_quarantined(row), row.intent
        stamp = (row.context_hints or {}).get(
            "attribution_absorbed_by") or {}
        assert stamp.get("decision_id") == result["decision_id"], \
            row.intent
    for greeting in ("Maya Patel", "Chen", "Robin Chen"):
        cid = await _clip(
            async_client, f"Pay {greeting} parking ticket",
            f"Hi {greeting},\n\nReminder: Pay {greeting} parking "
            f"ticket is due {_due()}.")
        row = await session.get(Capture, cid)
        await session.refresh(row)
        assert capture_quarantined(row), greeting


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mistaken_and_rubberstamp_claim_then_undo_restores(
        async_client, session, mock_user):
    """(b)+(c)+(d) A household member's pile claimed by typing
    the name (mistake or rubber-stamp-through: product cannot
    tell, leak is real while claimed), future Robin mail
    absorbed by the alias, one obligation completed and a push
    sent while claimed -- then undo re-quarantines pile +
    expansion + post-claim absorption, re-holds obligations,
    removes the alias, re-asks, and honestly reports the
    irreversible completed/sent counts instead of hiding them."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, main_held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    expansion, expansion_held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Pay Robin Ashford car insurance premium")
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    card = cards[0]
    # Rubber-stamper completes the step-up by copying the prompt.
    prompt_name = card.payload["claim_friction"]["named_person"]
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": prompt_name})
    await session.commit()
    await session.refresh(card)
    result = card.payload["batch_result"]
    assert result["obligations_promoted"] == 2
    for row in (main_held, expansion_held):
        await session.refresh(row)
        assert row.status == "planned"  # the leak, counted
    # Post-claim absorption through the learned alias.
    absorbed = await _clip(
        async_client, "Book Robin Ashford Sunrise Yoga retreat",
        f"Hi Robin Ashford,\n\nReminder: Book Robin Ashford "
        f"Sunrise Yoga retreat is due {_due()}.")
    absorbed_row = await session.get(Capture, absorbed)
    await session.refresh(absorbed_row)
    assert not capture_quarantined(absorbed_row)
    absorbed_held = await track_owner_obligation(
        session, absorbed_row, mock_user.username)
    await session.commit()
    assert absorbed_held.status == "planned"
    # While claimed: one obligation completed, one push sent,
    # one push still pending.
    await session.refresh(main_held)
    main_held.status = "completed"
    session.add(main_held)
    sent = Notification(
        owner_user_id=mock_user.id, commitment_id=expansion_held.id,
        kind="due_reminder", status="delivered", scheduled_for=BASE,
        title="Pay Robin Ashford car insurance premium",
        body="due soon")
    pending = Notification(
        owner_user_id=mock_user.id, commitment_id=expansion_held.id,
        kind="due_reminder", status="pending", scheduled_for=BASE,
        title="Pay Robin Ashford car insurance premium",
        body="due soon")
    session.add_all([sent, pending])
    await session.commit()

    undone = await undo_attribution_decision(
        session, mock_user.id, result["decision_id"])
    assert undone["restored"] == 3  # pile + expansion + absorbed
    assert undone["absorbed_restored"] == 1
    assert undone["aliases_removed"] == ["Robin Ashford"]
    assert undone["irreversible_completed"] == 1
    assert undone["irreversible_sent_notifications"] >= 1
    for row in (main, expansion, absorbed_row):
        await session.refresh(row)
        assert capture_quarantined(row), row.intent
        proposal = (row.context_hints or {}).get(
            "attribution_proposal") or {}
        assert proposal.get("guessed_label") == "Robin Ashford"
    for row in (expansion_held, absorbed_held):
        await session.refresh(row)
        assert row.status == "suggested"
        assert (row.data or {}).get("quarantined") is True
        assert not (row.data or {}).get("attribution_confirmed")
    await session.refresh(main_held)
    assert main_held.status == "completed"  # cannot un-action
    assert (main_held.data or {}).get("quarantined") is True
    assert not (main_held.data or {}).get("attribution_confirmed")
    await session.refresh(pending)
    assert pending.status == "cancelled"
    assert await load_owner_alias_records(session, mock_user.id) == []
    # Pile re-asks held; future Robin mail quarantines again.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).scalars())
    assert len(cards) == 1
    future = await _clip(
        async_client, "Submit Robin Ashford timesheet",
        f"Hi Robin Ashford,\n\nReminder: Submit Robin Ashford "
        f"timesheet is due {_due()}.")
    row = await session.get(Capture, future)
    await session.refresh(row)
    assert capture_quarantined(row)
    audits = list((await session.execute(select(AgentAuditEvent)
                   .where(AgentAuditEvent.action.in_(
                       ["attribution_decision",
                        "attribution_undo"])))).scalars())
    assert {a.action for a in audits} == {
        "attribution_decision", "attribution_undo"}
    assert all("Robin" not in str(a.detail) for a in audits)
    undo_audit = next(a for a in audits
                      if a.action == "attribution_undo")
    assert undo_audit.detail["absorbed_restored"] == 1
    assert undo_audit.detail["irreversible_completed"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cueless_context_claim_absorption_undo(
        async_client, session, mock_user):
    """FO lifecycle: confirmed shared-context claim trusts the
    context; future cue-less items from it absorb stamped;
    undo untrusts and re-quarantines absorbed items too."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    first = await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due "
        f"{_due()}.", provenance=MAIL_PROV)
    row = await session.get(Capture, first)
    await session.refresh(row)
    assert capture_quarantined(row)
    result = await batch_correct(
        session, mock_user.id, [first], actor_kind="owner",
        claim_confirmation=(
            "These are mine and their deadlines will be "
            "tracked as mine"))
    assert result["trusted_shared_contexts"] == [
        "account_id:household-mailbox"]
    absorbed = await _clip(
        async_client, "Pay car insurance premium",
        f"Reminder: Pay car insurance premium is due {_due()}.",
        provenance=MAIL_PROV)
    absorbed_row = await session.get(Capture, absorbed)
    await session.refresh(absorbed_row)
    assert not capture_quarantined(absorbed_row)
    stamp = (absorbed_row.context_hints or {}).get(
        "attribution_absorbed_by") or {}
    assert stamp.get("decision_id") == result["decision_id"]
    undone = await undo_attribution_decision(
        session, mock_user.id, result["decision_id"])
    assert undone["restored"] == 2
    assert undone["absorbed_restored"] == 1
    assert undone["shared_contexts_untrusted"] == [
        "account_id:household-mailbox"]
    for cid in (first, absorbed):
        row = await session.get(Capture, cid)
        await session.refresh(row)
        assert capture_quarantined(row), row.intent
    future = await _clip(
        async_client, "Book Sunrise Yoga retreat",
        f"Reminder: Book Sunrise Yoga retreat is due {_due()}.",
        provenance=MAIL_PROV)
    row = await session.get(Capture, future)
    await session.refresh(row)
    assert capture_quarantined(row)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_undo_scoped_alias_and_decision_retention(
        session, mock_user):
    """Undo removes only the alias its own decision learned: a
    later explicit owner-label confirmation of the same name
    survives undo of the earlier claim. Live (un-undone)
    decisions are never evicted by the snapshot bound."""
    from app.services.shared_device import remember_owner_label

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, _held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    result = await batch_correct(
        session, mock_user.id, [main.id], actor_kind="owner",
        claim_confirmation="Robin Ashford")
    # Owner later explicitly confirms the alias as their own act.
    await remember_owner_label(session, mock_user.id,
                               "Robin Ashford")
    await session.commit()
    records = await load_owner_alias_records(session, mock_user.id)
    assert records[0]["scope"] == "explicit"
    undone = await undo_attribution_decision(
        session, mock_user.id, result["decision_id"])
    assert undone["aliases_removed"] == []
    records = await load_owner_alias_records(session, mock_user.id)
    assert [r["label"] for r in records] == ["Robin Ashford"]
    # Retention: 55 further live decisions must not evict the
    # first live claim's undo snapshot.
    first_live = None
    for i in range(55):
        row, _ = await _held_capture(
            session, mock_user, greeting=f"Person{i} Example",
            title=f"Pay Person{i} Example bill {i}")
        res = await batch_correct(
            session, mock_user.id, [row.id], actor_kind="owner",
            claim_confirmation=f"Person{i} Example",
            learn_alias=False)
        first_live = first_live or res["decision_id"]
    decisions = await load_attribution_decisions(
        session, mock_user.id)
    assert first_live in {d["id"] for d in decisions}
    undone = await undo_attribution_decision(
        session, mock_user.id, first_live)
    assert undone["restored"] == 1
