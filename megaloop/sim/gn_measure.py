"""GN fixture timing: prompt/output sizes + call-count arithmetic.

No model calls, no proof smoke. Sizes are measured on synthetic
packets built with the product prompt builders; call counts are
c37 egress anchors (81e350b evidence) with GN cadence/cache
rules applied arithmetically. Latency projection is labelled
projection, not a measured smoke wall.
"""
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "gn-measure-synthetic")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.services.model_layer import (  # noqa: E402
    EvidenceItem,
    ValidationResult,
    build_escalation_prompt,
    build_evidence_packet,
    build_judge_prompt,
    candidates_from_deterministic,
)


def synthetic_packet(items=250, standing=40):
    evidence = [EvidenceItem(
        f"src-{i}", f"Calendar event {i} with a named facet and "
        "enough text to resemble a rendered clip summary line",
        source_kind="calendar", subject_kind="self",
        occurred_at="2027-01-10T09:00") for i in range(items)]
    candidates = candidates_from_deterministic([{
        "id": str(i), "kind": "project", "label": f"Facet {i}",
        "evidence_refs": [f"src-{i}"], "count": 5,
        "source_kinds": ["calendar"], "state": "candidate",
    } for i in range(standing)])
    return build_evidence_packet(evidence, candidates=candidates)


def verdict_json(n, reason_words):
    reason = " ".join(["evidence"] * reason_words)
    return json.dumps({"verdicts": [{
        "kind": "project", "label": f"Facet {i}",
        "verdict": "uncertain", "merge_into": None,
        "reason": reason} for i in range(n)],
        "asks": [], "abstentions": []})


def main():
    packet = synthetic_packet()
    standing = [{"kind": "project", "label": f"Facet {i}",
                 "state": "candidate", "evidence_days": 5,
                 "source_kinds": ["calendar"],
                 "evidence": [f"e{i + 1:04d}"]} for i in range(40)]
    judge = build_judge_prompt(ValidationResult(), packet, standing)
    escalation = build_escalation_prompt(
        [{**s, "first_verdict": "uncertain"} for s in standing[:10]],
        packet)
    out = {
        "synthetic_packet_items": len(packet.items),
        "judge_prompt_bytes_40_standing": len(judge.encode()),
        "escalation_prompt_bytes_10_uncertain_full_packet":
            len(escalation.encode()),
        "verdict_json_bytes_60_reason25w": len(verdict_json(60, 25)),
        "verdict_json_bytes_60_reason10w": len(verdict_json(60, 10)),
        "ask_suppression_calls_80_pile": {"before_chunk25": 4,
                                          "after_chunk40": 2},
        "c37_anchors": {
            "ignorer_escalation_nights_of_14": [12, 13],
            "ignorer_escalation_projected_gn": "~6 (material-growth "
            "cadence halves uncertain re-escalation)",
            "p2_brief_phrasing_calls_of_14": 14,
            "p2_brief_phrasing_gn": "fresh entries only per night; "
            "cached titles do not egress (call count falls only "
            "on stable-set nights, prompt/output shrink nightly)",
            "ask_pipeline_calls_p1_cells": [13, 20],
            "cheap_latency_share_of_wall": "55-80%",
        },
        "projection": "ratified cell wall x0.85 (segment budget "
                      "factor; provider variance dominates the "
                      "residual, c37 ignorer latency +40% at "
                      "fewer tokens)",
    }
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
