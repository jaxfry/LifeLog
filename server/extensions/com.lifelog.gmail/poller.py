"""Real Gmail poller over the OAuth broker token (read-only).

``config.sim_mode=true`` selects the sim fake explicitly; otherwise the
broker-stored ``secrets.access_token`` (refreshed by the runtime before
polling) drives ``lifelog_sdk.oauth_pollers.gmail_poll`` -- historyId
incremental, changed-only, tombstones. No token is a visible
reconnect error, never synthetic mail.
"""

from typing import Any

from lifelog_sdk.fakes import fake_poll
from lifelog_sdk.oauth_pollers import gmail_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if config.get("sim_mode"):
        return fake_poll("gmail", context)
    return gmail_poll(context)
