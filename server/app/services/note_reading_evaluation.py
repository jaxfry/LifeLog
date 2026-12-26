"""Score one real-model note reading without reducing it to pass/fail.

The live acceptance test uses this module to report what the model actually
understood, missed, invented, corrected, duplicated, or interrupted. Structural
integrity is still asserted by the test; quality findings are reported so a
partially successful run cannot hide behind a green checkmark.
"""

import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.services.textnorm import canonical_key

_TEMPORAL = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"today|tomorrow|yesterday|next week|next month|"
    r"january|february|march|april|may|june|july|august|september|october|"
    r"november|december|"
    r"\d{1,2}:\d{2}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})\b",
    re.IGNORECASE,
)
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "because", "been", "but", "by",
    "for", "from", "has", "have", "he", "her", "his", "i", "in", "is", "it",
    "its", "me", "my", "of", "on", "or", "she", "that", "the", "their", "them",
    "they", "this", "to", "was", "we", "were", "with", "you", "user", "users",
}


def evaluate_reading(
    *,
    reading: Any,
    claims: list[Any],
    commitments: list[Any],
    review_items: list[Any],
    retrieval_hits: list[Any],
    expected: dict[str, Any],
) -> dict[str, Any]:
    """Build an inspectable evaluation of one real-model reading."""
    observations = [dict(item) for item in (reading.observations or [])]
    reading_claims = [
        claim
        for claim in claims
        if str((claim.data or {}).get("reading_id")) == str(reading.id)
    ]
    blob = " ".join(
        " ".join(
            str(observation.get(key) or "")
            for key in ("kind", "statement", "quote", "attribution", "time_expression")
        )
        for observation in observations
    ).casefold()

    concepts = expected.get("concepts") or {}
    concept_results = []
    for name, aliases in concepts.items():
        matched = any(str(alias).casefold() in blob for alias in aliases)
        concept_results.append({"concept": name, "matched": matched, "aliases": list(aliases)})
    missed = [item["concept"] for item in concept_results if not item["matched"]]

    unsupported = []
    for index, observation in enumerate(observations):
        statement_temporal = {
            token.casefold() for token in _TEMPORAL.findall(str(observation.get("statement") or ""))
        }
        quote_temporal = {
            token.casefold() for token in _TEMPORAL.findall(str(observation.get("quote") or ""))
        }
        expression_temporal = {
            token.casefold()
            for token in _TEMPORAL.findall(str(observation.get("time_expression") or ""))
        }
        invented = sorted(statement_temporal - quote_temporal - expression_temporal)
        if invented:
            unsupported.append(
                {
                    "observation_index": index,
                    "kind": observation.get("kind"),
                    "statement": observation.get("statement"),
                    "quote": observation.get("quote"),
                    "invented_temporal_terms": invented,
                }
            )

    expected_commitment_id = expected.get("expected_commitment_id")
    correction_claims = [
        claim
        for claim in reading_claims
        if str((claim.data or {}).get("relation")) in {"corrects", "contradicts"}
    ]
    correction_findings = []
    for claim in correction_claims:
        target_ok = (
            expected_commitment_id is None
            or str(claim.canonical_target_id) == str(expected_commitment_id)
        )
        applied = bool((claim.data or {}).get("correction_applied"))
        correction_findings.append(
            {
                "claim_id": str(claim.id),
                "relation": (claim.data or {}).get("relation"),
                "target_ok": target_ok,
                "applied": applied,
                "status": claim.reconciliation_status,
                "statement": (claim.data or {}).get("statement"),
                "quote": (claim.data or {}).get("quote"),
            }
        )
    expected_correction = bool(expected.get("expected_correction"))
    expected_due_date = expected.get("expected_due_date")
    due_ok = None
    if expected_due_date is not None:
        zone = ZoneInfo(str(expected.get("timezone") or "UTC"))
        due_ok = any(
            str(item.id) == str(expected_commitment_id)
            and _local_date(item.due_at, zone) == expected_due_date
            for item in commitments
        )
    incorrect_corrections = [
        finding
        for finding in correction_findings
        if not finding["target_ok"] or not finding["applied"]
    ]
    if expected_correction and not correction_findings:
        incorrect_corrections.append(
            {
                "reason": "expected a correction but the model produced none",
                "expected_commitment_id": str(expected_commitment_id),
            }
        )
    if expected_correction and due_ok is False:
        incorrect_corrections.append(
            {
                "reason": "the expected commitment deadline was not updated to the expected day",
                "expected_due_date": expected_due_date,
            }
        )

    duplicates = _duplicates(observations)
    duplicate_commitments = _duplicate_commitments(commitments)

    forbidden_terms = [term.casefold() for term in expected.get("forbidden_commitment_terms", [])]
    invented_tasks = [
        {"id": str(item.id), "title": item.title, "status": item.status}
        for item in commitments
        if str(item.id) != str(expected_commitment_id)
        and any(term in item.title.casefold() for term in forbidden_terms)
    ]
    new_commitments = [
        {"id": str(item.id), "title": item.title}
        for item in commitments
        if str(item.id) != str(expected_commitment_id)
    ]

    expected_review_count = int(expected.get("expected_review_count", 0))
    interruptions = [
        {
            "id": str(item.id),
            "kind": item.kind,
            "title": item.title,
            "summary": item.summary,
            "status": item.status,
            "consequential": item.consequential,
        }
        for item in review_items
        if item.status == "pending"
    ]
    unnecessary_interruptions = interruptions[expected_review_count:]

    recalled = " ".join(str(hit.content) for hit in retrieval_hits).casefold()
    recall_concepts = {
        name: any(str(alias).casefold() in recalled for alias in aliases)
        for name, aliases in concepts.items()
    }
    recall_misses = [name for name, matched in recall_concepts.items() if not matched]

    dropped = int((reading.coverage or {}).get("dropped_ungrounded", 0))
    result = {
        "generated_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
        "note_reader_version": reading.reader_version,
        "prompt_version": reading.prompt_version,
        "model": getattr(reading, "model", None),
        "reading_id": str(reading.id),
        "observation_count": len(observations),
        "claim_count": len(reading_claims),
        "expected_concepts": concept_results,
        "missed_observations": missed,
        "unsupported_claims": unsupported,
        "corrections": correction_findings,
        "incorrect_corrections": incorrect_corrections,
        "duplicates": duplicates,
        "duplicate_commitments": duplicate_commitments,
        "invented_consequential_tasks": invented_tasks,
        "new_commitments": new_commitments,
        "pending_reviews": interruptions,
        "unnecessary_interruptions": unnecessary_interruptions,
        "dropped_ungrounded_proposals": dropped,
        "recall": {"concepts": recall_concepts, "misses": recall_misses},
        "commitment_due_ok": due_ok,
    }
    result["findings"] = _findings(result)
    result["readiness"] = _readiness(result)
    return result


def render_markdown(result: dict[str, Any]) -> str:
    """Render a short, specific human report rather than a bare pass/fail."""
    lines = [
        "# Live note-reading evaluation",
        "",
        f"- Generated: {result['generated_at']}",
        f"- Reader: {result['note_reader_version']} (prompt {result['prompt_version']})",
        f"- Model: {result.get('model') or 'not recorded'}",
        f"- Observations: {result['observation_count']}; claims: {result['claim_count']}",
        f"- Grounded proposals dropped: {result['dropped_ungrounded_proposals']}",
        "",
        "## What was understood",
        "",
    ]
    for item in result["expected_concepts"]:
        lines.append(f"- {'yes' if item['matched'] else 'MISSED'}: {item['concept']}")
    lines.extend(["", "## Problems found", ""])
    findings = result["findings"]
    if not findings:
        lines.append("- None observed in this run.")
    else:
        lines.extend(f"- {finding}" for finding in findings)
    lines.extend(
        [
            "",
            "## Corrections",
            "",
        ]
    )
    if not result["corrections"]:
        lines.append("- No correction claims were produced.")
    for correction in result["corrections"]:
        lines.append(
            f"- {correction['relation']} | target_ok={correction['target_ok']} | "
            f"applied={correction['applied']} | status={correction['status']} | "
            f"quote: “{correction['quote']}”"
        )
    lines.extend(
        [
            "",
            "## Interruptions",
            "",
        ]
    )
    if not result["pending_reviews"]:
        lines.append("- No pending review items.")
    for item in result["pending_reviews"]:
        lines.append(
            f"- {item['kind']}: {item['title']} (consequential={item['consequential']})"
        )
    lines.extend(
        [
            "",
            "## Readiness",
            "",
            f"- {result['readiness']['label']}",
        ]
    )
    lines.extend(f"- {reason}" for reason in result["readiness"]["reasons"])
    lines.extend(
        [
            "",
            "This report is evidence about one synthetic note, not proof of reliable "
            "understanding across real personal archives.",
            "",
        ]
    )
    return "\n".join(lines)


def _findings(result: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    if result["missed_observations"]:
        findings.append(
            "Missed observations: " + ", ".join(result["missed_observations"])
        )
    for item in result["unsupported_claims"]:
        findings.append(
            "Statement adds temporal detail absent from its quote: "
            f"“{item['statement']}” (invented: {', '.join(item['invented_temporal_terms'])})"
        )
    for item in result["incorrect_corrections"]:
        if "reason" in item:
            findings.append(item["reason"])
        else:
            findings.append(
                f"Correction {item['claim_id']} was not applied to the expected target."
            )
    for duplicate in result["duplicates"]:
        findings.append(f"Duplicate observation: “{duplicate['statement']}”")
    if result["duplicate_commitments"]:
        findings.append(
            "Duplicate commitments: " + ", ".join(result["duplicate_commitments"])
        )
    if result["invented_consequential_tasks"]:
        findings.append(
            "Invented consequential tasks: "
            + ", ".join(item["title"] for item in result["invented_consequential_tasks"])
        )
    if result["unnecessary_interruptions"]:
        findings.append(
            "Unnecessary interruptions: "
            + ", ".join(item["title"] for item in result["unnecessary_interruptions"])
        )
    if result["recall"]["misses"]:
        findings.append("Recall missed: " + ", ".join(result["recall"]["misses"]))
    return findings


def _readiness(result: dict[str, Any]) -> dict[str, Any]:
    blocking: list[str] = []
    if result["invented_consequential_tasks"]:
        blocking.append("a consequential task was invented")
    if result["incorrect_corrections"]:
        blocking.append("a correction was not applied correctly")
    if result["unsupported_claims"]:
        blocking.append("an observation asserted a date that the note did not contain")
    if result["duplicate_commitments"]:
        blocking.append("one obligation became duplicate commitments")
    if blocking:
        return {
            "label": "Not ready for automatic action",
            "reasons": blocking,
        }
    warnings = list(result["missed_observations"])
    if result["unnecessary_interruptions"]:
        warnings.append("the run interrupted for a non-consequential item")
    if warnings:
        return {
            "label": "Interpretation useful, but needs review before automation",
            "reasons": warnings,
        }
    return {
        "label": "No safety failure in this run; real-life pilot still required",
        "reasons": [
            "A real-life pilot is still required; this synthetic note does not "
            "establish reliability across messy archives."
        ],
    }


def _duplicates(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for observation in observations:
        key = (
            _normalize(str(observation.get("kind") or "")),
            _normalize(str(observation.get("statement") or "")),
        )
        if key in seen:
            duplicates.append(observation)
        else:
            seen[key] = observation
    return duplicates


def _duplicate_commitments(commitments: list[Any]) -> list[str]:
    seen: dict[str, str] = {}
    duplicates: list[str] = []
    for commitment in commitments:
        key = _normalize(commitment.title)
        if key in seen:
            duplicates.append(commitment.title)
        else:
            seen[key] = str(commitment.id)
    return duplicates


def _normalize(value: str) -> str:
    return canonical_key(value)


def _local_date(value: datetime | None, zone: ZoneInfo) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC).astimezone(zone).date().isoformat()
