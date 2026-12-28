"""Any-life surface API (cycle 4 impl V): owner view + shape proposals.

Read aggregator over personal day / shapes / open loops / attribution /
subject walls / voice-ratify status. Mutations for those stay on their
original endpoints; the only new write is ratifying an extracted shape
proposal, which re-extracts server-side (see services.anylife_surface).
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.anylife_surface import (
    accept_shape_proposal,
    anylife_surface,
    dismiss_shape_proposal,
    scan_shape_proposals,
)

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: uuid.UUID | None = None


class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: uuid.UUID
    proposal_key: str = Field(min_length=8, max_length=64)


@router.get("/anylife/surface")
@limiter.limit("60/minute")
async def get_surface(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(NO_STORE)
    return await anylife_surface(session, user.id)


@router.post("/anylife/shape-proposals/scan")
@limiter.limit("30/minute")
async def scan_proposals(
    request: Request,
    response: Response,
    body: ScanRequest | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Propose shapes from capture text. Creates nothing.

    Capture processing already surfaces these as Inbox cards
    (megaloop AA); scan remains the on-demand view and hides
    accepted/dismissed proposals.
    """
    response.headers.update(NO_STORE)
    proposals = await scan_shape_proposals(
        session, user.id, body.capture_id if body else None)
    return {"proposals": proposals, "created": 0}


@router.post("/anylife/shape-proposals/accept")
@limiter.limit("30/minute")
async def accept_proposal(
    request: Request,
    response: Response,
    body: AcceptRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Ratify one proposal into a planned shaped commitment (idempotent)."""
    response.headers.update(NO_STORE)
    try:
        commitment, created = await accept_shape_proposal(
            session, user.id, capture_id=body.capture_id,
            proposal_key_value=body.proposal_key)
    except LookupError:
        raise HTTPException(status_code=404, detail="Capture not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {
        "commitment_id": str(commitment.id),
        "title": commitment.title,
        "status": commitment.status,
        "shape": (commitment.data or {}).get("shape"),
        "created": created,
    }


@router.post("/anylife/shape-proposals/dismiss")
@limiter.limit("30/minute")
async def dismiss_proposal(
    request: Request,
    response: Response,
    body: AcceptRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Dismiss one proposal; the tombstone stops it reappearing."""
    response.headers.update(NO_STORE)
    try:
        item = await dismiss_shape_proposal(
            session, user.id, capture_id=body.capture_id,
            proposal_key_value=body.proposal_key)
    except LookupError:
        raise HTTPException(status_code=404, detail="Capture not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await session.commit()
    return {
        "review_item_id": str(item.id),
        "status": item.status,
        "proposal_key": body.proposal_key,
        "tombstone": True,
    }


class RosterProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, max_length=20000)
    capture_id: uuid.UUID | None = None


class RosterRatifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str = Field(min_length=8, max_length=64)
    row_label: str | None = Field(default=None, max_length=200)


@router.post("/anylife/roster/propose")
@limiter.limit("30/minute")
async def propose_roster_endpoint(
    request: Request, response: Response, body: RosterProposeRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Read a roster photo (its OCR text) or pasted text into a proposal.

    Creates no shifts: inferred shifts wait for ratification. A photo
    whose text has not been read yet is refused honestly, never guessed.
    """
    from app.models.captures import Capture
    from app.services.roster import propose_roster
    from app.services.shared_device import load_owner_labels

    response.headers.update(NO_STORE)
    text = (body.text or "").strip()
    if body.capture_id is not None:
        capture = await session.get(Capture, body.capture_id)
        if capture is None or capture.user_id != user.id:
            raise HTTPException(status_code=404, detail="Capture not found")
        text = (capture.text_content or "").strip()
        if not text:
            raise HTTPException(
                status_code=409,
                detail="That photo has not been read yet, so no shifts "
                       "were guessed. Try again once it has been read.")
    if not text:
        raise HTTPException(status_code=422,
                            detail="Send roster text or a roster photo capture.")
    return await propose_roster(session, user.id, text,
                                owner_labels=await load_owner_labels(session, user),
                                source_capture_id=body.capture_id)


@router.post("/anylife/roster/ratify")
@limiter.limit("30/minute")
async def ratify_roster_endpoint(
    request: Request, response: Response, body: RosterRatifyRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.roster import ratify_roster

    response.headers.update(NO_STORE)
    try:
        return await ratify_roster(session, user.id, body.proposal_id,
                                   row_label=body.row_label)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


class AttributionProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: uuid.UUID
    signals: dict[str, Any] = Field(default_factory=dict)


class AttributionBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    actor_kind: str = Field(max_length=20)
    actor_label: str | None = Field(default=None, max_length=200)
    subject_kind: str | None = Field(default=None, max_length=20)
    subject_label: str | None = Field(default=None, max_length=200)
    # FJ: type-the-name / consequence ack for claiming a pile that
    # names someone other than the account name; learn_alias=False
    # scopes the claim to this pile (no alias, no expansion).
    claim_confirmation: str | None = Field(default=None, max_length=500)
    learn_alias: bool = True


class AttributionUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision_id: str = Field(min_length=1, max_length=100)


@router.post("/anylife/attribution/propose")
@limiter.limit("60/minute")
async def propose_attribution_endpoint(
    request: Request, response: Response, body: AttributionProposeRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Weak shared-device signals -> quarantined proposal + held obligation."""
    from app.models.captures import Capture
    from app.services.shared_device import (
        propose_attribution,
        sync_capture_surfaces,
        track_owner_obligation,
    )

    response.headers.update(NO_STORE)
    capture = await session.get(Capture, body.capture_id)
    if capture is None or capture.user_id != user.id:
        raise HTTPException(status_code=404, detail="Capture not found")
    if capture.attribution_source == "explicit":
        raise HTTPException(
            status_code=409,
            detail="You already corrected this one; that correction sticks.")
    # GM: a resting pile cannot be re-proposed -- strong
    # signals would flip it to owner, weak signals would
    # rewrite its proposal identity and launder it out of
    # resting. Re-claim goes through a gated claim door with
    # post-cooldown undo-aware friction; not-mine/later stay
    # open on the card.
    from app.services.shared_device import capture_resting_entry

    resting = await capture_resting_entry(session, user.id, capture)
    if resting is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                "This pile is resting after an undone claim "
                f"(undo #{resting['undo_count']}); re-claiming "
                "is paused until "
                f"{resting['cooldown_until']} and then needs "
                "fresh undo-aware acknowledgement."))
    from app.services.shared_device import load_owner_labels

    signals = {**body.signals, "owner_label": user.username,
               "owner_labels": await load_owner_labels(session, user)}
    proposal = propose_attribution(capture, signals)
    session.add(capture)
    # Integration-14: quarantine retracts already-surfaced linked
    # commitments/cards, not just the capture row.
    await sync_capture_surfaces(session, capture)
    commitment = await track_owner_obligation(session, capture, user.username)
    # DA: surface the one coalesced attribution ask for the pile.
    from app.services.shared_device import ensure_attribution_review_cards

    await ensure_attribution_review_cards(session, user.id)
    await session.commit()
    return {"proposal": proposal,
            "obligation_tracked": commitment is not None,
            "obligation_status": commitment.status if commitment else None}


@router.post("/anylife/attribution/batch-correct")
@limiter.limit("30/minute")
async def batch_correct_endpoint(
    request: Request, response: Response, body: AttributionBatchRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """One owner decision fixes a pile of shared-device captures."""
    from app.services.shared_device import batch_correct

    response.headers.update(NO_STORE)
    try:
        result = await batch_correct(
            session, user.id, body.capture_ids, actor_kind=body.actor_kind,
            actor_label=body.actor_label, subject_kind=body.subject_kind,
            subject_label=body.subject_label,
            claim_confirmation=body.claim_confirmation,
            learn_alias=body.learn_alias)
        if body.actor_kind == "owner":
            # Reading was held while quarantined; correction requeues it.
            from app.models.captures import Capture
            from app.services.note_reading import ensure_note_reading_job

            for capture_id in body.capture_ids:
                capture = await session.get(Capture, capture_id)
                if capture is not None and capture.user_id == user.id:
                    await ensure_note_reading_job(session, capture)
            await session.commit()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/anylife/attribution/undo")
@limiter.limit("30/minute")
async def undo_attribution_endpoint(
    request: Request, response: Response, body: AttributionUndoRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Undo one attribution decision (FJ): re-quarantine the pile,
    re-hold its obligations, remove any alias it learned."""
    from app.services.shared_device import undo_attribution_decision

    response.headers.update(NO_STORE)
    try:
        return await undo_attribution_decision(
            session, user.id, body.decision_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/anylife/attribution/shared-sources")
@limiter.limit("30/minute")
async def shared_sources_endpoint(
    request: Request, response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Detect shared mailbox/calendar sources; quarantine the un-attributed.

    Multiple named actors in one source defeats account-alone
    attribution for the whole source (BX): non-explicit, non-owner-named
    captures become unknown/quarantine proposals, obligations held.
    Correction stays the one batched decision above.
    """
    from app.services.shared_device import (
        load_owner_labels,
        sweep_shared_sources,
    )

    response.headers.update(NO_STORE)
    return await sweep_shared_sources(
        session, user.id,
        owner_labels=await load_owner_labels(session, user))


class OwnerLabelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=200)
    remove: bool = False
    # GM: post-cooldown undo-aware ack for re-learning a label
    # whose claim was undone; typing the label alone is a
    # replay and never completes that re-claim.
    claim_confirmation: str | None = Field(
        default=None, max_length=500)


@router.get("/anylife/attribution/owner-labels")
@limiter.limit("60/minute")
async def owner_labels_endpoint(
    request: Request, response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Username + confirmed real-name aliases used for greeting cues."""
    from app.services.shared_device import load_owner_labels

    response.headers.update(NO_STORE)
    return {"owner_labels": await load_owner_labels(session, user)}


@router.post("/anylife/attribution/owner-labels")
@limiter.limit("30/minute")
async def update_owner_label_endpoint(
    request: Request, response: Response, body: OwnerLabelRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Confirm/remove an owner name alias (CB).

    Adding releases every quarantined capture guessed to be that name
    (held obligations promoted, cards restored) in one decision.
    Removing never retro-quarantines explicit corrections; future
    mail greeting that name quarantines again -- correctable, not
    permanent, in both directions.
    """
    from sqlalchemy import select as sa_select

    from app.models.captures import Capture
    from app.services.shared_device import (
        assert_label_claim_not_resting,
        batch_correct,
        forget_owner_label,
        load_owner_labels,
        remember_owner_label,
    )

    response.headers.update(NO_STORE)
    label = body.label.strip()
    if label.casefold() == user.username.casefold():
        raise HTTPException(
            status_code=422,
            detail="That is already your username label.")
    released = 0
    decision_id = None
    if body.remove:
        changed = await forget_owner_label(session, user.id, label)
        await session.commit()
    else:
        # GM resting gate first, matching pile or not: with no
        # matching pile this endpoint used to learn the alias
        # directly, so future mail naming the resting person
        # absorbed as the owner's inside the cooldown.
        try:
            await assert_label_claim_not_resting(
                session, user.id, label, body.claim_confirmation)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=str(exc)) from None
        # FJ: typing the label here is itself the explicit act, so
        # it satisfies first-claim friction as type-the-name;
        # routing the release through batch_correct learns the
        # alias scoped to that recorded, undoable decision
        # instead of pre-learning it unscoped. A resting label
        # needs the supplied undo-aware ack instead (above).
        pile = list((await session.execute(sa_select(Capture).where(
            Capture.user_id == user.id,
            Capture.actor_kind == "unknown"))).scalars())
        matching = [c.id for c in pile if str(((c.context_hints or {}).get(
            "attribution_proposal") or {}).get(
            "guessed_label") or "").strip().casefold() == label.casefold()]
        if matching:
            try:
                result = await batch_correct(
                    session, user.id, matching, actor_kind="owner",
                    claim_confirmation=body.claim_confirmation
                    or label)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail=str(exc)) from None
            released = result["corrected"]
            decision_id = result.get("decision_id")
            changed = label in result.get("owner_labels_learned", [])
            if not changed:
                # Post-cooldown resting re-claim of a pile whose
                # hold reason does not learn an alias in
                # batch_correct: the undo-aware ack above is the
                # explicit act, so learn it scoped here.
                changed = await remember_owner_label(
                    session, user.id, label,
                    scope="attribution_claim",
                    decision_id=decision_id)
                await session.commit()
        else:
            changed = await remember_owner_label(session, user.id, label)
            await session.commit()
    return {"owner_labels": await load_owner_labels(session, user),
            "changed": changed, "released": released,
            "decision_id": decision_id}
