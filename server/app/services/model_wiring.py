"""BU scheduler wiring: capture extraction + nightly stakes/brief.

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

Every lane is opt-in (``MODEL_*_ENABLED``, default off). An injected
client (tests, fake model) bypasses the flag but never the walls:
unknown/other subject, private/excluded capture, or a packet the BF
builder withholds means zero model calls.
"""

import hashlib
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
    """Operator-facing enablement state; never carries key material."""
    return {
        "nightly_adjudication": bool(
            getattr(settings, "MODEL_NIGHTLY_ENABLED", False)),
        "capture_extraction": bool(
            getattr(settings, "MODEL_EXTRACTION_ENABLED", False)),
        "nightly_stakes": bool(
            getattr(settings, "MODEL_STAKES_ENABLED", False)),
        "brief_phrasing": bool(
            getattr(settings, "MODEL_BRIEF_PHRASING_ENABLED", False)),
        "ask_pipeline": bool(
            getattr(settings, "MODEL_ASK_PIPELINE_ENABLED", False)),
        "model_configured": bool(getattr(settings, "DEEPSEEK_API_KEY", None)),
        "cron_hour": getattr(settings, "MODEL_NIGHTLY_CRON_HOUR", 3),
        "cron_minute": getattr(settings, "MODEL_NIGHTLY_CRON_MINUTE", 45),
    }


def any_nightly_enabled() -> bool:
    state = model_enablement()
    return any(state[key] for key in (
        "nightly_adjudication", "nightly_stakes", "brief_phrasing",
        "ask_pipeline"))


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

    async def complete(self, prompt: str) -> ModelResponse:
        packet = EvidencePacket(
            scope_subject_id=None, items=[], candidates=[],
            corrections=[], excluded={})
        return await self._inner.complete(packet, prompt=prompt)


def default_stakes_client() -> Any:
    if getattr(settings, "DEEPSEEK_API_KEY", None):
        return PromptModelClient(default_extraction_client())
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


async def run_capture_extraction(
        session: AsyncSession, capture: Capture, *,
        client: ModelClient | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    """One capture through BN extraction, ledgered per call.

    Caller commits. Returns a status dict; ``disabled``/``withheld``/
    ``already_extracted`` make zero model calls.
    """
    moment = now or _now()
    if client is None and not getattr(
            settings, "MODEL_EXTRACTION_ENABLED", False):
        return {"status": "disabled", "proposals": 0}
    owner_id = capture.user_id
    text = (capture.text_content or "").strip()
    if owner_id is None or not text:
        return {"status": "withheld", "reason": "no_owner_or_text",
                "proposals": 0}
    from app.services.context import capture_processable

    if not capture_processable(capture):
        return {"status": "withheld", "reason": "capture_not_processable",
                "proposals": 0}
    # Fail-closed lineage: only an explicitly self capture may egress.
    # Unknown/other subject captures are quarantined from extraction
    # exactly as from the nightly packet (integration-12 wall).
    if capture.subject_kind != "self":
        return {"status": "withheld",
                "reason": f"subject_kind_{capture.subject_kind}",
                "proposals": 0}
    text_hash = _hash(text)
    if await _already_extracted(session, owner_id, capture.id, text_hash):
        return {"status": "already_extracted", "proposals": 0}

    model_client = client or default_extraction_client()
    if model_client.provider == "stub":
        # Enabled but no model configured: abstain without egress and
        # without marking the capture extracted, so it stays eligible
        # once a key lands (a stub "complete" would bury it forever).
        return {"status": "no_model_configured", "proposals": 0}
    partition_state = "open"
    if capture.subject_id is not None:
        from app.services.nightly_adjudication import _partition_states

        partition_state = (await _partition_states(
            session, owner_id)).get(str(capture.subject_id), "pending")
    # Pre-build the same packet extract_obligations will build, so the
    # egress ledger row lands BEFORE the call (and only when a call
    # will actually happen: a withheld packet ledgers no egress).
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
        return {"status": "withheld", "excluded": packet.excluded,
                "proposals": 0}
    prompt = build_extraction_prompt(
        packet.render(), captured_on=capture.captured_at.date().isoformat())
    await record_audit(
        session, owner_user_id=owner_id, actor_type="system",
        action="model_egress", target_type="capture",
        target_id=capture.id,
        detail={"purpose": "obligation_extraction",
                "provider": model_client.provider,
                "model": model_client.model,
                "remote": model_client.remote,
                "prompt_version": EXTRACTION_PROMPT_VERSION,
                "prompt_hash": _hash(prompt),
                "packet_hash": packet.packet_hash,
                "payload_bytes": len(prompt.encode()),
                "evidence_items": len(packet.items),
                "excluded": packet.excluded})
    result = await extract_obligations(
        model_client, source_text=text, observed_at=capture.captured_at,
        timezone_name=capture.timezone or "UTC",
        source_ref=f"capture:{capture.id}", source_kind="capture",
        subject_kind=capture.subject_kind,
        subject_id=str(capture.subject_id) if capture.subject_id else None,
        partition_state=partition_state, sensitive_consent=consent)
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
        # double path): an identity twin -- title core + due +
        # subject partition, or the same source capture -- is a
        # duplicate, not a second ask. Exact-title-only twin checks
        # minted paraphrase duplicates (CZ1).
        from app.services.commitments import (
            commitment_capture_ids,
            commitment_local_due_date,
            obligation_identity_match,
        )

        twins = list((await session.execute(select(Commitment).where(
            Commitment.owner_user_id == owner_id,
            col(Commitment.status).in_(
                ["suggested", "planned", "in_progress"])))).scalars())
        if any(
            obligation_identity_match(
                twin.title, commitment_local_due_date(twin),
                data["title"], data["committed_due_date"],
                shared_source=str(capture.id)
                in commitment_capture_ids(twin))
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
                "text_hash": text_hash,
                "provider": result.get("provider"),
                "model": result.get("model"),
                "prompt_version": EXTRACTION_PROMPT_VERSION,
                "input_tokens": result.get("input_tokens"),
                "output_tokens": result.get("output_tokens"),
                "dispositions": counts, "suggested_created": created,
                "uncertain_cards": len(cards)})
    return {"status": "complete", "proposals": len(gated),
            "dispositions": counts, "suggested_created": created,
            "uncertain_cards": len(cards)}


async def run_extraction_sweep(
        session: AsyncSession, *, client: ModelClient | None = None,
        now: datetime | None = None,
        limit: int = EXTRACTION_SWEEP_LIMIT) -> dict[str, Any]:
    """Scheduler entry: recent self note captures -> BN extraction."""
    if client is None and not getattr(
            settings, "MODEL_EXTRACTION_ENABLED", False):
        return {"enabled": False, "captures": 0, "failed": 0, "results": {}}
    moment = now or _now()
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
    results: dict[str, dict] = {}
    failed = 0
    for capture in captures:
        try:
            result = await run_capture_extraction(
                session, capture, client=client, now=moment)
            results[str(capture.id)] = result
            await session.commit()
        except Exception:
            logger.exception(
                "Capture extraction failed for capture %s", capture.id)
            await session.rollback()
            failed += 1
    return {"enabled": True, "captures": len(captures),
            "failed": failed, "results": results}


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
    if client is None and not getattr(
            settings, "MODEL_BRIEF_PHRASING_ENABLED", False):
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
    if not is_stub and remote_entries:
        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_egress", target_type="brief_phrasing",
            detail={"purpose": "brief_phrasing",
                    "provider": stakes_client.provider,
                    "model": stakes_client.model,
                    "remote": stakes_client.remote,
                    "prompt_version": PHRASE_PROMPT_VERSION,
                    "admitted": len(remote_entries),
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
        return {"status": "complete", "lines": written,
                "source": result["source"],
                "rejected": result["rejected"],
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
    await record_audit(
        session, owner_user_id=owner_id, actor_type="system",
        action="model_run_complete", target_type="brief_phrasing",
        detail={"purpose": "brief_phrasing", "lines": written,
                "source": result["source"],
                "rejected": len(result["rejected"]),
                "prompt_version": PHRASE_PROMPT_VERSION})
    return {"status": "complete", "lines": written,
            "source": result["source"], "rejected": result["rejected"],
            "skipped_sensitive": len(sensitive_entries)}


async def run_nightly_stakes_brief_for_owner(
        session: AsyncSession, owner_id: uuid.UUID, *,
        stakes_client: Any | None = None,
        phrase_client: Any | None = None,
        now: datetime | None = None) -> dict[str, Any]:
    moment = now or _now()
    out: dict[str, Any] = {}
    if stakes_client is not None or getattr(
            settings, "MODEL_STAKES_ENABLED", False):
        client = stakes_client or default_stakes_client()
        if isinstance(client, StubStakesClient):
            # No model configured: unknown tier is the floor; do not
            # ledger a fake egress or queue-spam the banner nightly.
            out["stakes"] = {"status": "no_model_configured",
                             "classified": 0}
            stats = None
        else:
            stats = await run_nightly_stakes(
                session, owner_id, client, now=moment)
        if stats is not None:
            if stats.get("status") == "complete":
                await record_audit(
                    session, owner_user_id=owner_id, actor_type="system",
                    action="model_run_complete", target_type="stakes_gate",
                    detail={"purpose": "stakes_tier",
                            "classified": len(stats.get("classified") or {}),
                            "model_calls": stats.get("model_calls", 0)})
            out["stakes"] = {
                k: v for k, v in stats.items() if k != "classified"}
            out["stakes"]["classified"] = len(stats.get("classified") or {})
    # Integration-13: brief phrasing opts in separately -- it must run
    # when MODEL_BRIEF_PHRASING_ENABLED is set even if stakes is off
    # (BU nested it inside the stakes branch, so brief-only enablement
    # silently did nothing).
    if phrase_client is not None or getattr(
            settings, "MODEL_BRIEF_PHRASING_ENABLED", False):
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
    otherwise each lane obeys its own default-off flag.
    """
    moment = now or _now()
    lanes: dict[str, Any] = {"enabled": model_enablement()}
    if adjudication_client is not None or getattr(
            settings, "MODEL_NIGHTLY_ENABLED", False):
        from app.services.nightly_adjudication import (
            run_model_nightly_all_owners,
        )

        lanes["adjudication"] = await run_model_nightly_all_owners(
            session, client=adjudication_client, now=moment)
    if (stakes_client is not None or phrase_client is not None
            or getattr(settings, "MODEL_STAKES_ENABLED", False)
            or getattr(settings, "MODEL_BRIEF_PHRASING_ENABLED", False)):
        results: dict[str, Any] = {}
        failed = 0
        for owner_id in await _owners_with_commitments(session):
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
    if ask_checker is not None or getattr(
            settings, "MODEL_ASK_PIPELINE_ENABLED", False):
        from app.services.ask_generation import run_ask_generation_all_owners

        lanes["ask_pipeline"] = await run_ask_generation_all_owners(
            session, checker=ask_checker, now=moment)
    return lanes
