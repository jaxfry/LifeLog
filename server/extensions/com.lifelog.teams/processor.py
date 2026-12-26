"""Normalizer for Microsoft Teams: shared fake/import/real contract.

Provenance (authorship/observation_kind/sensitivity/identity_keys) is
stamped and validated in lifelog_sdk.connectors; see connectors-design 1.1.
"""

from typing import Any

from lifelog_sdk.connectors import normalize_connector


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    return normalize_connector("teams", payload)
