"""Onboarding surfaces: draft life map + QR pairing (megaloop K).

The life map is a *view* over inference that already exists
(``InferredStructure``), user-authored context the user already gave
(``UserContext``), and legacy manual Life Areas. It defines nothing and
defines no taxonomy: sentences are system-written, confidence is words,
proposals are capped at the day-1 budget of 3 and charged to the one
AskLedger before they show, and sensitive-category
structures are withheld from the payload entirely (onboarding spec
section 6: never proposed/briefed/pushed/granted by default).

Pairing replaces typed server URL + username + password + separately
issued device key (STUPIDITY S0-1) with a single-use code, a short
authentication string both sides compare, and a device key minted at
redemption and shown once to the new device.
"""

import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlparse

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, func, select

from app.core.security import hash_api_key
from app.models.assistant_context import UserContext
from app.models.auth import Device
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.inference import InferredStructure
from app.models.pairing import PairingSession
from app.models.sources import SourceConnection
from app.services.inference import serialize_structure

# Onboarding spec 3.3: at most 3 ratification asks on day 1, one ledger.
DAY1_PROPOSAL_BUDGET = 3
# Below 0.40 invisible (forming floor). DK: no 0.70 proposal bar --
# proposed state + value rank + day-1 budget decide eligibility;
# 0.70 remains only a confidence-words band.
VISIBLE_THRESHOLD = 0.40
_LOOKS_LIKE_BAND = 0.70
PAIRING_TTL = timedelta(minutes=5)
MAX_PAIRING_ATTEMPTS = 5

_SCOPE_COPY = {
    "phone": "This phone sees everything you can see.",
    "browser": "This browser sees everything; sign out revokes it.",
    "alarm_clock": (
        "This clock sees: today's brief, deadlines, wake time. "
        "Not: private notes, email, location history."
    ),
    "agent": "This agent can ask about today and your brief. It can't see the rest.",
    "helper": "This helper sees only what you approve here, and you can cut them off any time.",
}
DEFAULT_SCOPE_COPY = "This device sees everything you can see. You can revoke it any time."


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def confidence_words(p: float) -> str:
    """Confidence in words, never a percentage (STUPIDITY #26)."""
    if p >= 0.85:
        return "pretty sure"
    if p >= _LOOKS_LIKE_BAND:
        return "looks like"
    return "guess"


def sensitive_category(structure: InferredStructure) -> str | None:
    """H category (pattern tag or deterministic screen), if any."""
    from app.services.amendments import sensitive_category_for

    pattern = structure.pattern or {}
    return pattern.get("sensitive_category") or sensitive_category_for(
        structure.kind, structure.label,
        list(pattern.get("top_tokens") or []),
    )


def is_sensitive(structure: InferredStructure,
                 consent: dict | None = None) -> bool:
    """Withhold unless the category is explicitly consented.

    Single source (REAUDIT-c3 N7): the amendments lexicon is the only
    sensitive screen. Onboarding's former substring copy diverged from
    it (and matched "debt"/"union" inside other words); its extra
    categories (ethnicity, infidelity, ...) now live in amendments.
    """
    category = sensitive_category(structure)
    if category:
        return not (consent or {}).get(str(category))
    return False


def structure_sentence(structure: InferredStructure) -> str:
    """One system-written sentence; the user never authored this."""
    kind = (structure.kind or "part of your life").replace("_", " ")
    label = (structure.label or "").strip()
    if label and label.casefold() != kind.casefold():
        return f"{label} — a {kind} in your life."
    return f"A recurring {kind} in your life."


def _claim_payload(structure: InferredStructure) -> dict:
    serialized = serialize_structure(structure)
    return {
        "structure_id": str(structure.id),
        "sentence": structure_sentence(structure),
        "kind": structure.kind,
        "label": structure.label,
        "state": structure.state,
        "confidence_words": confidence_words(structure.existence_confidence),
        "evidence_summary": serialized["evidence_summary"],
        "descriptive": serialized["descriptive"],
        "evidence_day_count": structure.evidence_day_count,
        "source_kinds": structure.source_kinds,
        "ratified": structure.state == "ratified",
    }


async def build_life_map(session: AsyncSession, owner_user_id: uuid.UUID) -> dict:
    """The one draft life map (megaloop O consolidation).

    Canonical payload for ``GET /lifemap``: K claims/clusters/proposals
    plus the former J groups/evidence/stream-coverage, over one
    sensitive-gated visible set. Proposal asks shown here charge the
    one AskLedger (structure class, map surface) before visibility;
    over budget a proposal stays a hedged claim with no ask attached.
    """
    structures = list((
        await session.execute(
            select(InferredStructure)
            .where(
                InferredStructure.owner_user_id == owner_user_id,
                col(InferredStructure.state).in_(
                    ("candidate", "proposed", "ratified", "dormant", "ended")
                ),
            )
            .order_by(col(InferredStructure.existence_confidence).desc())
        )
    ).scalars().all())
    structures = [
        s for s in structures
        if s.state in {"ratified", "dormant", "ended"}
        or s.existence_confidence >= VISIBLE_THRESHOLD
    ]
    from app.services.amendments import sensitive_consent

    consent = await sensitive_consent(session, owner_user_id)
    visible = [s for s in structures if not is_sensitive(s, consent)]
    withheld = len(structures) - len(visible)

    claim_structures = [s for s in visible if s.state != "ended"]
    claims = [_claim_payload(s) for s in claim_structures]
    # Only state=proposed is an ask (DK quality-gated + ranked; no
    # 0.70/0.80 bar): a candidate stays a hedged guess in claims,
    # never a ratification ask. Quiet-list/snoozed stay unasked.
    # Each ask shown charges the AskLedger first (H wins over the K
    # day-1 cap of 3: cold structure budget is <=1/day, <=2/7d). An
    # already-outstanding Inbox ask for the same structure is the same
    # ask and is not charged twice.
    from app.services.amendments import charge_subject_ask

    # CI: a deferred ("Not now") structure is snoozed, not re-asked on
    # the next load — decide_structure writes snooze_until, and until
    # now this filter ignored it, so silence/deferral nagged daily.
    _now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat()
    eligible_proposals = [
        s for s in visible
        if s.state == "proposed"
        and not (s.pattern or {}).get("quiet_list_only")
        and str((s.pattern or {}).get("snooze_until") or "") <= _now_iso
    ][:DAY1_PROPOSAL_BUDGET]
    proposals = []
    proposal_denials: list[str] = []
    for structure in eligible_proposals:
        _entry, reason = await charge_subject_ask(
            session, owner_user_id, ask_class="structure",
            subject_type="inferred_structure", subject_id=structure.id,
            surface="map",
            value_score=float(structure.existence_confidence or 0.0),
        )
        if reason is not None:
            proposal_denials.append(reason)
            continue
        payload = _claim_payload(structure)
        payload["choices"] = [
            "ratify", "wrong_kind", "rename", "not_real", "defer",
            "dont_infer_kind",
        ]
        proposals.append(payload)
    if proposals:
        await session.commit()

    # Inferred clusters replace authored Life Areas as the scoping unit.
    clusters: dict[str, dict] = {}
    for structure in claim_structures:
        cluster = clusters.setdefault(structure.kind, {
            "kind": structure.kind,
            "label": structure.kind.replace("_", " "),
            "members": [],
        })
        cluster["members"].append({
            "structure_id": str(structure.id),
            "label": structure.label,
            "state": structure.state,
            "confidence_words": confidence_words(structure.existence_confidence),
        })

    manual_areas = list((
        await session.execute(
            select(LifeArea).where(
                LifeArea.user_id == owner_user_id,
                col(LifeArea.is_active).is_(True),
            )
        )
    ).scalars().all())

    told = list((
        await session.execute(
            select(UserContext).where(
                UserContext.owner_user_id == owner_user_id,
                col(UserContext.is_current).is_(True),
                col(UserContext.withdrawn_at).is_(None),
            ).order_by(col(UserContext.observed_at).desc())
        )
    ).scalars().all())

    capture_count = int((
        await session.execute(
            select(func.count()).select_from(Capture)
            .where(Capture.user_id == owner_user_id)
        )
    ).scalar_one())
    sources = list((
        await session.execute(
            select(SourceConnection).where(
                SourceConnection.user_id == owner_user_id,
                col(SourceConnection.is_active).is_(True),
            )
        )
    ).scalars().all())
    can_see = [f"{capture_count} capture{'s' if capture_count != 1 else ''}"]
    can_see += [source.name for source in sources]
    cant_see = [] if sources else ["any connected calendar or email yet"]
    coverage_sentence = f"I can see: {', '.join(can_see)}."
    if cant_see:
        coverage_sentence += (
            f" I can't see: {', '.join(cant_see)} — so people and "
            "deadlines from those aren't here yet."
        )

    from app.services.inference_wiring import life_map_groups
    from app.services.model_layer import interpretation_status

    grouped = await life_map_groups(session, owner_user_id, visible)
    # BO: model-down queue/stale banner rides the map surface so a
    # paused nightly adjudication is visible, never silent staleness.
    interpretation = await interpretation_status(session, owner_user_id)
    return {
        "interpretation": interpretation,
        "title": grouped["title"],
        "draft": True,
        "thin": not claims,
        "groups": grouped["groups"],
        "counts": grouped["counts"],
        "claims": claims,
        "proposals": proposals,
        "proposal_budget": {
            "max_asks": DAY1_PROPOSAL_BUDGET,
            "shown": len(proposals),
            "withheld_by_ask_budget": len(proposal_denials),
            "denial_reasons": sorted(set(proposal_denials)),
            "note": "That's all I'll ask today. Ignoring is fine.",
        },
        "clusters": sorted(clusters.values(), key=lambda c: c["label"]),
        # Legacy authored areas: shown, demoted, never silently deleted.
        "manual_areas": [
            {"id": str(a.id), "name": a.name, "description": a.description}
            for a in manual_areas
        ],
        "you_told_me": [
            {
                "id": str(item.id), "kind": item.kind, "key": item.key,
                "content": item.content, "visibility": item.visibility,
            }
            for item in told
        ],
        "coverage": {
            "capture_count": capture_count,
            "sources": [s.name for s in sources],
            "sentence": coverage_sentence,
            # Former J stream coverage, same payload now.
            "line": grouped["coverage"]["line"],
            "seen": grouped["coverage"]["seen"],
            "missing": grouped["coverage"]["missing"],
            "event_count": grouped["coverage"]["event_count"],
            "distinct_days": grouped["coverage"]["distinct_days"],
            "earliest_event_at": grouped["coverage"]["earliest_event_at"],
            "latest_event_at": grouped["coverage"]["latest_event_at"],
        },
        "withheld_sensitive_count": withheld,
    }


# --------------------------------------------------------------------------
# QR pairing
# --------------------------------------------------------------------------

def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def scope_copy_for(device_kind: str) -> str:
    return _SCOPE_COPY.get(device_kind, DEFAULT_SCOPE_COPY)


def validate_origin(origin: str) -> str:
    """Origin is pinned from the QR; only https (or local dev) is allowed."""
    parsed = urlparse(origin)
    host = parsed.hostname or ""
    if parsed.scheme == "https" and host:
        return f"https://{parsed.netloc}"
    if parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
        return f"http://{parsed.netloc}"
    raise ValueError("Pairing origin must be an https origin (http only for localhost)")


async def create_pairing_session(
    session: AsyncSession, *, owner_user_id: uuid.UUID,
    origin: str, device_kind: str = "phone",
) -> dict:
    origin = validate_origin(origin)
    code = secrets.token_urlsafe(16)  # 128-bit, single use
    short_code = f"{secrets.randbelow(1_000_000):06d}"
    row = PairingSession(
        owner_user_id=owner_user_id,
        code_hash=_hash(code),
        short_code_hash=_hash(short_code),
        origin=origin,
        device_kind=device_kind,
        scope_copy=scope_copy_for(device_kind),
        expires_at=_utcnow() + PAIRING_TTL,
    )
    session.add(row)
    await session.flush()
    exp = int(row.expires_at.replace(tzinfo=UTC).timestamp())
    # The session id must ride in the payload: claim/redeem address the
    # session by id, so a phone scanning only origin+code could never
    # consume the invite (lane P pairing consumption).
    qr_payload = (
        f"lifelog://pair?v=1&origin={quote(origin, safe='')}"
        f"&session={row.id}&code={quote(code, safe='')}&exp={exp}"
    )
    return {
        "session_id": str(row.id),
        "qr_payload": qr_payload,
        "short_code": short_code,
        "expires_at": row.expires_at.isoformat() + "Z",
        "scope_copy": row.scope_copy,
    }


async def _load_live_session(
    session: AsyncSession, session_id: uuid.UUID,
) -> PairingSession:
    row = await session.get(PairingSession, session_id)
    if row is None:
        raise LookupError("Pairing session not found")
    await session.refresh(row)  # tolerate caller rollbacks expiring attrs
    if row.status in ("redeemed", "revoked"):
        raise ValueError("This pairing code was already used")
    if _utcnow() > row.expires_at:
        row.status = "expired"
        session.add(row)
        await session.flush()
        raise ValueError("This pairing code expired. Make a new one.")
    return row


def _sas(code: str, device_public_key: str | None, device_name: str) -> str:
    digest = hashlib.sha256(
        f"{code}|{device_public_key or ''}|{device_name}".encode()
    ).hexdigest()
    return f"{int(digest[:8], 16) % 10000:04d}"


async def claim_pairing_session(
    session: AsyncSession, *, session_id: uuid.UUID, code: str,
    device_name: str, device_public_key: str | None = None,
) -> dict:
    """New device presents the code; approval still belongs to the owner."""
    row = await _load_live_session(session, session_id)
    if row.status != "pending":
        raise ValueError("This pairing code was already claimed")
    if row.attempts >= MAX_PAIRING_ATTEMPTS:
        row.status = "revoked"
        session.add(row)
        await session.flush()
        raise ValueError("Too many pairing attempts. Make a new code.")
    presented = _hash(code.strip())
    if not (
        secrets.compare_digest(presented, row.code_hash)
        or secrets.compare_digest(presented, row.short_code_hash)
    ):
        row.attempts += 1
        session.add(row)
        await session.flush()
        raise ValueError("That pairing code doesn't match")
    claim_token = secrets.token_urlsafe(32)
    row.claim_token_hash = _hash(claim_token)
    row.device_name = device_name.strip()[:120] or "New device"
    row.device_public_key = device_public_key
    row.sas = _sas(code.strip(), device_public_key, row.device_name)
    row.status = "claimed"
    row.claimed_at = _utcnow()
    row.updated_at = _utcnow()
    session.add(row)
    await session.flush()
    return {
        "session_id": str(row.id),
        "claim_token": claim_token,
        "sas": row.sas,
        "scope_copy": row.scope_copy,
        "status": row.status,
    }


async def approve_pairing_session(
    session: AsyncSession, *, owner_user_id: uuid.UUID,
    session_id: uuid.UUID, sas: str,
) -> dict:
    """Existing surface confirms the SAS matches; this is the consent tap."""
    row = await _load_live_session(session, session_id)
    if row.owner_user_id != owner_user_id:
        raise LookupError("Pairing session not found")
    if row.status != "claimed":
        raise ValueError("No device is waiting for approval")
    if not row.sas or not secrets.compare_digest(sas.strip(), row.sas):
        raise ValueError("Those codes don't match, so nothing was paired")
    row.status = "approved"
    row.approved_at = _utcnow()
    row.updated_at = _utcnow()
    session.add(row)
    await session.flush()
    return {"session_id": str(row.id), "status": row.status,
            "device_name": row.device_name, "scope_copy": row.scope_copy}


async def redeem_pairing_session(
    session: AsyncSession, *, session_id: uuid.UUID, claim_token: str,
) -> dict:
    """Approved new device redeems once and receives its device key."""
    row = await _load_live_session(session, session_id)
    if row.status != "approved":
        raise ValueError("Pairing hasn't been approved yet")
    if not row.claim_token_hash or not secrets.compare_digest(
        _hash(claim_token), row.claim_token_hash
    ):
        raise ValueError("That claim doesn't match this pairing")
    api_key = secrets.token_urlsafe(32)
    device_id = f"pair-{uuid.uuid4().hex[:16]}"
    device = Device(
        id=device_id,
        user_id=row.owner_user_id,
        name=row.device_name,
        device_type=row.device_kind,
        api_key_hash=hash_api_key(api_key),
    )
    session.add(device)
    row.device_id = device_id
    row.status = "redeemed"
    row.redeemed_at = _utcnow()
    row.updated_at = _utcnow()
    # Single use: burn the claim so the key can never be re-issued.
    row.claim_token_hash = None
    session.add(row)
    await session.flush()
    return {
        "device_id": device_id,
        "api_key": api_key,
        "origin": row.origin,
        "scope_copy": row.scope_copy,
    }


async def pairing_status(
    session: AsyncSession, *, owner_user_id: uuid.UUID, session_id: uuid.UUID,
) -> dict:
    row = await session.get(PairingSession, session_id)
    if row is None or row.owner_user_id != owner_user_id:
        raise LookupError("Pairing session not found")
    status_value = row.status
    if status_value in ("pending", "claimed", "approved") and _utcnow() > row.expires_at:
        status_value = "expired"
    return {
        "session_id": str(row.id),
        "status": status_value,
        "device_name": row.device_name,
        "device_kind": row.device_kind,
        "sas": row.sas,
        "scope_copy": row.scope_copy,
        "expires_at": row.expires_at.isoformat() + "Z",
    }


_DEVICE_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def normalize_device_kind(value: str | None) -> str:
    kind = (value or "phone").strip().casefold()
    return kind if _DEVICE_KIND_RE.match(kind) else "phone"
