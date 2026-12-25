# Loud capture failure

Thesis: *stop remembering things without worrying they'll be forgotten.*
The worst failure is a silent one — a photo that looks saved but was never
read. Capture processing failure is therefore explicit, visible, and
actionable state, never pending limbo.

## State machine

- A capture whose reading fails terminally (model not configured, daily
  budget reached, provider unavailable, timeout, unreadable/low-quality
  extraction, enrichment or interpretation failure) ends in capture status
  `failed`/`partially_ready`, `processing.needs_attention=true` with an
  `attention_reason`, and **one** pending Inbox item of kind
  `capture_processing_failure` linked to the capture and source photo:
  *"Couldn't read this photo — retake or type it in"*.
- Deterministic config/budget errors fail immediately instead of burning
  worker retries while looking "pending". Transient errors keep the normal
  bounded retry and only surface when the budget is exhausted.
- The Inbox item carries choices `retry`, `manual_entry`, `dismiss`, plus a
  payload with `reason`, `stage`, redacted error, `file_id`, and the retry /
  manual-entry endpoints.
- Dismissal is respected for the *same* failure (signature match). A new
  failure — e.g. a retry that fails again at a new input version — reopens
  the item. Successful extraction/interpretation resolves it
  (`payload.resolved_by="successful_processing"`).
- Private / excluded / `process=false` / cancelled captures never get
  failure items: they were never promised processing, and surfacing them
  would weaken Life-Area/privacy scoping. Items go only to the owner;
  manually entered obligations inherit the capture's context and policy.

## Retry and manual entry (idempotent)

- `POST /api/v1/captures/{id}/retry` and the Inbox `retry` decision requeue
  artifact reading at a fresh input version through the durable outbox. No
  live worker-pool connection is required to accept a retry. Unreadable
  photos are re-read, not reinterpreted from garbage evidence.
- `POST /api/v1/captures/{id}/manual-obligations`
  (`{obligations: [{title, due_date?, due_at?, description?,
  deadline_timezone?}], resolve_attention?}`) and the Inbox `manual_entry`
  decision (same obligations in `value`) create planned commitments with
  deadline reminders, linked to the capture/source photo.
- Idempotency: manual entry dedupes against already-tracked obligations
  (normalized title + due date; dateless only within the same capture), a
  suggested obligation is confirmed rather than duplicated, and
  reprocessing does not re-propose an obligation that is already tracked —
  so manual-entry-then-retry and retry-then-manual-entry both track once.

## Health and stuck detection

- `GET /api/v1/health/processing` (authenticated): secret-free booleans
  `vision_model_configured`, `vision_model_name_set`, `tesseract_available`,
  `llm_configured`, `photo_reading_available`, plus `stuck_capture_count` /
  `stuck_capture_ids`, `needs_attention_count`, `failed_capture_count`.
  `/health/ready` and `/readiness` carry the same config visibility.
- A capture is *stuck* when it is older than
  `CAPTURE_STUCK_THRESHOLD_MINUTES` (default 30), still non-terminal, was
  promised processing, and has no live-leased, future-scheduled, or recently
  updated job. Detection is deterministic with injectable `now`/threshold.
- `POST /api/v1/health/processing/sweep` surfaces the owner's stuck captures
  as Inbox items (idempotent); the worker dispatch cadence sweeps all owners
  automatically.

## Duplicate photos

Re-uploading the same photo/scan bytes (exact content-hash bundle match,
same owner) returns the existing capture with HTTP 200,
`duplicate=true`, `duplicate_of_capture_id`, and a "you already photographed
this" message instead of silently creating a second capture that could
duplicate obligations. A new caption/intent on a duplicate upload is not
applied; the signal tells the client to show the existing capture.
