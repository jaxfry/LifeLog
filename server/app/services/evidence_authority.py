"""Separate interpretation confidence from evidence authority and factual confidence.

The model reports how sure it is that it read the words correctly. That is not
evidence authority and it is not a factual conclusion. This module computes the
latter two deterministically so policy decisions never depend on a model's
self-reported certainty.
"""

from dataclasses import dataclass
from typing import Any

DIRECT_USER = "direct_user"
REPORTED_THIRD_PARTY = "reported_third_party"
MODEL_INFERENCE = "model_inference"
AUTHORITATIVE_RECORD = "authoritative_record"

_AUTHORITY_WEIGHTS = {
    DIRECT_USER: 1.0,
    REPORTED_THIRD_PARTY: 0.83,
    MODEL_INFERENCE: 0.6,
    AUTHORITATIVE_RECORD: 1.0,
}

_MODALITY_WEIGHTS = {
    "asserted": 1.0,
    "reported": 1.0,
    "planned": 0.95,
    "requested": 0.95,
    "possible": 0.75,
    "uncertain": 0.65,
    "inferred": 0.6,
}

_SELF_ATTRIBUTIONS = {"", "i", "me", "my", "self", "user"}


@dataclass(frozen=True)
class EvidenceAuthority:
    """Deterministic authority assessment for one grounded observation."""

    authority_class: str
    weight: float
    reasons: tuple[str, ...]


def assess_reading_authority(
    observation: dict[str, Any], *, source_authorship: str = "user",
) -> EvidenceAuthority:
    """Rate evidence authority without asking the interpreting model.

    ``source_authorship`` is route-determined provenance (see
    ``capture_text_provenance``): text an agent/source saved is never
    ``direct_user``, even when written in the first person.
    """
    modality = str(observation.get("modality") or "asserted").casefold()
    attribution = str(observation.get("attribution") or "").strip()
    reasons: list[str] = []

    if source_authorship != "user" and modality != "inferred":
        authority_class = REPORTED_THIRD_PARTY
        reasons.append(
            "The text was saved by an agent or external source, not "
            "authored directly by the user; it is source evidence.")
    elif modality == "inferred":
        authority_class = MODEL_INFERENCE
        reasons.append("The reader inferred this rather than quoting a direct claim.")
    elif modality == "reported" or attribution.casefold() not in _SELF_ATTRIBUTIONS:
        authority_class = REPORTED_THIRD_PARTY
        reasons.append("The user reported an external claim rather than asserting it directly.")
        if attribution:
            reasons.append(f"Attribution: {attribution[:200]}.")
    else:
        authority_class = DIRECT_USER
        reasons.append("The user authored the claim directly in the captured note.")

    return EvidenceAuthority(
        authority_class=authority_class,
        weight=_AUTHORITY_WEIGHTS[authority_class],
        reasons=tuple(reasons),
    )


def conclusion_confidence(
    interpretation_confidence: float,
    authority: EvidenceAuthority,
    *,
    modality: str = "asserted",
    grounding_exact: bool = True,
) -> float:
    """Compute factual confidence from reading confidence and evidence authority.

    This deliberately cannot exceed interpretation confidence or authority. A
    perfectly read report about someone else's claim remains a report.
    """
    interpretation = _clamp(interpretation_confidence)
    modality_weight = _MODALITY_WEIGHTS.get(str(modality).casefold(), 0.65)
    grounding_weight = 1.0 if grounding_exact else 0.98
    return round(
        _clamp(interpretation * authority.weight * modality_weight * grounding_weight),
        4,
    )


def claim_conclusion_confidence(claim: Any) -> float:
    """Return the factual confidence used for reconciliation decisions.

    Legacy claims created before the split retain their existing behavior by
    falling back to ``quality_score``.
    """
    value = getattr(claim, "conclusion_confidence", None)
    if value is not None:
        return _clamp(float(value))
    data = getattr(claim, "data", None) or {}
    stored = data.get("conclusion_confidence")
    if stored is not None:
        return _clamp(float(stored))
    return _clamp(float(getattr(claim, "quality_score", None) or 0.0))


def claim_interpretation_confidence(claim: Any) -> float:
    """Return the model's reading confidence, independent of factual authority."""
    value = getattr(claim, "interpretation_confidence", None)
    if value is not None:
        return _clamp(float(value))
    legacy = getattr(claim, "extraction_confidence", None)
    if legacy is not None:
        return _clamp(float(legacy))
    data = getattr(claim, "data", None) or {}
    return _clamp(float(data.get("interpretation_confidence") or 0.0))


def claim_evidence_authority(claim: Any) -> float:
    """Return the deterministic evidence-authority weight for a claim."""
    value = getattr(claim, "evidence_authority", None)
    if value is not None:
        return _clamp(float(value))
    data = getattr(claim, "data", None) or {}
    stored = data.get("evidence_authority")
    return _clamp(float(stored)) if stored is not None else 1.0


def claim_authority_class(claim: Any) -> str:
    value = getattr(claim, "authority_class", None)
    if value:
        return str(value)
    data = getattr(claim, "data", None) or {}
    return str(data.get("authority_class") or DIRECT_USER)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))
