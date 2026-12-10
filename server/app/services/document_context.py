"""A citable document-wide range for facts whose support crosses page boundaries.

This is an evidence normalization projection over originals, not another memory
store. Source edges preserve deletion/privacy lineage and page character ranges.
"""

import hashlib
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.services.context import copy_context, copy_policy
from app.services.derivations import fingerprint
from app.services.memory_dependencies import depend


async def whole_document_span(
    session: AsyncSession, *, owner: uuid.UUID, spans: list[EvidenceSpan],
) -> EvidenceSpan | None:
    spans = [span for span in spans if span.locator.get("parser") != "vision_description"]
    if len(spans) < 2:
        return None
    key = fingerprint({"processor": "core.document_context.v1", "spans": [str(span.id) for span in spans]})
    existing = await session.scalar(select(EvidenceDocument).where(
        EvidenceDocument.owner_user_id == owner, EvidenceDocument.derivation_key == key,
    ))
    while existing is not None and existing.is_superseded:
        # Restoring consent must create a new projection, never resurrect the
        # scrubbed range or collide with its immutable historical identity.
        key = fingerprint({"previous_projection": str(existing.id), "spans": [str(span.id) for span in spans]})
        existing = await session.scalar(select(EvidenceDocument).where(
            EvidenceDocument.owner_user_id == owner, EvidenceDocument.derivation_key == key,
        ))
    if existing:
        return await session.scalar(select(EvidenceSpan).where(EvidenceSpan.document_id == existing.id))
    originals = [await session.get(EvidenceDocument, span.document_id) for span in spans]
    captures = {document.capture_id for document in originals}
    if len({document.id for document in originals}) > 1 and (len(captures) != 1 or None in captures):
        return None  # Independent captures are not implicitly one physical document.
    capture_id = next(iter(captures)) if len(captures) == 1 else None
    parts, pages, cursor = [], [], 0
    for span in spans:
        if parts:
            cursor += 2
        pages.append({"span_id": str(span.id), "document_id": str(span.document_id),
                      "page": span.page_number, "char_start": cursor, "char_end": cursor + len(span.text),
                      "locator": span.locator})
        parts.append(span.text)
        cursor += len(span.text)
    text = "\n\n".join(parts)
    authored = all(document.structure.get("authorship") == "user" for document in originals)
    document = EvidenceDocument(owner_user_id=owner, capture_id=capture_id, kind="document", full_text=text,
        parser="core.document_context", parser_version="1", derivation_key=key,
        source_content_hash=hashlib.sha256(text.encode()).hexdigest(),
        structure={"pages": pages, "authorship": "user" if authored else "source",
                   "authority_basis": "capture_intent" if authored else "source_document",
                   "observed_at": originals[0].structure.get("observed_at"),
                   "timezone": originals[0].structure.get("timezone")})
    session.add(document)
    await session.flush()
    for span in spans:
        await depend(session, owner, "evidence_span", span.id, "evidence_document", document.id)
        await copy_context(session, from_type="evidence_span", from_id=span.id,
                           to_type="evidence_document", to_id=document.id)
        await copy_policy(session, user_id=owner, from_type="evidence_span", from_id=span.id,
                          to_type="evidence_document", to_id=document.id)
    whole = EvidenceSpan(document_id=document.id, sequence=0, text=text, char_start=0, char_end=len(text),
        content_hash=document.source_content_hash, locator={"scope": "whole_document", "pages": pages})
    session.add(whole)
    await session.flush()
    await depend(session, owner, "evidence_document", document.id, "evidence_span", whole.id)
    await copy_context(session, from_type="evidence_document", from_id=document.id,
                       to_type="evidence_span", to_id=whole.id)
    await copy_policy(session, user_id=owner, from_type="evidence_document", from_id=document.id,
                      to_type="evidence_span", to_id=whole.id)
    return whole
