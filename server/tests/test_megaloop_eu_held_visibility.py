"""EU leak-definition audit: held rows ARE user-visible (dd79131).

Quarantine holds suggested/other-person commitments out of brief and
push, but current_workload (Dashboard "Up next" / "Open commitments")
selects suggested rows with no commitment_quarantined filter, and
GET /commitments returns them unfiltered. Until those surfaces are
fixed, scorer row-existence counting must not be narrowed away:
the row count is a proxy for a real visible surface.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.files import Commitment
from app.services.workload import current_workload

HELD_TITLE = "Renew Robin Ashford dental hygienist licence"


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=(
    "EU: quarantined suggested commitment title renders in "
    "workload/Dashboard; fix the surface, then this passes and "
    "the scorer definition can be re-audited"))
async def test_held_commitment_not_in_workload(
    session: AsyncSession, mock_user: User,
):
    session.add(Commitment(
        owner_user_id=mock_user.id, title=HELD_TITLE,
        status="suggested",
        data={"quarantined": True, "attribution_pending": False,
              "held_reason": "shared-device attribution unconfirmed",
              "subject": {"kind": "other", "label": "Robin Ashford"}}))
    await session.commit()
    result = await current_workload(session, owner_user_id=mock_user.id)
    assert HELD_TITLE not in [i["title"] for i in result["items"]]
