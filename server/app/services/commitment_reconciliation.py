from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, update

from app.loader.contracts import ExtensionManifest
from app.models.auth import Device
from app.models.config import Extension
from app.models.files import Commitment, Notification, PlanBlock
from app.models.ingest import Event, RawLog
from app.models.sources import SourceConnection
from app.services.commitments import ensure_due_reminder
from app.services.context import copy_context
from app.services.inbox import upsert_review_item


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _read_path(value: dict, path: str | None) -> object | None:
    if not path:
        return None
    current: object = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _parse_datetime(value: object | None) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


async def _resolve_owner_user_id(
    session: AsyncSession,
    event: Event,
    raw_log: RawLog,
    connection: SourceConnection | None,
) -> UUID | None:
    if connection is not None:
        return connection.user_id
    if event.owner_user_id is not None:
        return event.owner_user_id
    if raw_log.owner_user_id is not None:
        return raw_log.owner_user_id
    device = await session.get(Device, raw_log.device_id)
    if device is not None and device.user_id is not None:
        return device.user_id
    return None


async def reconcile_event_commitments(session: AsyncSession, event: Event, raw_log: RawLog) -> int:
    """Project manifest mappings and surface consequential source revisions for review."""
    extension = await session.get(Extension, raw_log.extension_id)
    if extension is None:
        return 0
    manifest = ExtensionManifest.model_validate(extension.config)
    if not manifest.commitment_mappings:
        return 0
    connection = (
        await session.get(SourceConnection, raw_log.source_connection_id)
        if raw_log.source_connection_id is not None
        else None
    )
    owner_user_id = await _resolve_owner_user_id(session, event, raw_log, connection)
    if owner_user_id is None:
        return 0

    is_source_record = raw_log.source_record_id is not None and connection is not None
    raw_external_id = (event.data or {}).get("external_id") or raw_log.external_key
    device_external_id = str(raw_external_id).strip() if raw_external_id not in (None, "") else None
    if not is_source_record and not device_external_id:
        return 0

    changes = 0
    for index, mapping in enumerate(manifest.commitment_mappings):
        if mapping.event_type != event.event_type:
            continue
        title_value = _read_path(event.data or {}, mapping.title_path)
        if title_value is None or not str(title_value).strip():
            continue
        title = str(title_value).strip()
        description_value = _read_path(event.data or {}, mapping.description_path)
        description = (
            str(description_value).strip()
            if description_value is not None and str(description_value).strip()
            else None
        )
        due_at = _parse_datetime(_read_path(event.data or {}, mapping.due_at_path))
        not_before = _parse_datetime(_read_path(event.data or {}, mapping.not_before_path))
        if due_at is not None and not_before is not None and due_at < not_before:
            continue

        if is_source_record:
            mapping_key = f"manifest:{raw_log.extension_id}:commitment:{index}"
            lookup_stmt = (
                select(Commitment)
                .where(
                    Commitment.source_record_id == raw_log.source_record_id,
                    Commitment.mapping_key == mapping_key,
                    Commitment.superseded_by.is_(None),
                )
                .order_by(Commitment.created_at.desc())
                .limit(1)
            )
        else:
            mapping_key = f"manifest:{raw_log.extension_id}:commitment:{index}:{device_external_id}"
            lookup_stmt = (
                select(Commitment)
                .where(
                    Commitment.owner_user_id == owner_user_id,
                    Commitment.mapping_key == mapping_key,
                    Commitment.superseded_by.is_(None),
                )
                .order_by(Commitment.created_at.desc())
                .limit(1)
            )

        current = (await session.execute(lookup_stmt)).scalars().first()
        if current is not None and (
            current.title,
            current.description,
            current.due_at,
            current.not_before,
        ) == (title, description, due_at, not_before):
            continue

        commitment_data: dict[str, object] = {
            "source_connection_id": (
                str(raw_log.source_connection_id) if raw_log.source_connection_id is not None else None
            ),
            "external_key": raw_log.external_key or device_external_id,
            "external_revision": raw_log.external_revision,
            "requires_review": current is not None,
        }
        if not is_source_record:
            commitment_data["device_id"] = raw_log.device_id
            commitment_data["external_id"] = device_external_id

        commitment = Commitment(
            owner_user_id=owner_user_id,
            title=title,
            description=description,
            due_at=due_at,
            not_before=not_before,
            status="completed" if current and current.status == "completed" else "suggested",
            completed_at=current.completed_at if current and current.status == "completed" else None,
            confidence=mapping.confidence,
            source_event_id=event.id,
            source_record_id=raw_log.source_record_id if is_source_record else None,
            mapping_key=mapping_key,
            data=commitment_data,
        )
        session.add(commitment)
        await session.flush()
        await copy_context(
            session,
            from_type="event",
            from_id=event.id,
            to_type="commitment",
            to_id=commitment.id,
        )

        if current is None:
            await ensure_due_reminder(
                session,
                commitment,
                payload={"type": "commitment_reminder", "source": "manifest"},
            )
        else:
            previous_status = current.status
            current.superseded_by = commitment.id
            if current.status != "completed":
                current.status = "cancelled"
            current.updated_at = _now()
            session.add(current)
            await session.execute(
                update(Notification)
                .where(Notification.commitment_id == current.id, Notification.status == "pending")
                .values(status="cancelled")
            )
            await session.execute(
                update(PlanBlock)
                .where(
                    PlanBlock.commitment_id == current.id,
                    PlanBlock.status.in_(("suggested", "accepted")),
                )
                .values(status="cancelled", updated_at=_now())
            )
            external_ref = raw_log.external_key or device_external_id
            session.add(
                Notification(
                    owner_user_id=owner_user_id,
                    commitment_id=commitment.id,
                    title=f"Review source change: {commitment.title}",
                    body="A connected source changed this commitment. Review the new details before replanning.",
                    scheduled_for=_now(),
                    payload={
                        "type": "commitment_revision",
                        "previous_commitment_id": str(current.id),
                        "previous_due_at": current.due_at.isoformat() if current.due_at else None,
                        "new_due_at": due_at.isoformat() if due_at else None,
                        "external_key": external_ref,
                    },
                )
            )
            await upsert_review_item(
                session,
                user_id=owner_user_id,
                kind="commitment_revision",
                source_type="commitment_revision",
                source_id=commitment.id,
                title=f"Review changed commitment: {commitment.title}",
                summary="A connected source changed consequential commitment details.",
                payload={
                    "previous_commitment_id": str(current.id),
                    "previous_status": previous_status,
                    "previous_due_at": current.due_at.isoformat() if current.due_at else None,
                    "new_due_at": due_at.isoformat() if due_at else None,
                    "external_key": external_ref,
                },
                consequential=True,
            )
        changes += 1
    await session.flush()
    return changes
