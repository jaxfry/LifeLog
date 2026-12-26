"""Mandatory provenance schema for connector observations (megaloop connectors §1.1).

Before this module, ``observation_kind`` was a convention set by some
processors and read by intake, while ``EventEnvelope.data`` stayed a free
dict: a Discord stranger's message and the user's own note were
indistinguishable downstream. Connector events (the ``*.observed.v1``
contracts in :mod:`lifelog_sdk.connectors`) must now carry validated
authorship / observation_kind / sensitivity / identity_keys, and a record
that cannot state its provenance is rejected with named reasons -- never
silently defaulted, because a defaulted ``authorship`` is exactly how
third-party text gets promoted to ``direct_user`` authority.

Legacy contracts (iOS/macOS bare types, ``school.*.observed.v1`` with its
own typed schema) are not gated here; :func:`requires_provenance` is the
single place that decides, so widening the gate later is one edit.
"""

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Authorship = Literal["self", "other", "bot", "system", "unknown"]
ObservationKind = Literal["user_authored", "direct", "reported", "authoritative"]
Sensitivity = Literal["S0", "S1", "S2", "S3"]

AUTHORSHIPS = ("self", "other", "bot", "system", "unknown")
OBSERVATION_KINDS = ("user_authored", "direct", "reported", "authoritative")
SENSITIVITIES = ("S0", "S1", "S2", "S3")
# Design §1.1 kinds, extended with stable per-platform ids (discord_id,
# anilist_id, spotify_id, teams_id): a handle can be renamed or spoofed, the
# platform id is what downstream resolution actually needs. Connectors emit
# the keys their source really has, deliberately inconsistent across
# sources; merging people is downstream's job, never the connector's.
IDENTITY_KINDS = (
    "email",
    "handle",
    "upn",
    "steamid",
    "phone_hash",
    "display_name",
    "discord_id",
    "anilist_id",
    "spotify_id",
    "teams_id",
)

# Connectors emit observations only. A payload carrying one of these keys is
# trying to smuggle an inference past ratification.
FORBIDDEN_CONNECTOR_KEYS = ("obligation", "commitment", "preference", "facet", "facet_label")

_SOURCE_RE = re.compile(r"^com\.lifelog\.[a-z0-9_-]+$")
_PHONE_LIKE_RE = re.compile(r"^\+?[\d\s().-]{7,}$")

REQUIRED_FIELDS = (
    "external_id",
    "occurred_at",
    "start_time",
    "observed_at",
    "source",
    "authorship",
    "observation_kind",
    "sensitivity",
    "identity_keys",
    "deleted",
    "raw_ref",
)


class ProvenanceError(ValueError):
    """A connector event whose provenance is missing or inconsistent."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


class IdentityKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    value: str = Field(min_length=1, max_length=320)


class Provenance(BaseModel):
    """Validated provenance view of one connector event's ``data``."""

    model_config = ConfigDict(extra="allow")

    external_id: str = Field(min_length=1, max_length=500)
    occurred_at: str
    start_time: str
    end_time: str | None = None
    observed_at: str
    source: str
    authorship: Authorship
    observation_kind: ObservationKind
    sensitivity: Sensitivity
    identity_keys: list[IdentityKey] = Field(default_factory=list)
    deleted: bool = False
    raw_ref: str | None = None
    source_timezone: str | None = None
    derived: bool = False
    confidence: float | None = None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def validate_provenance(data: dict[str, Any]) -> Provenance:
    """Validate one event ``data`` dict; raise ProvenanceError listing every fault."""
    if not isinstance(data, dict):
        raise ProvenanceError(["event data is not an object"])
    reasons: list[str] = []

    for field in REQUIRED_FIELDS:
        if field not in data:
            reasons.append(f"missing required provenance field: {field}")
    for key in FORBIDDEN_CONNECTOR_KEYS:
        if key in data:
            reasons.append(f"connector event carries forbidden inference key: {key}")

    external_id = data.get("external_id")
    if "external_id" in data and (not isinstance(external_id, str) or not external_id.strip()):
        reasons.append("external_id must be a non-empty string")

    source = data.get("source")
    if "source" in data and (not isinstance(source, str) or not _SOURCE_RE.match(source)):
        reasons.append("source must be an extension id like com.lifelog.<name>")

    authorship = data.get("authorship")
    if "authorship" in data and authorship not in AUTHORSHIPS:
        reasons.append(f"authorship must be one of {AUTHORSHIPS}, got {authorship!r}")
    kind = data.get("observation_kind")
    if "observation_kind" in data and kind not in OBSERVATION_KINDS:
        reasons.append(f"observation_kind must be one of {OBSERVATION_KINDS}, got {kind!r}")
    if "sensitivity" in data and data.get("sensitivity") not in SENSITIVITIES:
        reasons.append(f"sensitivity must be one of {SENSITIVITIES}, got {data.get('sensitivity')!r}")

    # Cross-field honesty rules. These are the security core: they make the
    # dangerous combinations unrepresentable rather than merely discouraged.
    if kind == "user_authored" and authorship != "self":
        reasons.append("observation_kind=user_authored requires authorship=self")
    if kind == "reported" and authorship == "self":
        reasons.append("observation_kind=reported cannot have authorship=self")
    if kind == "authoritative" and authorship not in ("system", "bot", "unknown"):
        reasons.append("observation_kind=authoritative requires authorship in system/bot/unknown")

    identity_keys = data.get("identity_keys")
    if "identity_keys" in data:
        if not isinstance(identity_keys, list):
            reasons.append("identity_keys must be a list")
        else:
            seen: set[tuple[str, str]] = set()
            for item in identity_keys:
                if not isinstance(item, dict) or set(item) != {"kind", "value"}:
                    reasons.append(f"identity_key must be exactly {{kind, value}}: {item!r}")
                    continue
                k, v = item["kind"], item["value"]
                if k not in IDENTITY_KINDS:
                    reasons.append(f"identity_key kind not allowed: {k!r}")
                if not isinstance(v, str) or not v.strip() or len(v) > 320:
                    reasons.append(f"identity_key value must be a non-empty string: {item!r}")
                    continue
                if k == "phone_hash" and _PHONE_LIKE_RE.match(v.strip()):
                    reasons.append("phone_hash looks like a raw phone number; hash it at the collector")
                if (k, v) in seen:
                    reasons.append(f"duplicate identity_key: {k}={v}")
                seen.add((k, v))

    if "deleted" in data and not isinstance(data["deleted"], bool):
        reasons.append("deleted must be a boolean")
    if "raw_ref" in data and data["raw_ref"] is not None and not isinstance(data["raw_ref"], str):
        reasons.append("raw_ref must be a string or null")

    parsed: dict[str, datetime] = {}
    for field in ("occurred_at", "start_time", "observed_at", "end_time"):
        if field not in data or data[field] is None:
            if field == "end_time":
                continue
            if field in data:
                reasons.append(f"{field} must be an ISO timestamp")
            continue
        moment = _parse_time(data[field])
        if moment is None:
            reasons.append(f"{field} is not a parseable ISO timestamp: {data[field]!r}")
            continue
        # Source time is UTC ISO; a local-naive source (banking posting
        # dates, transit) must say so via source_timezone.
        if moment.tzinfo is None and not data.get("source_timezone"):
            reasons.append(f"{field} is timezone-naive and no source_timezone is stated")
        parsed[field] = moment
    if "start_time" in parsed and "end_time" in parsed:
        try:
            if parsed["end_time"] < parsed["start_time"]:
                reasons.append("end_time is before start_time")
        except TypeError:
            reasons.append("start_time/end_time timezone awareness mismatch")

    if data.get("derived"):
        confidence = data.get("confidence")
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
            reasons.append("derived events must state a numeric confidence")
        elif not 0 <= float(confidence) < 1:
            reasons.append("derived event confidence must be in [0, 1); a derivation is never certain")

    if reasons:
        raise ProvenanceError(reasons)
    return Provenance.model_validate(data)


def validate_connector_event(event: dict[str, Any]) -> Provenance:
    """Validate a full ``{type, data}`` envelope against the provenance schema."""
    if not isinstance(event, dict) or not isinstance(event.get("type"), str) or not event["type"]:
        raise ProvenanceError(["event envelope needs a non-empty type"])
    return validate_provenance(event.get("data") or {})


def partition_valid(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split events into (valid, rejected-with-reasons). Rejection is never silent."""
    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for event in events:
        try:
            validate_connector_event(event)
            valid.append(event)
        except ProvenanceError as exc:
            rejected.append({"event": event, "reasons": exc.reasons})
    return valid, rejected


def authority_for(data: dict[str, Any]) -> tuple[str, list[str]]:
    """Map validated provenance into the claims authority model (§1.1).

    Only ``authorship=self`` + ``user_authored`` can become ``direct_user``;
    third-party text stays ``reported_third_party`` however first-person it
    sounds. Callers should validate first; unknown combinations demote to
    reported rather than promote.
    """
    authorship = data.get("authorship")
    kind = data.get("observation_kind")
    if kind == "user_authored" and authorship == "self":
        return "direct_user", ["user authored this in a source they control"]
    if kind == "authoritative" and authorship in ("system", "bot", "unknown"):
        return "authoritative_record", ["record of fact from the source system"]
    if kind == "direct" and authorship in ("system", "self"):
        return "authoritative_record", ["device/system measurement is a fact; interpretation is downstream"]
    return "reported_third_party", [f"authorship={authorship} observation_kind={kind} is not the user's own assertion"]


def sensitivity_rank(sensitivity: str) -> int:
    return SENSITIVITIES.index(sensitivity) if sensitivity in SENSITIVITIES else len(SENSITIVITIES)


def max_sensitivity(values: list[str]) -> str:
    known = [v for v in values if v in SENSITIVITIES]
    return max(known, key=sensitivity_rank) if known else "S3"


def requires_provenance(event_type: str) -> bool:
    """Whether an event type is gated by this schema at ingestion.

    Connector contracts (registered in lifelog_sdk.connectors) are gated.
    School contracts have their own typed schema; legacy bare types are
    migrated separately. Imported lazily to avoid a cycle.
    """
    from lifelog_sdk.connectors import CONNECTOR_EVENT_TYPES

    return event_type in CONNECTOR_EVENT_TYPES
