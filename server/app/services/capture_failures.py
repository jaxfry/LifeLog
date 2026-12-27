"""Loud capture failure: processing problems become visible, actionable state.

The thesis is "stop remembering things without worrying they'll be
forgotten", so the worst failure is a silent one: a photo that looks saved
but was never read. This module is the single place where capture processing
failure turns into user-facing state:

- one pending Inbox item per capture (kind ``capture_processing_failure``)
  linked to the source capture/photo, with ``retry`` and ``manual_entry``
  choices, instead of a capture sitting in ``pending`` forever;
- dismissal is respected for the *same* failure (signature match) but a new
  failure — e.g. a retry that fails again at a new input version — reopens
  the item, because that is new information the user has not seen;
- successful processing resolves the item, so the Inbox only ever shows
  captures that still need attention;
- stuck detection (pending beyond a threshold) and secret-free config
  health, so setup problems are visible before photos vanish.

No new tables: the existing ``ReviewItem`` Inbox, capture status, and job
ledger already carry everything needed. Privacy/Life-Area scoping is not
weakened: items go only to the capture owner, non-processable captures
(private / process=False / excluded / cancelled) never get failure items,
and manually entered obligations inherit the capture's context and policy.
"""

import shutil
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.context import ReviewItem
from app.models.files import Commitment, FileAttachment
from app.services.failures import redact_sensitive
from app.services.model_router import ModelConfigurationError, ModelRole, model_router
from app.services.textnorm import canonical_key

FAILURE_KIND = "capture_processing_failure"
FAILURE_SOURCE_TYPE = "capture_failure"
FAILURE_CHOICES = [
    {"id": "retry", "label": "Retry reading it"},
    {"id": "manual_entry", "label": "Type it in myself"},
    {"id": "dismiss", "label": "Dismiss"},
]
# Stages whose terminal failure means the capture was not understood or its
# obligations were never proposed.
LOUD_STAGES = {
    "content_extraction", "classification", "memory_enrichment",
    "incremental_interpretation", "note_reading", "action_reconciliation",
}

_REASON_SUMMARIES = {
    "model_not_configured": (
        "LifeLog has no vision/OCR model configured, so this was never read. "
        "The original is safe. Fix the model setup, then retry — or type the "
        "obligations in yourself."
    ),
    "budget_reached": (
        "The daily AI budget was reached before this could be read. The "
        "original is safe. Retry later, or type the obligations in yourself."
    ),
    "provider_unavailable": (
        "The AI provider was unavailable and retries ran out, so this was "
        "never read. The original is safe. Retry, or type it in yourself."
    ),
    "timeout": (
        "Reading this timed out and retries ran out, so it was never "
        "understood. The original is safe. Retry, retake it, or type it in."
    ),
    "unreadable": (
        "LifeLog could not read any usable text from this. The original is "
        "safe. Retake it closer/brighter, retry, or type it in yourself."
    ),
    "low_quality": (
        "LifeLog read this only poorly, so anything extracted may be wrong "
        "or missing. Check the original, retake it, retry, or type it in."
    ),
    "stuck": (
        "This has been waiting to be read for a long time and may never "
        "finish on its own (worker down, or setup incomplete). The original "
        "is safe. Retry, or type it in yourself."
    ),
    "enrichment_unavailable": (
        "The text was read, but turning it into obligations failed, so "
        "nothing from this is being tracked yet. Retry, or type the "
        "obligations in yourself."
    ),
    "interpretation_failed": (
        "This was read, but interpretation failed, so its obligations are "
        "not being tracked yet. Retry, or type them in yourself."
    ),
    "extraction_failed": (
        "LifeLog failed to read this and retries ran out. The original is "
        "safe. Retry, retake it, or type it in yourself."
    ),
}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def classify_failure(error: Exception | None, *, stage: str, reason: str | None = None) -> str:
    if reason:
        return reason
    if isinstance(error, ModelConfigurationError):
        return "model_not_configured"
    name = type(error).__name__ if error is not None else ""
    if name == "DailyBudgetReached":
        return "budget_reached"
    if name == "ModelProvidersUnavailable":
        return "provider_unavailable"
    if isinstance(error, TimeoutError) or name in {"TimeoutError", "asyncio.TimeoutError"}:
        return "timeout"
    if stage == "memory_enrichment":
        return "enrichment_unavailable"
    if stage == "incremental_interpretation":
        return "interpretation_failed"
    return "extraction_failed"


def is_non_retryable(error: Exception) -> bool:
    """Deterministic failures the worker cannot fix by trying again soon.

    A missing model deployment or an exhausted daily budget will fail
    identically on every automatic retry; burning the retry budget only
    delays the moment the user learns their photo was never read. Fail
    immediately and loudly instead — manual retry stays available.
    """
    return (
        isinstance(error, ModelConfigurationError)
        or type(error).__name__ in {"DailyBudgetReached", "UnsupportedStageError"}
    )


def _title_for(capture: Capture) -> str:
    if capture.kind in {"photo", "scan"}:
        return "Couldn't read this photo — retake or type it in"
    if capture.kind == "audio":
        return "Couldn't transcribe this recording — retry or type it in"
    return "Couldn't process this capture — retry or type it in"


async def report_capture_failure(
    session: AsyncSession,
    capture: Capture,
    *,
    stage: str,
    error: Exception | None = None,
    reason: str | None = None,
    file_id: uuid.UUID | None = None,
    filename: str | None = None,
    input_version: int | None = None,
    attempts: int | None = None,
    signature_key: str | None = None,
    priority: str = "high",
    retrying: bool = False,
    next_retry_at: datetime | None = None,
) -> ReviewItem | None:
    """Create/refresh the one loud Inbox item for a capture. Idempotent.

    Returns ``None`` when the capture must not be processed (private,
    excluded, process=False, cancelled) or has no owner — those captures
    were never promised understanding, so nagging about them would be noise
    and, for private captures, a scoping leak.
    """
    from app.services.context import capture_processable

    if capture.user_id is None or not capture_processable(capture):
        return None
    resolved_reason = classify_failure(error, stage=stage, reason=reason)
    # Retrying and terminal are different information: a dismissed
    # "retrying" item must not suppress the later terminal failure, and
    # vice versa, so the state is part of the signature.
    signature = signature_key or ":".join([
        stage, resolved_reason, str(input_version or ""), str(file_id or ""),
        "retrying" if retrying else "failed",
    ])
    if signature_key and retrying:
        signature = f"{signature_key}:retrying"
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.source_type == FAILURE_SOURCE_TYPE,
        ReviewItem.source_id == capture.id,
    ))).scalars().first()
    now = _now()
    payload = {
        "reason": resolved_reason,
        "stage": stage,
        "error_type": type(error).__name__ if error is not None else None,
        "error_message": (redact_sensitive(str(error)) or "")[:500] if error is not None else None,
        "capture_id": str(capture.id),
        "file_id": str(file_id) if file_id else None,
        "filename": filename,
        "input_version": input_version,
        "attempts": attempts,
        "state": "retrying" if retrying else "failed",
        "next_retry_at": next_retry_at.isoformat() if next_retry_at else None,
        "failure_signature": signature,
        "retry_endpoint": f"/api/v1/captures/{capture.id}/retry",
        "manual_entry_endpoint": f"/api/v1/captures/{capture.id}/manual-obligations",
        "last_seen_at": now.isoformat(),
    }
    if item is None:
        item = ReviewItem(
            user_id=capture.user_id, kind=FAILURE_KIND, source_type=FAILURE_SOURCE_TYPE,
            source_id=capture.id, capture_id=capture.id, title=_title_for(capture),
            payload={**payload, "first_seen_at": now.isoformat(), "occurrence_count": 1},
        )
    else:
        same_failure = (item.payload or {}).get("failure_signature") == signature
        item.payload = {
            **(item.payload or {}), **payload,
            "first_seen_at": (item.payload or {}).get("first_seen_at", now.isoformat()),
            "occurrence_count": int((item.payload or {}).get("occurrence_count") or 0) + 1,
        }
        if item.status != "pending" and not same_failure:
            # A genuinely new failure (e.g. the retry failed too) is new
            # information; a repeat of a dismissed failure is not.
            item.status = "pending"
            item.decided_at = None
        elif item.status == "pending":
            pass
        else:
            # Same failure the user already decided on: refresh the record
            # without resurrecting the nag.
            item.updated_at = now
            session.add(item)
            await session.flush()
            return item
    item.kind = FAILURE_KIND
    item.title = (
        "Couldn't read this yet — retrying" if retrying else _title_for(capture)
    )
    item.summary = (
        "The AI provider was unavailable, so this has not been read yet. "
        "LifeLog is retrying automatically; the original is safe. You can "
        "also type the obligations in yourself instead of waiting."
        if retrying else
        _REASON_SUMMARIES.get(resolved_reason, _REASON_SUMMARIES["extraction_failed"])
    )
    item.choices = list(FAILURE_CHOICES)
    item.consequential = True
    item.priority = "normal" if retrying else priority
    item.capture_id = capture.id
    item.updated_at = now
    session.add(item)
    await session.flush()
    return item


async def report_job_failure(session: AsyncSession, job: ProcessingJob, error: Exception) -> ReviewItem | None:
    """Loud hook for terminal job failure; quiet for optional stages."""
    if job.capture_id is None or job.stage not in LOUD_STAGES:
        if job.stage == "incremental_interpretation":
            from app.models.intelligence import DirtyScope

            scope = await session.get(DirtyScope, job.target_id)
            if scope is not None:
                await report_interpretation_failure(session, scope, error)
        return None
    capture = await session.get(Capture, job.capture_id)
    if capture is None:
        return None
    file_id = job.target_id if job.target_type == "file_attachment" else None
    filename = None
    if file_id is not None:
        attachment = await session.get(FileAttachment, file_id)
        filename = attachment.filename if attachment else None
    return await report_capture_failure(
        session, capture, stage=job.stage, error=error, file_id=file_id,
        filename=filename, input_version=job.input_version, attempts=job.attempts,
    )


async def report_job_retrying(
    session: AsyncSession, job: ProcessingJob, error: Exception,
    *, next_retry_at: datetime | None = None,
) -> int:
    """Provider-down visibility before retries exhaust (F02).

    A scheduled retry used to look like silent "processing…" for minutes.
    Surface the failure item in a retrying state after the first failed
    attempt; success resolves it, terminal failure replaces it.
    """
    if classify_failure(error, stage=job.stage) not in {
        "provider_unavailable", "timeout",
    }:
        return 0
    if job.capture_id is not None and job.stage in LOUD_STAGES:
        capture = await session.get(Capture, job.capture_id)
        if capture is None:
            return 0
        file_id = job.target_id if job.target_type == "file_attachment" else None
        item = await report_capture_failure(
            session, capture, stage=job.stage, error=error, file_id=file_id,
            input_version=job.input_version, attempts=job.attempts,
            retrying=True, next_retry_at=next_retry_at,
        )
        return int(item is not None and item.status == "pending")
    if job.stage == "incremental_interpretation":
        from app.models.intelligence import DirtyScope

        scope = await session.get(DirtyScope, job.target_id)
        if scope is None:
            return 0
        surfaced = 0
        for capture_id in await _scope_capture_ids(session, scope):
            capture = await session.get(Capture, capture_id)
            if capture is None or capture.user_id != scope.owner_user_id:
                continue
            item = await report_capture_failure(
                session, capture, stage=job.stage, error=error,
                signature_key=f"interpretation:{scope.id}:{type(error).__name__}",
                attempts=job.attempts, retrying=True, next_retry_at=next_retry_at,
            )
            surfaced += int(item is not None and item.status == "pending")
        return surfaced
    return 0


async def _scope_capture_ids(session: AsyncSession, scope) -> list[uuid.UUID]:
    from app.models.evidence import EvidenceDocument

    capture_ids: list[uuid.UUID] = []
    for ref in scope.source_refs or []:
        try:
            ref_id = uuid.UUID(str(ref.get("id")))
        except (TypeError, ValueError):
            continue
        if ref.get("type") == "capture":
            capture_ids.append(ref_id)
        elif ref.get("type") == "evidence_document":
            document = await session.get(EvidenceDocument, ref_id)
            if document is not None and document.capture_id is not None:
                capture_ids.append(document.capture_id)
    return list(dict.fromkeys(capture_ids[:20]))


async def report_interpretation_failure(session: AsyncSession, scope, error: Exception) -> int:
    """Surface a terminal interpretation failure on each source capture."""
    surfaced = 0
    for capture_id in await _scope_capture_ids(session, scope):
        capture = await session.get(Capture, capture_id)
        if capture is None or capture.user_id != scope.owner_user_id:
            continue
        item = await report_capture_failure(
            session, capture, stage="incremental_interpretation", error=error,
            signature_key=f"interpretation:{scope.id}:{type(error).__name__}",
        )
        surfaced += int(item is not None and item.status == "pending")
    return surfaced


async def resolve_interpretation_failure(session: AsyncSession, scope) -> int:
    """A processed interpretation clears earlier failure items for its captures."""
    resolved = 0
    for capture_id in await _scope_capture_ids(session, scope):
        capture = await session.get(Capture, capture_id)
        if capture is None or capture.user_id != scope.owner_user_id:
            continue
        resolved += int(await resolve_capture_failure(
            session, capture_id, resolved_by="successful_processing",
        ))
    return resolved


async def _genuine_success(
    session: AsyncSession, capture_id: uuid.UUID, item: ReviewItem,
) -> bool:
    """Positive evidence the capture was actually read, not merely processed.

    Sim regression (blurry board): extraction produced an empty transcript
    and a loud failure item, then interpretation of that empty transcript
    "completed" and resolved the item the same instant — silent in effect.
    A processing stage finishing is not success. Success is a usable read
    (extraction quality good), obligations actually tracked/proposed from
    this capture, or — for text captures whose interpretation failed — the
    preserved text itself now interpreted.
    """
    file_ids = list((await session.execute(select(CaptureArtifact.file_id).where(
        CaptureArtifact.capture_id == capture_id,
    ))).scalars().all())
    payload_file = (item.payload or {}).get("file_id")
    relevant = file_ids
    if payload_file:
        try:
            relevant = [uuid.UUID(str(payload_file))]
        except ValueError:
            relevant = file_ids
    qualities: list[str] = []
    if relevant:
        attachments = list((await session.execute(select(FileAttachment).where(
            col(FileAttachment.id).in_(relevant),
        ))).scalars().all())
        qualities = [
            str((attachment.ai_metadata or {}).get("extraction_quality") or "")
            for attachment in attachments
        ]
    if any(quality in {"low", "unusable"} for quality in qualities):
        # Empty/low-quality extraction never counts as a successful re-read,
        # even if a later stage completed over its output.
        return False
    if any(quality in {"unreviewed", "text_layer"} for quality in qualities):
        return True
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == item.user_id,
        Commitment.status.in_(("suggested", "planned", "in_progress")),
    ))).scalars().all())
    for record in commitments:
        data = record.data or {}
        if (
            data.get("capture_id") == str(capture_id)
            or str(capture_id) in [str(value) for value in data.get("capture_ids") or []]
            or (file_ids and record.source_file_id in file_ids)
        ):
            return True
    proposed = (await session.execute(select(ReviewItem.id).where(
        ReviewItem.user_id == item.user_id,
        ReviewItem.capture_id == capture_id,
        ReviewItem.kind.in_(("source_obligation", "memory_proposal", "note_actions")),
        ReviewItem.status == "pending",
    ).limit(1))).scalars().first()
    if proposed is not None:
        return True
    reason = (item.payload or {}).get("reason")
    if reason in {"interpretation_failed", "enrichment_unavailable", "stuck"}:
        capture = await session.get(Capture, capture_id)
        if capture is not None and (capture.text_content or "").strip():
            return True
    return False


async def resolve_capture_failure(
    session: AsyncSession, capture_id: uuid.UUID, *, resolved_by: str,
) -> bool:
    """Successful processing (or manual entry) clears the loud item.

    ``successful_processing`` is gated on genuine evidence of a read (see
    ``_genuine_success``): the item stays pending until the user retries,
    types obligations in, dismisses it, or a re-read actually succeeds.
    User-driven resolutions (manual entry, retry, dismiss) are not gated.
    """
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.source_type == FAILURE_SOURCE_TYPE,
        ReviewItem.source_id == capture_id,
        ReviewItem.status == "pending",
    ))).scalars().first()
    if item is None:
        return False
    if resolved_by == "successful_processing":
        payload = item.payload or {}
        retry_recovered = (
            payload.get("state") == "retrying"
            and payload.get("reason") in {
                "provider_unavailable", "timeout", "extraction_failed",
                "interpretation_failed", "enrichment_unavailable",
            }
        )
        if not retry_recovered and not await _genuine_success(
            session, capture_id, item,
        ):
            return False
    item.status = "accepted"
    item.decided_at = _now()
    item.updated_at = _now()
    item.payload = {**(item.payload or {}), "resolved_by": resolved_by,
                    "resolved_at": _now().isoformat()}
    session.add(item)
    await session.flush()
    return True


async def pending_failures(
    session: AsyncSession, capture_ids: list[uuid.UUID],
) -> dict[uuid.UUID, ReviewItem]:
    if not capture_ids:
        return {}
    items = (await session.execute(select(ReviewItem).where(
        ReviewItem.source_type == FAILURE_SOURCE_TYPE,
        ReviewItem.source_id.in_(capture_ids),
        ReviewItem.status == "pending",
    ))).scalars().all()
    return {item.source_id: item for item in items}


def stuck_threshold(threshold: timedelta | None = None) -> timedelta:
    if threshold is not None:
        return threshold
    return timedelta(minutes=settings.CAPTURE_STUCK_THRESHOLD_MINUTES)


async def find_stuck_captures(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None = None,
    now: datetime | None = None,
    threshold: timedelta | None = None,
    limit: int = 100,
) -> list[Capture]:
    """Captures pending beyond the threshold with no live/scheduled work.

    Deterministic and testable: ``now`` and ``threshold`` are injectable, so
    no test (or operator) has to wait on a real clock. A capture is stuck
    when it is old, still in a non-terminal status, was promised processing
    (processable, has an artifact or text), and has no job that is actively
    running under a live lease, scheduled for the future, or recently
    updated — i.e. nothing will move it without intervention.
    """
    from app.services.context import capture_processable

    moment = now or _now()
    cutoff = moment - stuck_threshold(threshold)
    statement = select(Capture).where(
        Capture.status.in_(("received", "preserved", "processing")),
        Capture.created_at <= cutoff,
    ).order_by(col(Capture.created_at).asc()).limit(limit * 4)
    if user_id is not None:
        statement = statement.where(Capture.user_id == user_id)
    candidates = list((await session.execute(statement)).scalars().all())
    candidates = [c for c in candidates if c.user_id is not None and capture_processable(c)]
    if not candidates:
        return []
    ids = [c.id for c in candidates]
    artifact_capture_ids = set((await session.execute(select(CaptureArtifact.capture_id).where(
        CaptureArtifact.capture_id.in_(ids),
    ))).scalars().all())
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.capture_id.in_(ids),
    ))).scalars().all())
    jobs_by_capture: dict[uuid.UUID, list[ProcessingJob]] = {}
    for job in jobs:
        jobs_by_capture.setdefault(job.capture_id, []).append(job)
    stuck: list[Capture] = []
    for capture in candidates:
        if capture.id not in artifact_capture_ids and not (capture.text_content or "").strip():
            continue  # an empty draft awaiting upload was never promised reading
        capture_jobs = jobs_by_capture.get(capture.id, [])
        live = any(
            (job.status == "running" and job.lease_expires_at is not None
             and job.lease_expires_at > moment)
            or (job.status == "pending" and job.available_at is not None
                and job.available_at > moment)
            or (job.status in {"pending", "running"} and job.updated_at > cutoff)
            for job in capture_jobs
        )
        if not live:
            stuck.append(capture)
        if len(stuck) >= limit:
            break
    return stuck


async def sweep_stuck_captures(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None = None,
    now: datetime | None = None,
    threshold: timedelta | None = None,
    limit: int = 100,
) -> list[uuid.UUID]:
    """Create loud Inbox items for stuck captures; returns newly surfaced ids."""
    surfaced: list[uuid.UUID] = []
    for capture in await find_stuck_captures(
        session, user_id=user_id, now=now, threshold=threshold, limit=limit,
    ):
        latest_job = (await session.execute(select(ProcessingJob).where(
            ProcessingJob.capture_id == capture.id,
        ).order_by(col(ProcessingJob.created_at).desc()).limit(1))).scalars().first()
        before = (await session.execute(select(ReviewItem).where(
            ReviewItem.source_type == FAILURE_SOURCE_TYPE,
            ReviewItem.source_id == capture.id,
        ))).scalars().first()
        was_pending = before is not None and before.status == "pending"
        item = await report_capture_failure(
            session, capture, stage="stuck_detection", reason="stuck",
            input_version=latest_job.input_version if latest_job else None,
            signature_key=f"stuck:{latest_job.id if latest_job else capture.id}",
        )
        if item is not None and item.status == "pending" and not was_pending:
            surfaced.append(capture.id)
    return surfaced


def config_health() -> dict:
    """Secret-free setup visibility: booleans only, never keys or URLs."""
    vision = bool(model_router.deployments_for(ModelRole.VISION))
    llm = bool(model_router.deployments_for(ModelRole.EXTRACTION))
    tesseract = shutil.which("tesseract") is not None
    return {
        "vision_model_configured": vision,
        "vision_model_name_set": bool(settings.VISION_MODEL),
        "tesseract_available": tesseract,
        "llm_configured": llm,
        "photo_reading_available": vision or tesseract,
    }


async def processing_health(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    now: datetime | None = None,
    threshold: timedelta | None = None,
) -> dict:
    config = config_health()
    stuck = await find_stuck_captures(session, user_id=user_id, now=now, threshold=threshold)
    failure_items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.source_type == FAILURE_SOURCE_TYPE,
        ReviewItem.status == "pending",
    ))).scalars().all())
    needs_attention = len(failure_items)
    retrying_items = [
        item for item in failure_items
        if (item.payload or {}).get("state") == "retrying"
    ]
    failed = len(list((await session.execute(select(Capture.id).where(
        Capture.user_id == user_id, Capture.status.in_(("failed", "partially_ready")),
    ))).scalars().all()))
    from app.services.job_health import job_health

    jobs = await job_health(session, user_id, now=now, threshold=threshold)
    attention = bool(
        stuck or needs_attention or retrying_items
        or jobs["stuck_count"] or jobs["processing_failure_count"]
        or not config["photo_reading_available"] or not config["llm_configured"]
    )
    return {
        **config,
        "status": "attention" if attention else "ok",
        "stuck_capture_count": len(stuck),
        "stuck_capture_ids": [str(capture.id) for capture in stuck],
        "stuck_threshold_minutes": int(stuck_threshold(threshold).total_seconds() // 60),
        "needs_attention_count": needs_attention,
        "retrying_count": len(retrying_items),
        "retrying_capture_ids": [str(item.source_id) for item in retrying_items],
        "failed_capture_count": failed,
        # Job-ledger truth (stuck by stage, failed incl. unsupported-stage,
        # oldest stuck age). Failure counts must never read zero while
        # failed/stuck jobs exist — that masking hid 49 stuck jobs.
        "jobs": jobs,
        "processing_failure_count": jobs["processing_failure_count"],
        "stuck_job_count": jobs["stuck_count"],
    }


def _canonical_title(title: str) -> str:
    return canonical_key(title)


async def find_duplicate_commitment(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    title: str,
    due_at: datetime | None = None,
    due_date: str | None = None,
    capture_id: uuid.UUID | None = None,
    file_ids: list[uuid.UUID] | None = None,
    timezone_name: str | None = None,
    capture_area_ids: set[uuid.UUID] | None = None,
    capture_private: bool = False,
    subject_id: uuid.UUID | None = None,
) -> Commitment | None:
    """An active obligation that already covers this identity key.

    This is the retry/manual-entry idempotency guard: typing an obligation
    in by hand and later retrying the photo (or vice versa) must not track
    it twice. Dated obligations match on title core + calendar date +
    subject partition regardless of source (CZ1: paraphrased titles and
    held "Name: ..." copies are the same obligation, not twins);
    dateless ones only match within the same capture, so two distinct
    dateless tasks with the same title are not merged.
    """
    wanted = _canonical_title(title)
    if not wanted:
        return None

    def local_date(moment: datetime | None, tz_name: str | None) -> str | None:
        # due_at is stored naive UTC; a deadline at end-of-day Jan 8 in
        # Vancouver is Jan 9 in UTC, so calendar-date matching must happen
        # in the deadline's timezone, not UTC.
        if moment is None:
            return None
        try:
            zone = ZoneInfo(tz_name or timezone_name or "UTC")
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            zone = ZoneInfo("UTC")
        return moment.replace(tzinfo=UTC).astimezone(zone).date().isoformat()

    wanted_date = due_date or local_date(due_at, timezone_name)
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_user_id,
        Commitment.status.in_(("suggested", "planned", "in_progress")),
    ))).scalars().all())
    # Scope guard: dedupe must not confirm/merge across Life Areas or
    # across a privacy boundary. A School manual entry matching only a
    # Personal (or private) commitment creates its own School commitment;
    # the personal suggestion keeps its status and review flags.
    from app.models.context import ContextLink, MemoryPolicy

    row_ids = [row.id for row in rows]
    links_by_row: dict[uuid.UUID, set[uuid.UUID]] = {}
    private_rows: set[uuid.UUID] = set()
    if row_ids:
        for target_id, area_id in (await session.execute(
            select(ContextLink.target_id, ContextLink.life_area_id).where(
                ContextLink.target_type == "commitment",
                col(ContextLink.target_id).in_(row_ids))
        )).all():
            links_by_row.setdefault(target_id, set()).add(area_id)
        private_rows = set((await session.execute(
            select(MemoryPolicy.target_id).where(
                MemoryPolicy.user_id == owner_user_id,
                MemoryPolicy.target_type == "commitment",
                col(MemoryPolicy.target_id).in_(row_ids),
                (MemoryPolicy.visibility == "private")
                | (MemoryPolicy.sensitivity == "excluded"))
        )).scalars())
    for row in rows:
        row_areas = links_by_row.get(row.id, set())
        if capture_area_ids and row_areas and not (capture_area_ids & row_areas):
            continue
        # Private existing vs non-private capture (or vice versa): merging
        # would widen or misplace the obligation.
        if (row.id in private_rows) != capture_private and (
            row.id in private_rows or capture_area_ids or row_areas
        ):
            continue
        if row.subject_id is not None and row.subject_id != subject_id:
            continue
        row_date = (row.data or {}).get("due_date") or \
            (row.data or {}).get("due_local_date") or local_date(
                row.due_at, (row.data or {}).get("deadline_timezone"),
            )
        from app.services.commitments import (
            commitment_capture_ids,
            obligation_identity_match,
        )

        shared_source = capture_id is not None and \
            str(capture_id) in commitment_capture_ids(row)
        if wanted_date is not None:
            if row_date == wanted_date and (
                    _canonical_title(row.title) == wanted
                    or obligation_identity_match(
                        row.title, row_date, title, wanted_date,
                        shared_source=shared_source)):
                return row
        elif row_date is None and (
            shared_source
            or (file_ids and row.source_file_id in file_ids)
        ) and (_canonical_title(row.title) == wanted
               or obligation_identity_match(
                   row.title, None, title, None, shared_source=True)):
            return row
    return None


async def add_manual_obligations(
    session: AsyncSession,
    capture: Capture,
    obligations: list[dict],
) -> list[dict]:
    """Type obligations in by hand for a capture that could not be read.

    Each obligation is ``{title, due_date?, due_at?, description?,
    deadline_timezone?}``. Obligations inherit the capture's Life-Area
    context and privacy policy, get deadline reminders, and dedupe against
    anything already tracked (see ``find_duplicate_commitment``), so this
    path is safe to repeat and safe to combine with a later retry.
    """
    from app.services.commitments import apply_deadline_default, ensure_due_reminder
    from app.services.context import copy_context, copy_policy
    from app.services.planning import regenerate_current_plan

    if capture.user_id is None:
        raise ValueError("Capture has no owner")
    if not obligations:
        raise ValueError("At least one obligation is required")
    file_ids = list((await session.execute(select(CaptureArtifact.file_id).where(
        CaptureArtifact.capture_id == capture.id,
    ).order_by(CaptureArtifact.sequence))).scalars().all())
    from app.models.context import ContextLink as _ContextLink
    from app.services.context import capture_processable as _processable

    capture_area_ids = set((await session.execute(
        select(_ContextLink.life_area_id).where(
            _ContextLink.target_type == "capture",
            _ContextLink.target_id == capture.id)
    )).scalars())
    capture_private = not _processable(capture)
    results: list[dict] = []
    for entry in obligations:
        title = str(entry.get("title") or "").strip()
        if not title:
            raise ValueError("Each obligation requires a title")
        due_date = str(entry["due_date"]).strip() if entry.get("due_date") else None
        if due_date:
            try:
                date.fromisoformat(due_date)
            except ValueError as exc:
                raise ValueError(f"due_date must be an ISO date: {due_date!r}") from exc
        due_at = None
        if entry.get("due_at"):
            try:
                due_at = datetime.fromisoformat(str(entry["due_at"]).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"due_at must be an ISO datetime: {entry['due_at']!r}") from exc
            if due_at.tzinfo is not None:
                due_at = due_at.astimezone(UTC).replace(tzinfo=None)
        timezone_name = str(entry.get("deadline_timezone") or capture.timezone or "UTC")
        try:
            ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise ValueError(f"Unknown timezone: {timezone_name!r}") from exc
        existing = await find_duplicate_commitment(
            session, capture.user_id, title=title, due_at=due_at, due_date=due_date,
            capture_id=capture.id, file_ids=file_ids, timezone_name=timezone_name,
            capture_area_ids=capture_area_ids, capture_private=capture_private,
            subject_id=capture.subject_id,
        )
        if existing is not None:
            if existing.status == "suggested" and not (
                    (existing.data or {}).get("attribution_pending")
                    or (existing.data or {}).get("quarantined")):
                # Typing confirms the obligation, not its attribution:
                # a held row stays held until correction (BX/CZ1).
                # Typing it in confirms the system's earlier suggestion.
                existing.status = "planned"
                existing.data = {**(existing.data or {}), "user_confirmed": True,
                                 "confirmed_via": "manual_entry", "capture_id": str(capture.id),
                                 # User typed this date themselves: extracted
                                 # uncertainty no longer describes it.
                                 "date_status": "resolved" if (due_date or due_at) else "none",
                                 "date_flags": [], "date_needs_review": False}
                existing.updated_at = _now()
                session.add(existing)
                await ensure_due_reminder(session, existing)
            results.append({"commitment": existing, "created": False})
            continue
        data: dict = {
            "source": "manual_entry",
            "user_confirmed": True,
            "capture_id": str(capture.id),
            "deadline_timezone": timezone_name,
        }
        # Typed by the user, so the date is settled by construction.
        data.update(date_status="resolved" if (due_date or due_at) else "none",
                    date_flags=[], date_candidates=[due_date] if due_date else [],
                    date_needs_review=False, date_reason="typed in by user")
        if due_date and due_at is None:
            data["due_date"] = due_date
            data["date_precision"] = "date"
        elif due_at is not None:
            data["date_precision"] = "exact"
            data["date_candidates"] = [due_at.date().isoformat()]
        record = Commitment(
            owner_user_id=capture.user_id,
            title=title[:500],
            description=str(entry["description"]).strip()[:4000] if entry.get("description") else None,
            status="planned",
            due_at=due_at,
            source_file_id=file_ids[0] if file_ids else None,
            data=data,
        )
        session.add(record)
        await session.flush()
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="commitment", to_id=record.id)
        await copy_policy(session, user_id=capture.user_id, from_type="capture",
                          from_id=capture.id, to_type="commitment", to_id=record.id)
        await apply_deadline_default(session, record)
        await ensure_due_reminder(session, record)
        results.append({"commitment": record, "created": True})
    await regenerate_current_plan(session, capture.user_id)
    return results


async def retry_artifact_processing(session: AsyncSession, capture: Capture) -> list[FileAttachment]:
    """Requeue artifact reading at a fresh input version via the durable outbox.

    Works whether or not a live worker queue connection exists in this
    process: the outbox row commits with the job state and the worker
    dispatches it. Superseded pending/running jobs are cancelled so stale
    work cannot overwrite the retry's results.
    """
    from sqlalchemy import update

    from app.services.artifact_workflow import queue_artifact_workflow
    from app.services.context import capture_processable

    if not capture_processable(capture):
        raise ValueError("This capture does not allow processing")
    links = list((await session.execute(select(CaptureArtifact).where(
        CaptureArtifact.capture_id == capture.id,
    ).order_by(CaptureArtifact.sequence))).scalars().all())
    attachments: list[FileAttachment] = []
    for link in links:
        attachment = await session.get(FileAttachment, link.file_id)
        if attachment is None:
            continue
        attachment.processing_version += 1
        attachment.processing_status = "pending"
        attachment.processing_error = None
        attachment.is_processed = False
        attachment.updated_at = _now()
        session.add(attachment)
        await session.execute(update(ProcessingJob).where(
            ProcessingJob.target_type == "file_attachment",
            ProcessingJob.target_id == attachment.id,
            ProcessingJob.input_version < attachment.processing_version,
            ProcessingJob.status.in_(("pending", "running")),
        ).values(status="cancelled", completed_at=_now(), updated_at=_now(),
                 lease_token=None, lease_expires_at=None))
        await queue_artifact_workflow(session, attachment, capture.id)
        attachments.append(attachment)
    if not attachments:
        raise ValueError("Capture has no artifact processing to retry")
    capture.status = "processing"
    capture.processing_error = None
    capture.updated_at = _now()
    session.add(capture)
    await session.flush()
    return attachments
