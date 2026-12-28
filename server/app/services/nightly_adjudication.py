"""Nightly adjudication wiring (megaloop BO): BF end-to-end.

BF shipped the model layer with no scheduler and no evidence-source
adapter ("callers must supply EvidenceItems"). This module is that
caller:

- evidence adapter: owner events + note captures -> EvidenceItems,
  carrying subject_id, subject_kind and partition_state from the
  subjects wall so the packet builder can fail closed pre-egress
  (unknown lineage quarantined, sealed/revoked/ended/pending
  partitions dropped, other subjects out of scope). Raw GPS never
  egresses: location events contribute their place label only.
- L2 seed: current deterministic structures become candidate hints
  (candidates_from_deterministic), seeded with the distrust warning
  BC arm B was measured with.
- merge candidate pairs from merge_adjudication ride the same
  packet; verdicts are applied as user-decided cards / conflict
  state / durable splits, never auto-merges.
- scheduler entry: run_model_nightly_all_owners, gated by
  MODEL_NIGHTLY_ENABLED; no configured model = stub abstains
  (no queue spam, no silent structure invention).
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.core.logger import get_logger
from app.models.captures import Capture
from app.models.inference import InferredStructure, StructureEvidence
from app.models.ingest import Event
from app.services.merge_adjudication import (
    all_candidate_pairs,
    apply_merge_verdicts,
)
from app.services.model_layer import (
    DeepSeekModelClient,
    EvidenceItem,
    ModelClient,
    StubModelClient,
    build_evidence_packet,
    candidates_from_deterministic,
    collect_corrections,
    run_nightly,
)

logger = get_logger(__name__)

EVIDENCE_WINDOW_DAYS = 30
MAX_EVIDENCE_ITEMS = 400


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def default_model_client() -> ModelClient:
    """Real cheap model when configured; abstaining stub otherwise.

    DU: a configured Fireworks helper (Secure Vault transport,
    pinned model) takes precedence -- setting its path is an
    explicit operator decision, and it needs no raw key in env."""
    from app.services.fireworks_client import (
        FireworksHelperModelClient,
        fireworks_configured,
    )

    if fireworks_configured():
        return FireworksHelperModelClient()
    if getattr(settings, "DEEPSEEK_API_KEY", None):
        return DeepSeekModelClient()
    return StubModelClient()


async def _partition_states(
        session: AsyncSession, owner_id: uuid.UUID) -> dict[str, str]:
    """subject_id -> packet partition_state from consent status."""
    from app.services.subjects import list_subjects

    states = {}
    for subject in await list_subjects(session, owner_id):
        states[str(subject.id)] = (
            "open" if subject.consent_status == "granted"
            else subject.consent_status)  # pending|revoked|ended seal
    return states


def _event_text(event: Event, source_kind: str) -> str:
    data = event.data or {}
    if source_kind in {"gps", "location"}:
        # Raw GPS never egresses (LLM-AUDIT row 8): place label only.
        place = data.get("place_name") or data.get("location") \
            or data.get("place") or ""
        place_type = data.get("place_type") or ""
        label = f"at {place}" if place else ""
        return f"{label} ({place_type})" if label and place_type else label
    parts = []
    # EF: structured label fields are how non-email lives name their
    # structures (arm-B L3 carried payee/server/playlist/place_type;
    # BO dropped them, so banking/chat/music evidence arrived as
    # near-empty text). Same whitelist inference_signals uses.
    for key in ("title", "subject", "name", "text", "body", "summary",
                "description", "app", "place_name", "location", "venue",
                "payee", "merchant", "channel", "server", "playlist",
                "team", "group_name", "place_type"):
        value = data.get(key)
        if value and str(value).strip():
            parts.append(str(value).strip())
    return " — ".join(dict.fromkeys(parts))[:600]


async def collect_evidence_items(
        session: AsyncSession, owner_id: uuid.UUID,
        *, now: datetime | None = None,
        window_days: int = EVIDENCE_WINDOW_DAYS) -> list[EvidenceItem]:
    """Events + note captures as packet evidence, walls intact.

    Every row keeps its subject_kind/subject_id/partition_state so
    build_evidence_packet — not this adapter — makes the fail-closed
    egress decision and counts exclusions. Self scope only: proxy
    partitions wait for per-subject adjudication, exactly as
    deterministic inference treats them.
    """
    from app.services.context import capture_processable
    from app.services.inference_signals import source_kind_for
    from app.services.shared_device import attribution_weak_tag

    moment = now or _now()
    since = moment - timedelta(days=window_days)
    partitions = await _partition_states(session, owner_id)
    items: list[EvidenceItem] = []

    events = list((await session.execute(
        select(Event).where(
            Event.owner_user_id == owner_id,
            col(Event.is_superseded).is_(False),
            Event.start_time >= since,
        ).order_by(col(Event.start_time).asc(), col(Event.id).asc())
    )).scalars())
    for event in events:
        source_kind = source_kind_for(event)
        text = _event_text(event, source_kind)
        if not text:
            continue
        items.append(EvidenceItem(
            source_ref=f"event:{event.id}",
            text=text,
            source_kind=source_kind,
            subject_id=str(event.subject_id) if event.subject_id else None,
            subject_kind=event.subject_kind or "unknown",
            partition_state=partitions.get(
                str(event.subject_id), "open") if event.subject_id
            else "open",
            # EF: weekday/time are routine evidence (arm-B L3 had both).
            occurred_at=event.start_time.isoformat(timespec="minutes"),
            # GK: weak/shared-suspect event texture is pile
            # evidence, not self structure evidence.
            attribution_weak=bool(
                attribution_weak_tag(event.data or {})
                or (event.data or {}).get(
                    "shared_account_suspect")),
        ))

    captures = list((await session.execute(
        select(Capture).where(
            Capture.user_id == owner_id,
            Capture.kind == "note",
            col(Capture.text_content).is_not(None),
            Capture.captured_at >= since,
        ).order_by(col(Capture.captured_at).asc(), col(Capture.id).asc())
    )).scalars())
    for capture in captures:
        if not capture_processable(capture):
            continue
        items.append(EvidenceItem(
            source_ref=f"capture:{capture.id}",
            text=(capture.text_content or "")[:600],
            source_kind="capture",
            subject_id=str(capture.subject_id)
            if capture.subject_id else None,
            subject_kind=capture.subject_kind or "unknown",
            partition_state=partitions.get(
                str(capture.subject_id), "open") if capture.subject_id
            else "open",
            occurred_at=capture.captured_at.isoformat(timespec="minutes"),
            # GK: weak pile texture (c37 weekly update) drops
            # count-only in the packet builder; held captures
            # already drop as unknown lineage.
            attribution_weak=attribution_weak_tag(capture)
            is not None,
        ))
    items.sort(key=lambda i: (i.occurred_at or "", i.source_ref))
    return items[-MAX_EVIDENCE_ITEMS:]


async def l2_seed_candidates(
        session: AsyncSession, owner_id: uuid.UUID) -> list:
    """Deterministic structures as unverified L2 seed hints (BC arm B)."""
    rows = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_id,
        col(InferredStructure.state).in_(
            ["candidate", "proposed", "dormant", "ratified"]),
    ).order_by(col(InferredStructure.existence_confidence).desc())
    )).scalars())[:60]
    evidence_refs: dict[uuid.UUID, list[str]] = {}
    if rows:
        evidence = list((await session.execute(
            select(StructureEvidence).where(
                col(StructureEvidence.structure_id).in_(
                    [r.id for r in rows]))
        )).scalars())
        for row in evidence:
            if row.target_type in {"event", "capture"}:
                evidence_refs.setdefault(row.structure_id, []).append(
                    f"{row.target_type}:{row.target_id}")
    return candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": evidence_refs.get(r.id, [])[:8],
        "count": r.evidence_day_count,
        "source_kinds": list(r.source_kinds or []),
        "state": r.state,
        "last_seen": (r.last_evidence_at.date().isoformat()
                      if r.last_evidence_at else None),
        # FU standing-pile judge inputs (screened in packet builder).
        "label_source": r.label_source,
        "detector": r.detector,
        "descriptive": (r.pattern or {}).get("descriptive"),
        "descriptive_only": bool(
            (r.pattern or {}).get("descriptive_only")),
        "evidence_holds": list(
            (r.pattern or {}).get("evidence_holds") or []),
        "existence_confidence": r.existence_confidence,
        # GC hysteresis inputs: prior verdict + its evidence-day
        # count only; the judge reason text never re-egresses.
        "judge_verdict": ((r.pattern or {}).get("judge") or {}).get(
            "verdict"),
        "judge_evidence_days": ((r.pattern or {}).get("judge")
                                or {}).get("evidence_days"),
        # Integration-37: GH override presence only (bool), so the
        # standing pile treats an overridden drop as sticky.
        "judge_drop_overridden": bool(
            (r.pattern or {}).get("judge_drop_overridden")),
    } for r in rows])


async def run_model_nightly_for_owner(
        session: AsyncSession, owner_id: uuid.UUID,
        *, client: ModelClient | None = None,
        now: datetime | None = None) -> dict:
    """One owner's nightly adjudication: packet -> model -> cards."""
    moment = now or _now()
    model_client = client or default_model_client()
    if model_client.provider == "stub":
        # Integration-13: enabled with no key abstains without a fake
        # egress ledger row or a model_run_complete that would clear
        # a real queue / refresh last_success (same rule BU applied
        # to extraction and stakes). run_nightly's stub abstention
        # stays for direct callers/tests.
        return {"status": "no_model_configured", "cards": 0,
                "pairs": 0, "evidence_items": 0, "excluded": {}}
    from app.services.model_lanes import lane_budget_gate

    capped = await lane_budget_gate(
        session, owner_id, "nightly_adjudication",
        provider=model_client.provider)
    if capped is not None:
        return {**capped, "cards": 0, "pairs": 0,
                "evidence_items": 0, "excluded": {}}
    items = await collect_evidence_items(session, owner_id, now=moment)
    seeds = await l2_seed_candidates(session, owner_id)
    corrections = await collect_corrections(session, owner_id)
    pairs = await all_candidate_pairs(session, owner_id)
    # DL: consent checked before the packet is built; absent
    # consent blocks sensitive egress even if the model is on.
    from app.services.amendments import sensitive_consent

    consent = await sensitive_consent(session, owner_id)
    packet = build_evidence_packet(
        items, scope_subject_id=None, candidates=seeds,
        corrections=corrections,
        merge_pairs=[pair for _key, pair, _records in pairs],
        remote=model_client.remote, sensitive_consent=consent)
    result = await run_nightly(
        session, owner_id, packet, model_client, now=moment,
        sensitive_consent=consent)
    if result["status"] != "complete":
        return {**result, "pairs": len(pairs),
                "evidence_items": len(packet.items),
                "excluded": packet.excluded}
    from app.services.model_lanes import record_lane_usage

    await record_lane_usage(
        session, owner_id, "nightly_adjudication",
        provider=model_client.provider, model=model_client.model,
        input_tokens=int(result.get("input_tokens") or 0),
        output_tokens=int(result.get("output_tokens") or 0),
        cost_usd=result.get("cost_usd"),
        latency_ms=result.get("latency_ms"),
        served_model=result.get("served_model"))
    applied = await apply_merge_verdicts(
        session, owner_id, pairs, result.pop("merge_verdicts", []),
        model_snapshot=result.get("model_snapshot") or {}, now=moment)
    return {**result, **applied, "pairs": len(pairs),
            "evidence_items": len(packet.items),
            "excluded": packet.excluded}


async def run_model_nightly_all_owners(
        session: AsyncSession, *, client: ModelClient | None = None,
        now: datetime | None = None) -> dict:
    """Scheduler entry: every enabled owner with events, isolated.

    DI: enabled = ratified bundle (lane not switched off) or env
    force-on; env hard-off wins over ratification.
    """
    moment = now or _now()
    owner_ids = list((await session.execute(
        select(Event.owner_user_id)
        .where(col(Event.owner_user_id).is_not(None)).distinct()
    )).scalars())
    if client is None:
        from app.services.model_lanes import lane_enabled, ratified_owner_ids

        for oid in await ratified_owner_ids(session):
            if oid not in owner_ids:
                owner_ids.append(oid)
        owner_ids = [oid for oid in owner_ids
                     if await lane_enabled(
                         session, oid, "nightly_adjudication")]
        if not owner_ids:
            return {"enabled": False, "owners": 0, "failed": 0,
                    "results": {}}
    results: dict[str, dict] = {}
    failed = 0
    for owner_id in owner_ids:
        try:
            result = await run_model_nightly_for_owner(
                session, owner_id, client=client, now=moment)
            # Verdict objects are not JSON; keep counts only.
            results[str(owner_id)] = {
                k: v for k, v in result.items()
                if isinstance(v, (str, int, float, bool, dict, list))
                and k not in {"demoted", "rejected", "abstentions",
                              "merge_rejected"}}
            await session.commit()
        except Exception:
            logger.exception(
                "Nightly adjudication failed for owner %s", owner_id)
            await session.rollback()
            failed += 1
    return {"enabled": True, "owners": len(owner_ids),
            "failed": failed, "results": results}
