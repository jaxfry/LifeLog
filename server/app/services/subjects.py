"""Subject partitions and walls (megaloop Y).

One account, several subjects. The wall rules, enforced here and at the
grant/brief/MCP chokepoints that call in:

1. NULL ``subject_id`` is the owner-self partition, never "all subjects".
   Legacy rows and legacy grants therefore stay self-only when a proxy
   partition appears -- adding a subject must not retroactively widen
   any existing grant.
2. A proxy partition is readable only by a grant/brief explicitly scoped
   to that subject (or an explicit, step-up-gated all-subjects grant),
   and only while consent is ``granted``.
3. Consent precedes content: no assignment, grant, or brief for a
   ``pending`` subject. ``revoked``/``ended`` seal the partition --
   grants containing it are revoked, assignment stops, and even an
   all-subjects grant stops reading it. Owner export (handover) and
   erase stay available after sealing; that is their point.
4. Unknown-attribution rows (``subject_kind='unknown'``, NULL subject)
   belong to no partition: not self, not proxy. They stay quarantined.
"""

import io
import json
import re
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, or_
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.brief import BriefGrant
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink, MemoryPolicy
from app.models.files import Commitment, CommitmentProgress, Notification
from app.models.ingest import Event
from app.models.retrieval import SearchDocument
from app.models.subjects import Subject

VALID_KINDS: tuple[str, ...] = ("self", "household", "proxy", "client")
VALID_BASES: tuple[str, ...] = ("subject_direct", "guardian", "legal_proxy", "contract")
# Content models carrying a subject_id partition column, with the owner
# column name each uses.
PARTITIONED: tuple[tuple[type, str], ...] = (
    (Capture, "user_id"),
    (Event, "owner_user_id"),
    (Commitment, "owner_user_id"),
    (SearchDocument, "owner_user_id"),
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _slugify(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.strip().casefold()).strip("-")
    return slug[:80] or "subject"


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------

async def list_subjects(session: AsyncSession, owner_user_id: uuid.UUID) -> list[Subject]:
    return list((await session.execute(
        select(Subject).where(Subject.owner_user_id == owner_user_id)
        .order_by(col(Subject.created_at))
    )).scalars())


async def get_subject(
    session: AsyncSession, owner_user_id: uuid.UUID, subject_id: uuid.UUID,
) -> Subject | None:
    return await session.scalar(select(Subject).where(
        Subject.id == subject_id, Subject.owner_user_id == owner_user_id))


async def get_self_subject(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> Subject | None:
    return await session.scalar(select(Subject).where(
        Subject.owner_user_id == owner_user_id, Subject.kind == "self"))


async def ensure_self_subject(
    session: AsyncSession, owner_user_id: uuid.UUID, display_name: str = "Me",
) -> Subject:
    existing = await get_self_subject(session, owner_user_id)
    if existing is not None:
        return existing
    now = _utcnow()
    subject = Subject(
        owner_user_id=owner_user_id, slug="self", display_name=display_name,
        kind="self", consent_status="granted", consent_basis="self",
        consent_recorded_at=now, created_at=now, updated_at=now,
    )
    session.add(subject)
    await session.commit()
    await session.refresh(subject)
    return subject


async def create_subject(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    display_name: str,
    kind: str = "proxy",
    slug: str | None = None,
    consent_basis: str | None = None,
    consent_note: str | None = None,
) -> Subject:
    """Create a partition. Non-self starts pending unless a consent basis
    is recorded at creation (e.g. guardian for a baby)."""
    name = display_name.strip()
    if not name or len(name) > 200:
        raise ValueError("display_name must be between 1 and 200 characters.")
    if kind not in VALID_KINDS:
        raise ValueError(f"kind must be one of {VALID_KINDS}.")
    if kind == "self":
        return await ensure_self_subject(session, owner_user_id, name)
    if consent_basis is not None and consent_basis not in VALID_BASES:
        raise ValueError(f"consent_basis must be one of {VALID_BASES} for a non-self subject.")
    clean_slug = _slugify(slug or name)
    clash = await session.scalar(select(Subject.id).where(
        Subject.owner_user_id == owner_user_id, Subject.slug == clean_slug))
    if clash is not None:
        raise ValueError(f"A subject with slug {clean_slug!r} already exists.")
    now = _utcnow()
    granted = consent_basis is not None
    subject = Subject(
        owner_user_id=owner_user_id, slug=clean_slug, display_name=name,
        kind=kind,
        consent_status="granted" if granted else "pending",
        consent_basis=consent_basis,
        consent_note=(consent_note or "").strip()[:1000] or None,
        consent_recorded_at=now if granted else None,
        created_at=now, updated_at=now,
    )
    session.add(subject)
    await session.flush()
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_created", target_type="subject", target_id=subject.id,
        detail={"kind": kind, "consent_status": subject.consent_status},
    )
    await session.commit()
    await session.refresh(subject)
    return subject


def subject_is_open(subject: Subject) -> bool:
    """Open = content may be assigned and grants/briefs may read it."""
    return subject.consent_status == "granted" and subject.ended_at is None


async def _seal_grants(session: AsyncSession, subject: Subject) -> dict[str, int]:
    """Revoke every client grant naming this subject; delete its brief
    grants. All-subjects grants survive but stop reading the partition
    (resolve_grant_subjects only admits granted subjects)."""
    now = _utcnow()
    revoked = 0
    grants = list((await session.execute(select(ClientAccessGrant).where(
        ClientAccessGrant.owner_user_id == subject.owner_user_id,
        ClientAccessGrant.is_active == True,
    ))).scalars())
    for grant in grants:
        if str(subject.id) in [str(v) for v in (grant.subject_ids or [])]:
            grant.is_active = False
            grant.revoked_at = now
            session.add(grant)
            revoked += 1
    brief_rows = list((await session.execute(select(BriefGrant).where(
        BriefGrant.subject_id == subject.id))).scalars())
    for row in brief_rows:
        await session.delete(row)
    return {"client_grants_revoked": revoked, "brief_grants_deleted": len(brief_rows)}


async def record_consent(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    subject_id: uuid.UUID,
    basis: str,
    note: str | None = None,
) -> Subject:
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    if subject.kind == "self":
        raise ValueError("The self partition needs no consent record.")
    if subject.consent_status == "ended":
        raise ValueError("Subject has ended; create a new partition to resume.")
    if basis not in VALID_BASES:
        raise ValueError(f"basis must be one of {VALID_BASES}.")
    now = _utcnow()
    subject.consent_status = "granted"
    subject.consent_basis = basis
    if note:
        subject.consent_note = note.strip()[:1000]
    subject.consent_recorded_at = now
    subject.updated_at = now
    session.add(subject)
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_consent_granted", target_type="subject",
        target_id=subject.id, detail={"basis": basis},
    )
    await session.commit()
    await session.refresh(subject)
    return subject


async def revoke_consent(
    session: AsyncSession, *, owner_user_id: uuid.UUID, subject_id: uuid.UUID,
) -> tuple[Subject, dict[str, int]]:
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    if subject.kind == "self":
        raise ValueError("The self partition cannot have consent revoked.")
    if subject.consent_status == "ended":
        raise ValueError("Subject has already ended.")
    sealed = await _seal_grants(session, subject)
    subject.consent_status = "revoked"
    subject.updated_at = _utcnow()
    session.add(subject)
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_consent_revoked", target_type="subject",
        target_id=subject.id, detail=dict(sealed),
    )
    await session.commit()
    await session.refresh(subject)
    return subject, sealed


async def end_subject(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    subject_id: uuid.UUID,
    reason: str | None = None,
) -> tuple[Subject, dict[str, int]]:
    """End-of-subject: seal the partition permanently (grants revoked,
    assignment/read closed). Data remains for owner export/erase."""
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    if subject.kind == "self":
        raise ValueError("The self partition cannot be ended; delete the account instead.")
    if subject.consent_status == "ended":
        raise ValueError("Subject has already ended.")
    sealed = await _seal_grants(session, subject)
    now = _utcnow()
    subject.consent_status = "ended"
    subject.ended_at = now
    subject.end_reason = (reason or "").strip()[:500] or None
    subject.updated_at = now
    session.add(subject)
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_ended", target_type="subject",
        target_id=subject.id, detail=dict(sealed),
    )
    await session.commit()
    await session.refresh(subject)
    return subject, sealed


# --------------------------------------------------------------------------
# Scope resolution + partition predicate
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SubjectScope:
    """Partitions a grant/brief may read, resolved against live consent."""

    allowed_ids: frozenset[uuid.UUID]  # explicit subject ids (incl. self row if any)
    include_self_null: bool            # NULL subject_id rows (legacy self)
    all_subjects: bool                 # grant asked for every open partition
    explicit: bool                     # grant named subjects explicitly

    def allows_row(self, subject_id: uuid.UUID | None, subject_kind: str | None = None) -> bool:
        if subject_id is not None:
            return subject_id in self.allowed_ids
        if not self.include_self_null:
            return False
        # Unknown-attribution rows belong to no partition.
        return subject_kind is None or subject_kind == "self"


async def walls_active(session: AsyncSession, owner_user_id: uuid.UUID) -> bool:
    """True once any partitioned (non-NULL subject) content exists.

    Fast path for the overwhelmingly common single-subject account:
    legacy brief/search/timeline behaviour is untouched until a proxy
    partition actually holds content."""
    for model, owner_col in PARTITIONED:
        found = await session.scalar(
            sa_select(model.id).where(
                getattr(model, owner_col) == owner_user_id,
                model.subject_id.is_not(None),
            ).limit(1))
        if found is not None:
            return True
    return False


async def resolve_grant_subjects(
    session: AsyncSession, grant: ClientAccessGrant,
) -> tuple[SubjectScope | None, str | None]:
    """Resolve a client grant's subject scope against current consent.

    Fail closed: a named subject that is missing, another owner's,
    pending, revoked, or ended denies the whole request rather than
    silently narrowing (a narrowed brief looks like missing data; a
    denied one is legible)."""
    owner = grant.owner_user_id
    if grant.scope_all_subjects:
        open_subjects = list((await session.execute(select(Subject).where(
            Subject.owner_user_id == owner,
            Subject.consent_status == "granted",
            col(Subject.ended_at).is_(None),
        ))).scalars())
        return SubjectScope(
            allowed_ids=frozenset(s.id for s in open_subjects),
            include_self_null=True, all_subjects=True, explicit=False,
        ), None
    named = [str(v) for v in (grant.subject_ids or [])]
    if not named:
        self_subject = await get_self_subject(session, owner)
        return SubjectScope(
            allowed_ids=frozenset({self_subject.id}) if self_subject else frozenset(),
            include_self_null=True, all_subjects=False, explicit=False,
        ), None
    allowed: set[uuid.UUID] = set()
    include_null = False
    for raw in named:
        try:
            subject_id = uuid.UUID(raw)
        except ValueError:
            return None, "Grant names an invalid subject id."
        subject = await get_subject(session, owner, subject_id)
        if subject is None:
            return None, "Grant names a subject that no longer exists."
        if not subject_is_open(subject):
            return None, (
                f"Subject {subject.display_name!r} is not open "
                f"(consent {subject.consent_status}); access denied.")
        allowed.add(subject.id)
        if subject.kind == "self":
            include_null = True
    return SubjectScope(
        allowed_ids=frozenset(allowed), include_self_null=include_null,
        all_subjects=False, explicit=True,
    ), None


def partition_condition(model: type, scope: SubjectScope):
    """SQLAlchemy condition restricting ``model`` rows to ``scope``."""
    clauses = []
    if scope.allowed_ids:
        clauses.append(model.subject_id.in_(list(scope.allowed_ids)))
    if scope.include_self_null:
        null_clause = model.subject_id.is_(None)
        if hasattr(model, "subject_kind"):
            null_clause = null_clause & (model.subject_kind == "self")
        clauses.append(null_clause)
    if not clauses:
        return model.id.is_(None)  # empty scope reads nothing
    return or_(*clauses)


async def validate_subject_ids_for_grant(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    subject_ids: list[uuid.UUID] | None,
    scope_all_subjects: bool,
) -> list[str]:
    """Issue-time validation; returns normalized subject id strings."""
    if scope_all_subjects and subject_ids:
        raise ValueError("scope_all_subjects and subject_ids are mutually exclusive.")
    normalized: list[str] = []
    for subject_id in dict.fromkeys(subject_ids or []):
        subject = await get_subject(session, owner_user_id, subject_id)
        if subject is None:
            raise ValueError("One or more selected subjects were not found.")
        if not subject_is_open(subject):
            raise ValueError(
                f"Subject {subject.display_name!r} has no recorded consent "
                f"({subject.consent_status}); record consent before issuing a grant.")
        normalized.append(str(subject.id))
    return normalized


# --------------------------------------------------------------------------
# Assignment
# --------------------------------------------------------------------------

async def require_open_subject(
    session: AsyncSession, owner_user_id: uuid.UUID, subject_id: uuid.UUID,
) -> Subject:
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    if not subject_is_open(subject):
        raise ValueError(
            f"Subject {subject.display_name!r} is not open "
            f"(consent {subject.consent_status}); assignment refused.")
    return subject


async def assign_row(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    subject_id: uuid.UUID | None,
) -> dict:
    """Move one capture/event/commitment into a partition (or back to
    self with ``subject_id=None``). Target must be open; the source
    partition may be sealed (correcting a misattribution out of a
    revoked partition must stay possible). Search projections follow."""
    models = {"capture": (Capture, "user_id"), "event": (Event, "owner_user_id"),
              "commitment": (Commitment, "owner_user_id")}
    if target_type not in models:
        raise ValueError(f"target_type must be one of {tuple(models)}.")
    model, owner_col = models[target_type]
    row = await session.get(model, target_id)
    if row is None or getattr(row, owner_col) != owner_user_id:
        raise ValueError(f"{target_type} not found.")
    subject = None
    if subject_id is not None:
        subject = await require_open_subject(session, owner_user_id, subject_id)
    previous = row.subject_id
    row.subject_id = subject.id if subject else None
    if hasattr(row, "subject_kind"):
        if subject is None or subject.kind == "self":
            row.subject_kind = "self"
            row.subject_label = None
        else:
            row.subject_kind = "other"
            row.subject_label = subject.display_name
        row.attribution_source = "explicit"
    session.add(row)
    # Projections inherit the partition or search leaks across the wall.
    docs = list((await session.execute(select(SearchDocument).where(
        SearchDocument.source_type == target_type,
        SearchDocument.source_id == target_id,
    ))).scalars())
    for doc in docs:
        doc.subject_id = row.subject_id
        session.add(doc)
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_assigned", target_type=target_type, target_id=target_id,
        detail={"from_subject_id": str(previous) if previous else None,
                "to_subject_id": str(row.subject_id) if row.subject_id else None,
                "search_documents_updated": len(docs)},
    )
    await session.commit()
    return {"target_type": target_type, "target_id": str(target_id),
            "subject_id": str(row.subject_id) if row.subject_id else None,
            "search_documents_updated": len(docs)}


async def partition_counts(
    session: AsyncSession, owner_user_id: uuid.UUID, subject: Subject,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model, owner_col in PARTITIONED:
        rows = list((await session.execute(
            sa_select(model.id).where(
                getattr(model, owner_col) == owner_user_id,
                partition_condition(model, SubjectScope(
                    allowed_ids=frozenset({subject.id}),
                    include_self_null=subject.kind == "self",
                    all_subjects=False, explicit=True)),
            ))).scalars())
        counts[model.__tablename__] = len(rows)
    return counts


# --------------------------------------------------------------------------
# Per-subject export + erase
# --------------------------------------------------------------------------

def _iso(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat() if value else None


async def build_subject_export_zip(
    session: AsyncSession, *, owner_user_id: uuid.UUID, subject_id: uuid.UUID,
) -> bytes:
    """Portable ZIP of exactly one partition. Allowed in any consent
    state (handover after revoke/end is the point); owner-authenticated
    and step-up gated at the API layer. Search projections are excluded
    (rebuildable, and their text duplicates the sources)."""
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    scope = SubjectScope(
        allowed_ids=frozenset({subject.id}),
        include_self_null=subject.kind == "self",
        all_subjects=False, explicit=True)
    captures = list((await session.execute(
        select(Capture).where(Capture.user_id == owner_user_id,
                              partition_condition(Capture, scope))
        .order_by(col(Capture.captured_at)))).scalars())
    events = list((await session.execute(
        select(Event).where(Event.owner_user_id == owner_user_id,
                            partition_condition(Event, scope))
        .order_by(col(Event.start_time)))).scalars())
    commitments = list((await session.execute(
        select(Commitment).where(Commitment.owner_user_id == owner_user_id,
                                 partition_condition(Commitment, scope))
        .order_by(col(Commitment.created_at)))).scalars())
    manifest = {
        "format": "lifelog-subject-export/1",
        "exported_at": _iso(_utcnow()),
        "subject": {
            "id": str(subject.id), "slug": subject.slug,
            "display_name": subject.display_name, "kind": subject.kind,
            "consent_status": subject.consent_status,
            "consent_basis": subject.consent_basis,
            "consent_recorded_at": _iso(subject.consent_recorded_at),
            "ended_at": _iso(subject.ended_at),
        },
        "counts": {"captures": len(captures), "events": len(events),
                   "commitments": len(commitments)},
        "excluded": [
            "search_documents (rebuildable projection of the above)",
            "other subject partitions, including owner-self when exporting a proxy",
            "derived claims/readings not yet subject-tagged (see Y-walls report)",
        ],
    }
    payload = {
        "manifest": manifest,
        "captures": [{
            "id": str(c.id), "kind": c.kind, "captured_at": _iso(c.captured_at),
            "timezone": c.timezone, "intent": c.intent,
            "text_content": c.text_content, "status": c.status,
            "actor_kind": c.actor_kind, "subject_kind": c.subject_kind,
        } for c in captures],
        "events": [{
            "id": str(e.id), "event_type": e.event_type,
            "start_time": _iso(e.start_time), "end_time": _iso(e.end_time),
            "data": e.data, "subject_kind": e.subject_kind,
        } for e in events],
        "commitments": [{
            "id": str(c.id), "title": c.title, "description": c.description,
            "status": c.status, "due_at": _iso(c.due_at),
            "completed_at": _iso(c.completed_at),
        } for c in commitments],
    }
    lines = [f"# {subject.display_name} — LifeLog subject export", "",
             f"Consent: {subject.consent_status} ({subject.consent_basis or 'none recorded'})",
             "", "## Commitments", ""]
    lines += [f"- [{c['status']}] {c['title']}" + (f" (due {c['due_at']})" if c["due_at"] else "")
              for c in payload["commitments"]] or ["- none"]
    lines += ["", "## Captures", ""]
    lines += [f"- {c['captured_at']} {c['kind']}: {(c['text_content'] or c['intent'] or '')[:200]}"
              for c in payload["captures"]] or ["- none"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        archive.writestr("subject.json", json.dumps(payload, indent=2, default=str))
        archive.writestr("subject.md", "\n".join(lines) + "\n")
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_exported", target_type="subject", target_id=subject.id,
        detail={"counts": manifest["counts"]},
    )
    await session.commit()
    return buffer.getvalue()


async def erase_subject_partition(
    session: AsyncSession, *, owner_user_id: uuid.UUID, subject_id: uuid.UUID,
) -> dict:
    """Delete one partition's tagged rows (captures via the full
    erase_capture cascade). The subject row remains as a sealed record
    unless it never held content. Returns content-free counts."""
    subject = await get_subject(session, owner_user_id, subject_id)
    if subject is None:
        raise ValueError("Subject not found.")
    if subject.kind == "self":
        raise ValueError("The self partition cannot be erased per-subject.")
    sealed = await _seal_grants(session, subject)
    scope = SubjectScope(
        allowed_ids=frozenset({subject.id}), include_self_null=False,
        all_subjects=False, explicit=True)
    captures = list((await session.execute(
        select(Capture).where(Capture.user_id == owner_user_id,
                              partition_condition(Capture, scope)))).scalars())
    from app.services.capture_privacy import erase_capture

    files_to_unlink: list[Path] = []
    for capture in captures:
        paths, _report = await erase_capture(
            session, capture=capture, owner_user_id=owner_user_id,
            cascade_commitments=True)
        files_to_unlink.extend(paths)
    commitments = list((await session.execute(
        select(Commitment).where(Commitment.owner_user_id == owner_user_id,
                                 partition_condition(Commitment, scope)))).scalars())
    commitment_ids = [c.id for c in commitments]
    if commitment_ids:
        await session.execute(delete(CommitmentProgress).where(
            col(CommitmentProgress.commitment_id).in_(commitment_ids)))
        await session.execute(delete(Notification).where(
            col(Notification.commitment_id).in_(commitment_ids)))
        await session.execute(delete(ContextLink).where(
            ContextLink.target_type == "commitment",
            col(ContextLink.target_id).in_(commitment_ids)))
        await session.execute(delete(MemoryPolicy).where(
            MemoryPolicy.target_type == "commitment",
            col(MemoryPolicy.target_id).in_(commitment_ids)))
        for commitment in commitments:
            await session.delete(commitment)
    events = list((await session.execute(
        select(Event).where(Event.owner_user_id == owner_user_id,
                            partition_condition(Event, scope)))).scalars())
    for event in events:
        await session.delete(event)
    docs = list((await session.execute(
        select(SearchDocument).where(SearchDocument.owner_user_id == owner_user_id,
                                     partition_condition(SearchDocument, scope)))).scalars())
    for doc in docs:
        await session.delete(doc)
    if subject.consent_status != "ended":
        subject.consent_status = "ended"
        subject.ended_at = _utcnow()
        subject.end_reason = subject.end_reason or "partition erased"
    subject.updated_at = _utcnow()
    session.add(subject)
    counts = {"captures": len(captures), "commitments": len(commitments),
              "events": len(events), "search_documents": len(docs), **sealed}
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="subject_partition_erased", target_type="subject",
        target_id=subject.id, detail=dict(counts),
    )
    await session.commit()
    for path in files_to_unlink:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass
    return counts


async def row_partition_allowed(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    scope: SubjectScope,
    source_type: str | None,
    source_id: uuid.UUID,
) -> bool | None:
    """Is this source row inside ``scope``? ``None`` = source type carries
    no partition tag (claims, evidence docs, ...): callers fail closed
    when walls are active and the grant is not all-subjects."""
    models = {"capture": (Capture, "user_id"), "event": (Event, "owner_user_id"),
              "commitment": (Commitment, "owner_user_id"),
              "search_document": (SearchDocument, "owner_user_id")}
    entry = models.get(source_type or "")
    if entry is None:
        return None
    model, owner_col = entry
    row = await session.get(model, source_id)
    if row is None or getattr(row, owner_col) != owner_user_id:
        return False
    return scope.allows_row(row.subject_id, getattr(row, "subject_kind", None))
