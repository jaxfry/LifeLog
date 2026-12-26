"""Fake-only for now: refuses to emit synthetic data unless config.sim_mode=true is explicit.

The OAuth broker (app.services.oauth_broker) can already obtain/store a
read-only Google Calendar token via BYO client id, but no real calendar
poller exists yet; a token alone must never make this emit synthetic
events as if real.
"""

from typing import Any

from lifelog_sdk.connectors import ConnectorConfigError
from lifelog_sdk.fakes import fake_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if not config.get("sim_mode"):
        raise ConnectorConfigError(
            "calendar has no real poller yet (see connectors-design); "
            "set config.sim_mode=true to run the sim fake explicitly"
        )
    return fake_poll("calendar", context)
