"""Fake-only for now: refuses to emit synthetic data unless config.sim_mode=true is explicit."""

from typing import Any

from lifelog_sdk.connectors import ConnectorConfigError
from lifelog_sdk.fakes import fake_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if not config.get("sim_mode"):
        raise ConnectorConfigError(
            "banking has no real poller yet (see connectors-design); "
            "set config.sim_mode=true to run the sim fake explicitly"
        )
    return fake_poll("banking", context)
