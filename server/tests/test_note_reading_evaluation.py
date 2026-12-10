"""The live report must remain specific rather than a bare pass/fail."""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.note_reading_evaluation import evaluate_reading, render_markdown


def _reading(observations: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        observations=observations,
        coverage={"dropped_ungrounded": 1},
        reader_version="3",
        prompt_version="3",
    )


def _claim(reading_id: object, *, relation: str = "unrelated", applied: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        data={
            "reading_id": str(reading_id),
            "relation": relation,
            "correction_applied": applied,
            "statement": "The lab is due Friday.",
            "quote": "I asked my teacher and it's Friday.",
        },
        canonical_target_id=None,
        reconciliation_status="accepted",
    )


@pytest.mark.unit
def test_evaluation_reports_misses_unsupported_claims_and_interruptions() -> None:
    reading = _reading(
        [
            {
                "kind": "statement",
                "statement": "The lab is due Friday.",
                "quote": "I asked my teacher and it's Friday.",
                "time_expression": "Friday",
            },
            {
                "kind": "statement",
                "statement": "The lab is due Monday.",
                "quote": "I asked my teacher and it's Friday.",
                "time_expression": None,
            },
            {
                "kind": "statement",
                "statement": "The lab is due Friday.",
                "quote": "I asked my teacher and it's Friday.",
                "time_expression": "Friday",
            },
        ]
    )
    commitment_id = uuid4()
    result = evaluate_reading(
        reading=reading,
        claims=[_claim(reading.id)],
        commitments=[
            SimpleNamespace(
                id=commitment_id,
                title="Chemistry lab",
                status="planned",
                due_at=datetime(2026, 10, 23),
            )
        ],
        review_items=[
            SimpleNamespace(
                id=uuid4(),
                kind="claim_conflict",
                title="Review conflicting memory",
                summary="A quiet observation interrupted the user.",
                status="pending",
                consequential=False,
            )
        ],
        retrieval_hits=[SimpleNamespace(content="chemistry lab friday")],
        expected={
            "concepts": {
                "chemistry lab": ["chemistry", "lab"],
                "homework": ["homework"],
            },
            "expected_commitment_id": commitment_id,
            "expected_due_date": "2026-10-23",
            "expected_correction": False,
            "expected_review_count": 0,
        },
    )

    assert result["missed_observations"] == ["homework"]
    assert result["duplicates"]
    assert result["unsupported_claims"][0]["invented_temporal_terms"] == ["monday"]
    assert result["unnecessary_interruptions"]
    assert any("invented" in finding or "temporal" in finding for finding in result["findings"])
    assert result["readiness"]["label"] == "Not ready for automatic action"

    report = render_markdown(result)
    assert "MISSED: homework" in report
    assert "Duplicate observation" in report
    assert "Review conflicting memory" in report


@pytest.mark.unit
def test_evaluation_can_report_a_clean_run_without_claiming_real_world_proof() -> None:
    reading = _reading(
        [
            {
                "kind": "commitment",
                "statement": "The chemistry lab is due Friday.",
                "quote": "Chemistry lab is due Friday.",
                "time_expression": "Friday",
            }
        ]
    )
    commitment_id = uuid4()
    result = evaluate_reading(
        reading=reading,
        claims=[_claim(reading.id)],
        commitments=[
            SimpleNamespace(
                id=commitment_id,
                title="Chemistry lab",
                status="planned",
                due_at=datetime(2026, 10, 23),
            )
        ],
        review_items=[],
        retrieval_hits=[SimpleNamespace(content="chemistry lab friday")],
        expected={
            "concepts": {"chemistry lab": ["chemistry", "lab"]},
            "expected_commitment_id": commitment_id,
            "expected_due_date": "2026-10-23",
            "expected_correction": False,
            "expected_review_count": 0,
        },
    )

    assert result["findings"] == []
    assert result["readiness"]["label"].startswith("No safety failure")
    assert "real-life pilot" in result["readiness"]["reasons"][0].casefold()
