"""Shared-device attribution: weak signals propose, quarantine holds (AZ/BX).

BX closes the default-self hole (sim c6 headline 2, BS row 23): account
alone is not attribution. Owner/self is trusted only with a recorded
attribution source *and* confidence; textual cues naming another person
("Hi Robin Ashford", "for Robin, not for you", "Robin here") and
shared-source detection (multiple named actors in one mailbox/calendar)
route a capture to ``unknown`` quarantine as a *proposal* -- never an
asserted other-person attribution. Quarantined material is excluded
from brief and push; its obligation is still held-tracked so an
owner obligation caught in quarantine cannot vanish silently.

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
        if capture.subject_id is None:
            capture.subject_kind = "unknown"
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


# --- integration-14: quarantine retracts what already surfaced -------
# BX quarantined the capture and held a *new* obligation, but rows
# minted before quarantine (a planned commitment, its scheduled push,
# a digest-charged review card) kept naming the obligation in brief/
# push/digest. Sweep/correction now hold those rows too, and an owner
# correction restores them. An explicit owner confirmation of the
# commitment itself outranks an inferred sweep; an explicit batch
# correction outranks both.

def _commitment_explicit(data: dict | None) -> bool:
    data = data or {}
    return bool(data.get("user_confirmed") or data.get("confirmed_via")
                or data.get("explicit_reminder_requested"))


async def _cancel_pending_notifications(
        session: AsyncSession, commitment: Commitment) -> int:
    from app.models.files import Notification

    cancelled = 0
    rows = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.status == "pending"))).scalars())
    for row in rows:
        row.status = "cancelled"
        session.add(row)
        cancelled += 1
    return cancelled


async def hold_commitment(session: AsyncSession, commitment: Commitment,
                          *, force: bool = False) -> bool:
    """Hold a commitment out of brief/push/digest; cancel its pushes."""
    if commitment.status in {"completed", "cancelled"}:
        return False
    if not force and _commitment_explicit(commitment.data):
        return False
    commitment.data = {
        **(commitment.data or {}),
        "attribution_pending": True, "quarantined": True,
        "held_reason": "shared-device attribution unconfirmed",
    }
    if commitment.status in {"planned", "in_progress"}:
        commitment.status = "suggested"
    commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(commitment)
    await _cancel_pending_notifications(session, commitment)
    return True


def _commitment_links_capture(commitment: Commitment,
                              capture: Capture) -> bool:
    if commitment.mapping_key == f"shared-device:{capture.id}":
        return True
    data = commitment.data or {}
    if str(data.get("source_capture_id") or "") == str(capture.id):
        return True
    return str(capture.id) in {
        str(raw) for raw in (data.get("capture_ids") or [])}


async def commitment_link_quarantined(
        session: AsyncSession, owner_user_id, data: dict | None,
        mapping_key: str | None = None) -> bool:
    """Flags OR a quarantined linked capture (integration-14).

    A commitment minted after its capture was quarantined may carry
    no held flags; brief/push must still not name it.
    """
    if commitment_quarantined(data):
        return True
    data = data or {}
    raw_ids = {str(raw) for raw in (data.get("capture_ids") or [])}
    if data.get("source_capture_id"):
        raw_ids.add(str(data["source_capture_id"]))
    if mapping_key and mapping_key.startswith("shared-device:"):
        raw_ids.add(mapping_key.split(":", 1)[1])
    for raw in raw_ids:
        try:
            capture_id = uuid.UUID(raw)
        except (ValueError, TypeError):
            continue
        # populate_existing: the caller's session may hold a stale
        # pre-correction copy of the capture in its identity map.
        capture = (await session.execute(select(Capture).where(
            Capture.id == capture_id).execution_options(
            populate_existing=True))).scalars().first()
        if capture is not None and capture.user_id == owner_user_id \
                and capture.subject_id is None and (
                    capture.actor_kind != "owner"
                    or (capture.subject_kind or "self") == "unknown"):
            return True
    return False


async def linked_commitments(session: AsyncSession, capture: Capture,
                             ) -> list[Commitment]:
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.status.in_(  # type: ignore[attr-defined]
            ["suggested", "planned", "in_progress"])))).scalars())
    return [row for row in rows if _commitment_links_capture(row, capture)]


async def hold_review_items(session: AsyncSession, capture: Capture) -> int:
    """Pending cards from a quarantined capture leave the digest."""
    from app.models.context import ReviewItem

    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.capture_id == capture.id,
        ReviewItem.status == "pending"))).scalars())
    now = datetime.now(UTC).replace(tzinfo=None)
    for row in rows:
        row.payload = {
            **(row.payload or {}),
            "attribution_quarantined": True,
            "ask_deferred": {"reason": "attribution_quarantined",
                             "at": now.isoformat()},
        }
        session.add(row)
    return len(rows)


async def sync_capture_surfaces(session: AsyncSession, capture: Capture,
                                *, force_hold: bool = False) -> dict:
    """Hold/restore linked commitments + cards to match the capture.

    Quarantined capture: linked commitments held (pushes cancelled),
    pending cards out of the digest. Clean owner/self capture: held
    flags cleared and suggested rows restored to planned.
    """
    commitments_held = cards_held = restored = 0
    quarantined = capture.subject_id is None and (
        capture.actor_kind != "owner"
        or (capture.subject_kind or "self") == "unknown")
    await session.flush()
    for commitment in await linked_commitments(session, capture):
        if quarantined:
            if await hold_commitment(
                    session, commitment, force=force_hold):
                commitments_held += 1
        elif commitment_quarantined(commitment.data):
            if commitment.status == "suggested":
                commitment.status = "planned"
            commitment.data = {**(commitment.data or {}),
                               "attribution_pending": False,
                               "quarantined": False, "held_reason": None}
            commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)
            session.add(commitment)
            restored += 1
    if quarantined:
        cards_held = await hold_review_items(session, capture)
    else:
        from app.models.context import ReviewItem

        cards = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == capture.user_id,
            ReviewItem.capture_id == capture.id,
            ReviewItem.status == "pending"))).scalars())
        for card in cards:
            payload = dict(card.payload or {})
            payload.pop("attribution_quarantined", None)
            deferred = payload.get("ask_deferred") or {}
            if deferred.get("reason") == "attribution_quarantined":
                payload.pop("ask_deferred", None)
            card.payload = payload
            session.add(card)
    return {"commitments_held": commitments_held,
            "review_items_held": cards_held, "restored": restored}


async def track_owner_obligation(session: AsyncSession, capture: Capture,
                                 owner_label: str | None) -> Commitment | None:
    """Track an owner obligation even while its capture is quarantined."""
    text = capture.text_content or capture.intent or ""
    if not _OBLIGATION_RE.search(text):
        return None
    # BX: a quarantined obligation is always held-tracked, whoever it
    # turns out to belong to -- brief/push exclude it, but it cannot
    # vanish while attribution is undecided (owner-addressed or not:
    # the owner's greeting name need not match their username).
    key = f"shared-device:{capture.id}"
    existing = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.mapping_key == key))).scalars().first()
    if existing:
        # Integration-14: a row minted while the capture still read
        # as the owner's must be held when quarantine lands, not
        # returned still planned/briefed/pushed.
        if capture_quarantined(capture):
            await hold_commitment(session, existing)
            await session.flush()
        return existing
    due = None
    match = _DATE_RE.search(text)
    if match:
        due = datetime(int(match[1]), int(match[2]), int(match[3]), 23, 59)
    held = capture_quarantined(capture)
    title = (capture.intent or "").strip()
    if not title or title.casefold() in {"clip", "mail", "calendar"}:
        title = " ".join(text.split())[:160]
    commitment = Commitment(
        owner_user_id=capture.user_id, title=title[:160],
        status="suggested" if held else "planned", due_at=due,
        mapping_key=key, confidence=capture.attribution_confidence,
        data={"source_capture_id": str(capture.id),
              "attribution_pending": held, "quarantined": held,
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
    seen_commitments: set[uuid.UUID] = set()
    for capture in captures:
        capture.actor_kind = actor_kind
        capture.actor_label = actor_label if actor_kind == "other" else None
        if subject_kind:
            capture.subject_kind = subject_kind
            capture.subject_label = subject_label
        elif actor_kind == "owner" and capture.subject_kind == "unknown":
            capture.subject_kind = "self"
            capture.subject_label = None
        elif actor_kind == "other" and capture.subject_kind == "unknown":
            capture.subject_kind = "other"
            capture.subject_label = actor_label
        hints = dict(capture.context_hints or {})
        hints.pop("attribution_proposal", None)
        capture.context_hints = hints
        capture.attribution_source = "explicit"
        capture.attribution_confidence = 1.0
        capture.updated_at = now
        session.add(capture)
        # Integration-14: every commitment linked to the capture
        # (shared-device held row, source_capture_id, capture_ids)
        # follows the correction, not just the held row -- otherwise
        # a sweep-held commitment stays quarantined after the owner
        # says it is theirs, or stays briefed after they say it is
        # someone else's. Pending review cards follow too.
        await session.flush()
        for commitment in await linked_commitments(session, capture):
            if commitment.id in seen_commitments:
                continue
            seen_commitments.add(commitment.id)
            if actor_kind == "owner" and capture.subject_kind == "self":
                # A commitment also linked to a still-quarantined
                # capture outside this batch stays held.
                data = commitment.data or {}
                other_ids = {
                    str(raw) for raw in (data.get("capture_ids") or [])}
                if data.get("source_capture_id"):
                    other_ids.add(str(data["source_capture_id"]))
                other_ids -= {str(i) for i in found}
                still_held = False
                for raw in other_ids:
                    try:
                        other = await session.get(Capture, uuid.UUID(raw))
                    except (ValueError, TypeError):
                        continue
                    if other is not None and other.user_id == user_id \
                            and capture_quarantined(other):
                        still_held = True
                if still_held:
                    kept_held += 1
                    continue
                was_held = commitment_quarantined(data)
                if commitment.status == "suggested":
                    commitment.status = "planned"
                commitment.data = {**data,
                                   "attribution_pending": False,
                                   "quarantined": False, "held_reason": None}
                if was_held:
                    promoted += 1
            else:
                # Still tracked, still not the owner's to be briefed on.
                # Tracked, quarantined forever from owner brief/push.
                # The explicit correction outranks any earlier
                # confirmation, and scheduled pushes are cancelled.
                await hold_commitment(session, commitment, force=True)
                commitment.data = {**(commitment.data or {}),
                                   "attribution_pending": actor_kind == "unknown",
                                   "quarantined": True,
                                   "subject": {"kind": "other",
                                               "label": actor_label or subject_label},
                                   "subject_label": actor_label or subject_label}
                kept_held += 1
            commitment.updated_at = now
            session.add(commitment)
        from app.models.context import ReviewItem

        cards = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == user_id,
            ReviewItem.capture_id == capture.id,
            ReviewItem.status == "pending"))).scalars())
        for card in cards:
            payload = dict(card.payload or {})
            if actor_kind == "owner" and capture.subject_kind == "self":
                payload.pop("attribution_quarantined", None)
                deferred = payload.get("ask_deferred") or {}
                if deferred.get("reason") == "attribution_quarantined":
                    payload.pop("ask_deferred", None)
            else:
                payload["attribution_quarantined"] = True
                payload["ask_deferred"] = {
                    "reason": "attribution_quarantined",
                    "at": now.isoformat()}
            card.payload = payload
            session.add(card)
    await session.commit()
    return {"corrected": len(captures), "missing": missing,
            "actor_kind": actor_kind, "obligations_promoted": promoted,
            "obligations_kept_tracked": kept_held}


# --- BX: default-self hole -------------------------------------------------
# Sources that may carry owner/self trust. "default"/missing is not a
# source: it is the absence of attribution (BS row 23).
TRUSTED_SOURCES = frozenset({
    "explicit", "owner_authored", "device", "mcp_client", "source", "clip",
})
_NAME = r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}"
_STOP_NAMES = frozenset({
    "thanks", "thank", "reminder", "subject", "from", "calendar", "mail",
    "hello", "dear", "hi", "hey", "team", "all", "everyone", "there",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
})
# (pattern, evidence, external_only) -- greeting/for/title cues only mean
# "addressed to someone else" on an external channel (mail/calendar/clip);
# in the owner's own note "for Maya" is the owner talking about Maya.
# Self-identification means the actor is that person on any channel,
# including a shared device logged in as the owner.
_CUE_PATTERNS = (
    (re.compile(rf"\b({_NAME})\s+here\b"), "speaker named themselves", False),
    (re.compile(rf"\b[Tt]his is\s+({_NAME})\b"), "speaker named themselves", False),
    (re.compile(rf"\bI(?:'m| am)\s+({_NAME})\b"), "speaker named themselves", False),
    (re.compile(rf"(?m)^\s*(?:Hi|Hello|Dear|Hey)\s+({_NAME})\s*[,!]"),
     "addressed to a named person", True),
    (re.compile(rf"\bfor\s+({_NAME})\b"), "stated to be for a named person", True),
    (re.compile(rf"(?m)^\s*({_NAME})\s*:"), "titled with a named person", True),
    (re.compile(rf"\b({_NAME})'s\s+(?:appointment|licence|license|insurance|"
                r"timesheet|shift|shifts|retreat|deadline|renewal|premium)\b"),
     "possessive obligation of a named person", True),
    (re.compile(rf"(?m)^\s*(?:Renew|Pay|Submit|Book|Call|Collect|Return)\s+"
                rf"({_NAME})\b"), "obligation titled for a named person", True),
)
_FROM_RE = re.compile(rf"(?m)^From:\s*({_NAME})\s*<[^>]+>")
_SIGNOFF_RE = re.compile(rf"(?m)[\u2014\u2013-]\s*({_NAME})\s*$")
_FIRST_PERSON_RE = re.compile(r"\b(my|I|me)\b")


def _clean_name(raw: str) -> str | None:
    words = [w for w in raw.split() if w.casefold() not in _STOP_NAMES]
    # A cue name must start with a non-stopword; trailing stopwords trim.
    if not words or raw.split()[0].casefold() in _STOP_NAMES:
        return None
    return " ".join(words[:3])


def _is_owner_name(name: str, owner_labels) -> bool:
    tokens = {t.casefold() for label in owner_labels or [] if label
              for t in re.split(r"[^A-Za-z]+", str(label)) if t}
    return bool(tokens) and any(
        part.casefold() in tokens for part in name.split())


def textual_cues(text: str | None, *, owner_labels=(),
                 external: bool = True) -> dict:
    """Named-person cues in text: {other: [(name, evidence)], owner: bool}.

    Deterministic and propose-only: a cue never asserts the other
    person, it only defeats default-self. Sender headers alone are not
    a cue (reminders@ sends the owner's mail too); a named sender with
    first-person body / matching sign-off is the actor speaking.
    """
    body = text or ""
    other: list[tuple[str, str]] = []
    owner_named = False
    seen: set[str] = set()
    for pattern, evidence, external_only in _CUE_PATTERNS:
        if external_only and not external:
            continue
        for match in pattern.finditer(body):
            name = _clean_name(match.group(1))
            if not name:
                continue
            if _is_owner_name(name, owner_labels):
                owner_named = True
            elif name.casefold() not in seen:
                seen.add(name.casefold())
                other.append((name, evidence))
    sender = _FROM_RE.search(body)
    if sender and _FIRST_PERSON_RE.search(body):
        name = _clean_name(sender.group(1))
        signoff = _SIGNOFF_RE.search(body)
        signed = _clean_name(signoff.group(1)) if signoff else None
        if name and (signed is None or signed.casefold() == name.casefold()):
            if _is_owner_name(name, owner_labels):
                owner_named = True
            elif name.casefold() not in seen:
                other.append((name, "named sender speaking in first person"))
    if owner_labels and any(
            str(label).casefold() in body.casefold()
            for label in owner_labels if label):
        owner_named = True
    return {"other": other, "owner_named": owner_named,
            "not_for_you": "not for you" in body.casefold()}


def needs_attribution_check(capture) -> bool:
    """Owner/self without source+confidence is never silently trusted."""
    if getattr(capture, "actor_kind", None) != "owner":
        return True
    if getattr(capture, "subject_kind", None) == "unknown":
        return True
    source = getattr(capture, "attribution_source", None)
    if not source or source == "default" or source == "inferred":
        return True
    confidence = getattr(capture, "attribution_confidence", None)
    return confidence is None or confidence < 0.6


def capture_quarantined(capture) -> bool:
    """Held out of brief/push/inference until attribution is corrected."""
    if getattr(capture, "actor_kind", "owner") != "owner":
        return True
    return getattr(capture, "subject_kind", "self") != "self" \
        and getattr(capture, "subject_id", None) is None


def commitment_quarantined(data: dict | None) -> bool:
    """Held/other-person commitment: tracked, never briefed or pushed."""
    data = data or {}
    # Subject-other alone is not quarantine: an owner's commitment
    # about their baby briefs with its subject. Only unresolved or
    # corrected-to-other attribution (pending/quarantined flags) holds.
    return bool(data.get("attribution_pending") or data.get("quarantined"))


def quarantine_proposal(capture: Capture, *, guessed_label: str | None,
                        evidence: list[str], reason: str) -> dict:
    """Route to unknown/quarantine as a proposal (never asserted other)."""
    proposal = {
        "actor_kind": "unknown", "actor_label": None,
        "guessed_label": guessed_label, "confidence": WEAK_CAP,
        "evidence": evidence, "quarantined": True, "reason": reason,
        "sentence": "This names someone else, so it is held out of "
                    "your brief until you say whose it is."
                    if guessed_label else
                    "This source looks shared, so it is held out of "
                    "your brief until you say whose it is.",
    }
    capture.actor_kind = "unknown"
    capture.actor_label = None
    if capture.subject_id is None:
        capture.subject_kind = "unknown"
        capture.subject_label = None
    capture.attribution_source = "inferred"
    capture.attribution_confidence = WEAK_CAP
    capture.context_hints = {**(capture.context_hints or {}),
                             "attribution_proposal": proposal}
    return proposal


def source_key(capture) -> str | None:
    """Mailbox/calendar grouping key for shared-source detection."""
    if getattr(capture, "source_connection_id", None):
        return f"connection:{capture.source_connection_id}"
    hints = getattr(capture, "context_hints", None) or {}
    app = hints.get("source_app") or hints.get("source")
    return f"app:{str(app).casefold()}" if app else None


def named_actors(capture, *, owner_labels=()) -> set[str]:
    """Distinct named actors a capture's text states (owner included)."""
    text = "\n".join(filter(None, [getattr(capture, "intent", None),
                                   getattr(capture, "text_content", None)]))
    cues = textual_cues(text, owner_labels=owner_labels, external=True)
    names = {name.casefold() for name, _ in cues["other"]}
    if cues["owner_named"]:
        names.add("__owner__")
    label = getattr(capture, "actor_label", None)
    if label:
        names.add(str(label).casefold())
    return names


def detect_shared_sources(captures, *, owner_labels=()) -> dict[str, dict]:
    """Groups (mailbox/calendar) naming >=2 distinct actors = shared."""
    groups: dict[str, dict] = {}
    for capture in captures:
        key = source_key(capture)
        if key is None:
            continue
        group = groups.setdefault(key, {"actors": set(), "captures": []})
        group["actors"] |= named_actors(capture, owner_labels=owner_labels)
        group["captures"].append(capture)
    return {key: {"actors": sorted(g["actors"]),
                  "capture_ids": [str(c.id) for c in g["captures"]]}
            for key, g in groups.items() if len(g["actors"]) >= 2}


async def sweep_shared_sources(session: AsyncSession, user_id: uuid.UUID,
                               owner_label: str | None = None) -> dict:
    """Quarantine un-attributed captures from now-known shared sources.

    Explicit corrections are never overridden; owner-named captures in
    a shared mailbox stay the owner's. Everything else external in the
    group becomes an unknown/quarantine proposal with its obligation
    held-tracked. Returns the shared groups + quarantined count.
    """
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id).order_by(
        Capture.captured_at.desc()).limit(500))).scalars())  # type: ignore[attr-defined]
    shared = detect_shared_sources(captures, owner_labels=[owner_label])
    quarantined = held = commitments_held = cards_held = 0
    for capture in captures:
        key = source_key(capture)
        if key not in shared or capture.attribution_source == "explicit":
            continue
        if capture_quarantined(capture):
            continue
        text = "\n".join(filter(None, [capture.intent, capture.text_content]))
        cues = textual_cues(text, owner_labels=[owner_label], external=True)
        if cues["owner_named"] and not cues["other"]:
            continue
        guessed = cues["other"][0][0] if cues["other"] else None
        evidence = [e for _, e in cues["other"]] or [
            "multiple named actors use this source"]
        quarantine_proposal(capture, guessed_label=guessed,
                            evidence=evidence, reason="shared_source")
        session.add(capture)
        quarantined += 1
        # Integration-14: retract what already surfaced from this
        # capture -- linked commitments (brief/push, scheduled
        # notifications cancelled) and pending review cards (digest
        # membership) -- not just the capture row itself.
        synced = await sync_capture_surfaces(session, capture)
        commitments_held += synced["commitments_held"]
        cards_held += synced["review_items_held"]
        if await track_owner_obligation(session, capture, owner_label):
            held += 1
    await session.commit()
    return {"shared_sources": shared, "quarantined": quarantined,
            "obligations_held": held,
            "commitments_held": commitments_held,
            "review_items_held": cards_held}
