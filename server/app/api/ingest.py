import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.dependencies import verify_device
from app.core.rate_limit import limiter
from app.models.auth import Device
from app.services.ingestion import ingest_log

router = APIRouter()


class IngestRequest(BaseModel):
    extension_id: str
    payload: dict[str, Any]
    client_timestamp: datetime | None = None
    client_timezone: str | None = None


@router.post("/ingest")
@limiter.limit("60/minute")
async def ingest(
    request: Request,
    body: IngestRequest,
    device: Device = Depends(verify_device),
    session: AsyncSession = Depends(get_session),
):
    # Device->extension binding (finding 11): a device key may only
    # claim extension ids it is bound to, so a capture-only key cannot
    # spoof another source's provenance (e.g. an iOS key writing as
    # com.lifelog.gmail). Owners pre-bind at register/PATCH; migration
    # 058 backfilled bindings from raw-log history. An unbound device
    # TOFU-binds the first extension it ingests as -- pre-binding is
    # the way to close even that first-use window.
    # Row-lock the device so two concurrent first ingests as different
    # extensions cannot both TOFU-bind (last-bind-wins was a named
    # residual); the loser re-reads the winner's binding and 403s.
    bound_device = (
        await session.execute(
            select(Device).where(Device.id == device.id).with_for_update())
    ).scalars().first() or device
    allowed = list(bound_device.allowed_extension_ids or [])
    tofu_bound = False
    if allowed and body.extension_id not in allowed:
        # Loud starvation (AY): a bound device silently 403ing starves
        # a source the owner thinks is flowing. Surface it in the
        # owner Inbox (deduped per device+extension, count updated)
        # and the audit log, not only in this response to the device.
        await _surface_binding_mismatch(session, bound_device, body.extension_id, allowed)
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Device is not bound to extension {body.extension_id!r}; "
                "the owner can bind it via PATCH /devices/{id} "
                "allowed_extension_ids. This rejection was surfaced "
                "in the owner's Inbox."
            ),
        )
    if not allowed:
        bound_device.allowed_extension_ids = [body.extension_id]
        session.add(bound_device)
        tofu_bound = True
        # Loud first-bind (AY, R06 blocker 3): TOFU provenance trust
        # must never be silent. Audit + owner Inbox card naming the
        # device and the extension it just claimed, with the remedy
        # if that claim was not the owner's doing.
        await _surface_tofu_bind(session, bound_device, body.extension_id)
        await session.commit()

    raw_log, created = await ingest_log(
        session=session,
        device_id=device.id,
        extension_id=body.extension_id,
        payload=body.payload,
        client_timestamp=body.client_timestamp,
        client_timezone=body.client_timezone,
    )

    arq_pool = getattr(request.app.state, "arq_pool", None)
    if arq_pool is not None:
        try:
            await arq_pool.enqueue_job("task_dispatch_workflow_outbox")
        except Exception:
            # Durable processing intent already committed with the original.
            pass

    # Client clock divergence is recorded (client_timestamp + received_at
    # are both stored) and flagged here, never rejected: a skewed device
    # clock re-dates every event it sends, and silence hid that.
    from app.services.reminder_reliability import clock_skew

    skew_flag, skew_seconds = clock_skew(raw_log.client_timestamp, raw_log.received_at)
    return JSONResponse(
        status_code=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        content={"status": "created" if created else "duplicate", "id": str(raw_log.id),
                 "clock_skew": skew_flag, "clock_skew_seconds": skew_seconds,
                 **({"device_binding": "tofu_first_bind",
                     "bound_extension_id": body.extension_id,
                     "warning": "Device was unbound and is now bound to "
                                f"{body.extension_id!r}; the owner was "
                                "notified in their Inbox."}
                    if tofu_bound else {})},
    )


def _binding_source_id(device_id: str, extension_id: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"lifelog:device-binding:{device_id}:{extension_id}")


async def _surface_tofu_bind(session: AsyncSession, device: Device, extension_id: str) -> None:
    if device.user_id is None:
        return
    from app.services.audit import record_audit
    from app.services.inbox import upsert_review_item

    await record_audit(
        session, owner_user_id=device.user_id, actor_type="system",
        actor_id=device.id, action="device_extension_tofu_bound",
        target_type="device", target_id=device.id,
        detail={"extension_id": extension_id})
    await upsert_review_item(
        session, user_id=device.user_id, kind="device_binding",
        source_type="device_binding",
        source_id=_binding_source_id(device.id, extension_id),
        title=f"Device {device.name or device.id} now ingests as {extension_id}",
        summary=(
            "This device key was unbound, so its first ingest bound it "
            f"to {extension_id} (trust on first use). If you did not set "
            "this up, rotate the device key and pre-bind the correct "
            "extension via PATCH /devices/{id} allowed_extension_ids."),
        payload={"device_id": device.id, "extension_id": extension_id,
                 "binding": "tofu_first_bind"},
        consequential=True, priority="high",
        choices=[{"id": "accept", "label": "That's expected"},
                 {"id": "dismiss", "label": "Dismiss"}],
    )


async def _surface_binding_mismatch(
    session: AsyncSession, device: Device, extension_id: str, allowed: list[str],
) -> None:
    if device.user_id is None:
        return
    from app.models.context import ReviewItem
    from app.services.audit import record_audit
    from app.services.inbox import upsert_review_item

    source_id = _binding_source_id(device.id, f"mismatch:{extension_id}")
    existing = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == device.user_id,
        ReviewItem.source_type == "device_binding",
        ReviewItem.source_id == source_id))).scalars().first()
    count = int((existing.payload or {}).get("rejected_count") or 0) + 1 if existing else 1
    if count == 1 or count % 100 == 0:
        await record_audit(
            session, owner_user_id=device.user_id, actor_type="system",
            actor_id=device.id, action="device_extension_binding_rejected",
            target_type="device", target_id=device.id,
            detail={"extension_id": extension_id, "allowed": allowed,
                    "rejected_count": count})
    item = await upsert_review_item(
        session, user_id=device.user_id, kind="device_binding",
        source_type="device_binding", source_id=source_id,
        title=(f"Ingest rejected: {device.name or device.id} tried "
               f"{extension_id} but is bound to {', '.join(allowed)}"),
        summary=(
            f"{count} ingest(s) from this device were rejected (403) "
            "because the extension is not in its binding — that data "
            "is NOT being recorded. Bind it via PATCH /devices/{id} "
            "allowed_extension_ids if this source should flow."),
        payload={"device_id": device.id, "extension_id": extension_id,
                 "allowed_extension_ids": allowed, "rejected_count": count,
                 "binding": "mismatch_rejected"},
        consequential=True, priority="high",
        choices=[{"id": "accept", "label": "Got it"},
                 {"id": "dismiss", "label": "Dismiss"}],
    )
    # A dismissed card must not hide renewed starvation forever: at
    # each 100th rejection it re-surfaces pending.
    if item.status != "pending" and count % 100 == 0:
        item.status = "pending"
        item.decided_at = None
        session.add(item)
