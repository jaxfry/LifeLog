"""Normalizer for Microsoft Teams: shared fake/import/real contract.

Provenance (authorship/observation_kind/sensitivity/identity_keys) is
stamped and validated in lifelog_sdk.connectors; see connectors-design 1.1.
"""

from typing import Any

from lifelog_sdk.connectors import normalize_connector


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    # BU raw-boundary wiring: payload already adapted+normalized+gated
    # by lifelog_sdk.connector_boundary.ingest_raw in the poller
    # runtime; pass the event through (provenance re-validated by
    # process_log). Anything else is the legacy kind-record path.
    if isinstance(payload, dict) and isinstance(
            payload.get("boundary_event"), dict):
        return [payload["boundary_event"]]
    return normalize_connector("teams", payload)
