import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from sqlalchemy import and_, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.core.logger import get_logger
from app.models.ingest import Event
from app.models.kernel import Entity, EntityAlias, Relation
from app.models.processing import DailySummary, TimelineEntry
from app.models.retrieval import EmbeddingRecord, SearchDocument
from app.services.ai import embedding_with_fallback, embeddings_with_fallback
from app.services.context import disclosure_clause, has_restrictions, target_visible, visible_targets
from app.services.model_router import ModelRole, model_router

logger = get_logger(__name__)


def _content_hash(content: str) -> str:
    return sha256(content.encode("utf-8")).hexdigest()


def _embedding_model_name() -> str:
    deployment = model_router.require(ModelRole.EMBEDDING)[0]
    return f"{deployment.provider}:{deployment.model}:truncate-{settings.EMBEDDING_DIMENSIONS}"


async def _store_embedding(
    session: AsyncSession,
    document: SearchDocument,
    embedding: list[float],
    embedding_model: str,
) -> EmbeddingRecord:
    """Keep a model/version-specific vector while retaining legacy dual-write."""
    content_hash = _content_hash(document.content)
    existing = (
        (
            await session.execute(
                select(EmbeddingRecord).where(
                    EmbeddingRecord.search_document_id == document.id,
                    EmbeddingRecord.embedding_model == embedding_model,
                    EmbeddingRecord.content_hash == content_hash,
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        existing.is_current = True
        session.add(existing)
        return existing
    await session.execute(
        EmbeddingRecord.__table__.update()
        .where(EmbeddingRecord.search_document_id == document.id)
        .values(is_current=False)
    )
    record = EmbeddingRecord(
        owner_user_id=document.owner_user_id,
        search_document_id=document.id,
        embedding=embedding,
        embedding_model=embedding_model,
        content_hash=content_hash,
    )
    session.add(record)
    await session.flush()
    return record


@dataclass
class RecallHit:
    source_type: str
    source_id: uuid.UUID
    title: str | None
    content: str
    occurred_at: datetime | None
    score: float
    reasons: list[str]
    metadata: dict


async def upsert_search_document(
    session: AsyncSession,
    *,
    source_type: str,
    source_id: uuid.UUID,
    content: str,
    title: str | None = None,
    occurred_at: datetime | None = None,
    logical_date: str | None = None,
    version: int = 1,
    metadata: dict | None = None,
    generate_embedding: bool = False,
    subject_id: uuid.UUID | None = None,
) -> SearchDocument:
    """Write the rebuildable retrieval projection without owning source truth."""
    existing = (
        (
            await session.execute(
                select(SearchDocument).where(
                    SearchDocument.source_type == source_type,
                    SearchDocument.source_id == source_id,
                    SearchDocument.version == version,
                )
            )
        )
        .scalars()
        .first()
    )
    document = existing or SearchDocument(
        source_type=source_type,
        source_id=source_id,
        version=version,
        content=content,
    )
    content_changed = existing is not None and document.content != content
    document.title = title
    metadata = metadata or {}
    raw_owner = metadata.get("owner_user_id")
    if raw_owner is not None:
        document.owner_user_id = uuid.UUID(str(raw_owner))
    document.content = content
    # Subject wall: projection inherits the source row's partition so
    # search cannot surface a proxy capture to a self-scoped grant.
    if subject_id is not None:
        document.subject_id = subject_id
        document.subject_kind = "other"
    elif source_type in ("capture", "event", "commitment",
                         "memory_claim", "memory_reading", "open_loop"):
        from app.models.captures import Capture as _Capture
        from app.models.claims import MemoryClaim as _Claim
        from app.models.files import Commitment as _Commitment
        from app.models.ingest import Event as _Event
        from app.models.intelligence import MemoryReading as _Reading
        from app.models.open_loops import OpenLoop as _Loop
        _model = {"capture": _Capture, "event": _Event,
                  "commitment": _Commitment, "memory_claim": _Claim,
                  "memory_reading": _Reading, "open_loop": _Loop}[source_type]
        _source = await session.get(_model, source_id)
        if _source is not None:
            document.subject_id = _source.subject_id
            document.subject_kind = getattr(_source, "subject_kind", None) or (
                "other" if _source.subject_id else "self")
            if document.owner_user_id is None:
                document.owner_user_id = getattr(
                    _source, 'user_id', None) or getattr(
                    _source, 'owner_user_id', None)
    document.occurred_at = occurred_at
    document.logical_date = logical_date
    document.metadata_ = {**(document.metadata_ or {}), **metadata}
    document.is_superseded = False
    if content_changed:
        document.embedding = None
        document.embedding_model = None
        await session.execute(
            EmbeddingRecord.__table__.update()
            .where(EmbeddingRecord.search_document_id == document.id)
            .values(is_current=False)
        )
    session.add(document)
    await session.flush()
    if generate_embedding and document.embedding is None and (document.owner_user_id is None or await target_visible(
        session, user_id=document.owner_user_id, target_type=source_type, target_id=source_id, area_id=None,
    )):
        try:
            document.embedding = await embedding_with_fallback(
                content, db_session=session, owner_user_id=document.owner_user_id)
            document.embedding_model = _embedding_model_name()
            await _store_embedding(session, document, document.embedding, document.embedding_model)
        except Exception as exc:
            # Semantic recall is optional infrastructure. Lexical indexing must survive.
            logger.info("Embedding unavailable for %s/%s: %s", source_type, source_id, exc)
    session.add(document)
    await session.flush()
    return document


async def embed_pending_documents(session: AsyncSession, *, limit: int = 100) -> int:
    """Bounded semantic enrichment, intentionally outside source transactions."""
    if not model_router.deployments_for(ModelRole.EMBEDDING):
        return 0
    documents = (
        (
            await session.execute(
                select(SearchDocument)
                .where(
                    SearchDocument.is_superseded == False,
                    SearchDocument.embedding.is_(None),
                    col(SearchDocument.source_type).in_(
                        (
                            "daily_summary",
                            "timeline",
                            "capture",
                            "entity",
                            "artifact_chunk",
                            "evidence_span",
                            "memory_claim",
                            "memory_reading",
                        )
                    ),
                )
                .order_by(
                    (SearchDocument.source_type == "daily_summary").desc(),
                    (SearchDocument.source_type == "timeline").desc(),
                    col(SearchDocument.created_at).asc(),
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not documents:
        return 0
    from app.core.lifecycle_lock import lock_memory

    permitted = []
    for document in documents:
        await lock_memory(session, document.owner_user_id)
        if document.owner_user_id is None or await target_visible(
            session, user_id=document.owner_user_id, target_type=document.source_type,
            target_id=document.source_id, area_id=None,
        ):
            permitted.append(document)
    documents = permitted
    if not documents:
        return 0
    completed = 0
    # Do not mix owners in provider batches or assign another owner's spend.
    owners = {document.owner_user_id for document in documents}
    for owner in owners:
        batch = [document for document in documents if document.owner_user_id == owner]
        try:
            embeddings = await embeddings_with_fallback([document.content for document in batch],
                                                        db_session=session, owner_user_id=owner)
        except Exception as exc:
            logger.warning("Embedding batch failed: %s", exc)
            continue
        for document, embedding in zip(batch, embeddings, strict=True):
            document.embedding = embedding
            document.embedding_model = _embedding_model_name()
            await _store_embedding(session, document, embedding, document.embedding_model)
            session.add(document)
            completed += 1
    await session.flush()
    return completed


async def retrieve(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 12,
    source_types: set[str] | None = None,
    user_id: uuid.UUID | None = None,
    area_id: uuid.UUID | None = None,
    require_owner_metadata: bool = False,
    occurred_from: datetime | None = None,
    occurred_until: datetime | None = None,
    logical_from: str | None = None,
    logical_until: str | None = None,
    allow_semantic: bool = True,
    match_any_term: bool = False,
    exclude_source_ids: set[uuid.UUID] | None = None,
    candidate_multiplier: int = 12,
    stats: dict | None = None,
    include_selected_areas: bool = False,
) -> list[RecallHit]:
    """Hybrid lexical/semantic retrieval with reciprocal-rank fusion.

    Candidates are capped deterministically at ``limit *
    candidate_multiplier`` after SQL-side scoring, so exact matches are
    ranked before the cut, never dropped by insertion order. When
    ``stats`` is passed it is filled with the cap accounting
    (``candidates_considered``/``candidates_truncated``/``visible_dropped``)
    so callers can signal truncation instead of silently narrowing.
    """
    candidate_cap = limit * candidate_multiplier
    lexical = await _lexical_documents(
        session,
        query,
        candidate_cap,
        source_types,
        occurred_from=occurred_from,
        occurred_until=occurred_until,
        logical_from=logical_from,
        logical_until=logical_until,
        user_id=user_id,
        area_id=area_id,
        exclude_source_ids=exclude_source_ids,
        match_any_term=match_any_term,
        include_selected_areas=include_selected_areas,
    )
    lexical_considered = len(lexical)
    lexical = await _filter_scoped_documents(
        session,
        lexical,
        user_id=user_id,
        area_id=area_id,
        require_owner_metadata=require_owner_metadata,
        include_selected_areas=include_selected_areas,
    )
    if stats is not None:
        stats.update(
            candidate_cap=candidate_cap,
            candidates_considered=lexical_considered,
            # Cap hit means more matching documents may exist beyond the
            # ranked cut; exact/phrase matches rank first in SQL, so this
            # signals breadth truncation, not exact-match loss.
            candidates_truncated=lexical_considered >= candidate_cap,
            visible_dropped=lexical_considered - len(lexical),
        )
    semantic: list[tuple[SearchDocument, float]] = []
    # A precise multiword name already found verbatim does not need a remote
    # embedding request to rediscover it. The agent can broaden a later query
    # when related context is needed; freshly saved text is immediately usable.
    exact_phrase = len(query.split()) >= 2 and any(
        query.strip().casefold() in document.content.casefold() for document, _score in lexical
    )
    # FE (R09 obj.4): name which retrieval actually ran. An agent that
    # cannot distinguish "not in your life" from "semantic half never
    # ran" will confidently answer from absence; stats carries the
    # degradation reason to the payload instead of only the log.
    semantic_skip_reason: str | None = None
    if not allow_semantic:
        semantic_skip_reason = "disabled_by_caller"
    elif exact_phrase:
        semantic_skip_reason = "exact_phrase_lexical_hit"
    elif not model_router.deployments_for(ModelRole.EMBEDDING):
        semantic_skip_reason = "no_embedding_deployment"
    elif session.bind is None or session.bind.dialect.name != "postgresql":
        semantic_skip_reason = "vector_store_unavailable"
    use_vectors = semantic_skip_reason is None
    if use_vectors:
        # Avoid disclosing a query to an embedding provider when this scope has
        # no vectors to compare it with, including on a fresh installation.
        eligible = select(SearchDocument.id).where(
            SearchDocument.is_superseded == False,
            or_(SearchDocument.embedding.is_not(None), select(EmbeddingRecord.id).where(
                EmbeddingRecord.search_document_id == SearchDocument.id, EmbeddingRecord.is_current == True,
            ).exists()),
        )
        restricted = user_id is not None and await has_restrictions(session, user_id, area_id)
        if user_id is not None:
            eligible = eligible.where(SearchDocument.owner_user_id == user_id)
            if restricted:
                eligible = eligible.where(disclosure_clause(
                    user_id, SearchDocument.source_type, SearchDocument.source_id, area_id,
                    include_selected_areas=include_selected_areas))
        if source_types:
            eligible = eligible.where(col(SearchDocument.source_type).in_(source_types))
        if exclude_source_ids:
            eligible = eligible.where(col(SearchDocument.source_id).notin_(exclude_source_ids))
        eligible = _apply_temporal_filter(eligible, occurred_from=occurred_from, occurred_until=occurred_until,
                                          logical_from=logical_from, logical_until=logical_until)
        use_vectors = await session.scalar(eligible.limit(1)) is not None
        if not use_vectors:
            semantic_skip_reason = "no_indexed_vectors_in_scope"
    semantic_ran = False
    if use_vectors:
        try:
            query_embedding = await embedding_with_fallback(query, db_session=session, owner_user_id=user_id)
            distance = EmbeddingRecord.embedding.cosine_distance(query_embedding)
            statement = (
                select(SearchDocument, distance.label("distance"))
                .join(EmbeddingRecord, EmbeddingRecord.search_document_id == SearchDocument.id)
                .where(SearchDocument.is_superseded == False, EmbeddingRecord.is_current == True)
                .order_by(distance)
                .limit(candidate_cap)
            )
            if exclude_source_ids:
                statement = statement.where(col(SearchDocument.source_id).notin_(exclude_source_ids))
            if source_types:
                statement = statement.where(col(SearchDocument.source_type).in_(source_types))
            if user_id is not None:
                statement = statement.where(SearchDocument.owner_user_id == user_id)
                if restricted:
                    statement = statement.where(disclosure_clause(
                        user_id, SearchDocument.source_type, SearchDocument.source_id, area_id,
                        include_selected_areas=include_selected_areas))
            statement = _apply_temporal_filter(
                statement,
                occurred_from=occurred_from,
                occurred_until=occurred_until,
                logical_from=logical_from,
                logical_until=logical_until,
            )
            rows = (await session.execute(statement)).all()
            semantic_rows = list(rows)
            legacy_distance = SearchDocument.embedding.cosine_distance(query_embedding)
            legacy_statement = (
                select(SearchDocument, legacy_distance.label("distance"))
                .where(
                    SearchDocument.is_superseded == False,
                    SearchDocument.embedding.is_not(None),
                    ~SearchDocument.id.in_(
                        select(EmbeddingRecord.search_document_id).where(
                            EmbeddingRecord.is_current == True
                        )
                    ),
                )
                .order_by(legacy_distance)
                .limit(candidate_cap)
            )
            if exclude_source_ids:
                legacy_statement = legacy_statement.where(col(SearchDocument.source_id).notin_(exclude_source_ids))
            if source_types:
                legacy_statement = legacy_statement.where(
                    col(SearchDocument.source_type).in_(source_types)
                )
            if user_id is not None:
                legacy_statement = legacy_statement.where(SearchDocument.owner_user_id == user_id)
                if restricted:
                    legacy_statement = legacy_statement.where(disclosure_clause(
                        user_id, SearchDocument.source_type, SearchDocument.source_id, area_id,
                        include_selected_areas=include_selected_areas))
            legacy_statement = _apply_temporal_filter(
                legacy_statement,
                occurred_from=occurred_from,
                occurred_until=occurred_until,
                logical_from=logical_from,
                logical_until=logical_until,
            )
            semantic_rows.extend((await session.execute(legacy_statement)).all())
            semantic_rows.sort(key=lambda row: float(row[1]))
            semantic = [
                (doc, max(0.0, 1.0 - float(distance_value)))
                for doc, distance_value in semantic_rows[: candidate_cap]
            ]
            semantic = await _filter_scoped_documents(
                session,
                semantic,
                user_id=user_id,
                area_id=area_id,
                require_owner_metadata=require_owner_metadata,
                include_selected_areas=include_selected_areas,
            )
            semantic_ran = True
        except Exception as exc:
            semantic_skip_reason = "embedding_provider_error"
            logger.info("Semantic retrieval unavailable: %s", exc)
    if stats is not None:
        stats.update(
            lexical_ran=True,
            semantic_ran=semantic_ran,
            semantic_skip_reason=None if semantic_ran else semantic_skip_reason,
        )

    fused: dict[uuid.UUID, tuple[SearchDocument, float, list[str]]] = {}
    for reason, ranked in (("lexical", lexical), ("semantic", semantic)):
        for rank, (document, _raw_score) in enumerate(ranked, start=1):
            prior = fused.get(document.id)
            # PostgreSQL text ranks and cosine similarities are different units.
            # Fuse ranks only; raw cosine scores otherwise bury freshly indexed
            # exact matches that do not have an embedding yet.
            score = (prior[1] if prior else 0.0) + 1.0 / (60 + rank)
            reasons = [*(prior[2] if prior else []), reason]
            fused[document.id] = (document, score, reasons)
    source_boost = {
        "daily_summary": 0.025,
        "timeline": 0.020,
        "capture": 0.018,
        "artifact_chunk": 0.012,
        "evidence_span": 0.025,
        "memory_claim": 0.022,
        "memory_reading": 0.020,
        "entity": 0.010,
        "event": 0.0,
    }
    query_terms = set(re.findall(r"[\w'-]+", query.casefold()))
    query_terms = {term for term in query_terms if len(term) >= 3}
    # Tokenize each candidate once; relevance/novelty previously re-ran
    # the regex over full content three times per candidate.
    term_sets: dict[uuid.UUID, set[str]] = {}
    relevance_by_id: dict[uuid.UUID, float] = {}
    for document, score, _reasons in fused.values():
        terms = set(re.findall(r"[\w'-]+", document.content.casefold()))
        term_sets[document.id] = terms
        coverage = len(terms & query_terms) / max(len(query_terms), 1)
        relevance_by_id[document.id] = (
            score + source_boost.get(document.source_type, 0.005) + coverage * 0.1
        )

    candidates = sorted(
        fused.values(), key=lambda item: relevance_by_id[item[0].id], reverse=True,
    )
    ordered = []
    per_type: dict[str, int] = {}
    selected_terms: set[str] = set()
    event_cap = min(3, max(2, limit // 3))
    for candidate in candidates:
        source_type = candidate[0].source_type
        if source_type == "event" and per_type.get(source_type, 0) >= event_cap:
            continue
        candidate_terms = term_sets[candidate[0].id]
        novelty = len(candidate_terms - selected_terms) / max(len(candidate_terms), 1)
        # Stable deterministic reranking: query coverage wins, while novelty
        # prevents one repetitive source from consuming the whole answer.
        candidate = (candidate[0], relevance_by_id[candidate[0].id] + novelty * 0.005, candidate[2])
        ordered.append(candidate)
        per_type[source_type] = per_type.get(source_type, 0) + 1
        selected_terms |= candidate_terms
        if len(ordered) >= limit:
            break
    return [
        RecallHit(
            source_type=doc.source_type,
            source_id=doc.source_id,
            title=doc.title,
            content=doc.content,
            occurred_at=doc.occurred_at,
            score=score,
            reasons=reasons,
            metadata=doc.metadata_,
        )
        for doc, score, reasons in ordered
    ]


async def semantic_recall_available(session: AsyncSession) -> bool:
    """Whether this request can execute the semantic half of hybrid recall."""
    if not (
        model_router.deployments_for(ModelRole.EMBEDDING)
        and session.bind is not None
        and session.bind.dialect.name == "postgresql"
    ):
        return False
    count = await session.scalar(select(func.count(EmbeddingRecord.id)).where(EmbeddingRecord.is_current == True))
    return bool(count)


async def graph_context(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 20,
    user_id: uuid.UUID | None = None,
    area_id: uuid.UUID | None = None,
    occurred_from: datetime | None = None,
    occurred_until: datetime | None = None,
    include_selected_areas: bool = False,
) -> list[dict]:
    """Discover relevant entities, then return current facts around them."""
    terms = [term for term in re.findall(r"[\w.-]+", query.casefold()) if len(term) >= 3]
    if not terms:
        return []
    entity_statement = (
        select(Entity).where(Entity.is_superseded == False).where(func.lower(Entity.name).contains(max(terms, key=len)))
    )
    if user_id is not None:
        entity_statement = entity_statement.where(Entity.owner_user_id == user_id)
    entities = (await session.execute(entity_statement.limit(8))).scalars().all()
    if not entities:
        alias_statement = (
            select(EntityAlias)
            .join(
                Entity,
                Entity.id == EntityAlias.entity_id,
            )
            .where(
                Entity.is_superseded == False,
                func.lower(EntityAlias.alias).contains(max(terms, key=len)),
            )
        )
        if user_id is not None:
            alias_statement = alias_statement.where(Entity.owner_user_id == user_id)
        aliases = (await session.execute(alias_statement.limit(8))).scalars().all()
        entity_ids = [alias.entity_id for alias in aliases]
        if entity_ids:
            alias_statement = select(Entity).where(col(Entity.id).in_(entity_ids), Entity.is_superseded == False)
            if user_id is not None:
                alias_statement = alias_statement.where(Entity.owner_user_id == user_id)
            entities = (await session.execute(alias_statement)).scalars().all()
    if not entities:
        return []
    ids = [entity.id for entity in entities]
    from app.services.kernel import entity_family_ids_many

    family_ids = await entity_family_ids_many(session, ids)
    relation_statement = (
        select(Relation)
        .where(Relation.is_superseded == False, Relation.invalidated_at.is_(None))
        .where((col(Relation.subject_id).in_(list(family_ids))) | (col(Relation.object_id).in_(list(family_ids))))
        .order_by(col(Relation.occurred_from).desc())
        .limit(limit)
    )
    if user_id is not None:
        relation_statement = relation_statement.where(Relation.owner_user_id == user_id)
    if occurred_from is not None:
        relation_statement = relation_statement.where(
            or_(Relation.occurred_until.is_(None), Relation.occurred_until >= occurred_from)
        )
    if occurred_until is not None:
        relation_statement = relation_statement.where(Relation.occurred_from < occurred_until)
    relations = (await session.execute(relation_statement)).scalars().all()
    if user_id is not None:
        # One bulk visibility pass over every lineage source instead of a
        # recursive-CTE target_visible per relation per source.
        lineage_targets = [
            (source_type, source_id)
            for relation in relations
            for source_type, source_id in (
                ("event", relation.source_event_id),
                ("file_attachment", relation.source_file_id),
                ("artifact_chunk", relation.source_chunk_id),
            )
            if source_id is not None
        ]
        visible_lineage = await visible_targets(
            session, user_id=user_id, targets=lineage_targets,
            area_ids=[area_id] if area_id is not None else None,
            include_selected_areas=include_selected_areas,
        )
        scoped_relations = []
        for relation in relations:
            lineage = [
                ("event", relation.source_event_id),
                ("file_attachment", relation.source_file_id),
                ("artifact_chunk", relation.source_chunk_id),
            ]
            visible = area_id is None and not any(source_id for _, source_id in lineage)
            if not visible:
                visible = any(
                    source_id is not None and (source_type, source_id) in visible_lineage
                    for source_type, source_id in lineage
                )
            if visible:
                scoped_relations.append(relation)
        relations = scoped_relations
    all_entity_ids = set(ids)
    for relation in relations:
        if relation.subject_type == "entity":
            all_entity_ids.add(relation.subject_id)
        if relation.object_type == "entity":
            all_entity_ids.add(relation.object_id)
    names = {
        entity.id: entity
        for entity in (await session.execute(select(Entity).where(col(Entity.id).in_(list(all_entity_ids)))))
        .scalars()
        .all()
    }
    event_ids = {relation.subject_id for relation in relations if relation.subject_type == "event"} | {
        relation.object_id for relation in relations if relation.object_type == "event"
    }
    graph_events = {
        event.id: event
        for event in (await session.execute(select(Event).where(col(Event.id).in_(list(event_ids))))).scalars().all()
    }

    # Batch-resolve superseded display names level by level instead of a
    # session.get chain per relation endpoint.
    superseded = [e for e in names.values() if e.is_superseded and e.superseded_by]
    frontier = [e.superseded_by for e in superseded if e.superseded_by not in names]
    while frontier:
        rows = (await session.execute(
            select(Entity).where(col(Entity.id).in_(frontier))
        )).scalars().all()
        frontier = []
        for row in rows:
            if row.id not in names:
                names[row.id] = row
                if row.superseded_by is not None and row.superseded_by not in names:
                    frontier.append(row.superseded_by)

    def display_name(entity_id: uuid.UUID) -> str:
        entity = names.get(entity_id)
        if entity is None:
            return str(entity_id)
        current, seen = entity, set()
        while current.superseded_by is not None and current.id not in seen:
            seen.add(current.id)
            nxt = names.get(current.superseded_by)
            if nxt is None:
                break
            current = nxt
        return current.name or entity.name or str(entity_id)

    def event_display_name(event_id: uuid.UUID) -> str:
        event = graph_events.get(event_id)
        if event is None:
            return str(event_id)
        data = event.data or {}
        return str(
            data.get("title") or data.get("name") or data.get("app") or data.get("url") or event.event_type
        ).strip()

    return [
        {
            "subject": (
                display_name(relation.subject_id)
                if relation.subject_type == "entity"
                else event_display_name(relation.subject_id)
            ),
            "predicate": relation.predicate,
            "object": (
                display_name(relation.object_id)
                if relation.object_type == "entity"
                else event_display_name(relation.object_id)
            ),
            "occurred_from": relation.occurred_from,
            "occurred_until": relation.occurred_until,
            "confidence": relation.confidence,
            "source_event_id": relation.source_event_id,
            "source_file_id": relation.source_file_id,
            "source_chunk_id": relation.source_chunk_id,
        }
        for relation in relations
    ]


async def backfill_search_documents(session: AsyncSession, *, limit: int = 1000) -> dict[str, int]:
    """Rebuild recall documents from durable source tables; safe to rerun."""
    counts: dict[str, int] = {"event": 0, "timeline": 0, "daily_summary": 0, "entity": 0}
    events = (await session.execute(select(Event).where(Event.is_superseded == False).limit(limit))).scalars().all()
    for event in events:
        await upsert_search_document(
            session,
            source_type="event",
            source_id=event.id,
            title=event.event_type,
            content=f"{event.event_type}\n{event.data}",
            occurred_at=event.start_time,
            logical_date=event.logical_date,
            metadata={
                "event_type": event.event_type,
                "owner_user_id": str(event.owner_user_id) if event.owner_user_id else None,
            },
        )
        counts["event"] += 1
    entries = (await session.execute(select(TimelineEntry).limit(limit))).scalars().all()
    for entry in entries:
        await upsert_search_document(
            session,
            source_type="timeline",
            source_id=entry.id,
            title=entry.activity,
            content="\n".join(filter(None, [entry.activity, entry.category, entry.notes])),
            occurred_at=entry.start_time,
            logical_date=entry.logical_date,
            metadata={
                "owner_user_id": str(entry.owner_user_id) if entry.owner_user_id else None,
            },
        )
        counts["timeline"] += 1
    summaries = (await session.execute(select(DailySummary).limit(limit))).scalars().all()
    for summary in summaries:
        await upsert_search_document(
            session,
            source_type="daily_summary",
            source_id=summary.id,
            title=summary.logical_date,
            content=summary.summary_text,
            logical_date=summary.logical_date,
            metadata={
                "owner_user_id": (str(summary.owner_user_id) if summary.owner_user_id else None),
            },
        )
        counts["daily_summary"] += 1
    entities = (await session.execute(select(Entity).where(Entity.is_superseded == False).limit(limit))).scalars().all()
    for entity in entities:
        await upsert_search_document(
            session,
            source_type="entity",
            source_id=entity.id,
            title=entity.name,
            content=f"{entity.entity_type}: {entity.name or ''}\n{entity.data or {}}",
            metadata={
                "entity_type": entity.entity_type,
                "owner_user_id": str(entity.owner_user_id) if entity.owner_user_id else None,
            },
        )
        counts["entity"] += 1
    return counts


async def _lexical_documents(
    session: AsyncSession,
    query: str,
    limit: int,
    source_types: set[str] | None,
    *,
    occurred_from: datetime | None = None,
    occurred_until: datetime | None = None,
    logical_from: str | None = None,
    logical_until: str | None = None,
    user_id: uuid.UUID | None = None,
    area_id: uuid.UUID | None = None,
    exclude_source_ids: set[uuid.UUID] | None = None,
    match_any_term: bool = False,
    include_selected_areas: bool = False,
) -> list[tuple[SearchDocument, float]]:
    from sqlalchemy.orm import defer

    # Never drag the 768-float embedding column through candidate ranking.
    statement = select(SearchDocument).where(
        SearchDocument.is_superseded == False,
    ).options(defer(SearchDocument.embedding))
    if exclude_source_ids:
        statement = statement.where(col(SearchDocument.source_id).notin_(exclude_source_ids))
    if user_id is not None:
        statement = statement.where(SearchDocument.owner_user_id == user_id)
        # Disclosure CTE is a tautology with no restricted policy in scope;
        # materializing it per search was corpus-shaped cost for nothing.
        if await has_restrictions(session, user_id, area_id):
            statement = statement.where(disclosure_clause(
                user_id, SearchDocument.source_type, SearchDocument.source_id, area_id,
                include_selected_areas=include_selected_areas))
    if source_types:
        statement = statement.where(col(SearchDocument.source_type).in_(source_types))
    statement = _apply_temporal_filter(
        statement,
        occurred_from=occurred_from,
        occurred_until=occurred_until,
        logical_from=logical_from,
        logical_until=logical_until,
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        # 'simple', not 'english' (audit B2): English stemming/stopwords
        # mangled French-immersion and other non-English content. The
        # semantic path covers stemming loss; exact tokens survive in
        # every language.
        vector = func.to_tsvector("simple", SearchDocument.content)
        # For similarity proposals a changed word should not eliminate a
        # candidate before scoring. SQLite already uses any-term retrieval.
        # Leave ordinary searches and the semantic query unchanged.
        if match_any_term:
            tokens = re.findall(r"\w{3,}", query)[:12]
            if len(tokens) > 1:
                query = " OR ".join(tokens)
        parsed_query = func.websearch_to_tsquery("simple", query)
        rank = func.ts_rank_cd(vector, parsed_query)
        ranked_statement = (
            statement.add_columns(rank.label("rank"))
            .where(vector.op("@@")(parsed_query))
            .order_by(rank.desc())
            .limit(limit)
        )
        rows = (await session.execute(ranked_statement)).all()
        return [(document, float(score)) for document, score in rows]
    terms = [term for term in re.findall(r"[\w'-]+", query.casefold()) if len(term) >= 3][:12]
    if not terms:
        return []
    # Score in SQL before the candidate cut: an unordered LIMIT silently
    # dropped exact matches that happened to be inserted late (SQLite/dev
    # path; Postgres ranks with ts_rank_cd above). Exact phrase first, then
    # distinct-term presence -- instr() presence avoids the previous
    # length/replace occurrence count, which rebuilt every matching
    # document's text once per term. Occurrence ranking still happens in
    # Python over the bounded candidate set below.
    from sqlalchemy import case

    lowered = func.lower(SearchDocument.content)
    phrase = " ".join(terms)
    score_expr = sum(
        case((func.instr(lowered, term) > 0, 1), else_=0) for term in terms
    )
    if len(terms) > 1:
        score_expr = score_expr + case(
            (func.instr(lowered, phrase) > 0, len(terms) + 1), else_=0,
        )
    documents = (
        (
            await session.execute(
                statement.where(or_(*(SearchDocument.content.ilike(f"%{term}%") for term in terms)))
                .order_by(score_expr.desc(), col(SearchDocument.occurred_at).desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    scored = [
        (
            document,
            sum(document.content.casefold().count(term) for term in terms) / max(len(terms), 1),
        )
        for document in documents
    ]
    return sorted(scored, key=lambda item: item[1], reverse=True)


def _apply_temporal_filter(
    statement,
    *,
    occurred_from: datetime | None,
    occurred_until: datetime | None,
    logical_from: str | None,
    logical_until: str | None,
):
    """Include dated documents by either instant or LifeLog logical date."""
    instant_conditions = []
    logical_conditions = []
    if occurred_from is not None:
        instant_conditions.append(SearchDocument.occurred_at >= occurred_from)
    if occurred_until is not None:
        instant_conditions.append(SearchDocument.occurred_at < occurred_until)
    if logical_from is not None:
        logical_conditions.append(SearchDocument.logical_date >= logical_from)
    if logical_until is not None:
        logical_conditions.append(SearchDocument.logical_date < logical_until)
    alternatives = []
    if instant_conditions:
        alternatives.append(and_(*instant_conditions))
    if logical_conditions:
        alternatives.append(and_(*logical_conditions))
    return statement.where(or_(*alternatives)) if alternatives else statement


async def _filter_scoped_documents(
    session: AsyncSession,
    ranked: list[tuple[SearchDocument, float]],
    *,
    user_id: uuid.UUID | None,
    area_id: uuid.UUID | None,
    require_owner_metadata: bool = False,
    include_selected_areas: bool = False,
) -> list[tuple[SearchDocument, float]]:
    if user_id is None:
        return ranked if area_id is None else []
    owned = [(doc, score) for doc, score in ranked if doc.owner_user_id == user_id]
    visible = await visible_targets(
        session, user_id=user_id,
        targets=[(doc.source_type, doc.source_id) for doc, _score in owned],
        area_ids=[area_id] if area_id is not None else None,
        include_selected_areas=include_selected_areas,
    )
    return [
        (doc, score) for doc, score in owned
        if (doc.source_type, doc.source_id) in visible
    ]
