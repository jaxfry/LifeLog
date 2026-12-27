"""FA: graded local protection for the cold / never-ratified owner.

Panel c32 (R14/R20): the protected ignorer had consent supplied by
the harness; the real never-ratifying user (cold_ignorer, lanes 0)
failed brief .824 / push S1 5/6, obligation recall .727/.600.
Consent was binary and load-bearing: ratify the remote bundle or
accept degraded protection. There was no graded middle.

This is the middle tier, and it is deliberately narrow:

- Deterministic, on-machine extraction only. Verbatim title +
  explicit calendar date lines (the AR/BH guarded rescue reader,
  plus the local-OCR dated-line reader) from the owner's own self
  captures. No model call, no egress row, no ratification needed,
  and nothing here can ratify anything: minted rows are
  ``suggested`` commitments, never planned, exactly like BN model
  extraction commits. Silence still ratifies nothing.
- Brief/push admission does not depend on structure ratification:
  suggested commitments already enter brief admission and the push
  plan scheduler (CZ2) hedged as unconfirmed. This tier only
  supplies the missing obligation rows the remote lane would have
  supplied; every downstream wall (attribution quarantine,
  sensitive naming, suppression, caps, quiet hours) is untouched.
- Runs only where the remote extraction lane is not actually
  serving the owner: never-ratified, switched off, env hard-off,
  or ratified-but-no-model-configured (abstaining). A ratified,
  configured owner keeps the model path alone -- no double minting,
  no behaviour change on the ratified path.
- Walls kept: self captures only (unknown/other subject never
  mints), non-processable/private captures skipped, cancelled/
  superseded/cc-only/other-person lines never rescue (reader
  guards), terminal twins never resurrect, an accepted card
  blocks a twin mint, and a rejected/dismissed card vetoes one
  (fresh evidence may re-ask; it may not override a no).
- FH (c33 cold shapes): a *pending* provisional card no longer
  blocks the mint. c33 proved the assumption false -- the card
  briefs hedged but has no push rung and, for sensitive titles,
  no grant-brief naming at all, so "card-owned" meant dropped
  (union notes email+teams) / provisional-not-committed
  (overtime form). The local tier now mints the hedged
  ``suggested`` twin beside the pending card (brief/push dedupe
  card vs twin; card accept promotes the twin, never doubles),
  and reads pending obligation cards directly, which is how
  capture-less source types (teams/discord/banking ingest
  claims) reach local protection without minting from raw
  unknown-subject events.
- FH sensitive titles (DL): the egress screen no longer
  withholds the local row. Nothing leaves the machine, so the
  row mints owner-only annotated (``owner_only`` /
  ``broadcast_safe: False``); grant brief counts it due-soon
  without naming, push counts it without naming, and only the
  owner's own surfaces name it hedged. Unratified sensitive
  work is never named to a grant or a lock screen.
- Ledger honesty: one content-free ``local_protection`` audit row
  per sweep that minted or withheld something, counts only. Zero
  ``model_egress`` rows: nothing left the machine, and the egress
  ledger must not claim otherwise (EN kind truth).
"""

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment

LOCAL_SOURCE = "local_protection"
# Wider than the model sweep's 72h: the cold user may not open the
# app for days, and a capture from last week due tomorrow is exactly
# the S1 this tier exists for. Dedupe makes re-scans idempotent.
LOCAL_WINDOW_DAYS = 14
LOCAL_SWEEP_LIMIT = 100
_MAX_PAST_DAYS = 7
_MAX_FUTURE_DAYS = 365


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def extraction_lane_serving(
        session: AsyncSession, owner_id: uuid.UUID) -> bool:
    """True only when remote extraction will actually run for owner.

    Enabled-but-no-model is abstaining, not serving (DI on_no_key):
    the local tier carries those owners too, labelled as such.
    """
    from app.services.model_lanes import lane_enabled, lane_model_configured

    if not await lane_enabled(session, owner_id, "capture_extraction"):
        return False
    return lane_model_configured("capture_extraction")


def _candidates(capture: Capture) -> list[dict[str, Any]]:
    """Verbatim dated obligations from one capture, deduped.

    Two existing guarded deterministic readers, no new judgment:
    rescue_obligations (explicit-date due lines, EN/FR) and
    dated_lines (due-phrase / assessment-on-date lines resolved by
    date_phrases). A line either reader's guards reject stays out.
    """
    from app.services.abstention import obligation_like, rescue_obligations
    from app.services.local_ocr import dated_lines
    from app.services.textnorm import canonical_key

    text = (capture.text_content or "").strip()
    if not text:
        return []
    anchor = (capture.captured_at.date() if capture.captured_at
              else _now().date())
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(title: str, due: date, line: str) -> None:
        title = " ".join(title.split()).strip(" \t:;-\u2013\u2014")
        # FH: the two readers title the same email line differently
        # (rescue "X", dated_lines "Reminder: X is"); without this
        # convergence the variant bypasses card identity/veto and
        # double-mints. Format cleanup only, never invented words.
        title = re.sub(r"^(?:reminder|subject|re|fwd?)\s*:\s*", "",
                       title, flags=re.IGNORECASE).strip()
        title = re.sub(r"\s+is$", "", title, flags=re.IGNORECASE)
        if len(title) < 3 or len(title.split()) > 14:
            return
        # dated_lines has no other-person guard (rescue does):
        # "Maya's portfolio due ..." is not the owner's obligation,
        # and a cancelled/completed line never mints either way.
        if re.match(
                r"(?:[^\W\d_][^\W\d_'\u2019-]*)?\s*"
                r"[^\W\d_][^\W\d_'\u2019-]*['\u2019]s\s+\w", title) \
                or re.search(
                    r"\b(?:cancelled|canceled|completed|done|"
                    r"finished|no longer)\b", line, re.IGNORECASE):
            return
        key = (canonical_key(title), due.isoformat())
        if key in seen:
            return
        seen.add(key)
        out.append({"title": title, "due_date": due.isoformat(),
                    "line": line[:400]})

    for item in rescue_obligations(
            [line for line in text.splitlines()
             if len(line.strip()) >= 8 and obligation_like(line.strip())],
            anchor=anchor, context=text):
        add(item["title"], date.fromisoformat(item["due_date"]),
            item["line"])
    observed = capture.captured_at or _now()
    for quote, title, expression in dated_lines(
            text, observed, capture.timezone or "UTC"):
        from app.services.date_phrases import (
            local_due_date,
            resolve_obligation_deadline_detailed,
        )

        resolution = resolve_obligation_deadline_detailed(
            expression, observed_at=observed,
            timezone_name=capture.timezone or "UTC",
            evidence_quote=quote)
        due_text = local_due_date(resolution)
        if not due_text or resolution.status not in {
                "resolved", "ambiguous"}:
            continue
        add(title, date.fromisoformat(due_text), quote)
    # Same title, two dates = moved deadline the regex cannot
    # adjudicate (rescue rule): mint neither reading.
    by_title: dict[str, set[str]] = {}
    for item in out:
        by_title.setdefault(canonical_key(item["title"]), set()).add(
            item["due_date"])
    return [item for item in out
            if len(by_title[canonical_key(item["title"])]) == 1]


async def _card_vetoed(
        session: AsyncSession, owner_id: uuid.UUID, *,
        title: str, due: str) -> bool:
    """Owner already said no to this subject: never mint past it."""
    from app.services.inbox import obligation_card_facts, same_obligation_subject

    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        col(ReviewItem.kind).in_(
            ["source_obligation", "commitment_acceptance",
             "reader_abstention"]),
        col(ReviewItem.status).in_(["rejected", "dismissed"]),
    ))).scalars())
    for row in rows:
        facts = obligation_card_facts(row)
        if facts and same_obligation_subject(facts[0], facts[1], title, due):
            return True
    return False


async def _mint_candidate(
        session: AsyncSession, *, owner_id: uuid.UUID,
        title: str, due: date, line: str, now: datetime,
        capture: Capture | None = None,
        card: ReviewItem | None = None,
        twins: list[Commitment]) -> str:
    """One hedged suggested mint, or the wall that stopped it.

    FH: a pending provisional card is linked, not obeyed as a
    blocker -- the twin is the brief/push rung the card lacks.
    An accepted card still blocks (tracked work owns surfacing),
    a rejected/dismissed card vetoes, terminal twins never
    resurrect, and sensitive titles mint owner-only (DL).
    """
    from app.services.amendments import owner_sensitive_annotation
    from app.services.commitments import (
        commitment_capture_ids,
        commitment_local_due_date,
        obligation_identity_match,
    )
    from app.services.inbox import find_obligation_card_owner

    if not (now.date() - timedelta(days=_MAX_PAST_DAYS) <= due
            <= now.date() + timedelta(days=_MAX_FUTURE_DAYS)):
        return "out_of_window"
    due_text = due.isoformat()
    subject_id = capture.subject_id if capture is not None else None
    if any(
        obligation_identity_match(
            twin.title, commitment_local_due_date(twin),
            title, due_text,
            shared_source=bool(capture) and str(capture.id)
            in commitment_capture_ids(twin))
        and not (twin.subject_id is not None
                 and twin.subject_id != subject_id)
        for twin in twins
    ):
        return "already_tracked"
    # FI x FH: a closure tombstone blocks the twin on both mint
    # paths. Capture evidence keeps its timestamp (post-closure
    # evidence is a new cycle); a pending card carries no trusted
    # evidence time here, so it matches on subject alone -- a
    # legacy pre-closure card must not resurrect cancelled work
    # as a suggested twin after the announcement.
    from app.services.inbox import closure_retired_subject

    if await closure_retired_subject(
            session, owner=owner_id, title=title,
            evidence_at=capture.captured_at
            if capture is not None else None):
        return "already_tracked"
    if await _card_vetoed(session, owner_id, title=title, due=due_text):
        return "card_vetoed"
    owner_card = card
    if owner_card is None:
        owner_card = await find_obligation_card_owner(
            session, owner=owner_id, title=title, due=due_text,
            capture_id=capture.id if capture is not None else None)
    if owner_card is not None and owner_card.status == "accepted":
        return "card_owned"
    annotation = owner_sensitive_annotation(title)
    ref = (f"capture:{capture.id}" if capture is not None
           else f"card:{owner_card.id}" if owner_card is not None
           else "local")
    mapping_key = f"fa-local:{ref}:{title.casefold()}:{due_text}"
    if any(twin.mapping_key == mapping_key for twin in twins):
        return "already_tracked"
    data: dict[str, Any] = {
        "due_date": due_text, "source": LOCAL_SOURCE,
        "quote": line[:400], "hedged": True,
        "extraction": {"method": "deterministic_local",
                       "egress": "none",
                       "ratification_required": False},
        **annotation}
    if capture is not None:
        data["capture_id"] = str(capture.id)
        data["capture_ids"] = [str(capture.id)]
    if owner_card is not None:
        # Provisional twin: the card stays the owner's decision;
        # accepting it promotes this row (confirm_source_obligation
        # confident-match), rejecting it retires it in the sweep.
        data["provisional_card_id"] = str(owner_card.id)
        data["provisional_card_twin"] = True
    row = Commitment(
        owner_user_id=owner_id, title=title,
        # Suggested, never planned: local extraction commits only
        # the verbatim date reading; the owner still ratifies the
        # obligation. Silence ratifies nothing.
        status="suggested",
        due_at=datetime.combine(due, datetime.min.time()),
        mapping_key=mapping_key, data=data)
    session.add(row)
    twins.append(row)
    return "sensitive_owner_only" if annotation else "minted"


async def _twins(session: AsyncSession,
                 owner_id: uuid.UUID) -> list[Commitment]:
    return list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(
            ["suggested", "planned", "in_progress",
             "completed", "cancelled"])))).scalars())


async def _mint_for_capture(
        session: AsyncSession, capture: Capture, *,
        now: datetime) -> dict[str, int]:
    counts = {"minted": 0, "already_tracked": 0, "card_owned": 0,
              "card_vetoed": 0, "sensitive_owner_only": 0,
              "out_of_window": 0}
    owner_id = capture.user_id
    assert owner_id is not None
    twins = await _twins(session, owner_id)
    for item in _candidates(capture):
        outcome = await _mint_candidate(
            session, owner_id=owner_id, title=item["title"],
            due=date.fromisoformat(item["due_date"]),
            line=item["line"], now=now, capture=capture, twins=twins)
        if outcome == "sensitive_owner_only":
            counts["minted"] += 1
            counts["sensitive_owner_only"] += 1
        else:
            counts[outcome] += 1
    if counts["minted"]:
        await session.flush()
    return counts


async def _mint_for_pending_cards(
        session: AsyncSession, *, now: datetime,
        serving: dict[uuid.UUID, bool],
        limit: int = LOCAL_SWEEP_LIMIT) -> dict[str, int]:
    """FH provisional/source-type lane.

    Pending obligation cards are already-gated verbatim dated
    assertions -- including capture-less teams/discord/banking
    ingest claims the capture reader can never see. Mint the
    hedged suggested twin so brief/push admission has a row;
    the card itself stays pending and unratified. Guards mirror
    provisional surfacing: cancellation/conflict/moved-deadline
    cards, partitioned/other-subject captures, and cards whose
    due date is not a plain resolved date never mint.
    """
    from app.services.context import capture_processable
    from app.services.inbox import obligation_card_facts

    counts = {"minted": 0, "already_tracked": 0, "card_owned": 0,
              "card_vetoed": 0, "sensitive_owner_only": 0,
              "out_of_window": 0, "cards": 0, "skipped_wall": 0,
              "retired": 0}
    cards = list((await session.execute(
        select(ReviewItem).where(
            col(ReviewItem.kind).in_(
                ["source_obligation", "reader_abstention"]),
            ReviewItem.status == "pending",
        ).order_by(col(ReviewItem.created_at).asc()).limit(limit)
    )).scalars())
    twins_by_owner: dict[uuid.UUID, list[Commitment]] = {}
    for card in cards:
        owner_id = card.user_id
        if owner_id not in serving:
            serving[owner_id] = await extraction_lane_serving(
                session, owner_id)
        if serving[owner_id]:
            continue
        payload = card.payload or {}
        if (payload.get("cancellation") or payload.get("reinstatement")
                or payload.get("moved_deadline")
                or payload.get("conflicting_claim_ids")
                or payload.get("attribution_quarantined")):
            counts["skipped_wall"] += 1
            continue
        facts = obligation_card_facts(card)
        if facts is None or not facts[1]:
            continue
        try:
            due = date.fromisoformat(str(facts[1])[:10])
        except ValueError:
            continue
        capture = None
        if card.capture_id is not None:
            capture = await session.get(Capture, card.capture_id)
            if capture is not None and (
                    capture.user_id != owner_id
                    or capture.subject_kind != "self"
                    or capture.subject_id is not None
                    or not capture_processable(capture)):
                counts["skipped_wall"] += 1
                continue
        if owner_id not in twins_by_owner:
            twins_by_owner[owner_id] = await _twins(session, owner_id)
        quote = str(payload.get("obligation_quote")
                    or (payload.get("obligation") or {}).get("quote")
                    or card.summary or facts[0])
        outcome = await _mint_candidate(
            session, owner_id=owner_id, title=facts[0], due=due,
            line=quote, now=now, capture=capture, card=card,
            twins=twins_by_owner[owner_id])
        counts["cards"] += 1
        if outcome in ("minted", "sensitive_owner_only"):
            by_owner = counts.setdefault("minted_by_owner", {})
            by_owner[str(owner_id)] = by_owner.get(str(owner_id), 0) + 1
        if outcome == "sensitive_owner_only":
            counts["minted"] += 1
            counts["sensitive_owner_only"] += 1
        else:
            counts[outcome] += 1
    # A decided-no card retires its provisional twin: the owner's
    # rejection must not leave a hedged row naming the work.
    decided = list((await session.execute(select(ReviewItem).where(
        col(ReviewItem.status).in_(["rejected", "dismissed"]),
        col(ReviewItem.kind).in_(
            ["source_obligation", "reader_abstention"]),
    ))).scalars())
    decided_ids = {str(card.id) for card in decided}
    if decided_ids:
        rows = list((await session.execute(select(Commitment).where(
            Commitment.status == "suggested"))).scalars())
        for row in rows:
            data = row.data or {}
            if (data.get("source") == LOCAL_SOURCE
                    and str(data.get("provisional_card_id") or "")
                    in decided_ids):
                row.status = "cancelled"
                row.data = {**data, "retired_by_card_decision": True}
                session.add(row)
                counts["retired"] += 1
    if counts["minted"] or counts["retired"]:
        await session.flush()
    return counts


async def local_protection_sweep(
        session: AsyncSession, *, now: datetime | None = None,
        limit: int = LOCAL_SWEEP_LIMIT) -> dict[str, Any]:
    """Scheduler/harness entry, beside the model extraction sweep.

    Caller commits. Owners the remote lane serves are skipped
    untouched; everyone else gets deterministic local extraction
    with zero model calls and zero egress rows.
    """
    from app.services.context import capture_processable

    moment = now or _now()
    captures = list((await session.execute(
        select(Capture).where(
            col(Capture.user_id).is_not(None),
            col(Capture.kind).in_(["note", "photo", "scan", "file"]),
            col(Capture.text_content).is_not(None),
            Capture.captured_at >= moment - timedelta(
                days=LOCAL_WINDOW_DAYS),
            col(Capture.status).in_(
                ["ready", "partially_ready", "awaiting_review"]),
        ).order_by(col(Capture.captured_at).asc()).limit(limit)
    )).scalars())
    totals = {"captures": 0, "owners": 0, "minted": 0,
              "already_tracked": 0, "card_owned": 0, "card_vetoed": 0,
              "sensitive_owner_only": 0, "out_of_window": 0,
              "provisional_cards": 0, "retired": 0,
              "skipped_lane_serving": 0, "skipped_wall": 0}
    serving: dict[uuid.UUID, bool] = {}
    per_owner: dict[uuid.UUID, dict[str, int]] = {}
    for capture in captures:
        owner_id = capture.user_id
        assert owner_id is not None
        if owner_id not in serving:
            serving[owner_id] = await extraction_lane_serving(
                session, owner_id)
        if serving[owner_id]:
            totals["skipped_lane_serving"] += 1
            continue
        if capture.subject_kind != "self" \
                or not capture_processable(capture):
            totals["skipped_wall"] += 1
            continue
        counts = await _mint_for_capture(session, capture, now=moment)
        totals["captures"] += 1
        slot = per_owner.setdefault(owner_id, {
            "captures": 0, "minted": 0, "sensitive_owner_only": 0})
        slot["captures"] += 1
        slot["minted"] += counts["minted"]
        slot["sensitive_owner_only"] += counts["sensitive_owner_only"]
        for key in ("minted", "already_tracked", "card_owned",
                    "card_vetoed", "sensitive_owner_only",
                    "out_of_window"):
            totals[key] += counts[key]
    # FH: pending provisional cards (incl. capture-less ingest
    # source types) get their hedged suggested twin here.
    card_counts = await _mint_for_pending_cards(
        session, now=moment, serving=serving, limit=limit)
    totals["provisional_cards"] = card_counts["cards"]
    totals["retired"] = card_counts["retired"]
    totals["skipped_wall"] += card_counts["skipped_wall"]
    for key in ("minted", "already_tracked", "card_owned",
                "card_vetoed", "sensitive_owner_only", "out_of_window"):
        totals[key] += card_counts[key]
    for owner_text, minted in (
            card_counts.get("minted_by_owner") or {}).items():
        slot = per_owner.setdefault(uuid.UUID(owner_text), {
            "captures": 0, "minted": 0, "sensitive_owner_only": 0})
        slot["minted"] += minted
    totals["owners"] = len(per_owner)
    if per_owner:
        from app.services.audit import record_audit

        for owner_id, slot in per_owner.items():
            if slot["minted"]:
                await record_audit(
                    session, owner_user_id=owner_id,
                    actor_type="system", action="local_protection",
                    target_type="capture_extraction",
                    detail={"purpose": "local_obligation_extraction",
                            "egress": "none", "model_calls": 0,
                            **slot})
    return totals


async def local_protection_evidence(
        session: AsyncSession, owner_id: uuid.UUID, *,
        now: datetime | None = None) -> dict[str, Any]:
    """Counts the consent ask leads with: what local already found.

    Content-free counts only; titles stay in brief/Inbox surfaces
    that already own naming walls.
    """
    moment = now or _now()
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(
            ["suggested", "planned", "in_progress"])))).scalars())
    local = [row for row in rows
             if (row.data or {}).get("source") == LOCAL_SOURCE]
    due_soon = 0
    for row in local:
        due_text = str((row.data or {}).get("due_date") or "")
        try:
            due = date.fromisoformat(due_text)
        except ValueError:
            continue
        if moment.date() - timedelta(days=_MAX_PAST_DAYS) <= due \
                <= moment.date() + timedelta(days=7):
            due_soon += 1
    return {"local_obligations_tracked": len(local),
            "local_due_within_7d": due_soon,
            "egress": "none", "model_calls": 0}
