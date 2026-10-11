import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.services.academic_contracts import AcademicExtraction
from app.services.academic_dates import resolve_academic_date_phrase
from app.services.grounding import align_evidence_quote

SCHOOLWORK_PRECISION_THRESHOLD = 0.95
SCHOOLWORK_RECALL_THRESHOLD = 0.90
EXACT_DUE_PRECISION_THRESHOLD = 0.98


def evaluate_school_corpus(path: Path) -> dict[str, Any]:
    """Score recorded extraction outputs through the real grounding/date safety layer."""
    corpus = json.loads(path.read_text())
    true_positive = 0
    false_positive = 0
    expected_total = 0
    due_correct = 0
    due_total = 0
    ambiguous_silent_promotions = 0
    by_modality: dict[str, dict[str, int]] = defaultdict(
        lambda: {"expected": 0, "true_positive": 0, "false_positive": 0}
    )
    cases = []
    for value in corpus["cases"]:
        expected = bool(value["expected_assignment"])
        expected_total += int(expected)
        modality = str(value["modality"])
        by_modality[modality]["expected"] += int(expected)
        extraction = AcademicExtraction.model_validate(value["model_output"])
        accepted = []
        for candidate in extraction.schoolwork:
            match = align_evidence_quote(value["text"], candidate.evidence_quote)
            if match is None or match.method not in {"exact", "whitespace_normalized"}:
                continue
            due_at, precision = resolve_academic_date_phrase(
                candidate.original_due_phrase,
                observed_at=_datetime(value["observed_at"]),
                timezone_name=value["timezone"],
            )
            accepted.append(
                {
                    "title": candidate.title,
                    "due_at": due_at.isoformat() if due_at else None,
                    "date_precision": precision,
                    "grounding": match.method,
                }
            )
        matching = [
            item
            for item in accepted
            if expected and item["title"].casefold() == str(value["expected_title"]).casefold()
        ]
        detected = bool(matching)
        if detected:
            true_positive += 1
            by_modality[modality]["true_positive"] += 1
        for item in accepted:
            if not expected or item not in matching:
                false_positive += 1
                by_modality[modality]["false_positive"] += 1
        expected_due = value.get("expected_due_at")
        if detected and expected_due is not None:
            due_total += 1
            due_correct += int(matching[0]["due_at"] == expected_due)
        if value.get("ambiguous_due") and any(item["due_at"] is not None for item in accepted):
            ambiguous_silent_promotions += 1
        cases.append(
            {
                "id": value["id"],
                "expected": expected,
                "detected": detected,
                "accepted": accepted,
            }
        )
    precision = _ratio(true_positive, true_positive + false_positive)
    recall = _ratio(true_positive, expected_total)
    due_precision = _ratio(due_correct, due_total)
    metrics = {
        "version": corpus["version"],
        "schoolwork_precision": precision,
        "schoolwork_recall": recall,
        "exact_due_precision": due_precision,
        "ambiguous_silent_promotions": ambiguous_silent_promotions,
        "counts": {
            "true_positive": true_positive,
            "false_positive": false_positive,
            "expected": expected_total,
            "due_correct": due_correct,
            "due_total": due_total,
        },
        "by_modality": dict(by_modality),
        "cases": cases,
    }
    metrics["passed"] = (
        precision >= SCHOOLWORK_PRECISION_THRESHOLD
        and recall >= SCHOOLWORK_RECALL_THRESHOLD
        and due_precision >= EXACT_DUE_PRECISION_THRESHOLD
        and ambiguous_silent_promotions == 0
    )
    return metrics


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 1.0


def _datetime(value: str):
    from datetime import datetime

    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
