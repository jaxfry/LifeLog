"""Bounded authorized-source investigation over existing evidence and claims.

Date answers and quoted source passages share one bounded lookup contract.
Personal decisions, arbitrary browsing, and task mutations are outside it.
"""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.sources import SourceConnection
from app.services.claims import index_claim
from app.services.context import copy_context, target_visible
from app.services.derivations import complete_derivation, fingerprint, start_derivation
from app.services.memory_dependencies import depend
from app.services.subject_continuity import key


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DateFinding(BaseModel):
    external_key: str = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1, max_length=20000)
    quote: str = Field(min_length=1, max_length=4000)
    date: date
    subject_name: str = Field(min_length=1, max_length=300)
    context: str = Field(min_length=1, max_length=500)
    locator: str = Field(min_length=1, max_length=1000)


class TextFinding(BaseModel):
    external_key: str = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1, max_length=20000)
    quote: str = Field(min_length=1, max_length=4000)
    subject_name: str = Field(min_length=1, max_length=300)
    context: str = Field(min_length=1, max_length=500)
    locator: str = Field(min_length=1, max_length=1000)


def permitted(connection: SourceConnection, context: str) -> bool:
    policy = connection.config.get("investigation") or {}
    return bool(connection.is_active and connection.status == "active"
                and policy.get("enabled") is True and policy.get("authority") == "official"
                and key(context) in {key(item) for item in policy.get("contexts", [])})


async def gap_resolution(
    session: AsyncSession, gap: MemoryClaim, *, area_id: uuid.UUID | None,
) -> dict:
    """Derive current resolution from still-authorized answer evidence."""
    rows = (await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id == gap.owner_user_id,
        MemoryClaim.data["answer_for_claim_id"].as_string() == str(gap.id),
        MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.extractor == "core.source_investigation",
        MemoryClaim.reconciliation_status.in_(["accepted", "conflicting"]),
    ))).scalars().all()
    answers = []
    for row in rows:
        try:
            connection = await session.get(SourceConnection, uuid.UUID(row.data["connection_id"]))
            fresh_until = datetime.fromisoformat(row.data["fresh_until"])
        except (ValueError, KeyError):
            continue
        if (connection is None or connection.user_id != gap.owner_user_id
                or not permitted(connection, (gap.data.get("subject") or {}).get("context", ""))
                or fresh_until <= _now()
                or not await target_visible(session, user_id=gap.owner_user_id, target_type="memory_claim",
                                            target_id=row.id, area_id=area_id)):
            continue
        answers.append(row)
    if (gap.data.get("information_gap") or {}).get("answer_kind") == "text":
        return {"status": "evidence_found" if answers else "unresolved",
                "answer_claim_ids": [str(row.id) for row in answers],
                "passages": [{"text": row.value.get("text"), "locator": row.data["locator"],
                              "retrieved_at": row.data["retrieved_at"], "claim_id": str(row.id)}
                             for row in answers],
                "interpretation": "Quoted source evidence; relevance and agreement still require interpretation."}
    values = {row.value["date"] for row in answers if "date" in row.value}
    if len(values) > 1:
        return {"status": "conflicting", "answer_claim_ids": [str(row.id) for row in answers]}
    if not values:
        return {"status": "unresolved", "answer_claim_ids": []}
    return {"status": "resolved", "date": next(iter(values)),
            "answer_claim_ids": [str(row.id) for row in answers],
            "sources": [{"locator": row.data["locator"], "retrieved_at": row.data["retrieved_at"]} for row in answers]}


async def investigate_information_gap(
    session: AsyncSession, *, user_id: uuid.UUID, area_id: uuid.UUID | None, claim_id: uuid.UUID,
    background: bool = False,
) -> dict:
    from app.loader.runner import run_lookup

    gap = await session.get(MemoryClaim, claim_id)
    if (gap is None or gap.owner_user_id != user_id or gap.invalidated_at
            or gap.reconciliation_status in {"superseded", "rejected"}
            or not await target_visible(session, user_id=user_id, target_type="memory_claim",
                                        target_id=claim_id, area_id=area_id)):
        return {"status": "unavailable", "reason": "No accessible current question"}
    question, subject = gap.data.get("information_gap") or {}, gap.data.get("subject") or {}
    if question.get("resolution_mode") != "authorized_records":
        return {"status": "not_investigated", "reason": "This question is not for external records"}
    answer_kind = question.get("answer_kind", "text")
    if answer_kind not in {"date", "text"} or not subject.get("context"):
        return {"status": "not_investigated", "reason": "This capability requires a contextual source question"}
    existing = await gap_resolution(session, gap, area_id=area_id)
    if existing["status"] != "unresolved":
        return existing
    connections = (await session.execute(select(SourceConnection).where(
        SourceConnection.user_id == user_id, SourceConnection.is_active == True,
        SourceConnection.status == "active",
    ).order_by(SourceConnection.id))).scalars().all()
    allowed = []
    for connection in connections:
        if background and (connection.config.get("investigation") or {}).get("background") is not True:
            continue
        if permitted(connection, subject["context"]) and await target_visible(
            session, user_id=user_id, target_type="source_connection", target_id=connection.id, area_id=area_id,
        ):
            allowed.append(connection)
    if not allowed:
        return {"status": "unavailable", "reason": "No authorized lookup source for this context"}
    if len(allowed) > 3:
        return {"status": "not_investigated", "reason": "Source scope exceeds the three-source investigation budget"}
    run, attempt, should_run = await start_derivation(
        session, owner_user_id=user_id, purpose="information_gap_investigation", target_type="memory_claim",
        target_id=gap.id, inputs={"question": question, "subject": subject,
                                "sources": [(str(c.id), c.config, c.updated_at) for c in allowed],
                                "hour": _now().replace(minute=0, second=0, microsecond=0).isoformat()},
        processor="core.source_investigation", processor_version="2",
        policy_snapshot={"authorized_connection_ids": [str(c.id) for c in allowed], "actions": False},
        budget_snapshot={"source_calls": 3, "seconds_per_call": 10, "findings_per_source": 3},
    )
    if not should_run:
        return {**run.output_refs, "reused": True}
    findings: list[tuple[SourceConnection, DateFinding | TextFinding]] = []
    unavailable = 0
    for connection in allowed:
        try:
            async with asyncio.timeout(10):
                raw = await run_lookup(connection.extension_id, connection.config, {
                    "question": question["question"], "subject_name": subject["name"],
                    "context": subject["context"], "answer_kind": answer_kind, "limit": 3,
                })
            if not isinstance(raw, list) or len(raw) > 3:
                raise ValueError("Source exceeded finding budget")
            for value in raw:
                finding = (DateFinding if answer_kind == "date" else TextFinding).model_validate(value)
                if (finding.quote not in finding.text
                        or (isinstance(finding, DateFinding) and finding.date.isoformat() not in finding.quote)
                        or key(finding.context) != key(subject["context"])
                        or key(finding.subject_name) != key(subject["name"])):
                    continue
                findings.append((connection, finding))
        except Exception:
            unavailable += 1
    # Recheck access after I/O; authorization can be revoked while a source is running.
    await session.refresh(gap)
    retained: list[tuple[SourceConnection, DateFinding | TextFinding]] = []
    for connection, finding in findings:
        await session.refresh(connection)
        if (gap.invalidated_at is None and gap.reconciliation_status not in {"rejected", "superseded"}
                and permitted(connection, subject["context"])
                and (not background or (connection.config.get("investigation") or {}).get("background") is True)
                and await target_visible(session, user_id=user_id, target_type="memory_claim",
                                         target_id=gap.id, area_id=area_id)
                and await target_visible(session, user_id=user_id, target_type="source_connection",
                                         target_id=connection.id, area_id=area_id)):
            retained.append((connection, finding))
    dates = {finding.date for _, finding in retained if isinstance(finding, DateFinding)}
    for connection, finding in retained:
        await _retain_finding(session, gap, connection, finding, conflicting=len(dates) > 1)
    result = await gap_resolution(session, gap, area_id=area_id)
    if result["status"] == "unresolved":
        result = {"status": "no_reliable_answer", "source_calls": len(allowed), "unavailable_sources": unavailable}
    await complete_derivation(session, run, attempt, output_refs=result)
    return result


async def _retain_finding(
    session: AsyncSession, gap: MemoryClaim, connection: SourceConnection, finding: DateFinding | TextFinding,
    *, conflicting: bool,
) -> None:
    digest = fingerprint(finding.text)
    document_key = fingerprint([str(connection.id), finding.external_key, digest])
    document = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.owner_user_id == gap.owner_user_id, EvidenceDocument.derivation_key == document_key,
    ))).scalars().first()
    if document is None:
        document = EvidenceDocument(
            owner_user_id=gap.owner_user_id, kind="document", full_text=finding.text,
            parser="source_investigation", parser_version="1", source_content_hash=digest,
            derivation_key=document_key,
            structure={"connection_id": str(connection.id), "external_key": finding.external_key,
                       "locator": finding.locator, "retrieved_at": _now().isoformat(), "authority": "official"},
        )
        session.add(document)
        await session.flush()
    await copy_context(session, from_type="memory_claim", from_id=gap.id,
                       to_type="evidence_document", to_id=document.id)
    span = (await session.execute(select(EvidenceSpan).where(
        EvidenceSpan.document_id == document.id, EvidenceSpan.text == finding.quote,
    ))).scalars().first()
    if span is None:
        sequence = (await session.execute(select(EvidenceSpan.sequence).where(
            EvidenceSpan.document_id == document.id).order_by(EvidenceSpan.sequence.desc()))).scalars().first()
        start = finding.text.index(finding.quote)
        span = EvidenceSpan(document_id=document.id, sequence=(sequence + 1) if sequence is not None else 0,
                            text=finding.quote, char_start=start, char_end=start + len(finding.quote),
                            content_hash=fingerprint(finding.quote), locator={"url": finding.locator})
        session.add(span)
        await session.flush()
    await copy_context(session, from_type="evidence_document", from_id=document.id,
                       to_type="evidence_span", to_id=span.id)
    value = {"date": finding.date.isoformat()} if isinstance(finding, DateFinding) else {"text": finding.quote}
    claim_key = fingerprint([str(gap.id), str(span.id), value, _now().date().isoformat()])
    answer = (await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id == gap.owner_user_id, MemoryClaim.derivation_key == claim_key,
    ))).scalars().first()
    if answer is None:
        answer = MemoryClaim(
            owner_user_id=gap.owner_user_id, kind="attribute", predicate="source_answer",
            subject_entity_id=gap.subject_entity_id,
            value=value, extractor="core.source_investigation", extraction_version=2,
            ontology_version="1", derivation_key=claim_key, interpretation_confidence=1.0,
            evidence_authority=1.0, authority_class="authoritative_record", conclusion_confidence=1.0,
            data={"answer_for_claim_id": str(gap.id), "connection_id": str(connection.id),
                  "locator": finding.locator, "retrieved_at": _now().isoformat(),
                  "fresh_until": (_now() + timedelta(hours=24)).isoformat(),
                  "statement": f"{finding.subject_name}: {next(iter(value.values()))}",
                  "quote": finding.quote, "observed_at": _now().isoformat(),
                  "source_type": "evidence_document", "source_id": str(document.id),
                  "subject": {"name": finding.subject_name, "context": finding.context},
                  "verified": isinstance(finding, DateFinding),
                  "answer_kind": "date" if isinstance(finding, DateFinding) else "text"},
        )
        session.add(answer)
        await session.flush()
        session.add(ClaimEvidence(claim_id=answer.id, span_id=span.id))
    answer.reconciliation_status = "conflicting" if conflicting else "accepted"
    session.add(answer)
    for source_type, source_id, target_type, target_id in (
        ("source_connection", connection.id, "evidence_document", document.id),
        ("evidence_document", document.id, "evidence_span", span.id),
        ("evidence_span", span.id, "memory_claim", answer.id),
        ("memory_claim", gap.id, "memory_claim", answer.id),
    ):
        await depend(session, gap.owner_user_id, source_type, source_id, target_type, target_id)
    await copy_context(session, from_type="memory_claim", from_id=gap.id, to_type="memory_claim", to_id=answer.id)
    await index_claim(session, answer)
    from app.services.dirty_scopes import mark_dirty_scope

    await mark_dirty_scope(session, owner_user_id=gap.owner_user_id, reason="source_question_investigated",
                           entity_ids=[gap.subject_entity_id] if gap.subject_entity_id else [],
                           source_refs=[{"type": "memory_claim", "id": str(answer.id)}])
    from app.services.retrieval import upsert_search_document

    await upsert_search_document(
        session, source_type="evidence_document", source_id=document.id,
        title=finding.subject_name, content=finding.text, occurred_at=document.created_at,
        metadata={"owner_user_id": str(gap.owner_user_id), "connection_id": str(connection.id),
                  "locator": finding.locator, "source_authority": "official"},
    )
    await session.flush()


async def investigate_pending_gaps(session: AsyncSession, *, limit: int = 5) -> int:
    """One bounded sweep; only connections with explicit background permission."""
    from app.models.intelligence import DerivationRun

    connections = (await session.execute(select(SourceConnection).where(
        SourceConnection.is_active == True, SourceConnection.status == "active",
    ))).scalars().all()
    owners = {connection.user_id for connection in connections
              if (connection.config.get("investigation") or {}).get("background") is True
              and (connection.config.get("investigation") or {}).get("enabled") is True}
    if not owners:
        return 0
    recent = select(DerivationRun.target_id).where(
        DerivationRun.purpose == "information_gap_investigation",
        DerivationRun.started_at >= _now() - timedelta(hours=1),
    )
    gaps = (await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id.in_(owners), MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.reconciliation_status.notin_(["rejected", "superseded"]),
        MemoryClaim.data["information_gap"]["resolution_mode"].as_string() == "authorized_records",
        MemoryClaim.id.notin_(recent),
    ).order_by(MemoryClaim.learned_at.desc()).limit(100))).scalars().all()
    completed = 0
    for gap in gaps:
        if (await gap_resolution(session, gap, area_id=None))["status"] != "unresolved":
            continue
        result = await investigate_information_gap(
            session, user_id=gap.owner_user_id, area_id=None, claim_id=gap.id, background=True,
        )
        await session.commit()
        if result["status"] not in {"unavailable", "not_investigated"}:
            completed += 1
        if completed >= limit:
            break
    return completed
