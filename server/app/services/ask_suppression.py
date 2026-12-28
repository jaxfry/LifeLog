"""EE suppression producers: BR verdicts + live decided state.

EA derived suppression reasons in the planner, but no producer
ever fed them (c28: suppressed 0/0/0/0, ignorer piles 59/46):

- ``answered_by_data`` payload markers were stamped by nobody.
  The BR answered-checker ran only inside ask generation, on
  candidates, pre-creation -- pending cards from every other
  generator (det/llm structure, merge, obligation, claim) were
  never re-checked as data accumulated, so an ask the data
  answered on day 3 still sat in the pile on day 14.
- ``already_<state>`` read ``payload.state``, which
  proposal_card/model_layer payloads do not carry. Decided
  state lives on the structure/entity/commitment/claim rows;
  a twin card (llm vs det same proposal) stayed pending after
  its sibling was ratified/rejected.

This module is the producer half. ``live_decided_reasons``
resolves already-decided from live rows at plan time (bulk
queries, no model). ``sweep_answered_suppression`` runs the BR
checker over the pending pile nightly and stamps
``payload.answered_check`` verdicts the planner reads; a
checker failure/missing verdict stamps nothing and suppresses
nothing (pending asks are already visible -- hiding them on a
checker outage would silently shrink the pile), and the sweep
accounting says checked/answered/unchecked honestly.
Attribution and named-S1 are never checked or suppressed.
Suppressed-topic/sensitive cards never reach the checker.

FV: ``sweep_ask_decay`` is the deterministic forgiveness half.
Planner suppression/decay was presentation only, so moot and
stale rows warehoused as pending forever (aged p1: 5 answered
rows still pending at d90; ignorer pile 42/31). The sweep
withdraws forgiven (age x confidence tiers in ask_quality) and
moot (answered/already-decided/expired past grace) rows as
accounted system dismissals -- subject undecided, silence
ratifies/merges nothing, re-ask only after cooldown or on new
evidence. No model, no egress: it runs nightly whether or not
any model lane is enabled (defaults-off must not warehouse debt).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.logger import get_logger
from app.models.claims import EntityMention, MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.kernel import Entity
from app.services.ask_quality import (
    MOOT_GRACE_DAYS,
    REASK_COOLDOWN_DAYS,
    answered_by_data,
    confidence_of,
    decay_exempt,
    forgiveness_reason,
    never_suppressed,
    suppression_reason,
    unlock_score,
)

logger = get_logger(__name__)

# One batch call per owner per night; oldest first. The remainder
# is reported unchecked, never silently assumed unanswered.
SWEEP_LIMIT = 80
# Verdict JSON for a whole 59-pile would overflow the checker's
# output budget; chunk the batch, one call per chunk.
SWEEP_CHUNK = 40  # GN: was 25; summary amortized, budget 768
# A False verdict ages: data that answers the ask may land later.
RECHECK_AFTER_DAYS = 7

_STRUCTURE_DECIDED = frozenset({
    "ratified", "rejected", "merged", "split", "withdrawn", "ended",
})
# For a merge/conflict pair, ratified sides are the live question
# (EB duplicate areas); only gone sides make the card moot.
_PAIR_STRUCTURE_GONE = frozenset({
    "rejected", "merged", "split", "withdrawn", "ended",
})
_CLAIM_DECIDED = frozenset({"accepted", "rejected", "superseded"})


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _payload(item: ReviewItem) -> dict:
    return item.payload or {}


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _pair_side_ids(item: ReviewItem) -> list[uuid.UUID]:
    payload = _payload(item)
    ids = []
    for key in ("left_id", "right_id", "survivor_id", "merged_id"):
        parsed = _uuid_or_none(payload.get(key))
        if parsed is not None:
            ids.append(parsed)
    pair_key = str(payload.get("pair_key") or "")
    parts = pair_key.split(":")
    if len(parts) == 3:
        for part in parts[1:]:
            parsed = _uuid_or_none(part)
            if parsed is not None and parsed not in ids:
                ids.append(parsed)
    return ids


async def live_decided_reasons(
        session: AsyncSession, owner_id: uuid.UUID,
        items: list[ReviewItem], *, now: datetime | None = None,
) -> dict[str, str]:
    """{item_id: already_* reason} from live rows, bulk-loaded.

    Only moot decisions: the thing asked about was ratified,
    rejected, merged, resolved, completed or superseded through
    another card/path. Anything ambiguous stays live.
    """
    moment = now or _now()
    pending = [i for i in items
               if not never_suppressed(i, now=moment)]
    if not pending:
        return {}

    structure_ids: set[uuid.UUID] = set()
    entity_ids: set[uuid.UUID] = set()
    commitment_ids: set[uuid.UUID] = set()
    mention_ids: set[uuid.UUID] = set()
    claim_ids: set[uuid.UUID] = set()
    twin_keys: set[tuple[str, str]] = set()
    for item in pending:
        payload = _payload(item)
        if item.source_type == "inferred_structure":
            structure_ids.add(item.source_id)
        parsed = _uuid_or_none(payload.get("structure_id"))
        if parsed is not None:
            structure_ids.add(parsed)
        if item.source_type == "model_layer" and payload.get("label"):
            twin_keys.add((str(payload.get("structure_kind") or ""),
                           str(payload["label"]).casefold()))
        candidate_id = str(payload.get("candidate_id") or "")
        if candidate_id.startswith("structure:"):
            parsed = _uuid_or_none(candidate_id.split(":", 1)[1])
            if parsed is not None:
                structure_ids.add(parsed)
        elif candidate_id.startswith("commitment-date:"):
            parsed = _uuid_or_none(candidate_id.split(":", 1)[1])
            if parsed is not None:
                commitment_ids.add(parsed)
        for side_id in _pair_side_ids(item):
            structure_ids.add(side_id)
            entity_ids.add(side_id)
            commitment_ids.add(side_id)
        parsed = _uuid_or_none(payload.get("commitment_id"))
        if parsed is not None:
            commitment_ids.add(parsed)
        if item.source_type == "commitment":
            commitment_ids.add(item.source_id)
        if item.source_type == "entity_mention":
            mention_ids.add(item.source_id)
        if item.source_type == "memory_claim":
            claim_ids.add(item.source_id)
        parsed = _uuid_or_none(payload.get("claim_id"))
        if parsed is not None:
            claim_ids.add(parsed)

    async def _load(model, ids, owner_field=None):
        if not ids:
            return {}
        rows = list((await session.execute(
            select(model).where(col(model.id).in_(list(ids)))
        )).scalars())
        return {row.id: row for row in rows
                if owner_field is None
                or getattr(row, owner_field) == owner_id}

    structures = await _load(
        InferredStructure, structure_ids, "owner_user_id")
    entities = await _load(Entity, entity_ids, "owner_user_id")
    commitments = await _load(
        Commitment, commitment_ids, "owner_user_id")
    mentions = await _load(
        EntityMention, mention_ids, "owner_user_id")
    claims = await _load(MemoryClaim, claim_ids, "owner_user_id")

    twin_decided: dict[tuple[str, str], str] = {}
    twin_label_decided: dict[str, str] = {}
    if twin_keys:
        rows = list((await session.execute(select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id,
            col(InferredStructure.state).in_(list(_STRUCTURE_DECIDED)),
        ))).scalars())
        for row in rows:
            key = (str(row.kind), str(row.label).casefold())
            if key in twin_keys:
                twin_decided.setdefault(key, row.state)
            # EY: kind vocabulary shifts between generators (model
            # role vs det education "Westbrook Secondary"); an
            # exact-label twin the owner ratified/rejected under
            # any kind already decided this subject. Only those
            # two verdicts -- merged/withdrawn stay ambiguous.
            if row.state in {"ratified", "rejected"}:
                twin_label_decided.setdefault(
                    str(row.label).strip().casefold(), row.state)

    from app.services.merge_adjudication import known_different_keys

    known_different = await known_different_keys(session, owner_id)

    reasons: dict[str, str] = {}
    for item in pending:
        payload = _payload(item)
        reason: str | None = None

        pair_key = str(payload.get("pair_key") or "")
        if pair_key and pair_key in known_different:
            # Owner (or a decided twin card) already said these
            # are different; this pending copy is moot.
            reason = "already_known_different"

        if reason is None and item.source_type == "inferred_structure":
            structure = structures.get(item.source_id)
            if structure is not None:
                if structure.state in _STRUCTURE_DECIDED:
                    reason = f"already_{structure.state}"
                elif structure.state == "dormant" and \
                        payload.get("ask_class") != "dormant_reask":
                    reason = "already_dormant"
                elif structure.superseded_by is not None:
                    reason = "already_superseded"

        if reason is None and item.source_type == "model_layer":
            key = (str(payload.get("structure_kind") or ""),
                   str(payload.get("label") or "").casefold())
            state = twin_decided.get(key) or twin_label_decided.get(
                str(payload.get("label") or "").strip().casefold())
            if state:
                # Same (kind, label) proposal the planner dedupes
                # as one card was decided via its det twin (EY:
                # or exact label under a shifted kind).
                reason = f"already_{state}"

        if reason is None and payload.get("candidate_id"):
            candidate_id = str(payload["candidate_id"])
            kind, _, raw = candidate_id.partition(":")
            parsed = _uuid_or_none(raw)
            if kind == "structure" and parsed in structures:
                state = structures[parsed].state
                if state in _STRUCTURE_DECIDED:
                    reason = f"already_{state}"
            elif kind == "commitment-date" and parsed in commitments:
                status = commitments[parsed].status
                if status in {"completed", "cancelled"}:
                    reason = f"already_{status}"

        if reason is None and pair_key:
            for side_id in _pair_side_ids(item):
                structure = structures.get(side_id)
                if structure is not None and (
                        structure.state in _PAIR_STRUCTURE_GONE
                        or structure.superseded_by is not None):
                    reason = f"already_{structure.state}" \
                        if structure.state in _PAIR_STRUCTURE_GONE \
                        else "already_superseded"
                    break
                entity = entities.get(side_id)
                if entity is not None and entity.is_superseded:
                    reason = "already_merged" \
                        if entity.superseded_by in _pair_side_ids(item) \
                        else "already_superseded"
                    break
                commitment = commitments.get(side_id)
                if commitment is not None and (
                        commitment.status in {"completed", "cancelled"}
                        or commitment.superseded_by is not None):
                    reason = f"already_{commitment.status}" \
                        if commitment.status in {
                            "completed", "cancelled"} \
                        else "already_superseded"
                    break

        if reason is None and item.kind == "entity_merge":
            for key in ("merged_id", "survivor_id"):
                parsed = _uuid_or_none(payload.get(key))
                entity = entities.get(parsed) if parsed else None
                if entity is not None and entity.is_superseded:
                    survivor = _uuid_or_none(payload.get("survivor_id"))
                    reason = "already_merged" \
                        if entity.superseded_by == survivor \
                        else "already_superseded"
                    break

        if reason is None and item.source_type == "entity_mention":
            mention = mentions.get(item.source_id)
            if mention is not None and (
                    mention.resolved_entity_id is not None
                    or mention.resolution_status in {
                        "resolved", "rejected"}):
                reason = "already_resolved"

        if reason is None and item.source_type == "memory_claim" \
                and item.kind not in {"source_obligation",
                                      "commitment_acceptance"}:
            # FD: an accepted claim is the *precondition* for a
            # source_obligation ask (track this?), not its decision;
            # EE suppression ate those cards from the inbox (12
            # full-suite reds since int29). Claim-decided mootness
            # applies to claim_confirmation/memory_proposal asks.
            claim = claims.get(item.source_id)
            if claim is not None:
                if claim.reconciliation_status in _CLAIM_DECIDED:
                    reason = f"already_{claim.reconciliation_status}"
                elif claim.invalidated_at is not None:
                    reason = "already_invalidated"

        if reason is None:
            commitment = None
            parsed = _uuid_or_none(payload.get("commitment_id"))
            if parsed is not None:
                commitment = commitments.get(parsed)
            elif item.source_type == "commitment":
                commitment = commitments.get(item.source_id)
            if commitment is not None:
                if commitment.status in {"completed", "cancelled"}:
                    reason = f"already_{commitment.status}"
                elif commitment.superseded_by is not None:
                    reason = "already_superseded"
                elif item.kind == "commitment_acceptance" and \
                        commitment.status in {"planned", "in_progress"}:
                    # Acceptance already happened through a twin;
                    # a source_obligation card for a planned
                    # commitment is still the live ask, so this
                    # branch is acceptance-kind only.
                    reason = "already_accepted"

        if reason is not None:
            reasons[str(item.id)] = reason
    return reasons


def _check_stamp(item: ReviewItem) -> dict | None:
    check = _payload(item).get("answered_check")
    return check if isinstance(check, dict) else None


def _recently_checked(item: ReviewItem, moment: datetime) -> bool:
    check = _check_stamp(item)
    if not check or not isinstance(check.get("verdict"), bool):
        return False
    if check["verdict"] is True:
        return True  # answered stays answered; pull-expandable
    try:
        checked_at = datetime.fromisoformat(
            str(check.get("checked_at") or ""))
    except ValueError:
        return False
    return moment - checked_at < timedelta(days=RECHECK_AFTER_DAYS)


async def sweep_answered_suppression(
        session: AsyncSession, owner_id: uuid.UUID, *,
        checker: Any | None = None,
        now: datetime | None = None,
        limit: int = SWEEP_LIMIT,
) -> dict[str, Any]:
    """BR answered-check over the pending pile; stamp verdicts.

    Returns honest accounting: eligible / checked / answered /
    unchecked (limit, fresh stamp, exempt, sensitive, suppressed
    topic, checker failure) -- a 0 answered with checked>0 is a
    finding; checked=0 names why.
    """
    moment = now or _now()
    if checker is None:
        from app.services.model_lanes import lane_enabled

        if not await lane_enabled(session, owner_id, "ask_pipeline"):
            return {"status": "disabled", "checked": 0, "answered": 0}
    items = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            ReviewItem.status == "pending",
        ).order_by(col(ReviewItem.created_at).asc())
    )).scalars())
    decided = await live_decided_reasons(
        session, owner_id, items, now=moment)

    from app.services.ask_generation import _evidence_summary
    from app.services.brief_quality import (
        load_suppression_patterns,
        matches_suppression,
    )

    patterns = await load_suppression_patterns(session, owner_id)
    skipped: dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    eligible: list[ReviewItem] = []
    for item in items:
        if never_suppressed(item, now=moment):
            skip("attribution_or_s1")
        elif str(item.id) in decided:
            skip("already_decided")
        elif answered_by_data(item):
            skip("already_answered")
        elif _payload(item).get("sensitive_category"):
            skip("sensitive")
        elif matches_suppression(
                f"{item.title} {item.summary or ''}", patterns):
            # Suppressed-topic text never reaches the checker.
            skip("suppressed_topic")
        elif _recently_checked(item, moment):
            skip("fresh_verdict")
        else:
            eligible.append(item)
    batch = eligible[:limit]
    if len(eligible) > len(batch):
        skipped["over_sweep_limit"] = len(eligible) - len(batch)

    result: dict[str, Any] = {
        "status": "complete",
        "pending_rows": len(items),
        "decided_rows": len(decided),
        "decided_by_reason": {},
        "eligible_rows": len(eligible),
        "checked": 0,
        "answered": 0,
        "unchecked_rows": len(items),
        "skipped": skipped,
        "checker_error": None,
    }
    for reason in decided.values():
        result["decided_by_reason"][reason] = \
            result["decided_by_reason"].get(reason, 0) + 1
    if not batch:
        result["unchecked_rows"] = len(items) - len(decided)
        return result

    from app.services.ask_pipeline import (
        AskCandidate,
        _checker_error_class,
        make_llm_answered_checker,
    )

    summary = await _evidence_summary(session, owner_id, patterns)
    answered_checker = checker or make_llm_answered_checker(
        session, owner_user_id=owner_id)
    answered = 0
    checked = 0
    for start in range(0, len(batch), SWEEP_CHUNK):
        chunk = batch[start:start + SWEEP_CHUNK]
        candidates = []
        for item in chunk:
            confidence = item.confidence
            p = float(confidence) if isinstance(
                confidence, (int, float)) else 0.5
            candidates.append(AskCandidate(
                id=str(item.id),
                claim=str(item.title)[:240],
                evidence=str(item.summary or "")[:240],
                why_checked="Pending ask re-checked against "
                            "current data",
                p=min(0.99, max(0.01, p)),
                unlocks=max(0.1, unlock_score(item)),
                cost_of_wrong=1.0, kind=2, form="ratify"))
        try:
            verdicts = await answered_checker(summary, candidates)
        except Exception as exc:  # checker outage hides nothing
            result["checker_error"] = _checker_error_class(exc)
            for _item in chunk:
                skip("checker_failed")
            continue
        verdicts = verdicts or {}
        for item in chunk:
            verdict = verdicts.get(str(item.id))
            if not isinstance(verdict, bool):
                skip("missing_verdict")
                continue
            checked += 1
            item.payload = {
                **_payload(item),
                "answered_check": {
                    "verdict": verdict,
                    "checked_at": moment.isoformat(),
                    "checker": "br_answered_check",
                },
            }
            session.add(item)
            if verdict:
                answered += 1
    await session.flush()
    if checked == 0 and result["checker_error"] is not None:
        result["status"] = "queued"
    elif checked == 0:
        result["status"] = "partial"
        result["checker_error"] = "answered_check_unavailable"
    if 0 < checked < len(batch):
        result["status"] = "partial"
        result["checker_error"] = result["checker_error"] or \
            "answered_check_unavailable"
    result["checked"] = checked
    result["answered"] = answered
    result["unchecked_rows"] = len(items) - len(decided) - checked
    return result


async def run_suppression_sweep_all_owners(
        session: AsyncSession, *, checker: Any | None = None,
        now: datetime | None = None,
) -> dict[str, Any]:
    """Nightly sweep for every owner with a pending pile."""
    moment = now or _now()
    if checker is None:
        from app.services.model_lanes import any_lane_enabled

        if not await any_lane_enabled(session, "ask_pipeline"):
            return {"enabled": False, "owners": 0, "failed": 0,
                    "results": {}}
    owner_ids = list((await session.execute(
        select(ReviewItem.user_id).where(
            ReviewItem.status == "pending").distinct()
    )).scalars())
    results: dict[str, Any] = {}
    failed = 0
    for owner_id in sorted(owner_ids, key=str):
        try:
            results[str(owner_id)] = await sweep_answered_suppression(
                session, owner_id, checker=checker, now=moment)
            await session.commit()
        except Exception:
            logger.exception(
                "Ask suppression sweep failed for owner %s", owner_id)
            await session.rollback()
            failed += 1
    return {"enabled": True, "owners": len(results),
            "failed": failed, "results": results}


def _moot_withdrawal_reason(item: ReviewItem, *, now: datetime,
                            decided: dict[str, str]) -> str | None:
    """Moot pending row past grace -> withdrawal reason (FV).

    Already-decided twins are moot the moment the sibling verdict
    lands (they 409 on decide); answered/expired rows get
    MOOT_GRACE_DAYS of pull-expandable suppressed visibility
    first, in case the checker/TTL was wrong.
    """
    decided_reason = decided.get(str(item.id))
    if decided_reason:
        return f"moot_{decided_reason}"
    reason = suppression_reason(item, now=now)
    if reason == "answered_by_data":
        check = _check_stamp(item) or {}
        try:
            checked_at = datetime.fromisoformat(
                str(check.get("checked_at") or ""))
        except ValueError:
            checked_at = item.created_at
        if checked_at is not None and \
                now - checked_at > timedelta(days=MOOT_GRACE_DAYS):
            return "moot_answered_by_data"
    elif reason == "expired":
        if item.expires_at is not None and \
                now - item.expires_at > timedelta(days=MOOT_GRACE_DAYS):
            return "moot_expired"
    return None


async def sweep_ask_decay(
        session: AsyncSession, owner_id: uuid.UUID, *,
        now: datetime | None = None,
) -> dict[str, Any]:
    """Withdraw forgiven/moot pending asks, accounted (FV).

    Every withdrawal stamps payload.decay {reason, at, by:
    system_not_user, age_days, confidence, reask_after} and
    dismisses only the card: structure/commitment/claim rows are
    untouched and undecided. Attribution, named S1, high
    priority, live-due and sensitive-category asks are never
    withdrawn. Fresh/high-value asks are untouched, so the
    uncapped ranked Inbox and its ratification window stay as
    DG left them; push budget is not read here at all.
    """
    moment = now or _now()
    items = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            ReviewItem.status == "pending",
        ).order_by(col(ReviewItem.created_at).asc())
    )).scalars())
    decided = await live_decided_reasons(
        session, owner_id, items, now=moment)
    withdrawn_by_reason: dict[str, int] = {}
    kept_exempt = 0
    for item in items:
        if _payload(item).get("sensitive_category") or \
                decay_exempt(item, now=moment):
            kept_exempt += 1
            continue
        reason = forgiveness_reason(item, now=moment) or \
            _moot_withdrawal_reason(item, now=moment, decided=decided)
        if reason is None:
            continue
        age_days = (moment - item.created_at).total_seconds() / 86400 \
            if item.created_at else None
        item.status = "dismissed"
        item.decided_at = moment
        item.updated_at = moment
        item.payload = {
            **_payload(item),
            "decay": {
                "reason": reason,
                "at": moment.isoformat(),
                "by": "system_not_user",
                "age_days": round(age_days, 1)
                if age_days is not None else None,
                "confidence": round(confidence_of(item), 3),
                "reask_after": (moment + timedelta(
                    days=REASK_COOLDOWN_DAYS)).isoformat(),
            },
        }
        session.add(item)
        withdrawn_by_reason[reason] = \
            withdrawn_by_reason.get(reason, 0) + 1
    withdrawn = sum(withdrawn_by_reason.values())
    if withdrawn:
        await session.flush()
    return {
        "status": "complete",
        "pending_before": len(items),
        "withdrawn": withdrawn,
        "withdrawn_by_reason": withdrawn_by_reason,
        "pending_after": len(items) - withdrawn,
        "kept_exempt": kept_exempt,
    }


async def run_ask_decay_all_owners(
        session: AsyncSession, *, now: datetime | None = None,
) -> dict[str, Any]:
    """Nightly decay sweep for every owner with a pending pile.

    Deterministic and egress-free, so unlike the BR suppression
    sweep it is not gated on a model lane being enabled.
    """
    moment = now or _now()
    owner_ids = list((await session.execute(
        select(ReviewItem.user_id).where(
            ReviewItem.status == "pending").distinct()
    )).scalars())
    results: dict[str, Any] = {}
    failed = 0
    for owner_id in sorted(owner_ids, key=str):
        try:
            results[str(owner_id)] = await sweep_ask_decay(
                session, owner_id, now=moment)
            await session.commit()
        except Exception:
            logger.exception(
                "Ask decay sweep failed for owner %s", owner_id)
            await session.rollback()
            failed += 1
    return {"enabled": True, "owners": len(results),
            "failed": failed, "results": results}
