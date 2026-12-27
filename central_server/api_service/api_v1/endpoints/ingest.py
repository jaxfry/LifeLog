"""Direct event ingestion endpoint writing deduplicated events to PostgreSQL."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from typing import List, Tuple
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from central_server.api_service import schemas
from central_server.api_service.core.database import get_db
from central_server.db.models import DigitalActivityData, Event, EventKind

logger = logging.getLogger(__name__)

router = APIRouter()


def compute_event_payload_hash(raw_event: schemas.LogEvent) -> str:
    """Computes a deterministic MD5 hash for an incoming log event."""
    event_dict = raw_event.model_dump(mode="json")
    payload_str = json.dumps(event_dict, sort_keys=True)
    return hashlib.md5(payload_str.encode()).hexdigest()


async def store_raw_events_async(
    db: AsyncSession, payload: schemas.LogPayload
) -> List[Event]:
    """
    Stores deduplicated raw events from a LogPayload directly into PostgreSQL
    (`events` and `digital_activity_data` tables).
    """
    if not payload.events:
        return []

    # 1. Deduplicate events within the incoming payload batch
    seen_hashes: set[str] = set()
    unique_events: List[Tuple[schemas.LogEvent, str]] = []
    for raw_event in payload.events:
        payload_hash = compute_event_payload_hash(raw_event)
        if payload_hash in seen_hashes:
            logger.debug(
                f"Duplicate event in payload (hash {payload_hash[:8]}), skipping within batch."
            )
            continue
        seen_hashes.add(payload_hash)
        unique_events.append((raw_event, payload_hash))

    if not unique_events:
        return []

    # 2. Check which payload hashes already exist in PostgreSQL
    existing_result = await db.execute(
        select(Event.payload_hash).where(Event.payload_hash.in_(seen_hashes))
    )
    existing_hashes = set(existing_result.scalars().all())

    newly_created_events: List[Event] = []
    for raw_event, payload_hash in unique_events:
        if payload_hash in existing_hashes:
            logger.debug(
                f"Skipping duplicate event with hash {payload_hash[:8]} (already in DB)."
            )
            continue

        duration_seconds = raw_event.data.get("duration_seconds")
        if duration_seconds is None:
            duration_seconds = 1

        event = Event(
            id=uuid.uuid4(),
            event_type=EventKind.DIGITAL_ACTIVITY,
            source=payload.source_id,
            start_time=raw_event.timestamp,
            end_time=raw_event.timestamp + timedelta(seconds=float(duration_seconds)),
            payload_hash=payload_hash,
            details=raw_event.data,
        )
        event.digital_activity = DigitalActivityData(
            hostname=payload.source_id,
            app=raw_event.data.get("app"),
            title=raw_event.data.get("title"),
            url=raw_event.data.get("url"),
        )
        db.add(event)
        newly_created_events.append(event)

    if not newly_created_events:
        logger.info("No new events to insert after deduplication and DB check.")
        return []

    try:
        await db.flush()
        logger.info(
            f"Stored {len(newly_created_events)} new raw events in PostgreSQL "
            f"(source_id={payload.source_id})."
        )
        return newly_created_events
    except IntegrityError as exc:
        logger.warning(
            f"IntegrityError while storing raw events (likely concurrent duplicate batch): {exc}"
        )
        await db.rollback()
        return []


@router.post("/ingest", response_model=schemas.IngestResponse)
async def ingest_data(
    payload: schemas.LogPayload,
    db: AsyncSession = Depends(get_db),
) -> schemas.IngestResponse:
    """
    Receives activity event batches from local daemons, deduplicates them by
    payload hash, and stores them directly in PostgreSQL.
    """
    ingestion_timestamp = datetime.now(timezone.utc).isoformat()
    try:
        logger.info(
            f"Received ingestion batch at {ingestion_timestamp} from "
            f"source_id={payload.source_id} ({len(payload.events)} events)."
        )
        stored_events = await store_raw_events_async(db, payload)
        stored_count = len(stored_events)
        received_count = len(payload.events)
        return schemas.IngestResponse(
            status="success",
            message="Data ingested and stored in PostgreSQL.",
            source_id=payload.source_id,
            received_events=received_count,
            stored_events=stored_count,
            duplicates_skipped=received_count - stored_count,
            ingestion_timestamp=ingestion_timestamp,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            f"Unexpected error ingesting batch from source_id={payload.source_id}: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500, detail=f"Internal server error: {str(exc)}"
        )
