"""Real Google Calendar poller over the OAuth broker token (read-only).

``config.sim_mode=true`` selects the sim fake explicitly; otherwise the
broker-stored ``secrets.access_token`` (refreshed by the runtime before
polling) drives ``lifelog_sdk.oauth_pollers.calendar_poll`` -- per-
calendar syncToken, changed-only, cancellation tombstones. No token is
a visible reconnect error, never synthetic events.
"""

from typing import Any

from lifelog_sdk.fakes import fake_poll
from lifelog_sdk.oauth_pollers import calendar_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if config.get("sim_mode"):
        return fake_poll("calendar", context)
    return calendar_poll(context)
