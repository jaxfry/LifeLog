"""One ratification surface over proposals that already exist (CI, c15).

REAUDIT-c15 top blocker: school activation (AU), timetable patterns (AU),
roster shifts (AZ), shared-device attribution (AZ/BX) and model/deterministic
structures (BO/life map) all had backend proposals with no reachable card,
so a student could never ratify school and a nurse could never pick her
roster row. This module adds NO inference. It normalizes those existing
proposals into one card shape and routes Right / Wrong / Not now back to
each lane's existing decision service, so corrections keep whatever
stickiness that lane already guarantees:

- school: ratify activates + links evidence; reject sticks until
  materially new evidence (AU). Silence/defer leaves school off.
- timetable: ratify creates the pattern; reject is kept across re-inference.
- roster: ratify applies shifts (row choice is part of Right); Wrong
  clears the stored proposal and records its id; nothing was applied.
- attribution: Right/Wrong are explicit batch corrections (source
  ``explicit``, proposal cleared, re-propose refused); Not sure keeps the
  capture quarantined explicitly. Defer only snoozes the card — the
  capture stays quarantined either way.
- structure: life-map proposals (sensitive-gated, ask-ledger charged in
  ``build_life_map``); Right ratifies, Wrong is ``not_real``, Not now is
  the existing snoozing defer.

Partitions fail closed: everything is owner-scoped, and an attribution
capture filed under a sealed (revoked/ended/pending) subject partition is
neither carded nor decidable here — its snippet never leaves the wall.

CV (c16): roster discovery + queue priority. A photographed/read capture
that is roster-shaped (structural gate in ``roster.roster_shape_evidence``)
auto-proposes here — proposal only, evidence on the card, row pick still
the ratification — instead of waiting for the nurse to find the Inbox
paste/pick door. Priority is school > roster > timetable > attribution >
structure, and attribution is capped per list with genuine quarantine
ahead of legacy default-self captures, so the attribution flood CI
flagged can no longer bury roster/timetable/school. Ask budget: Today
still shows one card; Inbox shows at most ``_ATTRIBUTION_CARD_LIMIT``
attribution asks and says how many more are waiting.
"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import col, select

from app.models.auth import User
from app.models.captures import Capture
from app.models.inference import InferredStructure
from app.models.planning import PlanningProfile

DEFER_DAYS = 7
# CV: was 10, and legacy default-self captures filled it ahead of
# roster/timetable. Three attribution asks per list is the budget;
# the rest wait (counted honestly in the payload) instead of burying
# higher-priority cards. Legacy default-self fills at most one slot.
_ATTRIBUTION_CARD_LIMIT = 3
_ATTRIBUTION_LEGACY_LIMIT = 1
_ROSTER_DISCOVERY_SCAN = 50
_ROSTER_DISCOVERY_KINDS = ("photo", "scan", "file")
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday"]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _deferred_until() -> str:
    return (_now() + timedelta(days=DEFER_DAYS)).isoformat()


def _is_deferred(value: Any) -> bool:
    return bool(value) and str(value) > _now().isoformat()


def _card(kind: str, proposal_id: str, sentence: str, *,
          evidence: list[str] | None = None,
          details: list[str] | None = None,
          right_means: str = "", wrong_means: str = "",
          extra_choices: list[dict[str, Any]] | None = None,
          confidence_words: str | None = None) -> dict[str, Any]:
    return {
        "kind": kind,
        "proposal_id": proposal_id,
        "sentence": sentence,
        "evidence": [e for e in (evidence or []) if e],
        "details": [d for d in (details or []) if d],
        "right_means": right_means,
        "wrong_means": wrong_means,
        "extra_choices": extra_choices or [],
        "confidence_words": confidence_words,
        # Silence is a valid answer and never ratifies anything; every
        # card says so in the payload so no client has to guess.
        "silence_means": "Nothing changes if you ignore this.",
    }


async def _profile(session: AsyncSession,
                   owner_user_id: uuid.UUID) -> PlanningProfile | None:
    return (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id))).scalars().first()


# --- collectors ------------------------------------------------------------

async def _school_card(session: AsyncSession,
                       user: User) -> tuple[dict | None, str]:
    """School proposal, visible before School nav exists (AU dead end)."""
    from app.core.config import school_module_composed
    from app.services.school_activation import (
        DERIVATION_KEY,
        propose_school_from_evidence,
        school_status,
    )

    if not school_module_composed():
        return None, "off"
    status = await school_status(session, user.id)
    if status["state"] == "off":
        # Same existing evidence check GET /school/activation runs; the
        # card must not wait for the nightly pass to become reachable.
        status = await propose_school_from_evidence(session, user.id)
    if status["state"] != "proposed":
        return None, status["state"]
    structure = (await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == user.id,
        InferredStructure.derivation_key == DERIVATION_KEY,
    ))).scalars().first()
    if structure is not None and _is_deferred(
            (structure.pattern or {}).get("snooze_until")):
        return None, "proposed"
    evidence = status.get("evidence") or {}
    captures = int(evidence.get("evidence_captures") or 0)
    days = int(evidence.get("distinct_days") or 0)
    lines = []
    if captures:
        lines.append(
            f"{captures} thing{'s' if captures != 1 else ''} you saved "
            f"look school-related"
            + (f", across {days} different days." if days > 1 else "."))
    if evidence.get("course_matches"):
        lines.append("At least one matches a course you already have.")
    if evidence.get("education_structures"):
        lines.append("Your life map already has a school-shaped part.")
    return _card(
        "school_activation", str(status.get("structure_id") or "school"),
        "This looks like school is part of your life. "
        "Turn School on so classes and homework have a home?",
        evidence=lines or ["School-shaped evidence passed the bar to ask."],
        right_means="School turns on and those saved things are filed "
                    "under it. You can turn it off later.",
        wrong_means="School stays off, and LifeLog won't ask again "
                    "unless new school evidence shows up.",
    ), "proposed"


async def _timetable_cards(session: AsyncSession,
                           user: User) -> list[dict]:
    from app.services.school_activation import (
        infer_timetable_proposals,
        school_status,
    )

    if (await school_status(session, user.id))["state"] != "active":
        return []
    # Existing AU inference, triggered the same way its endpoint does;
    # rejected/deferred proposals keep their state across re-inference.
    proposals = await infer_timetable_proposals(session, user.id)
    cards = []
    for proposal in proposals:
        if _is_deferred(proposal.get("deferred_until")):
            continue
        weekday = _WEEKDAYS[int(proposal["weekday"]) % 7]
        starts = str(proposal["starts_at"])[:5]
        ends = str(proposal["ends_at"])[:5]
        sources = " and ".join(proposal.get("sources") or [])
        evidence = [
            f"Seen {proposal['occurrences']} times on {weekday}s, "
            f"from {proposal['first_seen']} to {proposal['last_seen']}"
            + (f" (from your {sources})." if sources else ".")]
        if proposal.get("room"):
            evidence.append(f"Usually in {proposal['room']}.")
        cards.append(_card(
            "timetable", proposal["id"],
            f"{proposal['course_name']} looks like it meets every "
            f"{weekday}, {starts}-{ends}. Add it to your timetable?",
            evidence=evidence,
            right_means="That weekly class time is added; meetings are "
                        "filled in from it.",
            wrong_means="No class time is added, and this pattern "
                        "won't be suggested again.",
        ))
    return cards


def _shift_line(shift: dict) -> str:
    if shift.get("times_known") and shift.get("start_at"):
        start = str(shift["start_at"])[11:16]
        end = str(shift.get("end_at") or "")[11:16]
        when = f"{start}-{end}" if end else start
    else:
        when = "time not read — not invented"
    code = f" ({shift['code']})" if shift.get("code") else ""
    return f"{shift['date']}{code}: {when}"


async def _discover_roster_proposal(session: AsyncSession,
                                    user: User) -> None:
    """Auto-propose a roster from a photographed/read capture (CV).

    Same contract as the school/timetable checks listing already
    triggers: noticing applies nothing. Guards, all fail-closed:

    - an existing stored proposal (manual door or earlier discovery)
      is never overwritten; a deferred proposal stays snoozed;
    - only the owner's own document captures (photo/scan/file) with
      read text; other-actor and sealed-partition captures are skipped
      (someone else's roster is not proposed as yours);
    - roster-shaped only (``roster_shape_evidence``): bare codes and
      one-off appointments never auto-propose;
    - a rejected proposal id, an already-ratified identical roster,
      and a capture already checked at its current text are never
      re-asked. Checked marks are kept (bounded) on the profile.
    """
    from app.services.roster import (
        parse_roster_text,
        propose_roster,
        roster_shape_evidence,
    )
    from app.services.shared_device import load_owner_labels

    profile = await _profile(session, user.id)
    data = (profile.data or {}) if profile else {}
    if (data.get("roster_proposal") or {}).get("proposal_id"):
        return
    rejected = set(data.get("roster_rejected_ids") or [])
    checked: dict[str, Any] = dict(data.get("roster_discovery_checked") or {})
    ratified_shifts = {
        (s.get("date"), s.get("code"), s.get("start_at"))
        for s in (data.get("roster") or {}).get("shifts") or []}
    captures = list((await session.execute(
        select(Capture).where(
            Capture.user_id == user.id,
            col(Capture.kind).in_(_ROSTER_DISCOVERY_KINDS),
            Capture.actor_kind == "owner",
            col(Capture.text_content).is_not(None),
        ).order_by(col(Capture.captured_at).desc())
        .limit(_ROSTER_DISCOVERY_SCAN)
    )).scalars())
    owner_labels = None
    marks_changed = False
    for capture in captures:
        text = (capture.text_content or "").strip()
        if len(text.splitlines()) < 3:
            continue
        text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
        mark = checked.get(str(capture.id)) or {}
        if mark.get("hash") == text_hash:
            continue  # already decided about this exact reading
        if not await _partition_open(session, capture):
            continue  # sealed: neither proposed nor marked from outside
        if owner_labels is None:
            owner_labels = await load_owner_labels(session, user)
        proposal = parse_roster_text(text, owner_labels=owner_labels)
        evidence = roster_shape_evidence(proposal)
        if evidence is None:
            verdict = "not_roster"
        elif proposal["proposal_id"] in rejected:
            verdict = "rejected"
        elif ratified_shifts and not proposal.get("needs_row_choice") and {
                (s["date"], s["code"], s["start_at"])
                for s in proposal.get("shifts") or []} == ratified_shifts:
            verdict = "already_ratified"
        else:
            when = capture.captured_at.date().isoformat() \
                if capture.captured_at else "an earlier day"
            await propose_roster(
                session, user.id, text, owner_labels=owner_labels,
                source_capture_id=capture.id,
                discovered_from="capture",
                discovery_evidence=[
                    f"LifeLog noticed this in a {capture.kind} you saved "
                    f"on {when} and read. You didn't have to label it.",
                    *evidence,
                ])
            verdict = "proposed"
        checked[str(capture.id)] = {"hash": text_hash, "verdict": verdict}
        marks_changed = True
        if verdict == "proposed":
            break  # one roster ask at a time (ask budget)
    if marks_changed:
        # propose_roster may have created/committed the profile; reload
        # so marks land beside (never over) the stored proposal.
        profile = await _profile(session, user.id)
        if profile is not None:
            bounded = dict(list(checked.items())[-100:])
            profile.data = {**(profile.data or {}),
                            "roster_discovery_checked": bounded}
            session.add(profile)
            await session.flush()


async def _roster_card(session: AsyncSession, user: User) -> dict | None:
    profile = await _profile(session, user.id)
    proposal = (profile.data or {}).get("roster_proposal") if profile else None
    if not proposal or not proposal.get("proposal_id"):
        return None
    deferred = (profile.data or {}).get("roster_proposal_deferred") or {}
    if deferred.get("proposal_id") == proposal["proposal_id"] and \
            _is_deferred(deferred.get("until")):
        return None
    shifts = proposal.get("shifts") or []
    if not shifts and not proposal.get("needs_row_choice"):
        # Nothing readable was proposed; a Right tap could only fail.
        # The propose response sentence already told the nurse plainly.
        return None
    details = [_shift_line(s) for s in shifts[:14]]
    if len(shifts) > 14:
        details.append(f"…and {len(shifts) - 14} more shifts.")
    if proposal.get("projected_shifts"):
        details.append(
            f"{len(proposal['projected_shifts'])} further shift(s) look "
            "like a repeating pattern; they are not applied.")
    evidence = [str(e) for e in proposal.get("discovery_evidence") or []]
    if not evidence and proposal.get("source_capture_id"):
        evidence.append("From the saved capture you picked.")
    rotation = proposal.get("rotation_change") or {}
    if rotation.get("sentence"):
        evidence.append(rotation["sentence"])
    extra: list[dict[str, Any]] = []
    if proposal.get("needs_row_choice"):
        # Picking your row IS the ratification (AZ); each row is a Right.
        for label in proposal.get("row_labels") or []:
            row_shifts = (proposal.get("rows") or {}).get(label) or []
            extra.append({
                "id": "right", "label": f"I'm {label}",
                "value": {"row_label": label},
                "means": f"Apply {len(row_shifts)} shift(s) from "
                         f"{label}'s row.",
            })
            details.append(
                f"{label}: {len(row_shifts)} shift(s)"
                + (f", {row_shifts[0]['date']} to {row_shifts[-1]['date']}"
                   if row_shifts else ""))
    return _card(
        "roster", proposal["proposal_id"],
        proposal.get("sentence") or "This looks like a work roster.",
        evidence=evidence, details=details,
        right_means=("Pick your row above; only that row's shifts are "
                     "added." if proposal.get("needs_row_choice") else
                     "Those shifts are added to your days. Times that "
                     "weren't read stay unknown."),
        wrong_means="No shifts are added and this roster is dropped.",
        extra_choices=extra,
    )


async def _partition_open(session: AsyncSession, capture: Capture) -> bool:
    """Fail closed: sealed subject partitions are never carded."""
    if capture.subject_id is None:
        return True
    from app.services.subjects import get_subject, subject_is_open

    subject = await get_subject(session, capture.user_id, capture.subject_id)
    return subject is not None and subject_is_open(subject)


def _attribution_guess(capture: Capture, username: str,
                       owner_labels=()) -> tuple[str, str | None]:
    """(guessed actor_kind, guessed label) recomputed server-side.

    I15 CBxCI: a confirmed CB owner alias (real name) is the owner,
    not "someone else" -- otherwise the card asks the wrong
    direction and Right would mark the owner's own mail as another
    person's and forget the alias.
    """
    proposal = (capture.context_hints or {}).get("attribution_proposal") or {}
    label = proposal.get("guessed_label") or capture.actor_label
    owner_names = {username.casefold()} | {
        str(name).casefold() for name in owner_labels if name}
    if proposal.get("actor_kind") == "owner" or (
            label and label.casefold() in owner_names):
        return "owner", None
    if label:
        return "other", label
    if capture.actor_kind == "other":
        return "other", capture.actor_label
    return "unknown", None


def _attribution_is_legacy(capture: Capture) -> bool:
    """Legacy default-self: owner/self with no proposal behind it (CV).

    ``needs_attribution_check`` rightly never silently trusts these,
    but they are the weakest ask in the queue — no guess, no
    quarantine signal — so they fill at most one slot, behind every
    genuine quarantine, instead of flooding the list (CI gap).
    """
    hints = capture.context_hints or {}
    return (capture.actor_kind == "owner"
            and capture.subject_kind == "self"
            and not hints.get("attribution_proposal"))


async def _attribution_cards(session: AsyncSession,
                             user: User) -> tuple[list[dict], int]:
    """(cards, waiting) — capped, genuine-first, oldest first (CV)."""
    from app.services.shared_device import (
        load_owner_labels,
        needs_attribution_check,
    )

    owner_labels = await load_owner_labels(session, user)
    captures = list((await session.execute(
        select(Capture).where(Capture.user_id == user.id)
        .order_by(col(Capture.captured_at).asc()).limit(1000)
    )).scalars())
    # Classify first, card second: the cap must never let whichever
    # captures happen to be newest starve genuine quarantine or the
    # higher-priority kinds ordered ahead of attribution.
    genuine: list[Capture] = []
    legacy: list[Capture] = []
    waiting = 0
    for capture in captures:
        if not needs_attribution_check(capture):
            continue
        if _is_deferred((capture.context_hints or {}).get(
                "attribution_deferred_until")):
            continue
        if not await _partition_open(session, capture):
            continue  # sealed: not carded, not even counted
        waiting += 1
        (legacy if _attribution_is_legacy(capture)
         else genuine).append(capture)
    chosen = genuine[:_ATTRIBUTION_CARD_LIMIT]
    room = min(_ATTRIBUTION_CARD_LIMIT - len(chosen),
               _ATTRIBUTION_LEGACY_LIMIT)
    if room > 0:
        chosen += legacy[:room]
    cards = []
    for capture in chosen:
        proposal = (capture.context_hints or {}).get(
            "attribution_proposal") or {}
        guess_kind, guess_label = _attribution_guess(
            capture, user.username, owner_labels)
        snippet = " ".join((capture.text_content or
                            capture.intent or "").split())[:160]
        evidence = [str(e) for e in proposal.get("evidence") or []]
        evidence.append("Until you say, it's kept out of your brief "
                        "and reminders.")
        if guess_kind == "other" and guess_label:
            sentence = (f"This looks like it came from {guess_label}, "
                        "not from you. Right?")
            right = (f"Mark it as {guess_label}'s. It stays tracked, "
                     "but out of your brief.")
            wrong = "Mark it as mine, about me."
        elif guess_kind == "owner":
            sentence = "This looks like yours. Right?"
            right = "Mark it as mine, about me."
            wrong = "Mark it as someone else's; it stays out of my brief."
        else:
            sentence = "We don't know whose this is yet. Is it yours?"
            right = "Mark it as mine, about me."
            wrong = "Mark it as someone else's; it stays out of my brief."
        cards.append(_card(
            "attribution", str(capture.id), sentence,
            evidence=evidence,
            details=[f"“{snippet}”"] if snippet else [],
            right_means=right, wrong_means=wrong,
            extra_choices=[{
                "id": "not_sure", "label": "Not sure",
                "value": {},
                "means": "Keep it out of my brief until I know. "
                         "That answer sticks too.",
            }],
        ))
    return cards, waiting


async def _structure_cards(session: AsyncSession,
                           user: User) -> list[dict]:
    """Life-map / model structures via the existing gated payload."""
    from app.services.onboarding import build_life_map
    from app.services.school_activation import DERIVATION_KEY

    life_map = await build_life_map(session, user.id)
    cards = []
    for proposal in life_map.get("proposals") or []:
        structure = await session.get(
            InferredStructure, uuid.UUID(proposal["structure_id"]))
        if structure is None or structure.owner_user_id != user.id:
            continue
        if structure.derivation_key == DERIVATION_KEY:
            continue  # the school card above is this ask, once
        cards.append(_card(
            "structure", proposal["structure_id"],
            proposal["sentence"] + " Right?",
            evidence=[proposal.get("evidence_summary") or ""],
            right_means="LifeLog treats this as a real part of your life.",
            wrong_means="LifeLog drops it and learns not to propose "
                        "this again.",
            confidence_words=proposal.get("confidence_words"),
        ))
    return cards


async def list_ratification_proposals(
        session: AsyncSession, user: User) -> dict[str, Any]:
    """All pending asks, one shape. Order = Today priority.

    School first (the c15 dead end: nav is hidden until ratified, so the
    card is the only door), then roster, timetable, capped attribution,
    structures (CV: attribution used to sit second with a 10-card cap,
    so legacy captures buried roster/timetable in Inbox and could take
    Today's one card). Today shows the first; Inbox shows them all.
    Listing applies nothing — roster discovery, like the school and
    timetable checks, only ever creates a proposal to answer.
    """
    school, school_state = await _school_card(session, user)
    await _discover_roster_proposal(session, user)
    proposals = [c for c in [school] if c]
    roster = await _roster_card(session, user)
    if roster:
        proposals.append(roster)
    proposals += await _timetable_cards(session, user)
    attribution, attribution_waiting = await _attribution_cards(session, user)
    proposals += attribution
    proposals += await _structure_cards(session, user)
    return {"proposals": proposals, "school_state": school_state,
            "attribution_waiting": attribution_waiting,
            "attribution_shown": len(attribution)}


# --- decisions -------------------------------------------------------------

async def _decide_school(session: AsyncSession, user: User,
                         decision: str) -> dict[str, Any]:
    from app.services.school_activation import (
        DERIVATION_KEY,
        ratify_school,
        reject_school,
        school_status,
    )

    if decision == "right":
        result = await ratify_school(session, user.id)
        return {"applied": True, "state": result["state"],
                "message": "School is on."}
    if decision == "wrong":
        result = await reject_school(session, user.id)
        return {"applied": False, "state": result["state"],
                "message": "School stays off. That answer sticks."}
    structure = (await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == user.id,
        InferredStructure.derivation_key == DERIVATION_KEY,
    ))).scalars().first()
    if structure is None or structure.state != "proposed":
        raise ValueError("No school proposal to defer")
    structure.pattern = {**(structure.pattern or {}),
                         "snooze_until": _deferred_until()}
    session.add(structure)
    await session.flush()
    status = await school_status(session, user.id)
    return {"applied": False, "state": status["state"],
            "message": "Not now. School stays off; nothing was turned on."}


async def _decide_timetable(session: AsyncSession, user: User,
                            proposal_id: str, decision: str) -> dict:
    from app.services.school_activation import (
        DERIVATION_KEY,
        decide_timetable_proposal,
    )

    if decision in {"right", "wrong"}:
        proposal = await decide_timetable_proposal(
            session, user.id, proposal_id, accept=decision == "right")
        return {"applied": decision == "right",
                "state": proposal["status"],
                "message": ("Class time added." if decision == "right"
                            else "Not added. That answer sticks.")}
    structure = (await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == user.id,
        InferredStructure.derivation_key == DERIVATION_KEY,
    ))).scalars().first()
    proposals = list((structure.pattern or {}).get(
        "timetable_proposals", [])) if structure else []
    proposal = next((p for p in proposals if p["id"] == proposal_id), None)
    if structure is None or proposal is None or \
            proposal.get("status") != "proposed":
        raise ValueError("Timetable proposal not found")
    proposal["deferred_until"] = _deferred_until()
    structure.pattern = {**(structure.pattern or {}),
                         "timetable_proposals": proposals}
    flag_modified(structure, "pattern")
    session.add(structure)
    await session.flush()
    return {"applied": False, "state": "proposed",
            "message": "Not now. No class time was added."}


async def _decide_roster(session: AsyncSession, user: User,
                         proposal_id: str, decision: str,
                         value: dict) -> dict:
    profile = await _profile(session, user.id)
    proposal = (profile.data or {}).get("roster_proposal") if profile else None
    if not proposal or proposal.get("proposal_id") != proposal_id:
        raise ValueError("No matching roster proposal; read it again first.")
    if decision == "right":
        from app.services.roster import ratify_roster

        result = await ratify_roster(
            session, user.id, proposal_id,
            row_label=value.get("row_label"))
        return {"applied": True, "state": "ratified",
                "message": f"{result['shifts']} shift(s) added.",
                "detail": result}
    data = dict(profile.data or {})
    if decision == "wrong":
        rejected = list(data.get("roster_rejected_ids") or [])
        if proposal_id not in rejected:
            rejected.append(proposal_id)
        data["roster_rejected_ids"] = rejected[-20:]
        data.pop("roster_proposal", None)
        data.pop("roster_proposal_deferred", None)
        message = "Roster dropped. No shifts were added."
    else:  # not_now: proposal kept, card snoozed, nothing applied
        data["roster_proposal_deferred"] = {
            "proposal_id": proposal_id, "until": _deferred_until()}
        message = "Not now. No shifts were added."
    profile.data = data
    session.add(profile)
    await session.flush()
    return {"applied": False,
            "state": "rejected" if decision == "wrong" else "proposed",
            "message": message}


async def _decide_attribution(session: AsyncSession, user: User,
                              proposal_id: str, decision: str) -> dict:
    try:
        capture_id = uuid.UUID(proposal_id)
    except ValueError:
        raise ValueError("Attribution proposal not found") from None
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != user.id:
        raise ValueError("Attribution proposal not found")
    if not await _partition_open(session, capture):
        raise ValueError(
            "This sits in a sealed partition and can't be decided here.")
    if capture.attribution_source == "explicit":
        raise ValueError("You already corrected this one; "
                         "that correction sticks.")
    if decision == "not_now":
        capture.context_hints = {
            **(capture.context_hints or {}),
            "attribution_deferred_until": _deferred_until()}
        session.add(capture)
        await session.flush()
        return {"applied": False, "state": "quarantined",
                "message": "Not now. It stays out of your brief."}
    from app.services.shared_device import load_owner_labels

    guess_kind, guess_label = _attribution_guess(
        capture, user.username, await load_owner_labels(session, user))
    if decision == "not_sure":
        actor_kind, actor_label = "unknown", None
        subject_kind = "unknown"
    elif decision == "right" and guess_kind == "other":
        actor_kind, actor_label = "other", guess_label
        subject_kind = None
    elif decision == "right" or guess_kind == "other":
        # Right when guessed mine, or Wrong when guessed theirs: mine.
        actor_kind, actor_label, subject_kind = "owner", None, "self"
    else:  # wrong: not mine
        actor_kind, actor_label, subject_kind = "other", None, None
    from app.services.shared_device import batch_correct

    result = await batch_correct(
        session, user.id, [capture.id], actor_kind=actor_kind,
        actor_label=actor_label, subject_kind=subject_kind)
    # batch_correct also drops a now-answered deferral with the proposal;
    # clear it explicitly so a corrected capture never looks snoozed.
    capture = await session.get(Capture, capture_id)
    if capture is not None and (capture.context_hints or {}).get(
            "attribution_deferred_until"):
        hints = dict(capture.context_hints or {})
        hints.pop("attribution_deferred_until", None)
        capture.context_hints = hints
        session.add(capture)
        await session.flush()
    return {"applied": True, "state": actor_kind,
            "message": ("Kept out of your brief. That answer sticks."
                        if actor_kind == "unknown" else
                        "Saved. That correction sticks."),
            "detail": result}


async def _decide_structure(session: AsyncSession, user: User,
                            proposal_id: str, decision: str) -> dict:
    from app.services.inference import (
        decide_structure,
        resolve_structure_review_item,
    )
    from app.services.school_activation import DERIVATION_KEY

    try:
        structure_id = uuid.UUID(proposal_id)
    except ValueError:
        raise ValueError("Proposal not found") from None
    structure = await session.get(InferredStructure, structure_id)
    if structure is None or structure.owner_user_id != user.id:
        raise ValueError("Proposal not found")
    if structure.derivation_key == DERIVATION_KEY:
        raise ValueError("School is decided on its own card.")
    mapped = {"right": "ratify", "wrong": "not_real",
              "not_now": "defer"}[decision]
    structure = await decide_structure(
        session, owner_user_id=user.id, structure_id=structure_id,
        decision=mapped, value={})
    await resolve_structure_review_item(session, structure, mapped, {})
    return {"applied": decision == "right", "state": structure.state,
            "message": {"right": "Saved as part of your life.",
                        "wrong": "Dropped. That answer sticks.",
                        "not_now": "Not now. Nothing changed."}[decision]}


async def decide_ratification(
        session: AsyncSession, user: User, *, kind: str,
        proposal_id: str, decision: str,
        value: dict | None = None) -> dict[str, Any]:
    """Route one tap to the owning lane. Never invents a decision."""
    if decision not in {"right", "wrong", "not_now", "not_sure"}:
        raise ValueError(f"Unknown decision: {decision!r}")
    if decision == "not_sure" and kind != "attribution":
        raise ValueError("Not sure is only an attribution answer.")
    value = value or {}
    if kind == "school_activation":
        result = await _decide_school(session, user, decision)
    elif kind == "timetable":
        result = await _decide_timetable(session, user, proposal_id, decision)
    elif kind == "roster":
        result = await _decide_roster(
            session, user, proposal_id, decision, value)
    elif kind == "attribution":
        result = await _decide_attribution(
            session, user, proposal_id, decision)
    elif kind == "structure":
        result = await _decide_structure(
            session, user, proposal_id, decision)
    else:
        raise ValueError(f"Unknown proposal kind: {kind!r}")
    return {"kind": kind, "proposal_id": proposal_id,
            "decision": decision, **result}
