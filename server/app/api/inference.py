"""Inference API: inferred structure, proposals, corrections, time.

Thin and owner-scoped. There is deliberately no endpoint to create/define
a structure by hand — structure is inferred, then ratified or corrected.
"""

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.services.amendments import (
    SENSITIVE_CATEGORIES,
    account_age_days,
    ask_load_summary,
    budget_phase_for_age,
    sensitive_consent,
    serialize_ask_entry,
    set_sensitive_consent,
)
from app.services.inference import (
    decide_structure,
    get_structure,
    pin_membership,
    resolve_structure_review_item,
    revoke_constraint,
    run_inference,
    serialize_structure,
)
from app.services.inference_calc import all_structures_time, structure_time

router = APIRouter()


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(min_length=1, max_length=50)
    value: dict[str, Any] = Field(default_factory=dict)


class PinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p: Literal[0, 1]
    target_type: str | None = None


@router.get("/inference/structures")
async def list_structures(
    state: str | None = None,
    kind: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    statement = select(InferredStructure).where(
        InferredStructure.owner_user_id == user.id
    )
    if state:
        statement = statement.where(InferredStructure.state == state)
    if kind:
        statement = statement.where(InferredStructure.kind == kind)
    structures = list((
        await session.execute(
            statement.order_by(
                col(InferredStructure.existence_confidence).desc(),
                col(InferredStructure.created_at).asc(),
            )
        )
    ).scalars().all())
    return {"structures": [serialize_structure(s) for s in structures]}


@router.get("/inference/structures/{structure_id}")
async def get_structure_detail(
    structure_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    structure = await get_structure(session, user.id, structure_id)
    if structure is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Inferred structure not found")
    evidence = list((
        await session.execute(
            select(StructureEvidence)
            .where(StructureEvidence.structure_id == structure.id)
            .order_by(col(StructureEvidence.occurred_at).desc())
            .limit(50)
        )
    ).scalars().all())
    constraints = list((
        await session.execute(
            select(UserConstraint).where(
                UserConstraint.owner_user_id == user.id,
                UserConstraint.structure_id == structure.id,
                col(UserConstraint.active).is_(True),
            )
        )
    ).scalars().all())
    memberships = list((
        await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.structure_id == structure.id
            )
        )
    ).scalars().all())
    detail = serialize_structure(structure)
    detail["evidence"] = [
        {
            "id": str(row.id),
            "target_type": row.target_type,
            "target_id": str(row.target_id),
            "role": row.role,
            "signal_group": row.signal_group,
            "weight": row.weight,
            "detail": row.detail,
            "occurred_at": row.occurred_at.isoformat(),
        }
        for row in evidence
    ]
    detail["constraints"] = [_serialize_constraint(c) for c in constraints]
    detail["membership_stats"] = {
        band: sum(1 for m in memberships if m.band == band)
        for band in ("certain", "ambiguous", "excluded")
    }
    return detail


@router.post("/inference/structures/{structure_id}/decision")
async def decide(
    structure_id: uuid.UUID,
    body: DecisionRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        structure = await decide_structure(
            session, owner_user_id=user.id, structure_id=structure_id,
            decision=body.decision, value=body.value,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await resolve_structure_review_item(session, structure, body.decision, body.value)
    await session.commit()
    await session.refresh(structure)
    return serialize_structure(structure)


@router.post("/inference/structures/{structure_id}/memberships/{target_id}/pin")
async def pin(
    structure_id: uuid.UUID,
    target_id: uuid.UUID,
    body: PinRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        membership = await pin_membership(
            session, owner_user_id=user.id, structure_id=structure_id,
            target_id=target_id, p=float(body.p), target_type=body.target_type,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await session.commit()
    return {
        "structure_id": str(membership.structure_id),
        "target_type": membership.target_type,
        "target_id": str(membership.target_id),
        "p": membership.p,
        "band": membership.band,
        "origin": membership.origin,
    }


@router.get("/inference/structures/{structure_id}/time")
async def get_structure_time(
    structure_id: uuid.UUID,
    from_: datetime = Query(alias="from"),
    to: datetime = Query(),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await structure_time(
            session, owner_user_id=user.id, structure_id=structure_id,
            start=from_, end=to,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Inferred structure not found")
    return result


@router.get("/inference/structures/{structure_id}/sessions")
async def list_structure_sessions(
    structure_id: uuid.UUID,
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    structure = await get_structure(session, user.id, structure_id)
    if structure is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Inferred structure not found")
    statement = select(MembershipAssignment).where(
        MembershipAssignment.owner_user_id == user.id,
        MembershipAssignment.structure_id == structure_id,
    )
    if from_ is not None:
        statement = statement.where(col(MembershipAssignment.end_time) > from_)
    if to is not None:
        statement = statement.where(col(MembershipAssignment.start_time) < to)
    memberships = list((
        await session.execute(
            statement.order_by(col(MembershipAssignment.start_time).asc())
        )
    ).scalars().all())
    return {
        "structure_id": str(structure_id),
        "sessions": [
            {
                "target_type": m.target_type,
                "target_id": str(m.target_id),
                "start_time": m.start_time.isoformat(),
                "end_time": m.end_time.isoformat(),
                "p": m.p,
                "band": m.band,
                "origin": m.origin,
                "components": m.components,
            }
            for m in memberships
        ],
    }


@router.get("/inference/time")
async def get_all_time(
    from_: datetime = Query(alias="from"),
    to: datetime = Query(),
    allocation: Literal["primary", "multi"] = "multi",
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await all_structures_time(
            session, owner_user_id=user.id, start=from_, end=to,
            allocation=allocation,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("/inference/run")
async def run(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    result = await run_inference(session, owner_user_id=user.id)
    await session.commit()
    return result


def _serialize_constraint(constraint: UserConstraint) -> dict:
    return {
        "id": str(constraint.id),
        "constraint_type": constraint.constraint_type,
        "structure_id": (
            str(constraint.structure_id) if constraint.structure_id else None
        ),
        "target_type": constraint.target_type,
        "target_id": str(constraint.target_id) if constraint.target_id else None,
        "payload": constraint.payload,
        "active": constraint.active,
        "created_at": constraint.created_at.isoformat(),
    }


class SensitiveConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    consent: dict[str, bool] = Field(default_factory=dict)


@router.get("/inference/ask-ledger")
async def list_ask_ledger(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Owner-inspectable ask ledger: why it asked, and the budget phase."""
    entries = list((
        await session.execute(
            select(AskLedgerEntry)
            .where(AskLedgerEntry.owner_user_id == user.id)
            .order_by(col(AskLedgerEntry.surfaced_at).desc())
            .limit(200)
        )
    ).scalars().all())
    age = await account_age_days(session, user.id)
    # Honest ask load (BW): cards the user saw in the last 30d --
    # digest members count once, as the one card presented.
    from datetime import UTC, datetime, timedelta

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=30)
    recent = list((
        await session.execute(
            select(AskLedgerEntry).where(
                AskLedgerEntry.owner_user_id == user.id,
                col(AskLedgerEntry.surfaced_at) >= cutoff,
            )
        )
    ).scalars().all())
    return {
        "budget_phase": budget_phase_for_age(age),
        "account_age_days": round(age, 2),
        "ask_load_30d": ask_load_summary(recent),
        "entries": [serialize_ask_entry(e) for e in entries],
    }


@router.get("/inference/sensitive-consent")
async def get_sensitive_consent(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Sensitive inference categories, off by default (AMENDMENTS-1 §4)."""
    return {
        "categories": list(SENSITIVE_CATEGORIES),
        "consent": await sensitive_consent(session, user.id),
    }


@router.put("/inference/sensitive-consent")
async def put_sensitive_consent(
    body: SensitiveConsentRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Explicit owner settings action; never inferred or bundled."""
    try:
        consent = await set_sensitive_consent(session, user.id, body.consent)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await session.commit()
    return {"categories": list(SENSITIVE_CATEGORIES), "consent": consent}


@router.get("/inference/constraints")
async def list_constraints(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """'Rules you taught me' — visible and revocable."""
    constraints = list((
        await session.execute(
            select(UserConstraint)
            .where(
                UserConstraint.owner_user_id == user.id,
                col(UserConstraint.active).is_(True),
            )
            .order_by(col(UserConstraint.created_at).desc())
        )
    ).scalars().all())
    return {"constraints": [_serialize_constraint(c) for c in constraints]}


@router.delete("/inference/constraints/{constraint_id}")
async def delete_constraint(
    constraint_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    constraint = await revoke_constraint(session, user.id, constraint_id)
    if constraint is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Constraint not found")
    await session.commit()
    return _serialize_constraint(constraint)
