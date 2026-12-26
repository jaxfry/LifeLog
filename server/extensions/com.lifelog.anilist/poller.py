"""Real poller: public AniList lists, no credentials. config.sim_mode=true selects the sim fake."""

from typing import Any

from lifelog_sdk.fakes import fake_poll
from lifelog_sdk.public_pollers import anilist_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if config.get("sim_mode"):
        return fake_poll("anilist", context)
    return anilist_poll(context)
