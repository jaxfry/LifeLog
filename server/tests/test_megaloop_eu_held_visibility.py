"""EU leak-definition audit pin, flipped by ET+EV (integration-32).

At dd79131 held rows rendered in current_workload (Dashboard
"Up next" / "Open commitments") and GET /commitments, so EU kept
the scorer definition unnarrowed and this test was xfail-strict.
ET+EV shut those surfaces (count-only held prompt instead), so
the marker is dropped and the assertion now passes for real.
The scorer definition itself stays unnarrowed until a re-audit
proves invisibility on every surface.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.files import Commitment
from app.services.workload import current_workload

HELD_TITLE = "Renew Robin Ashford dental hygienist licence"


@pytest.mark.asyncio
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
    # Count-only honesty: held, not vanished (integration-32).
    assert result["held_commitments_count"] == 1
