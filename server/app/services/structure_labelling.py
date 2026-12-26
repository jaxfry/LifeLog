"""Model-labelling interface for value-gate passers (lane AQ).

AMENDMENTS-1 agency map: *model proposes meaning, code scores/gates,
user ratifies.* Labelling a cluster (is this a job, a project, a
routine? what is it called?) is meaning, so a model may propose it —
but only for structures that already passed the deterministic value
gate (proposed state, existence over threshold, label quality over
the gate, not sensitive, not user-named), only as a label refinement
on the proposal card, and never as existence evidence, a kind
override, or ratification. A model-proposed different kind lands as
the card's runner-up choice; the user still picks.

No live model is wired here: ``run_labelling(structure, None)`` is
the deterministic fallback (the existing keyword/structural label
stands, byte-identical behaviour). A real adapter must be injected
by a caller that has owner consent for the provider, a cost cap, and
the sensitive-category screen — the request deliberately carries
only what the proposal card already shows (label, kind distribution,
evidence day count, source kinds), never titles, tokens, or evidence
text. Any labeller failure or invalid result falls back silently to
the deterministic label; a broken provider must never block an ask.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.models.inference import InferredStructure
from app.services.amendments import (
    LABEL_GATE_MIN,
    propose_threshold_for,
    sensitive_category_for,
)

ALLOWED_KINDS = frozenset({
    "employment", "education", "client", "course", "project",
    "routine", "place", "household", "person", "person_circle",
    "recurring_context",
})
MAX_LABEL_CHARS = 80
LABELLING_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class LabellingRequest:
    """Content-minimal labelling ask: card-visible fields only."""

    structure_id: str
    kind: str
    label: str
    label_confidence: float
    existence_confidence: float
    evidence_day_count: int
    source_kinds: tuple[str, ...]
    kind_distribution: dict


@dataclass(frozen=True)
class LabellingResult:
    kind: str
    label: str
    label_confidence: float
    rationale: str = ""


Labeller = Callable[
    [LabellingRequest],
    "LabellingResult | Awaitable[LabellingResult | None] | None",
]


def labelling_request(
    structure: InferredStructure,
) -> LabellingRequest | None:
    """Request iff the structure passed the deterministic value gate."""
    pattern = structure.pattern or {}
    if structure.state != "proposed":
        return None
    if structure.label_source == "user":
        return None  # the user's name is never model-rewritten
    if pattern.get("sensitive_category") or sensitive_category_for(
            structure.kind, structure.label):
        return None  # sensitive categories never leave for labelling
    if structure.existence_confidence < propose_threshold_for(
            structure.kind):
        return None
    quality = pattern.get("label_quality")
    if quality is not None and float(quality) < LABEL_GATE_MIN:
        return None
    return LabellingRequest(
        structure_id=str(structure.id),
        kind=structure.kind,
        label=structure.label,
        label_confidence=structure.label_confidence,
        existence_confidence=structure.existence_confidence,
        evidence_day_count=structure.evidence_day_count,
        source_kinds=tuple(structure.source_kinds or []),
        kind_distribution=dict(pattern.get("kind_distribution") or {}),
    )


def apply_labelling_result(
    structure: InferredStructure, result: LabellingResult | None,
) -> bool:
    """Validate + apply a model label. Returns True iff applied.

    Existence confidence, state, and kind are never touched: kind
    disagreement becomes the card's runner-up, so the consequential
    choice stays with the user (§6.3).
    """
    if result is None:
        return False
    label = " ".join(str(result.label or "").split())
    if result.kind not in ALLOWED_KINDS:
        return False
    if not (2 <= len(label) <= MAX_LABEL_CHARS):
        return False
    if not (0.0 <= float(result.label_confidence) <= 1.0):
        return False
    pattern = dict(structure.pattern or {})
    pattern["model_labelling"] = {
        "kind": result.kind,
        "label_confidence": round(float(result.label_confidence), 4),
        "rationale": str(result.rationale or "")[:280],
    }
    if result.kind != structure.kind:
        pattern["runner_up_kind"] = result.kind
    structure.pattern = pattern
    structure.label = label
    structure.label_source = "llm"
    structure.label_confidence = round(float(result.label_confidence), 4)
    return True


async def run_labelling(
    structure: InferredStructure,
    labeller: Labeller | None,
    *,
    timeout: float = LABELLING_TIMEOUT_SECONDS,
) -> bool:
    """Ask the injected labeller; deterministic fallback on any failure."""
    if labeller is None:
        return False
    request = labelling_request(structure)
    if request is None:
        return False
    try:
        outcome = labeller(request)
        if inspect.isawaitable(outcome):
            outcome = await asyncio.wait_for(outcome, timeout=timeout)
    except Exception:
        return False
    return apply_labelling_result(structure, outcome)
