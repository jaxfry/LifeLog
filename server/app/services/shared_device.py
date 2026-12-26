"""Shared-device attribution: weak signals propose, quarantine holds (AZ).

A family tablet / shared phone produces captures whose actor is genuinely
uncertain. Rules, end to end:

* Weak signals only (usual actor at this hour, device is shared, a name
  mentioned) produce a *proposal* capped below the ratification band and
  the capture stays ``actor_kind="unknown"`` -- quarantined from brief,
  inference and shape extraction until the owner corrects it.
* A strong self-identification ("this is Sam") may propose that actor,
  still ``attribution_source="inferred"`` so it stays in the check queue;
  only an explicit owner correction sticks at confidence 1.0.
* Correction is batched: one owner decision fixes a whole pile.
* An obligation that is the owner's does not vanish while its capture is
  quarantined: it is tracked immediately as a held ``suggested``
  commitment, promoted to ``planned`` when correction confirms the owner,
  and kept tracked (never briefed as the owner's) if it turns out to be
  someone else's.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.files import Commitment

WEAK_CAP = 0.55
_OBLIGATION_RE = re.compile(
    r"\b(remind|renew|pay|book|call|pick up|submit|return|collect|"
    r"appointment|deadline|due|must|need to|don't forget)\b", re.I)
_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def propose_attribution(capture: Capture, signals: dict) -> dict:
    """Score weak/strong signals; mutate capture to the proposal state."""
    owner_label = signals.get("owner_label")
    evidence: list[str] = []
    actor_kind, actor_label, confidence = "unknown", None, 0.3

    self_id = (signals.get("self_identified_label") or "").strip()
    voice_owner = signals.get("voice_match_owner")
    voice_label = (signals.get("voice_match_label") or "").strip()
    voice_conf = float(signals.get("voice_match_confidence") or 0)
    usual = (signals.get("usual_actor_label") or "").strip()

    if self_id:
        is_owner = bool(owner_label) and self_id.casefold() == owner_label.casefold()
        actor_kind = "owner" if is_owner else "other"
        actor_label = None if is_owner else self_id
        confidence = 0.85
        evidence.append("speaker identified themselves in the capture")
    elif voice_owner is not None and float(voice_owner) >= 0.8:
        actor_kind, confidence = "owner", 0.8
        evidence.append("voice strongly matches the owner")
    elif voice_label and voice_conf >= 0.8:
        actor_kind, actor_label, confidence = "other", voice_label, 0.8
        evidence.append("voice strongly matches someone else")
    else:
        # Weak signals: propose a guess, never an attribution.
        guess = usual or voice_label or None
        confidence = WEAK_CAP if guess else 0.3
        if signals.get("device_shared"):
            evidence.append("this device is shared")
        if usual:
            evidence.append("usual actor at this time")
        if voice_label:
            evidence.append("voice weakly resembles someone")
        actor_kind, actor_label = "unknown", None
        proposal = {"actor_kind": "unknown", "actor_label": None,
                    "guessed_label": guess, "confidence": confidence,
                    "evidence": evidence, "quarantined": True,
                    "sentence": "Not sure whose this is, so it is held out "
                                "of your brief until you say."}
        capture.actor_kind = "unknown"
        capture.attribution_source = "inferred"
        capture.attribution_confidence = confidence
        capture.context_hints = {**(capture.context_hints or {}),
                                 "attribution_proposal": proposal}
        return proposal

    proposal = {"actor_kind": actor_kind, "actor_label": actor_label,
                "guessed_label": actor_label or owner_label,
                "confidence": confidence, "evidence": evidence,
                "quarantined": actor_kind != "owner",
                "sentence": "Looks like yours; say if it is not."
                            if actor_kind == "owner" else
                            "Looks like someone else's; held out of your brief."}
    capture.actor_kind = actor_kind
    capture.actor_label = actor_label
    capture.attribution_source = "inferred"
    capture.attribution_confidence = confidence
    capture.context_hints = {**(capture.context_hints or {}),
                             "attribution_proposal": proposal}
    return proposal


async def track_owner_obligation(session: AsyncSession, capture: Capture,
                                 owner_label: str | None) -> Commitment | None:
    """Track an owner obligation even while its capture is quarantined."""
    text = capture.text_content or capture.intent or ""
    if not _OBLIGATION_RE.search(text):
        return None
    addressed_to_owner = bool(owner_label) and owner_label.casefold() in text.casefold()
    if capture.actor_kind != "owner" and not addressed_to_owner \
            and capture.subject_kind != "self":
        return None
    key = f"shared-device:{capture.id}"
    existing = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.mapping_key == key))).scalars().first()
    if existing:
        return existing
    due = None
    match = _DATE_RE.search(text)
    if match:
        due = datetime(int(match[1]), int(match[2]), int(match[3]), 23, 59)
    held = capture.actor_kind != "owner"
    commitment = Commitment(
        owner_user_id=capture.user_id, title=" ".join(text.split())[:160],
        status="suggested" if held else "planned", due_at=due,
        mapping_key=key, confidence=capture.attribution_confidence,
        data={"source_capture_id": str(capture.id),
              "attribution_pending": held,
              "held_reason": "shared-device attribution unconfirmed" if held else None})
    session.add(commitment)
    await session.flush()
    return commitment


async def batch_correct(session: AsyncSession, user_id: uuid.UUID,
                        capture_ids: list[uuid.UUID], *, actor_kind: str,
                        actor_label: str | None = None,
                        subject_kind: str | None = None,
                        subject_label: str | None = None) -> dict:
    """One explicit owner decision for a pile of quarantined captures."""
    if actor_kind not in {"owner", "other", "unknown"}:
        raise ValueError("actor_kind must be owner, other or unknown")
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id,
        Capture.id.in_(capture_ids)))).scalars())  # type: ignore[attr-defined]
    found = {c.id for c in captures}
    missing = [str(i) for i in capture_ids if i not in found]
    now = datetime.now(UTC).replace(tzinfo=None)
    promoted = kept_held = 0
    for capture in captures:
        capture.actor_kind = actor_kind
        capture.actor_label = actor_label if actor_kind == "other" else None
        if subject_kind:
            capture.subject_kind = subject_kind
            capture.subject_label = subject_label
        capture.attribution_source = "explicit"
        capture.attribution_confidence = 1.0
        capture.updated_at = now
        session.add(capture)
        held_rows = list((await session.execute(select(Commitment).where(
            Commitment.owner_user_id == user_id,
            Commitment.mapping_key == f"shared-device:{capture.id}"))).scalars())
        for commitment in held_rows:
            if actor_kind == "owner" and capture.subject_kind == "self":
                commitment.status = "planned"
                commitment.data = {**(commitment.data or {}),
                                   "attribution_pending": False, "held_reason": None}
                promoted += 1
            else:
                # Still tracked, still not the owner's to be briefed on.
                commitment.data = {**(commitment.data or {}),
                                   "attribution_pending": False,
                                   "subject_label": actor_label or subject_label}
                kept_held += 1
            commitment.updated_at = now
            session.add(commitment)
    await session.commit()
    return {"corrected": len(captures), "missing": missing,
            "actor_kind": actor_kind, "obligations_promoted": promoted,
            "obligations_kept_tracked": kept_held}
