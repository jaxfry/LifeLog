from enum import StrEnum

from pydantic import BaseModel, Field


class QueryIntent(StrEnum):
    AGGREGATE = "aggregate_or_comparison"
    COMMITMENT = "commitment_or_planning"
    CONTRADICTION = "contradiction_or_coverage"
    DIRECT_EVIDENCE = "direct_evidence"
    ENTITY_GRAPH = "entity_relationship"
    LONGITUDINAL = "longitudinal_synthesis"
    REFLECTIVE = "reflective_or_advice"
    TEMPORAL = "temporal_reconstruction"


class QueryPlan(BaseModel):
    intents: list[QueryIntent]
    retrieval_steps: list[str]
    needs_primary_evidence: bool = True
    needs_deterministic_computation: bool = False
    evidence_budget: int = Field(default=12, ge=1, le=40)
    explanation: str


def plan_query(selected: list[QueryIntent]) -> QueryPlan:
    """Translate the caller's typed intents into capabilities without parsing user language."""
    intents = list(dict.fromkeys(selected)) or [QueryIntent.DIRECT_EVIDENCE]
    steps = ["hybrid_recall"]
    if QueryIntent.TEMPORAL in intents:
        steps.append("time_filtered_evidence")
    if QueryIntent.ENTITY_GRAPH in intents:
        steps.append("owner_scoped_graph")
    if QueryIntent.AGGREGATE in intents:
        steps.append("deterministic_aggregate")
    if QueryIntent.COMMITMENT in intents:
        steps.extend(["current_work", "commitment_state"])
    if QueryIntent.CONTRADICTION in intents:
        steps.append("claim_and_source_history")
    return QueryPlan(
        intents=intents,
        retrieval_steps=steps,
        needs_deterministic_computation=QueryIntent.AGGREGATE in intents,
        evidence_budget=20 if QueryIntent.LONGITUDINAL in intents else 12,
        explanation="Selected intents suggest retrieval steps within the current permissions.",
    )
