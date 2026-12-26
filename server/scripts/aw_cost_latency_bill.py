"""AW proof debt 2: measured cost/latency bill from a sim run directory.

Reads harness2 artifacts (``<persona>-briefs.json`` + ``<persona>-score.json``)
and emits, per persona and pooled:

- brief tokens (p50/p95/max) and brief latency ms (p50/p95/p99/max),
  as recorded by the harness client (note: c5 ran 3 streams contended);
- ingest volume/day, clips/day, inference runs/day;
- structures proposed vs correct (facet tp sum) and proposed precision;
- interpretation shadow cost: the sim LLM is a deterministic stand-in, so
  actual LLM spend in-sim is $0. The bill therefore shadow-prices the
  measured interpretation surface at the repo's own tier anchors
  (app/services/cost_controls.py TIER_RATES): each clip that reaches
  interpretation carries the fixed prompt overhead the code itself
  estimates (INTERPRETATION_INSTRUCTIONS + Interpretation JSON schema +
  4096 tool-schema allowance, see incremental.py estimated_input) plus
  evidence text. Evidence/output token sizes are explicit assumptions
  (flags), so the bill is a sensitivity table, not a point claim.
- cost per correct structure = shadow interpretation cost / facet tp.

Usage:
    python scripts/aw_cost_latency_bill.py <sim-run-dir> [--json out.json]
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

# Repo tier anchors, USD per 1M tokens (in, out) — cost_controls.TIER_RATES.
TIER_RATES = {"cheap": (0.10, 0.40), "mid": (0.50, 2.00),
              "frontier": (2.00, 10.00), "embedding": (0.02, 0.0)}
# Measured 2026-12-26 (AW) with app.services.ai.count_tokens (tiktoken):
# INTERPRETATION_INSTRUCTIONS + Interpretation.model_json_schema().
# Re-measure if either changes; override with --fixed-overhead-tokens.
MEASURED_FIXED_OVERHEAD_TOKENS = 2056 + 3345 + 4096  # = 9497


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


def persona_bill(run_dir: Path, stem: str, args: argparse.Namespace) -> dict:
    briefs = json.loads((run_dir / f"{stem}-briefs.json").read_text())
    score = json.loads((run_dir / f"{stem}-score.json").read_text())
    days = score["days"]
    tokens = [b["tokens_est"] for b in briefs if b.get("status") == 200]
    latency = [b["latency_ms"] for b in briefs if b.get("status") == 200]
    ingest = score["ingest"]
    events = sum(v for k, v in ingest.items()
                 if k.startswith("ingest_") and k.endswith("_events"))
    clips = ingest.get("clip_status_201", 0)
    inference = score["inference"]
    facets = ("role", "project", "routine", "place", "people")
    tp = sum(inference[f]["tp"] for f in facets)
    fp = sum(inference[f]["fp"] for f in facets)
    proposed = inference["proposed_total"]

    # Shadow interpretation cost: one interpretation run per accepted clip
    # (upper bound; coalescing only lowers it). Input = fixed overhead +
    # evidence; output = assumed structured-output size.
    in_tok = clips * (args.fixed_overhead_tokens + args.evidence_tokens)
    out_tok = clips * args.output_tokens
    shadow = {}
    for tier, (rate_in, rate_out) in TIER_RATES.items():
        if tier == "embedding":
            continue
        total = (in_tok * rate_in + out_tok * rate_out) / 1_000_000
        shadow[tier] = {
            "total_30d_usd": round(total, 4),
            "per_day_usd": round(total / days, 4),
            "per_month_usd": round(total / days * 30.44, 4),
            "per_correct_structure_usd": round(total / tp, 4) if tp else None,
            "per_proposed_structure_usd": round(total / proposed, 4)
            if proposed else None,
        }
    return {
        "persona": stem, "days": days,
        "brief_tokens": {"n": len(tokens), "p50": pct(tokens, 0.5),
                         "p95": pct(tokens, 0.95), "max": max(tokens),
                         "mean": round(statistics.mean(tokens), 1)},
        "brief_latency_ms": {"n": len(latency),
                             "p50": round(pct(latency, 0.5), 1),
                             "p95": round(pct(latency, 0.95), 1),
                             "p99": round(pct(latency, 0.99), 1),
                             "max": round(max(latency), 1)},
        "ingest_events_per_day": round(events / days, 1),
        "clips_per_day": round(clips / days, 2),
        "inference_runs_per_day": round(
            ingest.get("inference_run_200", 0) / days, 2),
        "structures": {"proposed": proposed, "correct_tp": tp, "fp": fp,
                       "proposed_precision": inference["proposed_precision"]},
        "interpretation_shadow": shadow,
        "wall_seconds": score.get("wall_seconds"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--fixed-overhead-tokens", type=int,
                        default=MEASURED_FIXED_OVERHEAD_TOKENS,
                        help="instructions+schema+4096 tool allowance")
    parser.add_argument("--evidence-tokens", type=int, default=600,
                        help="assumed evidence bundle tokens per clip")
    parser.add_argument("--output-tokens", type=int, default=800,
                        help="assumed structured output tokens per clip")
    args = parser.parse_args()
    if args.fixed_overhead_tokens is None:
        print("set --fixed-overhead-tokens (measured instructions+schema"
              "+4096); see AW.md", file=sys.stderr)
        return 2
    stems = sorted(p.name.removesuffix("-score.json")
                   for p in args.run_dir.glob("*-score.json"))
    if not stems:
        print(f"no *-score.json in {args.run_dir}", file=sys.stderr)
        return 2
    bills = [persona_bill(args.run_dir, stem, args) for stem in stems]
    pooled_tokens = [b["brief_tokens"]["p50"] for b in bills]
    summary = {
        "run_dir": str(args.run_dir),
        "assumptions": {
            "fixed_overhead_tokens_per_clip": args.fixed_overhead_tokens,
            "evidence_tokens_per_clip": args.evidence_tokens,
            "output_tokens_per_clip": args.output_tokens,
            "interpretation_runs": "1 per accepted clip (upper bound)",
            "sim_llm_actual_spend_usd": 0,
            "tier_rates_usd_per_1m": TIER_RATES,
        },
        "personas": bills,
        "brief_tokens_p50_range": [min(pooled_tokens), max(pooled_tokens)],
    }
    print(f"{'persona':<16} {'tok p50/p95/max':<18} {'lat ms p50/p95/p99':<22}"
          f" {'clips/d':<8} {'tp/prop':<9} {'cheap $/mo':<11} {'$/correct'}")
    for b in bills:
        bt, bl, st = b["brief_tokens"], b["brief_latency_ms"], b["structures"]
        cheap = b["interpretation_shadow"]["cheap"]
        print(f"{b['persona']:<16} "
              f"{bt['p50']:.0f}/{bt['p95']:.0f}/{bt['max']:<7.0f} "
              f"{bl['p50']:.0f}/{bl['p95']:.0f}/{bl['p99']:<8.0f} "
              f"{b['clips_per_day']:<8} "
              f"{st['correct_tp']}/{st['proposed']:<7} "
              f"{cheap['per_month_usd']:<11} "
              f"{cheap['per_correct_structure_usd']}")
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2))
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
