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
  mints), non-processable/private captures skipped, sensitive-
  category lines withheld (counted, never named), cancelled/
  superseded/cc-only/other-person lines never rescue (reader
  guards), terminal twins never resurrect, a pending/accepted
  obligation card already owning the subject blocks a twin mint
  (the provisional card path already protects it).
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


async def _mint_for_capture(
        session: AsyncSession, capture: Capture, *,
        now: datetime) -> dict[str, int]:
    from app.services.commitments import (
        commitment_capture_ids,
        commitment_local_due_date,
        obligation_identity_match,
    )
    from app.services.egress_ledger import sensitive_egress_decision
    from app.services.inbox import find_obligation_card_owner

    counts = {"minted": 0, "already_tracked": 0, "card_owned": 0,
              "sensitive_withheld": 0, "out_of_window": 0}
    owner_id = capture.user_id
    assert owner_id is not None
    twins = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(
            ["suggested", "planned", "in_progress",
             "completed", "cancelled"])))).scalars())
    for item in _candidates(capture):
        due = date.fromisoformat(item["due_date"])
        if not (now.date() - timedelta(days=_MAX_PAST_DAYS) <= due
                <= now.date() + timedelta(days=_MAX_FUTURE_DAYS)):
            counts["out_of_window"] += 1
            continue
        detected, _blocked = sensitive_egress_decision(
            [item["line"]], None)
        if detected:
            # No egress happens here, but naming is the wall that
            # matters: a sensitive-category line is never turned
            # into a brief/push title without the owner's consent
            # machinery. Counted, never silent.
            counts["sensitive_withheld"] += 1
            continue
        if any(
            obligation_identity_match(
                twin.title, commitment_local_due_date(twin),
                item["title"], item["due_date"],
                shared_source=str(capture.id)
                in commitment_capture_ids(twin))
            and not (
                twin.subject_id is not None
                and twin.subject_id != capture.subject_id)
            for twin in twins
        ):
            counts["already_tracked"] += 1
            continue
        # FI: pre-closure evidence re-scanned after the closure
        # announcement mints no suggested row for cancelled work.
        from app.services.inbox import closure_retired_subject

        if await closure_retired_subject(
                session, owner=owner_id, title=item["title"],
                evidence_at=capture.captured_at):
            counts["already_tracked"] += 1
            continue
        card_owner = await find_obligation_card_owner(
            session, owner=owner_id, title=item["title"],
            due=item["due_date"], capture_id=capture.id)
        if card_owner is not None:
            # A pending/accepted card already asks this subject and
            # the provisional escalation path already briefs/pushes
            # it hedged. Minting a suggested twin would double it.
            counts["card_owned"] += 1
            continue
        mapping_key = (
            f"fa-local:{capture.id}:{item['title'].casefold()}:"
            f"{item['due_date']}")
        if any(twin.mapping_key == mapping_key for twin in twins):
            counts["already_tracked"] += 1
            continue
        row = Commitment(
            owner_user_id=owner_id, title=item["title"],
            # Suggested, never planned: local extraction commits
            # only the verbatim date reading; the owner still
            # ratifies the obligation. Silence ratifies nothing.
            status="suggested",
            due_at=datetime.combine(due, datetime.min.time()),
            mapping_key=mapping_key,
            data={"due_date": item["due_date"],
                  "source": LOCAL_SOURCE,
                  "capture_id": str(capture.id),
                  "capture_ids": [str(capture.id)],
                  "quote": item["line"],
                  "hedged": True,
                  "extraction": {"method": "deterministic_local",
                                 "egress": "none",
                                 "ratification_required": False}})
        session.add(row)
        twins.append(row)
        counts["minted"] += 1
    if counts["minted"]:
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
            col(Capture.kind).in_(["note", "photo", "scan"]),
            col(Capture.text_content).is_not(None),
            Capture.captured_at >= moment - timedelta(
                days=LOCAL_WINDOW_DAYS),
            col(Capture.status).in_(
                ["ready", "partially_ready", "awaiting_review"]),
        ).order_by(col(Capture.captured_at).asc()).limit(limit)
    )).scalars())
    totals = {"captures": 0, "owners": 0, "minted": 0,
              "already_tracked": 0, "card_owned": 0,
              "sensitive_withheld": 0, "out_of_window": 0,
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
            "captures": 0, "minted": 0, "sensitive_withheld": 0})
        slot["captures"] += 1
        slot["minted"] += counts["minted"]
        slot["sensitive_withheld"] += counts["sensitive_withheld"]
        for key in ("minted", "already_tracked", "card_owned",
                    "sensitive_withheld", "out_of_window"):
            totals[key] += counts[key]
    totals["owners"] = len(per_owner)
    if per_owner:
        from app.services.audit import record_audit

        for owner_id, slot in per_owner.items():
            if slot["minted"] or slot["sensitive_withheld"]:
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
