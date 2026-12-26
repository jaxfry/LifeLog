"""Real Spotify poller over the OAuth broker token (read-only).

``config.sim_mode=true`` selects the sim fake explicitly; otherwise the
broker-stored ``secrets.access_token`` (refreshed by the runtime before
polling) drives ``lifelog_sdk.oauth_pollers.spotify_poll`` -- 50-play
recently-played window with after-cursor, playlist snapshot revisions.
Poll at least every ~20 minutes or plays can age out of the window
(the poller flags possible loss in its checkpoint). No token is a
visible reconnect error, never synthetic plays.
"""

from typing import Any

from lifelog_sdk.fakes import fake_poll
from lifelog_sdk.oauth_pollers import spotify_poll


async def poll(context: dict[str, Any]) -> dict[str, Any]:
    config = context.get("config") or {}
    if config.get("sim_mode"):
        return fake_poll("spotify", context)
    return spotify_poll(context)
