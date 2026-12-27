"""Spoken proposal / ratification (AMENDMENTS-1 §1/§5.2/§8).

A proposal is a view over a pending ``ReviewItem``, not a new truth store.
Answers delegate to the same ``decide_review_item`` service the Inbox uses
— one decision path, no voice-only fork. Voice ratification is limited to
reversible, low-stakes, non-identity items (e.g. accept a commitment);
consequential/identity structure is never asked at wake, never ratified
by voice, and a voice "no" on it is defer + flag-for-screen, not
permanent rejection. Sensitive-tier items never enter a voice payload.

Discipline enforced server-side:
- one ask ledger across surfaces; at most one spoken question per wake
  brief / proactive wake per day (interruption-adjacent), recorded in
  the same ledger as Inbox asks; a user-started voice session is pull
  and uncapped, one question at a time conversationally (DG);
- timeout/skip is never consent; two skips suppress the question to pull;
- defer once, then suppress; "never" creates a SuppressedTopic;
- every answer is audited with a feedback label and why-now snapshot.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.brief import SuppressedTopic
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.planning import PlanningProfile
from app.services.attention import TOPIC_COOLDOWN

# Reversible, low-stakes kinds a voice client may ratify (§6.3 shared-room
# caveat). proposed_action / entity_merge / classification etc. stay app-only.
RATIFIABLE_KINDS: tuple[str, ...] = (
    "source_obligation",
    "claim_conflict",
    "claim_confirmation",
    "commitment_acceptance",
    "commitment_update",
    "progress_inference",
    "shape_proposal",
)
ANSWERS: tuple[str, ...] = (
    "yes", "no", "correct", "later", "never", "skip", "should_have_stayed_silent",
)
_LABEL_BY_ANSWER = {
    "yes": "accepted",
    "no": "wrong",
    "correct": "corrected",
    "later": "deferred",
    "never": "dismissed",
    "skip": "ignored",
    "should_have_stayed_silent": "should_have_stayed_silent",
}
_KIND_VIEW = {
    "source_obligation": "obligation",
    "claim_conflict": "conflict",
    "claim_confirmation": "inference",
    "commitment_acceptance": "obligation",
    "commitment_update": "obligation",
    "progress_inference": "inference",
    "shape_proposal": "obligation",
}
WAKE_WINDOW = timedelta(hours=3)
MAX_QUESTIONS_PER_DAY = 1  # proactive wake only (DG); session uncapped


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _clean(text: object, limit: int = 160) -> str:
    return " ".join(str(text or "").split())[:limit].strip()


def _due_phrase(due_date: str | None, *, today: date) -> str | None:
    if not due_date:
        return None
    try:
        due = date.fromisoformat(str(due_date)[:10])
    except ValueError:
        return None
    delta = (due - today).days
    if delta < 0:
        return "overdue"
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if delta <= 6:
        return due.strftime("%A")
    return due.strftime("%B %-d") if hasattr(due, "strftime") else due.isoformat()


async def _owner_zone(session: AsyncSession, owner_user_id: uuid.UUID) -> ZoneInfo:
    name = await session.scalar(
        select(PlanningProfile.timezone).where(
            PlanningProfile.owner_user_id == owner_user_id,
        )
    )
    try:
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return ZoneInfo("UTC")


async def _recent_answers(
    session: AsyncSession, grant: ClientAccessGrant,
) -> list:
    from app.models.ownership import AgentAuditEvent

    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == grant.owner_user_id,
        AgentAuditEvent.action.like("ratified_%"),  # type: ignore[attr-defined]
        AgentAuditEvent.created_at >= _now() - timedelta(days=2),
    ).order_by(col(AgentAuditEvent.created_at).desc()))).scalars())
    return [
        row for row in rows
        if str((row.detail or {}).get("grant_id") or "") == str(grant.id)
    ]


async def question_budget_reason(
    session: AsyncSession, grant: ClientAccessGrant, *, moment: str,
) -> str | None:
    """Why no further spoken question may be asked right now, or None."""
    answers = await _recent_answers(session, grant)
    now = _now()
    if moment == "wake" and answers and answers[0].created_at > now - WAKE_WINDOW:
        return "one_question_per_wake"
    if moment != "wake":
        return None  # user-started session: pull, uncapped (DG)
    zone = await _owner_zone(session, grant.owner_user_id)
    local_today = now.replace(tzinfo=UTC).astimezone(zone).date()
    today_count = sum(
        1 for row in answers
        if row.created_at.replace(tzinfo=UTC).astimezone(zone).date() == local_today
    )
    if today_count >= MAX_QUESTIONS_PER_DAY:
        return "daily_question_cap"
    return None


def _item_suppressed_for_voice(item: ReviewItem, *, now: datetime) -> bool:
    payload = item.payload or {}
    if payload.get("ratify_suppressed"):
        return True
    deferred_until = payload.get("ratify_deferred_until")
    if deferred_until:
        try:
            until = datetime.fromisoformat(str(deferred_until).replace("Z", "+00:00"))
            if until.tzinfo is not None:
                until = until.astimezone(UTC).replace(tzinfo=None)
            if until > now:
                return True
        except ValueError:
            pass
    return False


# Kinds whose verdict is identity/consequential structure: voice may
# defer, hand off, or suppress-topic, but never ratify or permanently
# reject them (§5.2). Commitment acceptance stays voice-ratifiable.
_IDENTITY_REVIEW_KINDS = frozenset({
    "inferred_structure", "entity_merge", "classification",
})
_CONSEQUENTIAL_CLAIM_KINDS = frozenset({
    "claim_confirmation", "claim_conflict", "progress_inference",
})


def _is_identity_item(item: ReviewItem) -> bool:
    from app.services.amendments import is_consequential_kind

    payload = item.payload or {}
    if item.kind in _IDENTITY_REVIEW_KINDS:
        return True
    if payload.get("sensitive_category"):
        return True
    if payload.get("structure_id") or payload.get("proposal_id"):
        return True
    if is_consequential_kind(str(payload.get("kind") or "")):
        return True
    return bool(item.consequential and item.kind in _CONSEQUENTIAL_CLAIM_KINDS)


def _ask_class_for(item: ReviewItem) -> str:
    if item.kind in {
        "source_obligation", "commitment_acceptance", "commitment_update",
        "claim_conflict", "claim_confirmation", "commitment_revision",
        "note_actions", "shape_proposal",
    }:
        return "commitment"
    if item.kind in {"entity_merge", "entity_resolution"}:
        return "merge_split"
    return "scope"


async def _candidates(
    session: AsyncSession,
    grant: ClientAccessGrant,
    *,
    area_ids: list[uuid.UUID] | None,
) -> list[ReviewItem]:
    from app.services.brief_quality import load_suppression_patterns, matches_suppression
    from app.services.client_grants import moment_in_grant_window

    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == grant.owner_user_id,
        ReviewItem.status == "pending",
        col(ReviewItem.kind).in_(RATIFIABLE_KINDS),
    ))).scalars())
    patterns = await load_suppression_patterns(session, grant.owner_user_id)
    now = _now()
    kept: list[ReviewItem] = []
    for item in items:
        if _is_identity_item(item):
            # Wake/voice never asks, announces, or seeks a verdict on
            # consequential/identity or sensitive proposals (§5.2/§4.3).
            # A neutral count in the brief is the only voice trace.
            continue
        if area_ids is not None and item.life_area_id not in set(area_ids):
            continue  # scoped grant: unscoped items fail closed
        if not moment_in_grant_window(grant, item.created_at):
            continue  # grant data window (impl-f) bounds proposals too
        if item.expires_at is not None and item.expires_at <= now:
            continue
        if _item_suppressed_for_voice(item, now=now):
            continue
        if (item.payload or {}).get("ask_deferred"):
            continue  # quarantined: invisible on every surface
        choice_ids = {
            str(choice.get("id")) for choice in (item.choices or []) if choice.get("id")
        }
        if choice_ids and "accept" not in choice_ids:
            continue
        # Confidence bands (§6.1): below 0.6 never ask the owner to do the
        # model's job. Obligations are exempt — acceptance gates commitment
        # creation at any confidence, so the question is the product.
        if (
            item.kind not in {"source_obligation", "commitment_acceptance",
                              "shape_proposal"}
            and item.confidence is not None
            and item.confidence < 0.6
        ):
            continue
        if matches_suppression(item.title, patterns):
            continue
        kept.append(item)
    return kept


async def _proposal_view(
    session: AsyncSession, item: ReviewItem, *, today: date,
) -> dict:
    from app.services.inbox import obligation_previews

    preview: dict = {}
    if item.kind == "source_obligation":
        preview = (await obligation_previews(
            session, [item], include_moved=True,
        )).get(item.id) or {}
    title = _clean(
        preview.get("title")
        or item.title.removeprefix("Track this obligation? ").strip()
    ) or "this"
    due_date = preview.get("due_date") or (item.payload or {}).get("due_date")
    due_phrase = _due_phrase(str(due_date) if due_date else None, today=today)
    moved = preview.get("moved_deadline") or {}
    if moved.get("date_changed") and moved.get("to_due_date"):
        question = (
            f"{title} moved to {_due_phrase(str(moved['to_due_date']), today=today)}"
            " — update it?"
        )
        trigger = "deadline_moved"
    elif item.kind == "claim_conflict":
        question = f"Two sources disagree about {title} — use the newer one?"
        trigger = "conflict"
    elif due_phrase:
        question = f"Looks like {title}, due {due_phrase} — right?"
        trigger = "unaccepted_due" if due_phrase in {"overdue", "today", "tomorrow"} else "possible_answer"
    else:
        question = f"Looks like {title} — right?"
        trigger = "possible_answer"
    quote = _clean(preview.get("quote") or item.summary, 200)
    evidence = f"From: {quote}" if quote else None
    priority = "P1" if trigger in {"unaccepted_due", "deadline_moved"} else "P2"
    expires = item.expires_at or (_now() + timedelta(hours=48))
    why_now = {
        "trigger": trigger,
        "source_refs": [{"type": "review_item", "id": str(item.id)}],
        "observed_at": item.created_at.replace(tzinfo=UTC).isoformat(),
        "deadline": str(due_date) if due_date else None,
        "confidence": item.confidence if item.confidence is not None
        else preview.get("confidence"),
        "gate": {"tier": "T1", "priority": priority,
                 "consequential": bool(item.consequential), "verified": False},
        "spoken": (
            "it is due soon and not yet accepted" if trigger == "unaccepted_due"
            else "a newer source moved the deadline" if trigger == "deadline_moved"
            else "two sources disagree on this" if trigger == "conflict"
            else "it is waiting for your confirmation"
        ),
        "expires_at": expires.replace(tzinfo=UTC).isoformat(),
    }
    return {
        "proposal_id": str(item.id),
        "review_item_id": str(item.id),
        "kind": _KIND_VIEW.get(item.kind, "inference"),
        "review_kind": item.kind,
        "title": title,
        "spoken_question": question,
        "evidence_spoken": evidence,
        "choices": ["yes", "no", "correct", "later", "never", "skip"],
        "consequence": (
            "yes accepts it like the Inbox; no rejects the inference; "
            "correct applies your version; later defers once; "
            "never stops mentioning this topic"
        ),
        "expires_at": expires.replace(tzinfo=UTC).isoformat(),
        "why_now": why_now,
        "_rank_due": str(due_date or "9999-12-31"),
    }


async def next_proposal(
    session: AsyncSession,
    grant: ClientAccessGrant,
    *,
    moment: str = "wake",
    area_ids: list[uuid.UUID] | None = None,
) -> tuple[dict | None, str | None]:
    """At most one proposal (pull, free), or (None, reason)."""
    reason = await question_budget_reason(session, grant, moment=moment)
    if reason:
        return None, reason
    items = await _candidates(session, grant, area_ids=area_ids)
    if not items:
        return None, "no_proposals"
    zone = await _owner_zone(session, grant.owner_user_id)
    today = _now().replace(tzinfo=UTC).astimezone(zone).date()
    # Pre-rank cheaply, then build previews only for the plausible winners
    # (obligation previews do moved-deadline matching per item).
    priority_rank_pre = {"high": 0, "normal": 1, "low": 2}
    items.sort(key=lambda i: (priority_rank_pre.get(i.priority, 1),
                              0 if i.consequential else 1, i.created_at))
    items = items[:12]
    views = [await _proposal_view(session, item, today=today) for item in items]
    by_id = {item.id: item for item in items}
    priority_rank = {"high": 0, "normal": 1, "low": 2}

    def rank(view: dict) -> tuple:
        item = by_id[uuid.UUID(view["review_item_id"])]
        return (
            0 if view["why_now"]["gate"]["priority"] == "P1" else 1,
            priority_rank.get(item.priority, 1),
            0 if item.consequential else 1,
            view["_rank_due"],
            item.created_at,
        )

    views.sort(key=rank)
    view = views[0]
    view.pop("_rank_due", None)
    chosen = by_id[uuid.UUID(view["review_item_id"])]
    # One ledger: the spoken question is recorded before it is
    # surfaced, exactly like an Inbox card. A second proactive wake
    # question today is the only denial.
    from app.services.amendments import check_and_record_ask

    entry, reason = await check_and_record_ask(
        session, grant.owner_user_id,
        ask_class=_ask_class_for(chosen),
        subject_type="review_item", subject_id=chosen.id,
        surface="voice_wake" if moment == "wake" else "voice_session",
        value_score=float(chosen.confidence or 0.0),
        surface_privacy_tier=0,
        snapshot={
            "snapshot_version": 1,
            "review_item_kind": chosen.kind,
            "confidence": chosen.confidence,
            "consequential": chosen.consequential,
            "priority": chosen.priority,
            "source_type": chosen.source_type,
            "source_id": str(chosen.source_id),
        },
    )
    if entry is None:
        return None, reason or "ask_budget"
    await session.flush()
    return view, None


async def _audit_answer(
    session: AsyncSession,
    grant: ClientAccessGrant,
    item: ReviewItem,
    *,
    answer: str,
    label: str,
    why_now: dict | None,
    idempotency_key: str | None,
    echo_spoken: str,
    applied: bool,
) -> None:
    from app.services.audit import record_audit

    detail: dict = {
        "grant_id": str(grant.id),
        "proposal_id": str(item.id),
        "answer": answer,
        "label": label,
        "topic_key": f"review_item:{item.id}",
        "trigger": (why_now or {}).get("trigger"),
        "applied": applied,
        "echo_spoken": echo_spoken,
        "idempotency_key": idempotency_key,
    }
    if answer in {"no", "should_have_stayed_silent", "never"}:
        detail["cooldown_until"] = (_now() + TOPIC_COOLDOWN).isoformat()
    await record_audit(
        session, owner_user_id=grant.owner_user_id, actor_type="owner",
        actor_id=grant.id, action=f"ratified_{answer}",
        target_type="review_item", target_id=item.id,
        evidence_type=item.source_type, evidence_id=item.source_id,
        detail=detail,
    )


async def _idempotent_replay(
    session: AsyncSession, grant: ClientAccessGrant, idempotency_key: str | None,
) -> dict | None:
    if not idempotency_key:
        return None
    for row in await _recent_answers(session, grant):
        detail = row.detail or {}
        if detail.get("idempotency_key") == idempotency_key:
            return {
                "applied": bool(detail.get("applied")),
                "answer": detail.get("answer"),
                "label": detail.get("label"),
                "echo_spoken": detail.get("echo_spoken") or "Got it.",
                "proposal_id": detail.get("proposal_id"),
                "next_proposal": None,
                "idempotent_replay": True,
            }
    return None


async def answer_proposal(
    session: AsyncSession,
    grant: ClientAccessGrant,
    proposal_id: uuid.UUID,
    *,
    answer: str,
    correction_text: str | None = None,
    correction: dict | None = None,
    defer_when: str = "tomorrow_morning",
    topic: str | None = None,
    idempotency_key: str | None = None,
    area_ids: list[uuid.UUID] | None = None,
) -> dict:
    """Apply one spoken answer. Raises ValueError for client errors.

    Never chains a second question: ``next_proposal`` is always None.
    """
    from app.services.client_grants import moment_in_grant_window
    from app.services.inbox import decide_review_item

    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {ANSWERS}")
    replay = await _idempotent_replay(session, grant, idempotency_key)
    if replay is not None:
        return replay
    item = await session.get(ReviewItem, proposal_id)
    if (
        item is None
        or item.user_id != grant.owner_user_id
        or (area_ids is not None and item.life_area_id not in set(area_ids))
        or not moment_in_grant_window(grant, item.created_at)
    ):
        raise LookupError("Proposal not found")
    if item.status != "pending":
        raise ValueError("Proposal has already been decided")
    if _is_identity_item(item):
        # §5.2: voice MUST NOT ratify consequential/identity structure,
        # and a voice "no" is defer + flag-for-screen, never permanent
        # rejection (bystander/mishearing protection). Defer, handoff
        # and suppress-topic remain available.
        if answer in {"yes", "correct", "no"}:
            from app.services.amendments import record_ask_verdict
            from app.services.audit import record_audit

            payload = dict(item.payload or {})
            payload["voice_flag_for_screen"] = True
            payload["voice_handoff_at"] = _now().replace(
                tzinfo=UTC).isoformat()
            payload["ratify_suppressed"] = True
            item.payload = payload
            session.add(item)
            await session.flush()
            await record_ask_verdict(
                session, grant.owner_user_id,
                subject_type="review_item", subject_id=item.id,
                verdict="deferred", surface="voice_session",
                ask_class="structure", create_if_missing=True,
            )
            await record_audit(
                session, owner_user_id=grant.owner_user_id,
                actor_type="owner", actor_id=grant.id,
                action="voice_identity_handoff",
                target_type="review_item", target_id=item.id,
                evidence_type=item.source_type, evidence_id=item.source_id,
                detail={"grant_id": str(grant.id), "answer": answer,
                        "applied": False},
            )
            return {
                "applied": False,
                "answer": answer,
                "label": "deferred",
                "echo_spoken": (
                    "I'll put that in your Inbox to confirm."
                ),
                "proposal_id": str(item.id),
                "next_proposal": None,
                "handoff": "inbox",
            }
        if item.kind not in RATIFIABLE_KINDS and answer != "later":
            raise LookupError("Proposal not found")
    elif item.kind not in RATIFIABLE_KINDS:
        raise LookupError("Proposal not found")
    # One question per wake, enforced on the write path too — a client
    # cannot answer its way through the queue by guessing ids.
    budget_reason = await question_budget_reason(session, grant, moment="wake")
    if budget_reason:
        raise ValueError(budget_reason)

    zone = await _owner_zone(session, grant.owner_user_id)
    today = _now().replace(tzinfo=UTC).astimezone(zone).date()
    view = await _proposal_view(session, item, today=today)
    title = "that" if _is_identity_item(item) else view["title"]
    why_now = view["why_now"]
    label = _LABEL_BY_ANSWER[answer]
    payload = dict(item.payload or {})
    applied = True
    echo = "Got it."

    if answer == "yes":
        await decide_review_item(session, item, "accept", {})
        echo = f"Done — {title}."
    elif answer == "no":
        choice_ids = {
            str(choice.get("id")) for choice in (item.choices or []) if choice.get("id")
        }
        decision = "reject" if (not choice_ids or "reject" in choice_ids) else "dismiss"
        await decide_review_item(session, item, decision, {})
        payload = dict(item.payload or {})
        echo = f"Got it — dropping that. I won't bring up {title} again unless it changes."
    elif answer == "correct":
        structured = {
            key: value for key, value in (correction or {}).items()
            if key in {"title", "due_date", "due_at", "deadline_timezone", "description"}
        }
        if structured:
            await decide_review_item(session, item, "accept", structured)
            payload = dict(item.payload or {})
            corrected_title = _clean(structured.get("title") or title)
            echo = f"Got it — {corrected_title}. Updated."
        elif correction_text:
            # Never silently store a misheard date as direct_user truth:
            # park the heard text on the item for Inbox confirmation.
            payload["voice_correction_text"] = _clean(correction_text, 500)
            payload["voice_correction_at"] = _now().replace(tzinfo=UTC).isoformat()
            item.payload = payload
            session.add(item)
            await session.flush()
            applied = False
            echo = f"I heard '{_clean(correction_text, 120)}'. I'll put it in your Inbox to check."
        else:
            raise ValueError("correct requires correction_text or a structured correction")
    elif answer == "later":
        from app.services.attention import proactive_defer_time

        if item.kind == "inferred_structure":
            # Voice deferral of a structure ask snoozes the structure
            # itself (§1.6) and dismisses the card; it never ratifies.
            from app.services.inference import decide_structure

            await decide_structure(
                session, owner_user_id=grant.owner_user_id,
                structure_id=item.source_id, decision="defer",
                review_item_id=item.id,
            )
            item.status = "dismissed"
            item.decided_at = _now()
            payload = dict(item.payload or {})
            echo = "Okay — I'll put that in your Inbox for later."
            item.payload = {**payload, "feedback_label": "deferred",
                            "feedback_at": _now().replace(
                                tzinfo=UTC).isoformat()}
            session.add(item)
            await session.flush()
            await _audit_answer(
                session, grant, item, answer=answer, label="deferred",
                why_now=why_now, idempotency_key=idempotency_key,
                echo_spoken=echo, applied=False,
            )
            return {
                "applied": False, "answer": answer, "label": "deferred",
                "echo_spoken": echo, "proposal_id": str(item.id),
                "next_proposal": None, "handoff": "inbox",
            }

        defer_count = int(payload.get("ratify_defer_count") or 0)
        if defer_count >= 1:
            payload["ratify_suppressed"] = True
            payload["ratify_suppressed_reason"] = "deferred_twice"
            echo = "Okay — I won't ask about that again. It stays in your Inbox."
        else:
            until = await proactive_defer_time(session, grant.owner_user_id, defer_when)
            payload["ratify_defer_count"] = 1
            payload["ratify_deferred_until"] = until.replace(tzinfo=UTC).isoformat()
            echo = "Okay — I'll ask again later." if defer_when == "tonight" \
                else "Okay — I'll ask tomorrow morning."
        item.payload = payload
        session.add(item)
        await session.flush()
    elif answer == "never":
        pattern = _clean(topic or title, 200)
        if len(pattern) < 2:
            raise ValueError("never requires a topic of at least two characters")
        existing = await session.scalar(select(SuppressedTopic).where(
            SuppressedTopic.owner_user_id == grant.owner_user_id,
            SuppressedTopic.pattern == pattern,
        ))
        if existing is None:
            session.add(SuppressedTopic(
                owner_user_id=grant.owner_user_id, pattern=pattern,
                reason="voice_ratification",
            ))
            await session.flush()
        payload["ratify_suppressed"] = True
        payload["ratify_suppressed_reason"] = "never_topic"
        item.payload = payload
        session.add(item)
        await session.flush()
        echo = f"Okay — I won't mention {pattern} again. You can undo that in the app."
    elif answer == "skip":
        skip_count = int(payload.get("ratify_skip_count") or 0) + 1
        payload["ratify_skip_count"] = skip_count
        if skip_count >= 2:
            payload["ratify_suppressed"] = True
            payload["ratify_suppressed_reason"] = "skipped_twice"
        item.payload = payload
        session.add(item)
        await session.flush()
        applied = False
        echo = "Okay."
    elif answer == "should_have_stayed_silent":
        # True, but not worth interrupting for (§9): the inference stands,
        # the question is suppressed and the topic cools down.
        payload["ratify_suppressed"] = True
        payload["ratify_suppressed_reason"] = "should_have_stayed_silent"
        item.payload = payload
        session.add(item)
        await session.flush()
        applied = False
        echo = "Got it — I won't push that kind of thing."

    # Terminal label on the item itself, whichever path decided it.
    item.payload = {**(item.payload or {}), "feedback_label": label,
                    "feedback_at": _now().replace(tzinfo=UTC).isoformat()}
    session.add(item)
    await session.flush()
    await _audit_answer(
        session, grant, item, answer=answer, label=label, why_now=why_now,
        idempotency_key=idempotency_key, echo_spoken=echo, applied=applied,
    )
    from app.services.amendments import record_ask_verdict

    await record_ask_verdict(
        session, grant.owner_user_id,
        subject_type="review_item", subject_id=item.id,
        verdict={
            "yes": "ratified", "no": "rejected", "correct": "corrected",
            "later": "deferred", "never": "suppressed",
            "skip": "ignored",
            "should_have_stayed_silent": "suppressed",
        }[answer],
        surface="voice_session", ask_class=_ask_class_for(item),
        create_if_missing=True,
    )
    return {
        "applied": applied,
        "answer": answer,
        "label": label,
        "echo_spoken": echo,
        "proposal_id": str(item.id),
        "next_proposal": None,
    }
