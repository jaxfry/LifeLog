"""OpenLoops: six kinds, cross-stream closure, surface ladder, draft-never-send.

Synthetic mail/message fixtures only; ``now`` is injected
(2027-01-04 15:00 UTC, a Monday).
"""

import io
import json
import uuid
import zipfile
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea
from app.models.files import Notification
from app.models.open_loops import OpenLoop
from app.services import open_loops as svc
from app.services.mcp_server import compile_context_brief

NOW = datetime(2027, 1, 4, 15, 0)


def msg(direction, *, days_ago=0, hours_ago=0, stream="email", who="sam@example.com",
        label="Sam", thread="t1", subject="", text="", **kw):
    return svc.MessageEvent(
        stream=stream, direction=direction, counterparty_key=who,
        counterparty_label=label, thread_key=thread, subject=subject, text=text,
        occurred_at=NOW - timedelta(days=days_ago, hours=hours_ago), **kw,
    )


async def _user(session) -> User:
    user = User(username=f"u{uuid.uuid4().hex[:8]}", hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    return user


async def _loops(session, owner) -> list[OpenLoop]:
    return list(await session.scalars(
        select(OpenLoop).where(OpenLoop.owner_user_id == owner)))


# --- deterministic thread-state detectors ---------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_waiting_on_them_aged_ask_proposed_not_auto_ratified(session):
    user = await _user(session)
    mail = [msg("outbound", days_ago=4, subject="Contract",
                text="Could you review the contract redlines?")]
    result = await svc.sync_open_loops(session, user.id, mail, now=NOW)
    assert len(result.created) == 1
    loop = result.created[0]
    # Ask-regex semantics (REAUDIT-c3 N4): proposed at band confidence,
    # never auto-ratified.
    assert (loop.kind, loop.state, loop.origin) == ("waiting_on_them", "proposed", "deterministic")
    assert loop.confidence == svc.THREAD_LOOP_CONFIDENCE_ASK < svc.PUSH_MIN_CONFIDENCE
    assert "no reply in any stream" in loop.why_now
    assert loop.evidence[0]["quote"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_no_loop_before_threshold_or_without_ask(session):
    user = await _user(session)
    fresh_ask = [msg("outbound", hours_ago=5, text="Could you check this?")]
    handled = [msg("outbound", days_ago=9, thread="t2", text="Here is the file. Done.")]
    result = await svc.sync_open_loops(session, user.id, fresh_ask + handled, now=NOW)
    assert result.created == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_machine_cc_list_muted_filtered(session):
    user = await _user(session)
    mail = [
        msg("inbound", days_ago=5, who="no-reply@bank.example", thread="a",
            text="Could you confirm your statement?"),
        msg("inbound", days_ago=5, who="team@example.com", thread="b", cc_only=True,
            text="Could you review?"),
        msg("inbound", days_ago=5, who="news@example.com", thread="c", is_list=True,
            text="What do you think?"),
        msg("outbound", days_ago=5, who="muted@example.com", thread="d", muted=True,
            text="Could you reply?"),
    ]
    result = await svc.sync_open_loops(session, user.id, mail, now=NOW)
    assert result.created == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_owe_reply_requires_ask_or_two_way_history(session):
    user = await _user(session)
    ask = [msg("inbound", days_ago=3, text="Can you send the photos?")]
    newsletter = [msg("inbound", days_ago=3, who="blog@example.com", thread="n",
                      text="Our weekly roundup of links.")]
    result = await svc.sync_open_loops(session, user.id, ask + newsletter, now=NOW)
    assert [loop.kind for loop in result.created] == ["owe_reply"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_cadence_relative_threshold_slow_correspondent(session):
    user = await _user(session)
    history = []
    for i in range(2):  # Sam replies after ~4 days, twice
        history.append(msg("outbound", days_ago=20 - i * 9, text="Could you check?"))
        history.append(msg("inbound", days_ago=16 - i * 9, text="Done, thanks."))
    history.append(msg("outbound", days_ago=3, text="Could you review the draft?"))
    # 3 days of silence is normal for Sam: no loop yet.
    result = await svc.sync_open_loops(session, user.id, history, now=NOW)
    assert result.created == []
    # At 11 days (> 2.5 x 4d cadence) it loops, and says why.
    result = await svc.sync_open_loops(
        session, user.id, history, now=NOW + timedelta(days=8))
    assert len(result.created) == 1
    assert "usually reply in ~4d" in result.created[0].why_now


# --- extraction = proposals only ------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_owe_deliverable_from_sent_mail_is_proposal_even_after_thanks(session):
    user = await _user(session)
    mail = [
        msg("outbound", days_ago=1, hours_ago=5,
            text="I'll send the budget spreadsheet by Thursday."),
        msg("inbound", hours_ago=23, text="Thanks!"),
    ]
    result = await svc.sync_open_loops(session, user.id, mail, now=NOW)
    assert len(result.created) == 1
    loop = result.created[0]
    assert (loop.kind, loop.state, loop.origin) == ("owe_deliverable", "proposed", "extraction")
    assert loop.due_at is not None and loop.due_at.weekday() == 3  # Thursday
    assert "I'll send the budget spreadsheet" in loop.evidence[0]["quote"]
    # Proposal surface: brief only — never push, never voice.
    assert svc.eligible_surface(loop, now=NOW, push_budget_remaining=5) == "brief"
    assert svc.eligible_surface(
        loop, now=NOW, push_budget_remaining=5, in_user_session=True) == "brief"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_owed_to_me_proposal(session):
    user = await _user(session)
    mail = [msg("inbound", days_ago=2,
                text="We'll send you the signed contract by Friday.")]
    result = await svc.sync_open_loops(session, user.id, mail, now=NOW)
    kinds = {(loop.kind, loop.state) for loop in result.created}
    assert ("owed_to_me", "proposed") in kinds


@pytest.mark.asyncio
@pytest.mark.unit
async def test_extraction_grounding_gate_rejects(session):
    user = await _user(session)
    source = msg("outbound", days_ago=1, text="I'll send the report by Friday.")
    bad = [
        svc.ExtractionProposal(  # ungrounded quote
            kind="owe_deliverable", counterparty_key=source.counterparty_key,
            title="x", quote="I'll send the moon by Friday", source=source),
        svc.ExtractionProposal(  # extraction may not mint deterministic kinds
            kind="waiting_on_them", counterparty_key=source.counterparty_key,
            title="x", quote="I'll send the report by Friday", source=source),
        svc.ExtractionProposal(  # wrong direction for owed_to_me
            kind="owed_to_me", counterparty_key=source.counterparty_key,
            title="x", quote="I'll send the report by Friday", source=source),
    ]
    result = await svc.sync_open_loops(
        session, user.id, [], now=NOW, proposals=bad, run_heuristic_extractor=False)
    assert result.created == []
    assert len(result.rejected_proposals) == 3


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inferred_gap_proposal_and_drop_tombstone(session):
    user = await _user(session)
    source = msg("inbound", days_ago=1, who="hotel@example.com", label="Hotel",
                 text="Your hotel in Denver is booked for Friday night.")
    gap = svc.ExtractionProposal(
        kind="inferred_gap", counterparty_key="hotel@example.com",
        counterparty_label="Hotel", title="Hotel booked, no ground transport seen",
        quote="Your hotel in Denver is booked", source=source, extractor="model-x")
    result = await svc.sync_open_loops(
        session, user.id, [source], now=NOW, proposals=[gap],
        run_heuristic_extractor=False)
    loop = result.created[0]
    assert (loop.kind, loop.state) == ("inferred_gap", "proposed")
    await svc.drop(session, user.id, loop.id, label="not_a_loop")
    # Re-detection must not re-propose what the user dropped (P7).
    again = await svc.sync_open_loops(
        session, user.id, [source], now=NOW, proposals=[gap],
        run_heuristic_extractor=False)
    assert again.created == [] and again.suppressed_skipped == 1
    assert len(await _loops(session, user.id)) == 1


# --- cross-stream closure ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reply_in_messages_closes_email_waiting_loop(session):
    user = await _user(session)
    email = msg("outbound", days_ago=4, subject="Contract redlines",
                text="Could you review the contract redlines?")
    await svc.sync_open_loops(session, user.id, [email], now=NOW)
    reply_elsewhere = msg("inbound", hours_ago=2, stream="messages", thread="im-9",
                          text="contract redlines look good to me")
    result = await svc.sync_open_loops(
        session, user.id, [email, reply_elsewhere], now=NOW)
    assert len(result.closed) == 1
    loop = result.closed[0]
    assert loop.state == "closed" and loop.resolution_label == "auto_closed"
    assert loop.closure_evidence["cross_stream"] is True
    assert loop.closure_evidence["matched_on"] == "topic"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_unrelated_message_does_not_close_loop(session):
    user = await _user(session)
    email = msg("outbound", days_ago=4, subject="Contract redlines",
                text="Could you review the contract redlines?")
    await svc.sync_open_loops(session, user.id, [email], now=NOW)
    unrelated = msg("inbound", hours_ago=2, stream="messages", thread="im-9",
                    text="lunch tomorrow sounds great")
    result = await svc.sync_open_loops(session, user.id, [email, unrelated], now=NOW)
    assert result.closed == []
    assert (await _loops(session, user.id))[0].state == "proposed"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_deliverable_artifact_only_proposes_closure(session):
    user = await _user(session)
    mail = [msg("outbound", days_ago=3,
                text="I'll send the budget spreadsheet by Thursday.")]
    result = await svc.sync_open_loops(session, user.id, mail, now=NOW)
    loop = result.created[0]
    await svc.ratify(session, user.id, loop.id)
    sent = msg("outbound", hours_ago=1, stream="files", thread="f1",
               text="budget spreadsheet attached", event_kind="artifact_sent",
               has_attachment=True)
    result = await svc.sync_open_loops(session, user.id, [sent], now=NOW)
    # Extracted kind: grey-out pending ratification, never silent close.
    assert result.closed == [] and len(result.closure_proposed) == 1
    assert loop.state == "ratified" and loop.closure_state == "proposed"
    items, _, _ = await svc.brief_open_loops(session, user.id, now=NOW)
    assert items[0]["closure_proposed"] is True
    done = await svc.mark_done(session, user.id, loop.id, label="handled_elsewhere")
    assert done.state == "closed" and done.resolution_label == "handled_elsewhere"


# --- confirmed watch --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_confirmed_watch_cap_autostop_and_promotion(session):
    user = await _user(session)
    watches = [
        svc.WatchEvent(watch_key=f"flight-{i}", title=f"Flight {i}", state="active",
                       due_at=NOW + timedelta(days=2))
        for i in range(6)
    ]
    result = await svc.sync_open_loops(session, user.id, [], now=NOW, watches=watches)
    states = sorted(loop.state for loop in result.created)
    assert states == ["proposed"] + ["ratified"] * 5  # cap 5, 6th is a proposal

    done = svc.WatchEvent(watch_key="flight-0", title="Flight 0", state="completed")
    result = await svc.sync_open_loops(session, user.id, [], now=NOW, watches=[done])
    assert len(result.closed) == 1
    assert result.closed[0].resolution_label == "watch_completed"

    # A slot freed: re-syncing the proposed watch promotes it.
    await svc.sync_open_loops(session, user.id, [], now=NOW, watches=[watches[5]])
    loops = await _loops(session, user.id)
    assert sum(loop.state == "ratified" for loop in loops) == 5


# --- surface ladder ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_surface_ladder_precision_bars_and_dedupe(session):
    user = await _user(session)
    mail = [msg("outbound", days_ago=7, text="Could you review the contract?")]
    loop = (await svc.sync_open_loops(session, user.id, mail, now=NOW)).created[0]
    # Proposed (N4 demotion): brief only, however aged/budgeted.
    assert svc.eligible_surface(loop, now=NOW, push_budget_remaining=1) == "brief"
    assert svc.eligible_surface(loop, now=NOW, in_user_session=True) == "brief"
    # User ratification supersedes band confidence: aged 7d >= 3x48h
    # threshold is now push-eligible with budget.
    loop = await svc.ratify(session, user.id, loop.id)
    assert svc.eligible_surface(loop, now=NOW, push_budget_remaining=1) == "push"
    assert svc.eligible_surface(loop, now=NOW, push_budget_remaining=0) == "brief"
    assert svc.eligible_surface(
        loop, now=NOW, push_budget_remaining=1, attention_level="digest") == "brief"
    assert svc.eligible_surface(
        loop, now=NOW, push_budget_remaining=1, attention_level="off") is None
    # Voice only inside a user-started session.
    assert svc.eligible_surface(loop, now=NOW, in_user_session=True) == "voice"
    # Cue-anchored when the counterparty is in context.
    assert svc.eligible_surface(
        loop, now=NOW, cue_counterparty_key="sam@example.com") == "cue"
    # Surfaced in today's brief -> no push today (cross-surface dedupe).
    await svc.record_surface(session, loop, "brief", now=NOW)
    assert svc.eligible_surface(loop, now=NOW, push_budget_remaining=1) == "brief"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_snooze_once_then_suppress(session):
    user = await _user(session)
    mail = [msg("inbound", days_ago=3, text="Can you send the photos?")]
    loop = (await svc.sync_open_loops(session, user.id, mail, now=NOW)).created[0]
    loop = await svc.snooze(session, user.id, loop.id, until=NOW + timedelta(days=1), now=NOW)
    assert loop.state == "snoozed"
    assert svc.eligible_surface(loop, now=NOW) is None
    loop = await svc.snooze(session, user.id, loop.id, until=NOW + timedelta(days=2), now=NOW)
    assert loop.state == "suppressed"  # suppress beats defer


# --- draft, never send ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_followup_draft_staged_approved_never_sent(session):
    user = await _user(session)
    mail = [msg("outbound", days_ago=4, text="Could you review the contract redlines?")]
    loop = (await svc.sync_open_loops(session, user.id, mail, now=NOW)).created[0]
    loop = await svc.stage_followup_draft(session, user.id, loop.id)
    assert loop.draft_state == "staged" and "Following up" in loop.draft_text
    approved = await svc.approve_draft(session, user.id, loop.id)
    assert approved["sent"] is False
    assert approved["draft_text"] == loop.draft_text
    # Nothing queued anywhere: no notification/outbox row exists.
    assert list(await session.scalars(select(Notification))) == []


# --- brief + API + export integration ---------------------------------------


@pytest.mark.asyncio
@pytest.mark.unit
async def test_brief_open_loops_labels_proposals(session):
    user = await _user(session)
    mail = [
        msg("outbound", days_ago=4, text="Could you review the contract redlines?"),
        msg("outbound", days_ago=3, who="lee@example.com", label="Lee", thread="t9",
            text="I'll send the budget spreadsheet by Thursday."),
    ]
    await svc.sync_open_loops(session, user.id, mail, now=NOW)
    items, total, proposal_count = await svc.brief_open_loops(session, user.id, now=NOW)
    # Tracked total excludes proposals; proposals are proposal-only asks.
    # Integration-4 (U x O): thread kinds are ask-regex proposals too
    # (REAUDIT-c3 N4), so neither loop is tracked/auto-applied.
    assert total == 0 and proposal_count == 2
    by_kind = {item["kind"]: item for item in items}
    assert by_kind["owe_deliverable"]["proposal"] is True
    assert by_kind["owe_deliverable"]["proposal_only"] is True
    assert by_kind["owe_deliverable"]["title"].startswith("Proposal only")
    assert by_kind["waiting_on_them"]["proposal_only"] is True
    assert by_kind["waiting_on_them"]["ratification"] == "proposed"
    assert by_kind["waiting_on_them"]["title"].startswith("Proposal only")
    assert by_kind["waiting_on_them"]["evidence_quote"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_context_brief_includes_loops_whole_life_only(session):
    user = await _user(session)
    mail = [msg("outbound", days_ago=4, text="Could you review the contract redlines?")]
    await svc.sync_open_loops(session, user.id, mail, now=NOW)

    whole = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"], scope_all_areas=True,
        area_ids=[])
    area = LifeArea(user_id=user.id, slug="work", name="Work")
    session.add_all([whole, area])
    await session.commit()
    scoped = ClientAccessGrant(
        owner_user_id=user.id, name="Scoped", token_prefix="llg_y",
        token_hash=uuid.uuid4().hex, capabilities=["read"], scope_all_areas=False,
        area_ids=[str(area.id)])
    session.add(scoped)
    await session.commit()

    brief = await compile_context_brief(session, whole, max_chars=6000, now=NOW)
    # Integration-4 (U x O): a thread loop is a proposal, not a tracked
    # fact, until the owner keeps it.
    assert brief["open_loop_count"] == 0
    assert brief["open_loop_proposal_count"] == 1
    assert brief["open_loops"][0]["kind"] == "waiting_on_them"
    assert brief["open_loops"][0]["proposal_only"] is True

    scoped_brief = await compile_context_brief(session, scoped, max_chars=6000, now=NOW)
    assert scoped_brief["open_loop_count"] == 0
    assert scoped_brief["open_loops"] == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_open_loops_api_ratify_draft_approve(session, async_client, mock_user):
    mail = [msg("outbound", days_ago=3,
                text="I'll send the budget spreadsheet by Thursday.")]
    loop = (await svc.sync_open_loops(session, mock_user.id, mail, now=NOW)).created[0]

    listed = await async_client.get("/api/v1/open-loops")
    assert listed.status_code == 200
    assert listed.json()[0]["state"] == "proposed"

    ratified = await async_client.post(f"/api/v1/open-loops/{loop.id}/ratify")
    assert ratified.json()["state"] == "ratified"

    staged = await async_client.post(f"/api/v1/open-loops/{loop.id}/draft")
    assert staged.json()["draft_state"] == "staged"
    approved = await async_client.post(f"/api/v1/open-loops/{loop.id}/draft/approve")
    assert approved.json()["sent"] is False
    # No send endpoint exists.
    assert (await async_client.post(f"/api/v1/open-loops/{loop.id}/send")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.unit
async def test_export_includes_open_loops_and_tombstones(session):
    from app.services.account_export import build_account_export_zip

    user = await _user(session)
    mail = [msg("outbound", days_ago=4, text="Could you review the contract redlines?")]
    loop = (await svc.sync_open_loops(session, user.id, mail, now=NOW)).created[0]
    await svc.drop(session, user.id, loop.id, label="not_a_loop")

    archive = await build_account_export_zip(session, user)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        assert "open_loops.json" in zf.namelist()
        payload = json.loads(zf.read("open_loops.json"))
        manifest = json.loads(zf.read("manifest.json"))
    assert payload[0]["state"] == "dropped"
    assert payload[0]["dedupe_key"] == loop.dedupe_key
    assert manifest["counts"]["open_loops"] == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_export_import_roundtrip_restores_tombstone(session):
    from app.services.account_export import build_account_export_zip
    from app.services.account_import import import_account_export

    user = await _user(session)
    mail = [msg("outbound", days_ago=4, text="Could you review the contract redlines?")]
    loop = (await svc.sync_open_loops(session, user.id, mail, now=NOW)).created[0]
    await svc.drop(session, user.id, loop.id, label="not_a_loop")
    archive = await build_account_export_zip(session, user)

    fresh = await _user(session)
    summary = await import_account_export(session, fresh, archive)
    await session.commit()
    assert summary["open_loops"] == 1
    restored = await _loops(session, fresh.id)
    assert len(restored) == 1
    assert restored[0].state == "dropped"
    assert restored[0].dedupe_key == loop.dedupe_key
    assert restored[0].id != loop.id  # ids remapped, never claimed
    # The tombstone still suppresses re-proposal after restore.
    again = await svc.sync_open_loops(session, fresh.id, mail, now=NOW)
    assert again.created == [] and again.suppressed_skipped == 1
