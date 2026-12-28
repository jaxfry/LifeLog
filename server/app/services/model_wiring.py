"""BU scheduler wiring: capture extraction + nightly stakes/brief.

DI: lanes default ON per owner once the owner ratifies the bundle in
product (services/model_lanes.py); env flags are tri-state overrides.

Integration-12 left BN extraction, BQ stakes/phrasing and BR ask
pipeline unwired (defaults fail-closed). This module is the caller:

- capture -> BN ``extract_obligations`` on a scheduler sweep, with a
  content-free egress-ledger audit row BEFORE every model call and a
  queue/complete row after (purpose-tagged, so the stale banner can
  tell lanes apart). Commit-disposition proposals land as *suggested*
  commitments (silence is not consent: nothing auto-plans); uncertain
  proposals land as BN ratification cards; cancelled/excluded are
  counted, never tracked.
- nightly stakes (BQ ``run_nightly_stakes``) + brief phrasing pre-gen
  (``phrase_admitted_brief`` over the lemons-admitted set only; lines
  cached on the commitment, hash-checked, never in the serve path).
- ask generation lives in ``ask_generation``; the nightly entry here
  sequences every enabled lane with per-owner/per-lane isolation.

An injected client (tests, fake model) bypasses enablement but never
the walls:
unknown/other subject, private/excluded capture, or a packet the BF
builder withholds means zero model calls.
"""

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.core.logger import get_logger
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.ownership import AgentAuditEvent
from app.services.audit import record_audit
from app.services.model_layer import (
    EvidenceItem,
    EvidencePacket,
    ModelClient,
    ModelResponse,
    build_evidence_packet,
)
from app.services.obligation_extraction import (
    PROMPT_VERSION as EXTRACTION_PROMPT_VERSION,
)
from app.services.obligation_extraction import (
    build_extraction_prompt,
    extract_obligations,
    surface_uncertain_cards,
)
from app.services.stakes_gate import (
    PHRASE_PROMPT_VERSION,
    StubStakesClient,
    phrase_admitted_brief,
    run_nightly_stakes,
)

logger = get_logger(__name__)

EXTRACTION_WINDOW_HOURS = 72
EXTRACTION_SWEEP_LIMIT = 50


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def model_enablement() -> dict[str, Any]:
    """Operator env-override view; never carries key material.

    DI: lane keys are True only under env force-on. The per-owner
    truth (ratified bundle, per-lane switches) is
    ``model_lanes.resolve_lanes``; this sync view exists for payloads
    with no owner in hand and must not be read as "lanes are off".
    """
    from app.services.model_lanes import LANE_FLAGS, env_override

    state: dict[str, Any] = {
        lane: env_override(lane) is True for lane in LANE_FLAGS}
    state["env_overrides"] = {
        lane: env_override(lane) for lane in LANE_FLAGS}
    state["mode"] = "owner_ratification"
    from app.services.model_lanes import key_configured

    state["model_configured"] = key_configured()
    state["cron_hour"] = getattr(settings, "MODEL_NIGHTLY_CRON_HOUR", 3)
    state["cron_minute"] = getattr(settings, "MODEL_NIGHTLY_CRON_MINUTE", 45)
    return state


def default_extraction_client() -> ModelClient:
    from app.services.nightly_adjudication import default_model_client

    return default_model_client()


class PromptModelClient:
    """Adapt a packet ModelClient to the stakes prompt protocol.

    DeepSeek's client sends ``prompt`` verbatim when given, so an empty
    packet is a carrier, never content. Fake/stub stakes clients in
    tests implement the protocol directly.
    """

    def __init__(self, inner: ModelClient) -> None:
        self._inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.remote = inner.remote

    async def complete(self, prompt: str,
                       purpose: str | None = None) -> ModelResponse:
        packet = EvidencePacket(
            scope_subject_id=None, items=[], candidates=[],
            corrections=[], excluded={})
        from app.services.model_layer import complete_packet

        return await complete_packet(
            self._inner, packet, prompt=prompt, purpose=purpose)


def default_stakes_client() -> Any:
    client = default_extraction_client()
    if client.provider != "stub":
        return PromptModelClient(client)
    return StubStakesClient()


# ---------------------------------------------------------- capture -> BN

async def _already_extracted(
        session: AsyncSession, owner_id: uuid.UUID,
        capture_id: uuid.UUID, text_hash: str) -> bool:
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner_id,
        AgentAuditEvent.action == "model_run_complete",
        AgentAuditEvent.target_type == "capture",
        AgentAuditEvent.target_id == str(capture_id),
    ))).scalars())
    return any(
        (row.detail or {}).get("purpose") == "obligation_extraction"
        and (row.detail or {}).get("text_hash") == text_hash
        for row in rows)


async def _prepare_capture_extraction(
        session: AsyncSession, capture: Capture, *,
        client: ModelClient | None, check_lane: bool,
        now: datetime) -> dict[str, Any]:
    """Walls/enablement/dedupe/cap + walled packet for one capture.

    Returns {"terminal": result} when no call may happen, else the
    prepared dict the caller ledgers + calls with. No egress row is
    written here: the caller writes it with the ACTUAL prompt (single
    or DV batch) immediately before the call.
    """
    owner_id = capture.user_id
    if check_lane and owner_id is not None:
        from app.services.model_lanes import lane_enabled

        if not await lane_enabled(session, owner_id, "capture_extraction"):
            return {"terminal": {"status": "disabled", "proposals": 0}}
    text = (capture.text_content or "").strip()
    if owner_id is None or not text:
        return {"terminal": {"status": "withheld",
                             "reason": "no_owner_or_text", "proposals": 0}}
    from app.services.context import capture_processable

    if not capture_processable(capture):
        return {"terminal": {"status": "withheld",
                             "reason": "capture_not_processable",
                             "proposals": 0}}
    # Fail-closed lineage: only an explicitly self capture may egress.
    if capture.subject_kind != "self":
        return {"terminal": {"status": "withheld",
                             "reason": f"subject_kind_{capture.subject_kind}",
                             "proposals": 0}}
    text_hash = _hash(text)
    if await _already_extracted(session, owner_id, capture.id, text_hash):
        return {"terminal": {"status": "already_extracted", "proposals": 0}}
    model_client = client or default_extraction_client()
    if model_client.provider == "stub":
        # Enabled but no model configured: abstain without egress and
        # without marking the capture extracted, so it stays eligible
        # once a key lands (a stub "complete" would bury it forever).
        return {"terminal": {"status": "no_model_configured",
                             "proposals": 0}}
    from app.services.model_lanes import lane_budget_gate

    capped = await lane_budget_gate(
        session, owner_id, "capture_extraction",
        provider=model_client.provider)
    if capped is not None:
        return {"terminal": {**capped, "proposals": 0}}
    partition_state = "open"
    if capture.subject_id is not None:
        from app.services.nightly_adjudication import _partition_states

        partition_state = (await _partition_states(
            session, owner_id)).get(str(capture.subject_id), "pending")
    from app.services.amendments import sensitive_consent

    consent = await sensitive_consent(session, owner_id)
    packet = build_evidence_packet(
        [EvidenceItem(
            source_ref=f"capture:{capture.id}", text=text,
            source_kind="capture", subject_kind=capture.subject_kind,
            subject_id=str(capture.subject_id)
            if capture.subject_id else None,
            partition_state=partition_state)],
        remote=model_client.remote, max_snippet_chars=8000,
        sensitive_consent=consent)
    if not packet.items:
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_withheld", target_type="capture",
            target_id=capture.id,
            detail={"purpose": "obligation_extraction",
                    "excluded": packet.excluded,
                    "prompt_version": EXTRACTION_PROMPT_VERSION})
        return {"terminal": {"status": "withheld",
                             "excluded": packet.excluded, "proposals": 0}}
    return {"capture": capture, "owner_id": owner_id, "text": text,
            "text_hash": text_hash, "packet": packet, "consent": consent,
            "partition_state": partition_state,
            "model_client": model_client, "now": now}


async def _ledger_extraction_egress(
        session: AsyncSession, prepared: dict[str, Any], *,
        prompt: str, prompt_version: str,
        batch_size: int = 1) -> None:
    """Egress row BEFORE the call, carrying the actual prompt hash."""
    capture = prepared["capture"]
    model_client = prepared["model_client"]
    packet = prepared["packet"]
    from app.services.egress_ledger import sensitive_egress_decision

    _detected, _blocked = sensitive_egress_decision(
        [prepared["text"]], prepared["consent"])
    await record_audit(
        session, owner_user_id=prepared["owner_id"], actor_type="system",
        action="model_egress", target_type="capture",
        target_id=capture.id,
        detail={"purpose": "obligation_extraction",
                "provider": model_client.provider,
                "model": model_client.model,
                "remote": model_client.remote,
                "prompt_version": prompt_version,
                "prompt_hash": _hash(prompt),
                "packet_hash": packet.packet_hash,
                "payload_bytes": len(prompt.encode()),
                "evidence_items": len(packet.items),
                "excluded": packet.excluded,
                "batch_size": batch_size,
                "sensitive_screening": "consent_checked",
                "sensitive_categories": list(_detected)})


async def _apply_extraction_result(
        session: AsyncSession, prepared: dict[str, Any],
        result: dict[str, Any], *, record_usage: bool = True,
        prompt_version: str = EXTRACTION_PROMPT_VERSION) -> dict[str, Any]:
    """Queue/complete bookkeeping + gated proposals -> suggested/cards."""
    capture = prepared["capture"]
    owner_id = prepared["owner_id"]
    model_client = prepared["model_client"]
    moment = prepared["now"]
    if result["status"] != "complete":
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_queue", target_type="capture",
            target_id=capture.id,
            detail={"purpose": "obligation_extraction",
                    "reason": str(result.get("reason") or result["status"])[:200],
                    "provider": model_client.provider,
                    "model": model_client.model,
                    "retry_after": (moment + timedelta(hours=1)).isoformat()})
        return {"status": result["status"], "proposals": 0,
                "reason": result.get("reason")}
    gated = result.pop("gated", [])
    counts = {"commit": 0, "card_uncertain": 0, "cancelled": 0, "exclude": 0}
    created = 0
    for item in gated:
        counts[item.disposition] = counts.get(item.disposition, 0) + 1
        if item.disposition != "commit":
            continue
        data = item.as_data()
        mapping_key = (
            f"bn:{capture.id}:{data['title'].casefold()}:"
            f"{data['committed_due_date'] or ''}")
        existing = (await session.execute(select(Commitment).where(
            Commitment.owner_user_id == owner_id,
            Commitment.mapping_key == mapping_key))).scalars().first()
        if existing is not None:
            continue
        # The reader path may already track this obligation (BU
        # double path): an identity twin is a duplicate, not a
        # second ask. Exact-title-only checks minted paraphrase
        # duplicates (CZ1).
        from app.services.commitments import (
            commitment_capture_ids,
            commitment_local_due_date,
            obligation_identity_match,
        )

        # EL (c29): terminal twins count too -- re-minting a
        # completed/cancelled identity resurrects it as a fresh
        # suggested push (p2 daycare). And an exact-title tracked
        # rival at a different due blocks a BN mint whose date rests
        # on a redacted/weekday-only phrase ("due [phone] (Sunday)"
        # resolved to the wrong week, p3 tax Jan 10 vs tracked
        # Jan 17): a weekday cannot pick its week, so the tracked
        # record stands and no misdated duplicate is born. An
        # explicit calendar date in the phrase is a real moved-
        # deadline reading and still mints for adjudication.
        # Silence ratifies nothing either way: the tracked record
        # is untouched.
        twins = list((await session.execute(select(Commitment).where(
            Commitment.owner_user_id == owner_id,
            col(Commitment.status).in_(
                ["suggested", "planned", "in_progress",
                 "completed", "cancelled"])))).scalars())
        def _norm_title(title: str) -> str:
            return " ".join(
                "".join(ch if ch.isalnum() else " "
                        for ch in title.casefold()).split())

        phrase = str(data.get("date_phrase") or "")
        explicit_date = bool(re.search(
            r"\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}|"
            r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec",
            phrase, re.IGNORECASE))
        if any(
            (
                obligation_identity_match(
                    twin.title, commitment_local_due_date(twin),
                    data["title"], data["committed_due_date"],
                    shared_source=str(capture.id)
                    in commitment_capture_ids(twin))
                # EK: dateless identity otherwise requires a shared
                # source, so a second capture re-minted the same undated
                # obligation (c29 Daycare drop-off x2). Exact normalized
                # title with both sides dateless is already tracked
                # (terminal twins included, per EL: no resurrection).
                or (commitment_local_due_date(twin) is None
                    and data["committed_due_date"] is None
                    and _norm_title(twin.title)
                    == _norm_title(data["title"]))
                or (
                    not explicit_date
                    and twin.status in (
                        "suggested", "planned", "in_progress")
                    and commitment_local_due_date(twin)
                    and data["committed_due_date"]
                    and commitment_local_due_date(twin)
                    != data["committed_due_date"]
                    and " ".join(twin.title.casefold().split())
                    == " ".join(data["title"].casefold().split())
                )
            )
            and not (
                twin.subject_id is not None
                and twin.subject_id != capture.subject_id
                and (capture.subject_id is not None
                     or (capture.subject_kind or "self") == "self"))
            for twin in twins
        ):
            continue
        due_at = None
        if data["committed_due_at"]:
            try:
                due_at = datetime.fromisoformat(
                    str(data["committed_due_at"]).replace("Z", "+00:00"))
                if due_at.tzinfo is not None:
                    due_at = due_at.astimezone(UTC).replace(tzinfo=None)
            except ValueError:
                due_at = None
        session.add(Commitment(
            owner_user_id=owner_id, title=data["title"],
            # Suggested, never planned: the gate commits the *date
            # reading*, the owner still ratifies the obligation.
            status="suggested", due_at=due_at, mapping_key=mapping_key,
            data={"due_date": data["committed_due_date"],
                  "source": "bn_extraction",
                  "capture_id": str(capture.id),
                  "quote": data["quote"],
                  "confidence_word": data["confidence"],
                  "extraction": data}))
        created += 1
    cards = await surface_uncertain_cards(
        session, owner_id, gated, capture_id=capture.id)
    await session.flush()
    await record_audit(
        session, owner_user_id=owner_id, actor_type="system",
        action="model_run_complete", target_type="capture",
        target_id=capture.id,
        detail={"purpose": "obligation_extraction",
                "text_hash": prepared["text_hash"],
                "provider": result.get("provider") or model_client.provider,
                "model": result.get("model") or model_client.model,
                "prompt_version": prompt_version,
                "input_tokens": result.get("input_tokens"),
                "output_tokens": result.get("output_tokens"),
                "dispositions": counts, "suggested_created": created,
                "uncertain_cards": len(cards)})
    if record_usage:
        from app.services.model_lanes import record_lane_usage

        await record_lane_usage(
            session, owner_id, "capture_extraction",
            provider=model_client.provider, model=model_client.model,
            input_tokens=int(result.get("input_tokens") or 0),
            output_tokens=int(result.get("output_tokens") or 0),
            cost_usd=result.get("cost_usd"),
            latency_ms=result.get("latency_ms"),
            served_model=result.get("served_model"))
    return {"status": "complete", "proposals": len(gated),
            "dispositions": counts, "suggested_created": created,
            "uncertain_cards": len(cards)}


async def run_capture_extraction(
        session: AsyncSession, capture: Capture, *,
        client: ModelClient | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    """One capture through BN extraction, ledgered per call.

    Caller commits. Returns a status dict; ``disabled``/``withheld``/
    ``already_extracted`` make zero model calls.
    """
    moment = now or _now()
    prepared = await _prepare_capture_extraction(
        session, capture, client=client, check_lane=client is None,
        now=moment)
    if "terminal" in prepared:
        return prepared["terminal"]
    prompt = build_extraction_prompt(
        prepared["packet"].render(),
        captured_on=capture.captured_at.date().isoformat())
    await _ledger_extraction_egress(
        session, prepared, prompt=prompt,
        prompt_version=EXTRACTION_PROMPT_VERSION)
    result = await extract_obligations(
        prepared["model_client"], source_text=prepared["text"],
        observed_at=capture.captured_at,
        timezone_name=capture.timezone or "UTC",
        source_ref=f"capture:{capture.id}", source_kind="capture",
        subject_kind=capture.subject_kind,
        subject_id=str(capture.subject_id) if capture.subject_id else None,
        partition_state=prepared["partition_state"],
        sensitive_consent=prepared["consent"])
    return await _apply_extraction_result(session, prepared, result)


async def _run_extraction_chunk(
        session: AsyncSession, chunk: list[dict[str, Any]],
        results: dict[str, dict]) -> None:
    """DV: one model call per chunk of <=8 same-owner captures.

    A lone capture keeps the single-capture prompt/path exactly.
    Batch failure queues every capture in the chunk (none marked
    extracted); usage is recorded once for the one call.
    """
    if len(chunk) == 1:
        prepared = chunk[0]
        capture = prepared["capture"]
        prompt = build_extraction_prompt(
            prepared["packet"].render(),
            captured_on=capture.captured_at.date().isoformat())
        await _ledger_extraction_egress(
            session, prepared, prompt=prompt,
            prompt_version=EXTRACTION_PROMPT_VERSION)
        result = await extract_obligations(
            prepared["model_client"], source_text=prepared["text"],
            observed_at=capture.captured_at,
            timezone_name=capture.timezone or "UTC",
            source_ref=f"capture:{capture.id}", source_kind="capture",
            subject_kind=capture.subject_kind,
            subject_id=str(capture.subject_id)
            if capture.subject_id else None,
            partition_state=prepared["partition_state"],
            sensitive_consent=prepared["consent"])
        results[str(capture.id)] = await _apply_extraction_result(
            session, prepared, result)
        return
    from app.services.model_layer import (
        EvidencePacket,
        ModelUnavailable,
        complete_packet,
    )
    from app.services.obligation_extraction import (
        BATCH_PROMPT_VERSION,
        build_extraction_batch_prompt,
        parse_extraction_batch,
    )

    prompt = build_extraction_batch_prompt([{
        "captured_on": p["capture"].captured_at.date().isoformat(),
        "packet_text": p["packet"].render()} for p in chunk])
    for prepared in chunk:
        await _ledger_extraction_egress(
            session, prepared, prompt=prompt,
            prompt_version=BATCH_PROMPT_VERSION, batch_size=len(chunk))
    model_client = chunk[0]["model_client"]
    carrier = EvidencePacket(scope_subject_id=None, items=[],
                             candidates=[], corrections=[], excluded={})
    try:
        response = await complete_packet(
            model_client, carrier, prompt=prompt,
            purpose="obligation_extraction_batch")
        per_capture = parse_extraction_batch(response.raw_text, [{
            "source_text": p["text"],
            "observed_at": p["capture"].captured_at,
            "timezone_name": p["capture"].timezone or "UTC",
        } for p in chunk])
    except (ModelUnavailable, ValueError) as exc:
        per_capture = [{"status": "queued", "reason": str(exc)[:200],
                        "proposals": []} for _ in chunk]
        response = None
    for prepared, result in zip(chunk, per_capture, strict=True):
        results[str(prepared["capture"].id)] = (
            await _apply_extraction_result(
                session, prepared, result, record_usage=False,
                prompt_version=BATCH_PROMPT_VERSION))
    if response is not None:  # spent tokens count even if all queued
        from app.services.model_lanes import record_lane_usage

        await record_lane_usage(
            session, chunk[0]["owner_id"], "capture_extraction",
            provider=model_client.provider, model=model_client.model,
            input_tokens=int(response.input_tokens or 0),
            output_tokens=int(response.output_tokens or 0),
            cost_usd=getattr(response, "cost_usd", None),
            latency_ms=getattr(response, "latency_ms", None),
            served_model=getattr(response, "served_model", None))


async def run_extraction_sweep(
        session: AsyncSession, *, client: ModelClient | None = None,
        now: datetime | None = None,
        limit: int = EXTRACTION_SWEEP_LIMIT) -> dict[str, Any]:
    """Scheduler entry: recent self note captures -> BN extraction.

    Per-owner enablement (DI): captures of owners who have not
    ratified (or switched extraction off) are skipped, not egressed.
    DV: prepared captures are batched per owner into one model call
    per <=8 captures (was one sequential call per capture).

    FA: owners the remote lane is not serving (never-ratified,
    switched off, ratified-but-no-model) get the deterministic
    local protection tier in the same sweep -- verbatim dated
    obligations minted suggested, zero model calls, zero egress.
    It runs even when no lane is enabled for anyone: that is
    exactly the cold cell. An injected client is a test seam that
    bypasses lane enablement, so local minting stands down there.
    """
    moment = now or _now()
    local: dict[str, Any] = {}
    if client is None:
        from app.services.local_protection import local_protection_sweep

        local = await local_protection_sweep(session, now=moment)
        await session.commit()
    if client is None:
        from app.services.model_lanes import any_lane_enabled

        if not await any_lane_enabled(session, "capture_extraction"):
            return {"enabled": False, "captures": 0, "failed": 0,
                    "results": {}, "local_protection": local}
    captures = list((await session.execute(
        select(Capture).where(
            col(Capture.user_id).is_not(None),
            # Notes plus OCR'd board photos/scans carrying text.
            col(Capture.kind).in_(["note", "photo", "scan"]),
            col(Capture.text_content).is_not(None),
            Capture.captured_at >= moment - timedelta(
                hours=EXTRACTION_WINDOW_HOURS),
            col(Capture.status).in_(
                ["ready", "partially_ready", "awaiting_review"]),
        ).order_by(col(Capture.captured_at).asc()).limit(limit)
    )).scalars())
    from app.services.obligation_extraction import BATCH_MAX_CAPTURES

    resolved = client or default_extraction_client()
    results: dict[str, dict] = {}
    failed = 0
    prepared_by_owner: dict[Any, list[dict[str, Any]]] = {}
    for capture in captures:
        try:
            prepared = await _prepare_capture_extraction(
                session, capture, client=resolved,
                check_lane=client is None, now=moment)
        except Exception:
            logger.exception(
                "Capture extraction failed for capture %s", capture.id)
            await session.rollback()
            failed += 1
            continue
        if "terminal" in prepared:
            if prepared["terminal"].get("status") != "disabled":
                results[str(capture.id)] = prepared["terminal"]
            await session.commit()
            continue
        prepared_by_owner.setdefault(
            prepared["owner_id"], []).append(prepared)
    for owner_prepared in prepared_by_owner.values():
        for i in range(0, len(owner_prepared), BATCH_MAX_CAPTURES):
            chunk = owner_prepared[i:i + BATCH_MAX_CAPTURES]
            try:
                await _run_extraction_chunk(session, chunk, results)
                await session.commit()
            except Exception:
                logger.exception(
                    "Capture extraction chunk failed (%d captures)",
                    len(chunk))
                await session.rollback()
                failed += len(chunk)
    return {"enabled": True, "captures": len(results),
            "failed": failed, "results": results,
            "local_protection": local}


# ------------------------------------------------- nightly stakes + brief

async def _admitted_brief_entries(
        session: AsyncSession, owner_id: uuid.UUID, *,
        today: Any) -> list[dict[str, Any]]:
    """Open commitments -> lemons-admitted, brief-admitted entries.

    Gate-first: suppression/state decided in code before any phrasing
    prompt exists; rejected titles contribute no text downstream.
    """
    from app.services.brief_quality import (
        admit_obligations,
        load_suppression_patterns,
    )
    from app.services.commitments import commitment_local_due_date
    from app.services.stakes_gate import (
        GateCandidate,
        Moment,
        admit_to_context,
        stakes_of,
    )

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(["planned", "in_progress", "suggested"]),
    ))).scalars())
    patterns = await load_suppression_patterns(session, owner_id)
    entries = []
    for row in rows:
        # CC fail-closed: phrasing is a self-partition lane. Another
        # subject's commitment title must never egress in the prompt
        # or be cached as a brief line for the self brief.
        if getattr(row, "subject_id", None) is not None:
            continue
        due = commitment_local_due_date(row)
        stakes = stakes_of(row.data, row.title, due)
        entries.append({
            "id": str(row.id), "title": row.title, "due_date": due,
            "status": row.status,
            # BZ: entry_tier reads stakes_tier; the old "tier" key made
            # the cached BQ tier invisible to brief admission here.
            "stakes_tier": (stakes or {}).get("tier"),
            "explicit_reminder_requested": bool(
                (row.data or {}).get("explicit_reminder_requested")),
            "reminder_at": (row.data or {}).get("reminder_at"),
            "user_confirmed": bool((row.data or {}).get("user_confirmed")),
            "state": ("tentative" if row.status == "suggested"
                      else "current"),
        })
    shown, _overflow = admit_obligations(entries, today)
    admitted, _decisions = admit_to_context(
        [GateCandidate(id=e["id"], text=e["title"], state=e["state"])
         for e in shown],
        Moment(surface="brief", day=today),
        suppression_patterns=patterns)
    framing = {a["id"]: a["framing"] for a in admitted}
    return [{**e, "framing": framing[e["id"]]}
            for e in shown if e["id"] in framing]


async def run_brief_phrasing_for_owner(
        session: AsyncSession, owner_id: uuid.UUID, *,
        client: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    """Nightly pre-gen of brief lines within the admitted set only."""
    moment = now or _now()
    if client is None:
        from app.services.model_lanes import lane_enabled

        if not await lane_enabled(session, owner_id, "brief_phrasing"):
            return {"status": "disabled", "lines": 0}
    from app.services.brief_quality import load_suppression_patterns

    admitted = await _admitted_brief_entries(
        session, owner_id, today=moment.date())
    if not admitted:
        return {"status": "complete", "lines": 0, "source": "template"}
    stakes_client = client or default_stakes_client()
    is_stub = isinstance(stakes_client, StubStakesClient)
    patterns = await load_suppression_patterns(session, owner_id)
    # CC+DL: sensitive-title entries egress to a remote model for
    # phrasing only under per-category consent. Without it they get
    # the deterministic template locally, counted, not dropped, and
    # cached as template -- never labelled model phrasing.
    remote_entries = admitted
    sensitive_entries: list[dict[str, Any]] = []
    if getattr(stakes_client, "remote", False) and not is_stub:
        from app.services.amendments import (
            sensitive_blocks_remote,
            sensitive_category_for,
            sensitive_consent,
        )
        from app.services.stakes_gate import _template_line

        consent = await sensitive_consent(session, owner_id)
        remote_entries = []
        for entry in admitted:
            if sensitive_blocks_remote(
                    sensitive_category_for(
                        "commitment", entry["title"]), consent):
                sensitive_entries.append({
                    "id": entry["id"], "text": _template_line(entry),
                    "source": "template"})
            else:
                remote_entries.append(entry)
    # GN per-entry cache (was DV identical-set only): an entry
    # whose model line matches title|due hash + prompt version is
    # revalidated locally and never re-egresses; only fresh/changed
    # entries phrase. c37 p2 phrased 14/14 nights because one new
    # admitted entry invalidated the whole set. A now-sensitive
    # entry is in sensitive_entries, not here, so consent
    # revocation still wins over the cache.
    cached_count = 0
    if not is_stub and remote_entries:
        fresh_entries = []
        for entry in remote_entries:
            row = await session.get(Commitment, uuid.UUID(entry["id"]))
            line = ((row.data or {}).get("brief_line")
                    if row is not None else None)
            if (isinstance(line, dict)
                    and line.get("source") == "model"
                    and line.get("prompt_version")
                    == PHRASE_PROMPT_VERSION
                    and line.get("hash") == _hash(
                        f"{entry['title']}|{entry['due_date'] or ''}")):
                row.data = {**(row.data or {}), "brief_line": {
                    **line, "for_date": moment.date().isoformat(),
                    "revalidated_at": moment.isoformat()}}
                session.add(row)
                cached_count += 1
            else:
                fresh_entries.append(entry)
        if cached_count:
            await session.flush()
        remote_entries = fresh_entries
        if not remote_entries and not sensitive_entries:
            return {"status": "complete", "lines": cached_count,
                    "source": "model_cached", "rejected": [],
                    "cached": cached_count}
    if not is_stub and remote_entries:
        from app.services.model_lanes import lane_budget_gate

        capped = await lane_budget_gate(
            session, owner_id, "brief_phrasing",
            provider=stakes_client.provider)
        if capped is not None:
            # Deterministic template lines serve instead; no cached
            # model line is written and no egress is ledgered.
            return {**capped, "lines": cached_count,
                    "source": ("model_cached" if cached_count
                               else "template"),
                    "rejected": [], "cached": cached_count}
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_egress", target_type="brief_phrasing",
            detail={"purpose": "brief_phrasing",
                    "provider": stakes_client.provider,
                    "model": stakes_client.model,
                    "remote": stakes_client.remote,
                    "prompt_version": PHRASE_PROMPT_VERSION,
                    "admitted": len(remote_entries), "cached": cached_count,
                    "skipped_sensitive": len(sensitive_entries),
                    "sensitive_screening": "consent_checked",
                    "admitted_ids_hash": _hash(
                        ",".join(sorted(e["id"] for e in remote_entries)))})
    if not is_stub and not remote_entries and sensitive_entries:
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_withheld", target_type="brief_phrasing",
            detail={"purpose": "brief_phrasing",
                    "provider": stakes_client.provider,
                    "model": stakes_client.model,
                    "remote": stakes_client.remote,
                    "skipped_sensitive": len(sensitive_entries),
                    "sensitive_screening": "consent_checked",
                    "fallback": "local_template"})
    if remote_entries:
        result = await phrase_admitted_brief(
            remote_entries, stakes_client,
            suppression_patterns=patterns)
    else:
        result = {"lines": [], "source": "template",
                  "model_status": "not_called", "rejected": []}
    if sensitive_entries:
        result = {**result,
                  "lines": [*result["lines"], *sensitive_entries],
                  "skipped_sensitive": len(sensitive_entries)}
    by_id = {e["id"]: e for e in admitted}
    written = 0
    for line in result["lines"]:
        row = await session.get(Commitment, uuid.UUID(line["id"]))
        if row is None or row.owner_user_id != owner_id:
            continue
        entry = by_id[line["id"]]
        row.data = {**(row.data or {}), "brief_line": {
            "text": line["text"],
            "source": line.get("source") or result["source"],
            "prompt_version": PHRASE_PROMPT_VERSION,
            "generated_at": moment.isoformat(),
            "for_date": moment.date().isoformat(),
            "hash": _hash(f"{entry['title']}|{entry['due_date'] or ''}"),
        }}
        session.add(row)
        written += 1
    await session.flush()
    # Integration-13 per-purpose banner: template fallback is not a
    # model success. Stub (enabled, no key) neither queues (no spam,
    # like extraction/stakes) nor completes (must not clear an older
    # queue or refresh last_success); a real model that is down or
    # unusable queues under brief_phrasing and stays on the banner
    # until a later run actually responds.
    if is_stub:
        return {"status": "no_model_configured", "lines": written,
                "source": result["source"],
                "rejected": result["rejected"]}
    if result.get("model_status") == "not_called":
        return {"status": "complete",
                "lines": written + cached_count,
                "source": ("model_cached" if cached_count
                           and not sensitive_entries
                           else result["source"]),
                "rejected": result["rejected"], "cached": cached_count,
                "skipped_sensitive": len(sensitive_entries)}
    if result.get("model_status") != "responded":
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_queue", target_type="brief_phrasing",
            detail={"purpose": "brief_phrasing",
                    "reason": "model_unavailable",
                    "provider": stakes_client.provider,
                    "model": stakes_client.model,
                    "retry_after": (moment + timedelta(hours=1)).isoformat()})
        return {"status": "queued", "lines": written,
                "source": result["source"],
                "rejected": result["rejected"],
                "skipped_sensitive": len(sensitive_entries)}
    from app.services.model_lanes import record_lane_usage

    await record_lane_usage(
        session, owner_id, "brief_phrasing",
        provider=stakes_client.provider, model=stakes_client.model,
        input_tokens=int(result.get("input_tokens") or 0),
        output_tokens=int(result.get("output_tokens") or 0),
        cost_usd=result.get("cost_usd"),
        latency_ms=result.get("latency_ms"),
        served_model=result.get("served_model"))
    await record_audit(
        session, owner_user_id=owner_id, actor_type="system",
        action="model_run_complete", target_type="brief_phrasing",
        detail={"purpose": "brief_phrasing", "lines": written,
                "source": result["source"],
                "rejected": len(result["rejected"]),
                "prompt_version": PHRASE_PROMPT_VERSION})
    return {"status": "complete", "lines": written + cached_count,
            "source": result["source"], "rejected": result["rejected"],
            "cached": cached_count,
            "skipped_sensitive": len(sensitive_entries)}


async def run_nightly_stakes_brief_for_owner(
        session: AsyncSession, owner_id: uuid.UUID, *,
        stakes_client: Any | None = None,
        phrase_client: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    moment = now or _now()
    out: dict[str, Any] = {}
    from app.services.model_lanes import lane_enabled

    if stakes_client is not None or await lane_enabled(
            session, owner_id, "nightly_stakes"):
        client = stakes_client or default_stakes_client()
        if isinstance(client, StubStakesClient):
            # No model configured: unknown tier is the floor; do not
            # ledger a fake egress or queue-spam the banner nightly.
            out["stakes"] = {"status": "no_model_configured",
                             "classified": 0}
            stats = None
        else:
            from app.services.model_lanes import lane_budget_gate

            capped = await lane_budget_gate(
                session, owner_id, "nightly_stakes",
                provider=client.provider)
            if capped is not None:
                out["stakes"] = {**capped, "classified": 0}
                stats = None
            else:
                stats = await run_nightly_stakes(
                    session, owner_id, client, now=moment)
        if stats is not None:
            if stats.get("status") == "complete":
                from app.services.model_lanes import record_lane_usage

                await record_lane_usage(
                    session, owner_id, "nightly_stakes",
                    provider=client.provider, model=client.model,
                    input_tokens=int(stats.get("input_tokens") or 0),
                    output_tokens=int(stats.get("output_tokens") or 0),
                    calls=int(stats.get("model_calls") or 1),
                    cost_usd=stats.get("cost_usd"),
                    latency_ms=stats.get("latency_ms"),
                    served_model=stats.get("served_model"))
                await record_audit(
                    session, owner_user_id=owner_id, actor_type="system",
                    action="model_run_complete", target_type="stakes_gate",
                    detail={"purpose": "stakes_tier",
                            "classified": len(stats.get("classified") or {}),
                            "model_calls": stats.get("model_calls", 0)})
            out["stakes"] = {
                k: v for k, v in stats.items() if k != "classified"}
            out["stakes"]["classified"] = len(stats.get("classified") or {})
    # Integration-13: brief phrasing is its own lane -- it must run
    # when brief phrasing is on even if stakes is off (BU nested it
    # inside the stakes branch, so brief-only enablement silently
    # did nothing). DI: "on" is per-owner resolved, switch included.
    if phrase_client is not None or await lane_enabled(
            session, owner_id, "brief_phrasing"):
        out["brief_phrasing"] = await run_brief_phrasing_for_owner(
            session, owner_id, client=phrase_client, now=moment)
    return out


async def _owners_with_commitments(session: AsyncSession) -> list[uuid.UUID]:
    return list((await session.execute(
        select(Commitment.owner_user_id).where(
            col(Commitment.owner_user_id).is_not(None),
            col(Commitment.status).in_(
                ["planned", "in_progress", "suggested"]),
        ).distinct())).scalars())


async def run_model_nightly_lanes(
        session: AsyncSession, *,
        adjudication_client: ModelClient | None = None,
        stakes_client: Any | None = None,
        phrase_client: Any | None = None,
        ask_checker: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    """One nightly pass over every enabled lane, failures isolated.

    Injected clients/checker enable their lane for this run (tests);
    otherwise each lane runs for owners who ratified and did not
    switch it off (DI), subject to env overrides.
    """
    moment = now or _now()
    lanes: dict[str, Any] = {"enabled": model_enablement()}
    from app.services.model_lanes import any_lane_enabled

    if adjudication_client is not None or await any_lane_enabled(
            session, "nightly_adjudication"):
        from app.services.nightly_adjudication import (
            run_model_nightly_all_owners,
        )

        lanes["adjudication"] = await run_model_nightly_all_owners(
            session, client=adjudication_client, now=moment)
    if (stakes_client is not None or phrase_client is not None
            or await any_lane_enabled(session, "nightly_stakes")
            or await any_lane_enabled(session, "brief_phrasing")):
        results: dict[str, Any] = {}
        failed = 0
        owner_ids = await _owners_with_commitments(session)
        if stakes_client is None and phrase_client is None:
            from app.services.model_lanes import ratified_owner_ids

            for oid in await ratified_owner_ids(session):
                if oid not in owner_ids:
                    owner_ids.append(oid)
        for owner_id in owner_ids:
            try:
                results[str(owner_id)] = (
                    await run_nightly_stakes_brief_for_owner(
                        session, owner_id, stakes_client=stakes_client,
                        phrase_client=phrase_client, now=moment))
                await session.commit()
            except Exception:
                logger.exception(
                    "Nightly stakes/brief failed for owner %s", owner_id)
                await session.rollback()
                failed += 1
        lanes["stakes_brief"] = {
            "owners": len(results), "failed": failed, "results": results}
    if ask_checker is not None or await any_lane_enabled(
            session, "ask_pipeline"):
        from app.services.ask_generation import run_ask_generation_all_owners

        lanes["ask_pipeline"] = await run_ask_generation_all_owners(
            session, checker=ask_checker, now=moment)
        # EE: BR verdicts over the whole pending pile, not only
        # generation candidates -- stamps answered_check so the
        # planner suppresses asks the data already answered.
        from app.services.ask_suppression import (
            run_suppression_sweep_all_owners,
        )

        lanes["ask_suppression"] = \
            await run_suppression_sweep_all_owners(
                session, checker=ask_checker, now=moment)
    # FV: deterministic ask decay/forgiveness runs every night,
    # model lanes on or off -- warehoused pending debt must not
    # depend on egress ratification. Withdraws only forgiven/moot
    # rows accounted; fresh asks and push budget untouched.
    from app.services.ask_suppression import run_ask_decay_all_owners

    lanes["ask_decay"] = await run_ask_decay_all_owners(
        session, now=moment)
    return lanes
