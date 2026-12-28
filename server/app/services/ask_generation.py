"""BU ask-pipeline generator: honest P/unlock/cost or abstain (BR owed).

BR shipped selection (suppression -> answered-check -> value rank ->
lint -> cap) but no generator, because no site emitted P/unlock/cost
and inventing that metadata at card creation is exactly the dishonest
move BK warns about. This generator therefore derives every number
from a stated evidence source, records the provenance beside the ask,
and *abstains* (no candidate, counted reason) when a number has no
source:

- Inferred structures (proposed/candidate): P = the deterministic
  pipeline's ``existence_confidence`` (only when strictly inside
  (0, 1) with >=2 evidence days; a 0/1 or single-day score is not a
  probability worth ranking on). Unlocks = distinct source kinds
  whose scoping a ratification settles. Cost-of-wrong = the explicit
  kind-consequence policy table below (person/role mistakes poison
  scoping; routine/place less), labelled policy, not evidence.
- Uncertain-date commitments with a cached stakes tier: P = the
  *fitted* calibration rate for the extraction confidence word
  (``fit_confidence_words``, >=10 verdicts) -- an unfitted word has
  no honest number, so those abstain. Unlocks = 1 commitment + its
  pending reminders (counted rows). Cost = stakes-tier table
  (A/B/C); tier ``none``/unknown abstains.

Selected asks land as pending ReviewItems charged to the one ask
ledger; over-budget asks are deferred-invisible, never dropped.
DI: on for ratified owners (per-lane switch); an injected checker
(tests/fake) enables one run. The production checker is BR's
``make_llm_answered_checker`` and fails closed inside the pipeline.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.logger import get_logger
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.inference import InferredStructure
from app.services.ask_pipeline import AskCandidate, run_ask_pipeline
from app.services.audit import record_audit

logger = get_logger(__name__)

# Policy tables, named as policy in provenance -- not measurements.
KIND_COST_OF_WRONG = {
    "person": 3.0, "people": 3.0, "role": 3.0, "recurring_context": 3.0,
    "project": 2.0, "routine": 1.0, "place": 1.0, "other": 1.0,
}
TIER_COST_OF_WRONG = {"A": 3.0, "B": 2.0, "C": 1.0}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _candidate(**kwargs: Any) -> AskCandidate | None:
    """Build a candidate only when every ranking number is sourced."""
    provenance = kwargs.pop("provenance", {})
    for key in ("p", "unlocks", "cost_of_wrong"):
        if kwargs.get(key) is None or not provenance.get(key):
            return None
    if not (0.0 < float(kwargs["p"]) < 1.0):
        return None
    if float(kwargs["unlocks"]) <= 0 or float(kwargs["cost_of_wrong"]) <= 0:
        return None
    candidate = AskCandidate(**kwargs)
    object.__setattr__(candidate, "_provenance", provenance)
    return candidate


def provenance_of(candidate: AskCandidate) -> dict[str, str]:
    return dict(getattr(candidate, "_provenance", {}) or {})


async def _fitted_word_rates(
        session: AsyncSession, owner_id: uuid.UUID) -> dict[tuple, dict]:
    from app.models.ask_ledger import AskLedgerEntry
    from app.services.inference_calibration import fit_confidence_words

    rows = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == owner_id))).scalars())
    return fit_confidence_words(rows)


async def _carded_structure_ids(
        session: AsyncSession, owner_id: uuid.UUID) -> set[str]:
    """Pending inferred_structure card subjects, every identity shape.

    I29 (EC x ED): EC read only payload.structure_id; a legacy det
    card carries identity in source_id alone (the shape ED's
    _asks_about and EE live-decided already honour), so the ask lane
    generated a candidate for an already-asked subject and left ED
    to skip it downstream. One subject identity, read everywhere.
    """
    ids: set[str] = set()
    for item in list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.status == "pending"))).scalars()):
        payload_id = (item.payload or {}).get("structure_id")
        if payload_id:
            ids.add(str(payload_id))
        if item.source_type == "inferred_structure" and item.source_id:
            ids.add(str(item.source_id))
    return ids


def _held_duplicate(row: InferredStructure,
                    structures: list[InferredStructure]) -> bool:
    """FF held weaker twin whose keeper is still live (FL, c33).

    ``surface_proposals`` stamps ``duplicate_of_live_structure``
    when a marked weaker twin abstains from its own det ask --
    the keeper's card and the merge card own the question. The
    ask lane never read that hold, so every held routine in the
    ignorer pile re-carded here (p3: 4/4 ask_pipeline pending
    were held routines). A hold whose keeper has left the live
    states is stale and does not block: the subject re-asks.

    FR (c34): same identity rule as inference -- the keeper
    resolves by identity key when the mark carries one; a
    same-label place is not a project keeper and must not hold
    the facet proposed with both cards retired.
    """
    pattern = row.pattern or {}
    if "duplicate_of_live_structure" not in (
            pattern.get("proposal_holds") or []):
        return False
    mark = pattern.get("merge_candidate") or {}
    keeper_id = str(mark.get("with_structure_id") or "")
    keeper_key = str(mark.get("with_identity_key") or "")
    keeper_label = " ".join(
        str(mark.get("with_label") or "").casefold().split())
    adjudication = pattern.get("merge_adjudication") or {}
    for other in structures:
        if other.id == row.id or other.state not in (
                "proposed", "dormant", "ratified"):
            continue
        if keeper_id and str(other.id) == keeper_id:
            keeper = other
        elif keeper_key:
            from app.services.inference import _structure_identity_keys

            if keeper_key not in _structure_identity_keys(other):
                continue
            keeper = other
        elif keeper_label and " ".join(
                str(other.label).casefold().split()) == keeper_label:
            keeper = other
        else:
            continue
        if adjudication.get("verdict") == "different" and str(
                keeper.id) in str(adjudication.get("pair_key") or ""):
            return False
        return True
    return False


async def generate_ask_candidates(
        session: AsyncSession, owner_id: uuid.UUID, *,
        now: datetime | None = None,
) -> tuple[list[AskCandidate], dict[str, int]]:
    """Evidence-derived candidates + abstention counts by reason."""
    moment = now or _now()
    candidates: list[AskCandidate] = []
    abstained: dict[str, int] = {}

    def abstain(reason: str) -> None:
        abstained[reason] = abstained.get(reason, 0) + 1

    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id,
            col(InferredStructure.state).in_(["candidate", "proposed"]),
        ).order_by(col(InferredStructure.existence_confidence).desc())
    )).scalars())[:30]
    # EC quality gate (c28: 35 ask cards, most echoing a structure
    # card or naming junk): an ask is a *second* assertion surface,
    # so it must never duplicate the inferred_structure card, never
    # name a below-floor/descriptive label ("Place F1EF", "Bus Ride"
    # at label_confidence 0.1, a timetable string), and never ask
    # twice about the same label+kind (duplicate candidate rows).
    # This is a quality gate, not a cap: every candidate that passes
    # is generated, ranked uncapped downstream.
    carded_structure_ids = await _carded_structure_ids(session, owner_id)
    live_structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id,
            col(InferredStructure.state).in_(
                ["proposed", "dormant", "ratified"]),
        ))).scalars())
    seen_label_kind: set[tuple[str, str]] = set()
    seen_identities: set[tuple] = set()
    for row in structures:
        holds = set((row.pattern or {}).get("evidence_holds") or [])
        if (holds & {"label_below_floor", "descriptive_only"}
                or float(row.label_confidence or 0.0) < 0.5):
            abstain("structure_label_below_floor")
            continue
        if _held_duplicate(row, live_structures):
            # FL: keeper + merge card own this question; a second
            # ask surface for the weaker twin is pile, not signal.
            abstain("structure_duplicate_of_live")
            continue
        if str(row.id) in carded_structure_ids:
            abstain("structure_already_carded")
            continue
        label_key = (" ".join(str(row.label).casefold().split()),
                     str(row.kind).casefold())
        if label_key in seen_label_kind:
            abstain("structure_duplicate_label")
            continue
        # PR1 canonical identity: the same facet as project +
        # schedule-suffixed routine twin gets ONE ask, not one per
        # surface. Identity is cross-kind core label (people keep
        # full-name identity); the first (highest-confidence) row
        # owns the ask, twins abstain counted, never carded.
        from app.services.canonical_proposals import identity_key

        identity = identity_key(str(row.kind), str(row.label))
        if identity in seen_identities:
            abstain("structure_duplicate_identity")
            continue
        seen_label_kind.add(label_key)
        seen_identities.add(identity)
        p = float(row.existence_confidence or 0.0)
        if not (0.0 < p < 1.0):
            abstain("structure_p_not_a_probability")
            continue
        if int(row.evidence_day_count or 0) < 2:
            abstain("structure_single_evidence_day")
            continue
        kinds = [str(k) for k in (row.source_kinds or []) if k]
        if not kinds:
            abstain("structure_no_source_kinds")
            continue
        cost = KIND_COST_OF_WRONG.get(str(row.kind).casefold())
        if cost is None:
            abstain("structure_kind_no_cost_policy")
            continue
        candidate = _candidate(
            id=f"structure:{row.id}",
            claim=f"{row.label} is a real {row.kind} in your life",
            evidence=(
                f"Seen on {row.evidence_day_count} days across "
                f"{', '.join(sorted(set(kinds)))}"),
            why_checked="Checked your records; nothing confirms it yet",
            p=p, unlocks=float(len(set(kinds))), cost_of_wrong=cost,
            kind=2, form="ratify", state="tentative",
            subject_type="inferred_structure", subject_id=str(row.id),
            subject_label=str(row.label), subject_kind=str(row.kind),
            provenance={
                "p": "inferred_structure.existence_confidence",
                "unlocks": "distinct source_kinds settled by ratification",
                "cost_of_wrong": "kind_consequence_policy_v1",
            })
        if candidate is None:
            abstain("structure_metadata_incomplete")
        else:
            candidates.append(candidate)

    rates = await _fitted_word_rates(session, owner_id)
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(["planned", "in_progress", "suggested"]),
    ))).scalars())
    for row in commitments:
        data = row.data or {}
        extraction = data.get("extraction") or {}
        candidates_dates = extraction.get("date_candidates") or []
        uncertain = bool(extraction.get("uncertain")) or len(
            candidates_dates) > 1
        if not uncertain or not candidates_dates:
            continue
        tier = ((data.get("stakes") or {}).get("tier"))
        cost = TIER_COST_OF_WRONG.get(str(tier))
        if cost is None:
            abstain("commitment_no_stakes_tier")
            continue
        word = str(extraction.get("confidence") or "")
        snapshot = extraction.get("model_snapshot") or {}
        fit = rates.get((
            str(snapshot.get("model") or "unknown"),
            str(snapshot.get("prompt_version") or "unknown"), word))
        rate = (fit or {}).get("rate")
        if rate is None:
            # A confidence word with no fitted verdict history has no
            # honest numeric P. Abstain rather than map word->number.
            abstain("commitment_confidence_word_unfitted")
            continue
        reminders = len(list((await session.execute(
            select(Notification).where(
                Notification.commitment_id == row.id,
                Notification.status == "pending"))).scalars()))
        candidate = _candidate(
            id=f"commitment-date:{row.id}",
            claim=f"{row.title} is due {candidates_dates[0]}",
            evidence=(
                f"Source read candidate dates "
                f"{', '.join(str(d) for d in candidates_dates)}"),
            why_checked="Checked the source; it does not settle the date",
            p=float(rate), unlocks=float(1 + reminders),
            cost_of_wrong=cost, kind=2, form="ratify",
            state="tentative",
            subject_type="commitment", subject_id=str(row.id),
            subject_label=str(row.title),
            subject_value=str(candidates_dates[0]),
            provenance={
                "p": f"fitted confidence-word rate ({word}, "
                     f"n={(fit or {}).get('n')})",
                "unlocks": "1 commitment + pending reminder rows",
                "cost_of_wrong": "cached stakes tier table",
            })
        if candidate is None:
            abstain("commitment_metadata_incomplete")
        else:
            candidates.append(candidate)
    _ = moment
    return candidates, abstained


async def _evidence_summary(
        session: AsyncSession, owner_id: uuid.UUID,
        suppression_patterns: list[str]) -> str:
    """Suppression-filtered summary for the answered-by-data checker."""
    from app.services.brief_quality import matches_suppression

    lines: list[str] = []
    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id,
            InferredStructure.state == "ratified"))).scalars())[:40]
    for row in structures:
        line = f"Confirmed {row.kind}: {row.label}"
        if not matches_suppression(line, suppression_patterns):
            lines.append(line)
    # EE: rejected/merged/ended structures also answer a pending
    # twin ask ("is X real?" -- already decided no/gone); the
    # checker cannot see that from ratified-only evidence.
    decided = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_id,
            col(InferredStructure.state).in_(
                ["rejected", "merged", "ended", "withdrawn"]),
        ))).scalars())[:40]
    for row in decided:
        line = f"Decided {row.state} {row.kind}: {row.label}"
        if not matches_suppression(line, suppression_patterns):
            lines.append(line)
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(["planned", "in_progress"]),
    ))).scalars())[:40]
    from app.services.commitments import commitment_local_due_date

    for row in commitments:
        line = f"Owed: {row.title} due {commitment_local_due_date(row)}"
        if not matches_suppression(line, suppression_patterns):
            lines.append(line)
    return "\n".join(lines)


async def _withdraw_stale_asks(
        session: AsyncSession, owner_id: uuid.UUID, *,
        now: datetime | None = None) -> int:
    """EC: an ask whose structure was ratified/rejected/merged, or
    which now has its own inferred_structure card, is answered by
    that decision/card -- withdraw it instead of leaving a second
    pending assertion (c28 p1: 17 stale asks pending at day 14).
    Withdrawal is a system dismissal, never a user decision: no
    ReviewDecision, no rejection constraint, silence ratifies
    nothing and rejects nothing."""
    moment = now or _now()
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        ReviewItem.kind == "ask_pipeline",
        ReviewItem.status == "pending"))).scalars())
    if not pending:
        return 0
    structures = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_id))).scalars())
    by_id = {str(r.id): r for r in structures}
    by_label_kind = {
        (" ".join(str(r.label).casefold().split()),
         str(r.kind).casefold()): r
        for r in structures}
    carded_ids = await _carded_structure_ids(session, owner_id)
    withdrawn = 0
    for item in pending:
        payload = item.payload or {}
        candidate_id = str(payload.get("candidate_id") or "")
        # I29 (EC x ED): ED subject identity wins over the legacy
        # candidate/title shapes, and a subject-stamped card whose
        # subject is decided/gone is ED retire's to settle (named
        # resolved_by, retired_stale accounting) -- EC withdrawal
        # owns only legacy decided cards and the duplicate-surface
        # case (live subject, own card now exists). One stale card,
        # one owner, one count.
        subject_id = str(payload.get("subject_id") or "")
        held_duplicate = False
        if payload.get("subject_type") == "inferred_structure" \
                and subject_id:
            row = by_id.get(subject_id)
            if row is None or row.state not in ("candidate", "proposed"):
                continue
            # FL: a held weaker twin's ask card is the duplicate
            # surface FF already abstained from minting det-side;
            # withdraw it accounted, structure undecided.
            held_duplicate = _held_duplicate(row, structures)
            if not held_duplicate and \
                    str(row.id) not in carded_ids:
                continue  # still a live, uncarded question
        else:
            row = None
            if candidate_id.startswith("structure:"):
                row = by_id.get(candidate_id.split(":", 1)[1])
            if row is None and payload.get("structure_id"):
                row = by_id.get(str(payload["structure_id"]))
            if row is None and " is a real " in item.title:
                label, _, rest = item.title.partition(" is a real ")
                kind = rest.removesuffix(" in your life").strip()
                row = by_label_kind.get(
                    (" ".join(label.casefold().split()),
                     kind.casefold()))
            if row is None:
                continue
            held_duplicate = _held_duplicate(row, structures)
        if row.state in ("candidate", "proposed") \
                and str(row.id) not in carded_ids \
                and not held_duplicate:
            continue  # still a live, uncarded question
        item.status = "dismissed"
        item.decided_at = moment
        item.payload = {**(item.payload or {}), "withdrawn": {
            "reason": ("duplicate_of_live_structure"
                       if held_duplicate
                       else "structure_decided_or_carded"),
            "structure_state": row.state, "at": moment.isoformat(),
            "by": "system_not_user"}}
        session.add(item)
        withdrawn += 1
    if withdrawn:
        await session.flush()
    return withdrawn


async def _pending_subject_asks(
        session: AsyncSession, owner_id: uuid.UUID) -> list[ReviewItem]:
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        ReviewItem.status == "pending"))).scalars())


def _asks_about(item: ReviewItem, candidate: AskCandidate) -> bool:
    """Does this pending card already ask the candidate's subject?

    ED (c28 volume): the ask lane minted a second card for every
    structure the deterministic surface already asked about (and a
    third beside the LLM card), roughly doubling the pile. One
    subject, one live ask -- whoever surfaced first owns it.
    """
    if not candidate.subject_id:
        return False
    payload = item.payload or {}
    if candidate.subject_type == "inferred_structure":
        if item.kind == "inferred_structure" and \
                str(item.source_id) == candidate.subject_id:
            return True
        if str(payload.get("structure_id") or "") == candidate.subject_id:
            return True
        # LLM proposal card for the same (kind, label).
        return bool(
            payload.get("label") and payload.get("structure_kind")
            and str(payload["structure_kind"]) == candidate.subject_kind
            and str(payload["label"]).casefold()
            == candidate.subject_label.casefold())
    if candidate.subject_type == "commitment":
        return str(payload.get("commitment_id") or "") == candidate.subject_id
    return False


async def _retire_stale_ask_cards(
        session: AsyncSession, owner_id: uuid.UUID,
        pending: list[ReviewItem], *, now: datetime) -> int:
    """Retire pending ask_pipeline cards whose subject is settled.

    A structure ratified/rejected through its deterministic card
    (or a commitment closed) leaves the ask-lane twin pending
    forever, re-asked daily and 409ing on decide (c28). Retire it
    as auto-dismissed with the reason named; the owner's verdict
    already happened on the sibling card.
    """
    retired = 0
    for item in pending:
        if item.kind != "ask_pipeline":
            continue
        payload = item.payload or {}
        subject_type = str(payload.get("subject_type") or "")
        subject_id = str(payload.get("subject_id") or "")
        reason = None
        try:
            subject_uuid = uuid.UUID(subject_id)
        except (ValueError, TypeError):
            continue  # legacy card, no subject: decidable as-is
        if subject_type == "inferred_structure":
            row = await session.get(InferredStructure, subject_uuid)
            if row is None or row.owner_user_id != owner_id:
                reason = "subject_gone"
            elif row.state not in {"candidate", "proposed"}:
                reason = f"subject_already_{row.state}"
        elif subject_type == "commitment":
            row = await session.get(Commitment, subject_uuid)
            if row is None or row.owner_user_id != owner_id:
                reason = "subject_gone"
            elif row.status in {"completed", "cancelled"}:
                reason = f"subject_already_{row.status}"
        if reason:
            item.status = "dismissed"
            item.decided_at = now
            item.updated_at = now
            item.payload = {**payload, "resolved_by": reason}
            session.add(item)
            retired += 1
    if retired:
        await session.flush()
    return retired


async def run_ask_generation_for_owner(
        session: AsyncSession, owner_id: uuid.UUID, *,
        checker: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    """Generate -> BR pipeline -> ledger-charged pending asks."""
    moment = now or _now()
    if checker is None:
        from app.services.model_lanes import lane_enabled

        if not await lane_enabled(session, owner_id, "ask_pipeline"):
            return {"status": "disabled", "selected": 0}
    from app.services.amendments import check_and_record_ask
    from app.services.ask_pipeline import make_llm_answered_checker
    from app.services.brief_quality import load_suppression_patterns

    withdrawn = await _withdraw_stale_asks(session, owner_id, now=moment)
    candidates, abstained = await generate_ask_candidates(
        session, owner_id, now=moment)
    patterns = await load_suppression_patterns(session, owner_id)
    summary = await _evidence_summary(session, owner_id, patterns)
    answered_checker = checker or make_llm_answered_checker(
        session, owner_user_id=owner_id)
    from app.services.fireworks_client import fireworks_configured

    if checker is None and not fireworks_configured():
        # Production checker egresses: ledger before the first actual
        # call, content-free (counts + candidate-id hash only).
        # DW: the Fireworks checker ledgers its own egress row
        # (purpose ask_pipeline, pinned model) -- wrapping it here
        # would double-count one call as two egresses.
        # Integration-13: ledgering up front claimed egress even when
        # suppression/lemons gates dropped every candidate before the
        # checker ran -- the ledger must only record real egress.
        import hashlib

        production_checker = answered_checker
        ledgered = False

        async def answered_checker(summary_text, survivors):
            nonlocal ledgered
            # DL: if the call_llm choke point will withhold this
            # batch (sensitive, no consent), do not ledger egress
            # that never happens; call_llm ledgers the withheld row.
            from app.services.amendments import sensitive_consent
            from app.services.egress_ledger import (
                sensitive_egress_decision,
            )

            _detected, _blocked = sensitive_egress_decision(
                [summary_text]
                + [str(getattr(c, "claim", "")) for c in survivors],
                await sensitive_consent(session, owner_id))
            if _blocked:
                return await production_checker(summary_text, survivors)
            if not ledgered:
                ledgered = True
                await record_audit(
                    session, owner_user_id=owner_id, actor_type="system",
                    action="model_egress", target_type="ask_pipeline",
                    detail={"purpose": "ask_pipeline",
                            "candidates": len(survivors),
                            "candidate_ids_hash": hashlib.sha256(
                                ",".join(sorted(
                                    c.id for c in survivors))
                                .encode()).hexdigest()})
            return await production_checker(summary_text, survivors)

    result = await run_ask_pipeline(
        candidates, evidence_summary=summary,
        suppression_patterns=patterns,
        answered_checker=answered_checker,
        moment_day=moment.date(), moment_at=moment.time())
    unavailable = any(
        d["reason"] == "answered_check_unavailable"
        for d in result.dropped)
    # DW honest label: name the abstention class (unconfigured /
    # cap / withheld / unavailable) and queue ONCE per owner/reason
    # per 24h -- nightly re-queueing the same partial_no_key state
    # inflated pending counts without new information.
    queue_reason = (result.checker_error
                    or "answered_check_unavailable")
    if unavailable:
        from app.services.model_lanes import record_model_queue_once

        await record_model_queue_once(
            session, owner_id, purpose="ask_pipeline",
            reason=queue_reason, target_type="ask_pipeline",
            now=moment)
    by_id = {c.id: c for c in candidates}
    created = deferred = skipped_duplicate = 0
    pending = await _pending_subject_asks(session, owner_id)
    retired = await _retire_stale_ask_cards(
        session, owner_id, pending, now=moment)
    pending = [i for i in pending if i.status == "pending"]
    for ask in result.selected:
        candidate = by_id[ask.candidate_id]
        source_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bu-ask:{owner_id}:{candidate.id}")
        existing = (await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            ReviewItem.source_type == "ask_pipeline",
            ReviewItem.source_id == source_id))).scalars().first()
        if existing is not None:
            continue
        # ED: a pending card already asks this subject (det/LLM
        # structure card, obligation card) -- a second card is pure
        # admin, not a second decision. Counted, never silent.
        if any(_asks_about(i, candidate) for i in pending):
            skipped_duplicate += 1
            continue
        payload = {
            "ask_text": ask.text, "options": list(ask.options),
            "value": ask.value,
            "candidate_id": candidate.id,
            "subject_type": candidate.subject_type,
            "subject_id": candidate.subject_id,
            "subject_label": candidate.subject_label,
            "subject_value": candidate.subject_value,
            "metadata": {
                "p": candidate.p, "unlocks": candidate.unlocks,
                "cost_of_wrong": candidate.cost_of_wrong,
                "provenance": provenance_of(candidate),
            },
            "auto_apply": False,
            # EE: BR verdict this card already passed (selected =
            # answered False) so the nightly suppression sweep does
            # not re-check it fresh.
            "answered_check": {
                "verdict": False,
                "checked_at": moment.isoformat(),
                "checker": "br_answered_check",
            },
        }
        if candidate.subject_type == "inferred_structure":
            # Proposal identity so the planner groups this with the
            # subject's det/LLM cards instead of a second card.
            payload.update({
                "structure_id": candidate.subject_id,
                "label": candidate.subject_label,
                "structure_kind": candidate.subject_kind,
            })
        elif candidate.subject_type == "commitment":
            payload["commitment_id"] = candidate.subject_id
            payload["claimed_date"] = candidate.subject_value
        # ED: choice ids are the decision vocabulary every other
        # card uses (accept/reject); yes/no ids made accept-style
        # triage fall through to the first choice and then 409 on
        # the unsupported kind. Labels stay Yes/Not quite/No.
        choice_ids = {"yes": "accept", "no": "reject",
                      "not_quite": "not_quite"}
        item = ReviewItem(
            user_id=owner_id, kind="ask_pipeline",
            source_type="ask_pipeline", source_id=source_id,
            title=candidate.claim, summary=ask.text,
            consequential=False, priority="normal",
            payload=payload,
            choices=[{"id": choice_ids.get(
                          option.casefold().replace(" ", "_"),
                          option.casefold().replace(" ", "_")),
                      "label": option} for option in ask.options])
        session.add(item)
        await session.flush()
        entry, reason = await check_and_record_ask(
            session, owner_id, ask_class="scope",
            subject_type="review_item", subject_id=item.id,
            surface="inbox", value_score=ask.value, now=moment,
            snapshot={"candidate_id": candidate.id,
                      "provenance": provenance_of(candidate)})
        if entry is None:
            item.payload = {**item.payload, "ask_deferred": {
                "reason": reason, "at": moment.isoformat()}}
            session.add(item)
            await session.flush()
            deferred += 1
        created += 1
        pending.append(item)
    # Integration-13 per-purpose banner: a run whose answered-checker
    # was unavailable queued above; recording model_run_complete in
    # the same run cleared that queue instantly, so the ask lane
    # could never show paused/stale. Selected asks still land; the
    # lane completes only when the checker actually answered.
    # DI: zero candidates means the checker never ran; a complete row
    # would mark the lane ever_succeeded without any model call.
    if not unavailable and candidates:
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_run_complete", target_type="ask_pipeline",
            detail={"purpose": "ask_pipeline",
                    "generated": len(candidates),
                    "abstained": abstained,
                    "selected": len(result.selected),
                    "created": created, "deferred": deferred,
                    "metrics": result.metrics})
    return {"status": "queued" if unavailable else "complete",
            "withdrawn_stale": withdrawn,
            "reason": queue_reason if unavailable else None,
            "generated": len(candidates),
            "abstained": abstained, "selected": len(result.selected),
            "created": created, "deferred": deferred,
            "skipped_duplicate_subject": skipped_duplicate,
            "retired_stale": retired,
            "dropped": result.dropped, "metrics": result.metrics}


async def run_ask_generation_all_owners(
        session: AsyncSession, *, checker: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    moment = now or _now()
    if checker is None:
        from app.services.model_lanes import any_lane_enabled

        if not await any_lane_enabled(session, "ask_pipeline"):
            return {"enabled": False, "owners": 0, "failed": 0,
                    "results": {}}
    owner_ids = set(list((await session.execute(
        select(InferredStructure.owner_user_id).distinct())).scalars()))
    owner_ids |= {row for row in list((await session.execute(
        select(Commitment.owner_user_id).where(
            col(Commitment.owner_user_id).is_not(None)).distinct()
    )).scalars()) if row is not None}
    if checker is None:
        from app.services.model_lanes import ratified_owner_ids

        owner_ids |= set(await ratified_owner_ids(session))
    results: dict[str, Any] = {}
    failed = 0
    for owner_id in sorted(owner_ids, key=str):
        try:
            results[str(owner_id)] = await run_ask_generation_for_owner(
                session, owner_id, checker=checker, now=moment)
            await session.commit()
        except Exception:
            logger.exception("Ask generation failed for owner %s", owner_id)
            await session.rollback()
            failed += 1
    return {"enabled": True, "owners": len(results),
            "failed": failed, "results": results}
