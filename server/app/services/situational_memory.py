"""Evidence-backed situations and unknowns, without creating obligations."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import String, cast, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import select

from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.services.context import disclosure_clause, scoped_targets_query, target_visible
from app.services.retrieval import retrieve
from app.services.subject_continuity import key


def observation_time() -> ColumnElement[str]:
    """Compare normalized UTC instants, including claims learned in a later import."""
    return func.coalesce(
        MemoryClaim.data["observed_at"].as_string(),
        func.replace(cast(MemoryClaim.valid_from, String), " ", "T"),
        func.replace(cast(MemoryClaim.learned_at, String), " ", "T"),
    )


async def inspect_situation(
    session: AsyncSession, *, user_id: uuid.UUID, area_id: uuid.UUID | None,
    query: str, limit: int = 10, allow_semantic: bool = True,
    entity_id: uuid.UUID | None = None, claim_id: uuid.UUID | None = None,
) -> dict:
    limit = min(max(limit, 1), 30)
    hits = []
    if entity_id is not None or claim_id is not None:
        statement = select(MemoryClaim).where(
            MemoryClaim.owner_user_id == user_id, MemoryClaim.invalidated_at.is_(None),
            MemoryClaim.reconciliation_status.notin_(["rejected", "superseded"]),
            disclosure_clause(user_id, "memory_claim", MemoryClaim.id, area_id),
        )
        statement = statement.where(MemoryClaim.subject_entity_id == entity_id) if entity_id else statement.where(
            MemoryClaim.id == claim_id
        )
        if area_id:
            statement = statement.where(MemoryClaim.id.in_(scoped_targets_query(
                area_id=area_id, user_id=user_id, target_type="memory_claim",
            )))
        candidates = list((await session.execute(statement.order_by(
            observation_time().desc(), MemoryClaim.id,
        ).limit(101))).scalars())
        at_limit = len(candidates) > 100
        candidates = candidates[:100]
    else:
        hits = await retrieve(
            session, query, limit=limit, source_types={"memory_claim"},
            user_id=user_id, area_id=area_id, require_owner_metadata=True, allow_semantic=allow_semantic,
        )
        candidates = [await session.get(MemoryClaim, hit.source_id) for hit in hits]
        at_limit = len(hits) >= limit
    observations = []
    entity_ids = {claim.subject_entity_id for claim in candidates if claim and claim.subject_entity_id}
    if entity_ids and entity_id is None and claim_id is None:
        history = (await session.execute(select(MemoryClaim).where(
            MemoryClaim.owner_user_id == user_id, MemoryClaim.subject_entity_id.in_(entity_ids),
            MemoryClaim.invalidated_at.is_(None),
        ).order_by(MemoryClaim.learned_at.desc()).limit(100))).scalars().all()
        seen = {claim.id for claim in candidates if claim}
        candidates.extend(claim for claim in history if claim.id not in seen)
    gaps = []
    for claim in candidates:
        if (claim is None or claim.owner_user_id != user_id or claim.invalidated_at is not None
                or claim.reconciliation_status in {"rejected", "superseded"}
                or not await target_visible(session, user_id=user_id, target_type="memory_claim",
                                            target_id=claim.id, area_id=area_id)):
            continue
        evidence_rows = (await session.execute(
            select(EvidenceSpan, EvidenceDocument).join(
                EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id,
            ).join(ClaimEvidence, ClaimEvidence.span_id == EvidenceSpan.id).where(
                ClaimEvidence.claim_id == claim.id, EvidenceDocument.owner_user_id == user_id,
                EvidenceDocument.is_superseded == False,
            ).limit(5)
        )).all()
        evidence = []
        for span, document in evidence_rows:
            if await target_visible(session, user_id=user_id, target_type="evidence_span",
                                    target_id=span.id, area_id=area_id):
                evidence.append({"span_id": str(span.id), "quote": span.text[:1000],
                                 "capture_id": str(document.capture_id) if document.capture_id else None,
                                 "event_id": str(document.source_event_id) if document.source_event_id else None,
                                 "kind": document.kind, "page": span.page_number,
                                 "start_seconds": span.start_seconds})
        resolution = None
        if claim.data.get("information_gap"):
            from app.services.investigation import gap_resolution

            resolution = await gap_resolution(session, claim, area_id=area_id)
            gap = claim.data["information_gap"]
            gaps.append({"claim_id": str(claim.id), "subject": _subject_label(claim.data.get("subject")),
                         "question": gap["question"], "resolution_mode": gap["resolution_mode"],
                         "answer_kind": gap.get("answer_kind"), "affects": gap.get("affects", []), **resolution})
        observations.append({
            "claim_id": str(claim.id),
            "statement": claim.data.get("statement") or claim.value,
            "subject": _subject_label(claim.data.get("subject")),
            "subject_mention_id": str(claim.subject_mention_id) if claim.subject_mention_id else None,
            "subject_entity_id": str(claim.subject_entity_id) if claim.subject_entity_id else None,
            "identity_status": "evidence_linked" if claim.subject_entity_id else "unresolved",
            "information_gap": claim.data.get("information_gap"),
            "gap_resolution": resolution,
            "states": claim.data.get("states", []),
            "action": claim.data.get("action"),
            "deadline_dependency": claim.data.get("deadline_dependency"),
            "observed_at": claim.data.get("observed_at"),
            "learned_at": claim.learned_at.isoformat(),
            "valid_from": claim.valid_from.isoformat() if claim.valid_from else None,
            "valid_until": claim.valid_until.isoformat() if claim.valid_until else None,
            "modality": claim.modality, "attribution": claim.data.get("attribution"),
            "status": claim.reconciliation_status,
            "kind": claim.data.get("observation_kind") or claim.kind,
            "canonical_target_type": claim.canonical_target_type,
            "canonical_target_id": str(claim.canonical_target_id) if claim.canonical_target_id else None,
            "continuity": {"status": claim.data["continuity_status"]}
            if claim.data.get("continuity_status") not in {None, "rejected"} else None,
            "evidence": evidence,
        })
    # An older reference can become restricted independently. Resolve the link
    # from this view's authorized observations instead of replaying stored text.
    visible = {item["claim_id"]: item for item in observations}
    for claim in candidates:
        item = visible.get(str(claim.id)) if claim else None
        if not item or not item["continuity"]:
            continue
        prior = visible.get(claim.data.get("prior_claim_id"))
        if prior:
            item["continuity"].update(statement=prior["statement"], reading_id=claim.data.get("related_reading_id"),
                                      observation_index=claim.data.get("related_observation_index"))
    return {
        "observations": observations,
        "subjects": _subject_history(observations),
        "information_gaps": gaps,
        "next_action": _next_action(observations, gaps),
        "coverage": {"exhaustive": False, "limit": 100 if entity_id or claim_id else limit, "at_limit": at_limit},
        "interpretation": (
            "These are attributed historical observations. Unresolved subject names do not prove "
            "identity. Evidence-linked subjects use reversible references, shared identifiers, or user confirmation. "
            "Current state is user-reported, not independently verified. Dependency dates are suggestions, "
            "not changes to commitments. User decisions are not external research. No actions were taken."
        ),
    }


def _subject_label(subject: dict | None) -> dict | None:
    return {key: subject.get(key) for key in ("name", "type", "context")} if subject else None


def _subject_history(observations: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for observation in observations:
        if observation["subject_entity_id"]:
            grouped.setdefault(observation["subject_entity_id"], []).append(observation)
    result = []
    for entity_id, history in grouped.items():
        history.sort(key=lambda item: item["observed_at"] or "")
        states: dict[str, dict] = {}
        for observation in history:
            observed_at = observation["observed_at"]
            if not observed_at or datetime.fromisoformat(observed_at) > datetime.now(UTC).replace(tzinfo=None):
                continue
            for state in observation["states"]:
                if state["temporal_scope"] != "at_observation":
                    continue
                name = state["property"]
                prior = states.get(name)
                if prior and prior["observed_at"] == observed_at and prior["value"] != state["value"]:
                    states[name] = {"status": "conflicting", "value": None, "observed_at": observed_at,
                                    "claim_ids": [*prior["claim_ids"], observation["claim_id"]]}
                else:
                    states[name] = {"status": "user_reported", "value": state["value"], "observed_at": observed_at,
                                    "claim_ids": [observation["claim_id"]]}
        result.append({"entity_id": entity_id, "subject": history[-1]["subject"],
                       "history": [{"claim_id": item["claim_id"], "observed_at": item["observed_at"]}
                                   for item in history], "current_state": states})
    return result


def _next_action(observations: list[dict], gaps: list[dict]) -> dict | None:
    candidates = []
    for observation in observations:
        action = observation.get("action") or {}
        if action.get("intent") != "obligation" or observation["modality"] not in {"asserted", "planned", "requested"}:
            continue
        dependency = observation.get("deadline_dependency") or {}
        matching = [gap for gap in gaps if dependency and gap.get("subject")
                    and key(gap["subject"].get("name")) == key(dependency.get("subject_name"))
                    and key(gap["subject"].get("context")) == key(dependency.get("context"))]
        resolved = matching[0] if len(matching) == 1 and matching[0]["status"] == "resolved" else None
        steps = [step for step in action.get("steps", []) if step.get("phase") == "prepare"]
        candidates.append({
            "title": steps[0]["title"] if steps else action["title"],
            "due_date": resolved["date"] if resolved else None,
            "evidence_claim_ids": [observation["claim_id"], *(
                [resolved["claim_id"], *resolved["answer_claim_ids"]] if resolved else [])],
            "reason": "Explicit outstanding work with an evidence-resolved deadline dependency" if resolved
            else "Explicit outstanding work; deadline remains unspecified or unresolved",
            "status": "suggestion_only",
        })
    return min(candidates, key=lambda item: (item["due_date"] or "9999", item["title"])) if candidates else None
