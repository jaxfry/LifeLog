"""Voice/proactive Phase 1: ratify grant, proposals, why-now, push budget.

Spec: megaloop ux/voice-proactive.md §4-§7, §9. Synthetic data only.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.attention import (
    AttentionFinding,
    set_attention_settings,
    surface_discovery,
    weekly_cap_for,
)
from app.services.client_grants import issue_grant
from scripts.solace_wake import estimate_seconds, render_wake_script
from tests.test_escalation_guard import NOW, seed_obligation

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _finding(title: str, **kwargs) -> AttentionFinding:
    defaults = dict(
        title=title, summary="synthetic", source_type="test_finding",
        source_id=uuid.uuid4(), consequential=True, verified=True, confidence=0.95,
    )
    defaults.update(kwargs)
    return AttentionFinding(**defaults)


async def _ratify_token(session: AsyncSession, user: User, caps=("read", "ratify")) -> str:
    _, token = await issue_grant(
        session, owner_user_id=user.id, name="Solace", client_type="device",
        scope_all_areas=True, capabilities=list(caps),
    )
    return token


async def _commitment_item(
    session: AsyncSession, user: User, *, title: str = "Physics lab",
) -> tuple[ReviewItem, Commitment]:
    commitment = Commitment(
        owner_user_id=user.id, title=title, status="suggested", data={},
        due_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=2),
    )
    session.add(commitment)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=commitment.id,
        title=f"Track {title}?", summary=f"{title} from the board photo.",
        payload={"commitment_id": str(commitment.id)},
        choices=[{"id": "accept", "label": "Track"},
                 {"id": "reject", "label": "Not mine"}],
        consequential=True, confidence=0.8, priority="high",
    )
    session.add(item)
    await session.commit()
    return item, commitment


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------- why-now (§5)

async def test_why_now_payload_and_push_body(
    session: AsyncSession, mock_user: User,
) -> None:
    note = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Lab moved"),
    )
    assert note is not None
    why = note.payload["why_now"]
    assert why["trigger"] and why["source_refs"] and why["spoken"]
    assert why["gate"] == {"tier": "T3", "priority": "P1",
                           "consequential": True, "verified": True}
    assert note.payload["priority"] == "P1"
    assert note.payload["label"] is None
    assert note.payload["expires_at"] == why["expires_at"]
    assert "Why now:" in (note.body or "")


async def test_incomplete_why_now_never_surfaces(
    session: AsyncSession, mock_user: User,
) -> None:
    result = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("No citation", why_now={"trigger": "conflict"}),
    )
    assert result is None
    audits = list((await session.execute(select(AgentAuditEvent))).scalars())
    assert any((a.detail or {}).get("reason") == "missing_why_now" for a in audits)


# --------------------------------------------------------- push budget (§4)

async def test_weekly_cap_formula() -> None:
    assert weekly_cap_for(0) == 0
    assert weekly_cap_for(1) == 5
    assert weekly_cap_for(2) == 6
    assert weekly_cap_for(3) == 7


async def test_weekly_ceiling_suppresses_non_p1_never_p1(
    session: AsyncSession, mock_user: User,
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    for days_ago in (1, 2, 3, 4, 5):  # 5 creations this week, none today
        session.add(AgentAuditEvent(
            owner_user_id=mock_user.id, actor_type="proactive",
            action="proactive_created", detail={"kind": "memory_digest"},
            created_at=now - timedelta(days=days_ago),
        ))
    await session.commit()
    # DG: weekly ceiling binds non-P1 proactive only.
    result = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("One too many", priority="P2"),
    )
    assert result is None
    audits = list((await session.execute(select(AgentAuditEvent))).scalars())
    assert any((a.detail or {}).get("reason") == "weekly_cap" for a in audits)
    # A named due-S1 (P1) is never weekly-blocked; daily slot free.
    urgent = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Licence due tomorrow"),
    )
    assert urgent is not None


async def test_p3_held_to_digest_and_p1_preempts_it(
    session: AsyncSession, mock_user: User,
) -> None:
    # Interrupt level, cap 1: a P3 finding is held to the digest window…
    held = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Trivial discovery", priority="P3"),
    )
    assert held is not None and held.kind == "memory_digest"
    assert held.payload["items"][0]["priority"] == "P3"
    # …and cannot spend the slot a P1 needs: the pending digest is preempted.
    urgent = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Deadline moved"),
    )
    assert urgent is not None and urgent.kind == "attention_consequence"
    await session.refresh(held)
    assert held.status == "cancelled"
    assert held.payload["suppressed_reason"] == "preempted_by_p1"


async def test_topic_cooldown_and_material_change_bypass(
    session: AsyncSession, mock_user: User,
) -> None:
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=5,
    )
    await session.commit()
    first = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Lab Friday", consequential=False, verified=False,
                         confidence=0.5, topic_key="lab-deadline"),
    )
    assert first is not None
    repeat = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Lab Friday again", consequential=False, verified=False,
                         confidence=0.5, topic_key="lab-deadline"),
    )
    assert repeat is None, "same topic inside 72h cooldown must rest"
    changed = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Lab moved to tomorrow", consequential=False,
                         verified=False, confidence=0.5,
                         topic_key="lab-deadline", material_change=True),
    )
    assert changed is not None and changed.id == first.id


async def test_escalation_carries_p1_why_now(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.escalation import sweep_inbox_escalations

    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone="America/Vancouver"))
    await session.commit()
    await seed_obligation(
        session, mock_user, title="Physics problem set 7",
        due=date(2027, 1, 5), observed=datetime(2027, 1, 1, 18, 0),
    )
    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    assert result["notification_id"]
    note = await session.get(Notification, uuid.UUID(result["notification_id"]))
    assert note.payload["priority"] == "P1"
    assert note.payload["why_now"]["trigger"] == "unaccepted_due"
    assert note.payload["items"][0]["why_now"]["spoken"]
    assert note.payload["label"] is None


# ------------------------------------------- labels + defer-once (§4.4, §9)

async def test_feedback_label_should_have_stayed_silent(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    note = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("True but noisy"),
    )
    await session.commit()
    response = await async_client.post(
        f"/api/v1/notifications/{note.id}/proactive-feedback",
        json={"label": "should_have_stayed_silent"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["label"] == "should_have_stayed_silent"
    await session.refresh(note)
    assert note.payload["label"] == "should_have_stayed_silent"


async def test_defer_once_then_suppress_via_endpoint(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    note = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Later please"),
    )
    await session.commit()
    first = await async_client.post(
        f"/api/v1/notifications/{note.id}/proactive-defer",
        json={"when": "tomorrow_morning"},
    )
    assert first.status_code == 200 and first.json()["suppressed"] is False
    second = await async_client.post(
        f"/api/v1/notifications/{note.id}/proactive-defer",
        json={"when": "tonight"},
    )
    assert second.status_code == 200 and second.json()["suppressed"] is True
    assert second.json()["status"] == "cancelled"
    await session.refresh(note)
    assert note.payload["suppressed_reason"] == "deferred_twice"
    assert note.payload["label"] == "deferred"


async def test_snooze_of_proactive_is_defer_once(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    note = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Snooze me"),
    )
    await session.commit()
    first = await async_client.post(
        f"/api/v1/notifications/{note.id}/snooze", json={"minutes": 60},
    )
    assert first.status_code == 201, first.text
    snoozed_id = first.json()["id"]
    assert first.json()["payload"]["defer_count"] == 1
    second = await async_client.post(
        f"/api/v1/notifications/{snoozed_id}/snooze", json={"minutes": 60},
    )
    assert second.status_code == 201, second.text
    assert second.json()["status"] == "cancelled"
    assert second.json()["payload"]["suppressed_reason"] == "deferred_twice"


async def test_dismiss_labels_proactive(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    note = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Dismiss me"),
    )
    await session.commit()
    response = await async_client.post(f"/api/v1/notifications/{note.id}/dismiss")
    assert response.status_code == 200, response.text
    assert response.json()["payload"]["label"] == "dismissed"


# ---------------------------------------------------- ratification (§6)

async def test_ratify_capability_required_and_revocation_kills_it(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _commitment_item(session, mock_user)
    read_only = await _ratify_token(session, mock_user, caps=("read",))
    denied = await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(read_only),
    )
    assert denied.status_code == 403

    token = await _ratify_token(session, mock_user)
    ok = await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(token),
    )
    assert ok.status_code == 200, ok.text
    proposal = ok.json()["proposal"]
    assert proposal and "Physics lab" in proposal["spoken_question"]
    assert proposal["why_now"]["trigger"]
    assert proposal["choices"][:2] == ["yes", "no"]

    grants = (await async_client.get("/api/v1/clients/grants")).json()
    ratify_grant = next(g for g in grants if "ratify" in g["capabilities"])
    revoked = await async_client.delete(f"/api/v1/clients/grants/{ratify_grant['id']}")
    assert revoked.status_code == 204
    gone = await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(token),
    )
    assert gone.status_code == 401


async def test_yes_delegates_to_decide_and_one_question_per_wake(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, commitment = await _commitment_item(session, mock_user)
    await _commitment_item(session, mock_user, title="History essay")
    token = await _ratify_token(session, mock_user)
    proposal = (await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(token),
    )).json()["proposal"]
    answer = await async_client.post(
        f"/api/v1/clients/proposals/{proposal['proposal_id']}/answer",
        json={"answer": "yes", "idempotency_key": "wake-1"},
        headers=_auth(token),
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["applied"] is True and body["label"] == "accepted"
    assert body["next_proposal"] is None, "never chain a second question"
    await session.refresh(item)
    await session.refresh(commitment)
    assert item.status == "accepted"
    assert commitment.status == "planned"
    assert item.payload["feedback_label"] == "accepted"

    # Idempotent replay does not re-decide.
    replay = await async_client.post(
        f"/api/v1/clients/proposals/{proposal['proposal_id']}/answer",
        json={"answer": "yes", "idempotency_key": "wake-1"},
        headers=_auth(token),
    )
    assert replay.json()["idempotent_replay"] is True

    # One question per wake: the second item waits.
    nxt = (await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(token),
    )).json()
    assert nxt["proposal"] is None
    assert nxt["reason"] == "one_question_per_wake"


async def test_no_rejects_with_wrong_label(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, commitment = await _commitment_item(session, mock_user)
    token = await _ratify_token(session, mock_user)
    answer = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "no"}, headers=_auth(token),
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["label"] == "wrong"
    assert "dropping that" in answer.json()["echo_spoken"]
    await session.refresh(item)
    await session.refresh(commitment)
    assert item.status == "rejected"
    assert commitment.status == "cancelled"


async def test_correct_structured_applies_and_text_parks_for_inbox(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, commitment = await _commitment_item(session, mock_user)
    token = await _ratify_token(session, mock_user)
    heard = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "correct", "correction_text": "no, it's Monday"},
        headers=_auth(token),
    )
    assert heard.json()["applied"] is False
    assert "Inbox to check" in heard.json()["echo_spoken"]
    await session.refresh(item)
    assert item.status == "pending", "misheard correction must not decide"
    assert item.payload["voice_correction_text"] == "no, it's Monday"

    # A second grant (fresh wake window) applies the structured correction.
    token2 = await _ratify_token(session, mock_user)
    fixed = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "correct", "correction": {"title": "Physics lab (Monday)"}},
        headers=_auth(token2),
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["label"] == "corrected"
    await session.refresh(commitment)
    assert commitment.title == "Physics lab (Monday)"


async def test_later_defers_once_then_suppresses_question(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, _ = await _commitment_item(session, mock_user)
    token = await _ratify_token(session, mock_user)
    first = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "later", "defer_when": "tonight"}, headers=_auth(token),
    )
    assert first.json()["label"] == "deferred"
    await session.refresh(item)
    assert item.status == "pending"
    assert item.payload["ratify_deferred_until"]

    token2 = await _ratify_token(session, mock_user)
    second = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "later"}, headers=_auth(token2),
    )
    assert "won't ask" in second.json()["echo_spoken"]
    await session.refresh(item)
    assert item.payload["ratify_suppressed"] is True
    assert item.status == "pending", "suppressed question stays in the Inbox (pull)"


async def test_never_creates_suppression_and_skip_is_not_consent(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, _ = await _commitment_item(session, mock_user, title="Lemons inventory")
    token = await _ratify_token(session, mock_user)
    skipped = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "skip"}, headers=_auth(token),
    )
    assert skipped.json()["applied"] is False
    assert skipped.json()["label"] == "ignored"
    await session.refresh(item)
    assert item.status == "pending", "timeout/skip is never consent"

    token2 = await _ratify_token(session, mock_user)
    never = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "never", "topic": "lemons"}, headers=_auth(token2),
    )
    assert never.json()["label"] == "dismissed"
    topics = list((await session.execute(select(SuppressedTopic))).scalars())
    assert [t.pattern for t in topics] == ["lemons"]


async def test_should_have_stayed_silent_answer(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item, _ = await _commitment_item(session, mock_user)
    token = await _ratify_token(session, mock_user)
    answer = await async_client.post(
        f"/api/v1/clients/proposals/{item.id}/answer",
        json={"answer": "should_have_stayed_silent"}, headers=_auth(token),
    )
    assert answer.json()["label"] == "should_have_stayed_silent"
    await session.refresh(item)
    assert item.status == "pending", "fact stands; only the push was wrong"
    assert item.payload["ratify_suppressed"] is True
    audits = list((await session.execute(select(AgentAuditEvent))).scalars())
    labelled = [a for a in audits if a.action == "ratified_should_have_stayed_silent"]
    assert labelled and (labelled[0].detail or {}).get("cooldown_until")


async def test_obligation_proposal_question_from_preview(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC).date() + timedelta(days=1)
    item = await seed_obligation(
        session, mock_user, title="Physics lab report", due=due,
        observed=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
    )
    token = await _ratify_token(session, mock_user)
    proposal = (await async_client.get(
        "/api/v1/clients/proposals/next", headers=_auth(token),
    )).json()["proposal"]
    assert proposal["review_item_id"] == str(item.id)
    assert proposal["kind"] == "obligation"
    assert "Physics lab report" in proposal["spoken_question"]
    assert proposal["spoken_question"].endswith("right?")


# ------------------------------------------------- wake script (§7)

async def test_wake_script_empty_is_silence() -> None:
    assert render_wake_script({"silent": True}) is None
    assert render_wake_script({}) is None
    assert render_wake_script(
        {"silent": True}, {"spoken_question": "Looks like work is X — right?"},
    ) == "Looks like work is X — right?"


async def test_wake_script_order_question_last_and_budget() -> None:
    today = datetime.now(UTC).date().isoformat()
    data = {
        "timezone": "UTC",
        "missed_reminders": [{"title": "Dentist form"}],
        "open_commitments": (
            [{"title": f"Due today task {i}", "due": today, "is_due_today": True}
             for i in range(6)]
            + [{"title": f"Upcoming {i}", "due": "2999-01-01"} for i in range(10)]
        ),
        "calendar_today": [{"title": f"Class {i}", "time": f"{9 + i}am"}
                           for i in range(5)],
        "unaccepted_due": [{"title": "Lab report", "due_date": today}],
        "unaccepted_due_count": 1,
        "pending_inbox_count": 3,
        "unreadable_captures": 2,
    }
    script = render_wake_script(
        data, {"spoken_question": "Looks like work is the lab report — right?"},
    )
    assert script is not None
    assert script.startswith("Missed reminder: Dentist form")
    assert script.endswith("Looks like work is the lab report — right?")
    assert script.index("Due today") < script.index("9am")
    # AB: named provisional deadlines are loud; pending is a neutral
    # trailing count only.
    assert "possible deadline(s), not confirmed" in script
    assert "3 items waiting for confirmation in Inbox" in script
    assert "couldn't be read, so there may be more" in script
    assert estimate_seconds(script) <= 90
