"""Optional, explicitly composed contributions to universal planning inputs."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass
class PlanningInputs:
    busy: list[tuple[datetime, datetime]] = field(default_factory=list)
    estimates: dict[uuid.UUID, int] = field(default_factory=dict)
    revisions: dict[str, str | None] = field(default_factory=dict)


Contributor = Callable[
    [AsyncSession, uuid.UUID, datetime, datetime, uuid.UUID | None], Awaitable[PlanningInputs]
]
contributors: tuple[Contributor, ...] = ()


async def collect_inputs(
    session: AsyncSession, owner_user_id: uuid.UUID, start_at: datetime,
    end_at: datetime, area_id: uuid.UUID | None,
) -> PlanningInputs:
    combined = PlanningInputs()
    for contributor in contributors:
        value = await contributor(session, owner_user_id, start_at, end_at, area_id)
        combined.busy.extend(value.busy)
        combined.estimates.update(value.estimates)
        combined.revisions.update(value.revisions)
    return combined
