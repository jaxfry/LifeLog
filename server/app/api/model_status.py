"""CC: model enablement/status surface (read-only, no model call).

Deliberately no "test connection" endpoint: a ping would either fake
success (config-only) or spend/egress on a synthetic call. Status says
what is configured, what actually ran, and what left; the first real
scheduled run is the proof, and ``ever_succeeded`` says whether it has
happened yet.
"""

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.model_status import model_status

router = APIRouter()


@router.get("/model/status")
@limiter.limit("60/minute")
async def get_model_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return await model_status(session, user.id)
