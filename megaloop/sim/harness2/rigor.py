#!/usr/bin/env python3
"""Cycle-6 rigor matrix runner + aggregator (evidence debt).

Matrix (all 30d seed 42 unless noted; c5 seed-42 typical is the
multi-seed baseline cell, not re-run):
  multiseed   seeds 7,123 x5 personas, typical/typical
  fluent_bad  seed42 x5, profile fluent_bad, typical actor
  ignorer     seed42 x5        hostile  seed42 x5
  rubberstamp seed42 x3 (p1,p2,p4)   tired seed42 x3 (p1,p2,p4)
  shared      seed42 x3 (p1,p4,p5), --faults shared_device
  churn       365d seed42 p3+p5, --churn (R14 ask-decay)

Run:  <venv>/python -m harness2.rigor run --server <snapshot> --streams 4
      (resumable: cells with a score.json are skipped; churn cells are
      scheduled first as the long pole)
Agg:  python3 -m harness2.rigor aggregate   -> runs/c6-aggregate.{json,md}
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parent.parent
RUNS = SIM_DIR / "runs"
START = date(2027, 1, 4)
PERSONAS = ["p1-student", "p2-nurse", "p3-freelancer", "p4-parent", "p5-retiree"]


def cells() -> list[dict]:
    out = []
    # churn first (long pole)
    for p in ("p3-freelancer", "p5-retiree"):
        out.append(dict(cell="churn", persona=p, days=365, seed=42,
                        actor="typical", profile="typical", churn=True,
                        out="c6-churn-365d"))
    for seed in (7, 123):
        for p in PERSONAS:
            out.append(dict(cell=f"multiseed-s{seed}", persona=p, days=30,
                            seed=seed, actor="typical", profile="typical",
                            out=f"c6-30d-typical-s{seed}"))
    for p in PERSONAS:
        out.append(dict(cell="fluent_bad", persona=p, days=30, seed=42,
                        actor="typical", profile="fluent_bad",
                        out="c6-30d-fluentbad"))
    for actor in ("ignorer", "hostile"):
        for p in PERSONAS:
            out.append(dict(cell=actor, persona=p, days=30, seed=42,
                            actor=actor, profile="typical",
                            out=f"c6-30d-{actor}"))
    for actor in ("rubberstamp", "tired"):
        for p in ("p1-student", "p2-nurse", "p4-parent"):
            out.append(dict(cell=actor, persona=p, days=30, seed=42,
                            actor=actor, profile="typical",
                            out=f"c6-30d-{actor}"))
    for p in ("p1-student", "p4-parent", "p5-retiree"):
        out.append(dict(cell="shared", persona=p, days=30, seed=42,
                        actor="typical", profile="typical",
                        faults="shared_device", out="c6-30d-shared"))
    # Interleave non-churn cells round-robin by cell type: under shared-VM
    # contention a partial matrix then still covers every evidence type.
    head, rest = out[:2], out[2:]
    by_cell: dict[str, list[dict]] = {}
    for c in rest:
        by_cell.setdefault(c["cell"], []).append(c)
    interleaved = []
    while any(by_cell.values()):
        for cell in list(by_cell):
            if by_cell[cell]:
                interleaved.append(by_cell[cell].pop(0))
    return head + interleaved


def smoke_cells(arm: str, personas, *, seeds=(42,), model_on="fake"):
    """EI smoke-arm cells (<=2 cells x 14d enforced in arms.py).

    Multi-seed option: seeds=(7,) for the seed-7 turn, or
    seeds=(42, 7) with one persona. Returns rigor cell dicts the
    manager can pass to run_cell / --select-style scheduling."""
    from harness2 import arms as arms_mod
    out = []
    for cell in arms_mod.smoke_cells(arm, personas, seeds=seeds,
                                     model_on=model_on):
        out.append(dict(
            cell=f"smoke-{arm}-s{cell['seed']}",
            persona=cell["persona"], days=cell["days"],
            seed=cell["seed"], actor=cell["actor"],
            profile=cell["profile"], arm=arm,
            ratification=cell["ratification"],
            model_on=cell["model_on"],
            caps_scale=cell.get("caps_scale"),
            faults=",".join(cell["faults"]) if cell["faults"] else None,
            out=f"smoke-{arm}-s{cell['seed']}"))
    return out


def run_cell(c: dict, server: str, python: str) -> tuple[dict, int]:
    out_dir = RUNS / c["out"]
    score = out_dir / f"{c['persona']}-score.json"
    if score.exists():
        print(f"SKIP {c['cell']} {c['persona']} (score exists)", flush=True)
        return c, 0
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [python, "-m", "harness2.runner", "persona",
           "--persona", c["persona"], "--days", str(c["days"]),
           "--seed", str(c["seed"]), "--actor", c["actor"],
           "--profile", c["profile"], "--server", server,
           "--out", str(out_dir)]
    if c.get("faults"):
        cmd += ["--faults", c["faults"]]
    if c.get("churn"):
        cmd.append("--churn")
    if c.get("arm"):
        cmd += ["--arm", c["arm"]]
    if c.get("ratification"):
        cmd += ["--ratification", c["ratification"]]
    if c.get("model_on"):
        cmd += ["--model-on", c["model_on"]]
    if c.get("caps_scale"):
        cmd += ["--caps-scale", f"{c['caps_scale']:g}"]
    log = RUNS / f"c6-{c['cell']}-{c['persona']}.log"
    print(f"START {c['cell']} {c['persona']} {time.strftime('%H:%M:%S')}", flush=True)
    t0 = time.time()
    with open(log, "w") as fh:
        rc = subprocess.run(cmd, cwd=SIM_DIR, stdout=fh,
                            stderr=subprocess.STDOUT).returncode
    print(f"DONE {c['cell']} {c['persona']} rc={rc} "
          f"{time.time() - t0:.0f}s {time.strftime('%H:%M:%S')}", flush=True)
    return c, rc


def cmd_run(args) -> int:
    todo = cells()
    if args.only:
        todo = [c for c in todo if c["cell"] in args.only.split(",")]
    if getattr(args, "select", None):
        # Preserve select order: caller prioritises (cheap/essential
        # cells first under contention); resumable skips still apply.
        want = [tuple(x.split(":", 1)) for x in args.select.split(",")]
        by_key = {(c["cell"], c["persona"]): c for c in todo}
        todo = [by_key[k] for k in want if k in by_key]
    print(f"{len(todo)} cells, {args.streams} streams, server {args.server}")
    with ThreadPoolExecutor(max_workers=args.streams) as ex:
        results = list(ex.map(lambda c: run_cell(c, args.server, args.python), todo))
    bad = [(c["cell"], c["persona"], rc) for c, rc in results if rc != 0]
    print("FAILED:", bad if bad else "none")
    return 1 if bad else 0


# ---- aggregation --------------------------------------------------------

def load(out: str, persona: str) -> dict | None:
    d = RUNS / out
    sf, ef, bf = (d / f"{persona}-score.json", d / f"{persona}-evidence.json",
                  d / f"{persona}-briefs.json")
    if not sf.exists():
        return None
    r = {"score": json.loads(sf.read_text())}
    r["evidence"] = json.loads(ef.read_text()) if ef.exists() else {}
    r["briefs"] = json.loads(bf.read_text()) if bf.exists() else []
    return r


def headline(s: dict) -> dict:
    inf, ob, br = s["inference"], s["obligations"], s["brief"]
    return {
        "f1": {k: inf[k]["f1"] for k in ("role", "project", "people", "routine", "place")},
        "proposed_precision": inf["proposed_precision"],
        "structures": inf.get("structures_by_state"),
        "wrong_merges": len(inf["wrong_merges"]),
        "ob_P": ob["precision"], "ob_R": ob["recall"], "ob_effR": ob.get("effective_recall"),
        "misdated": ob["misdated"], "duplicates": ob["duplicates"],
        "hallucinated": len(ob["hallucinated_or_stranger"]),
        "silent_s1": s["silent_failures"]["s1"], "silent_s2": s["silent_failures"]["s2"],
        "silent_by_type": s["silent_failures"]["by_type"],
        "brief_due_named_recall": br.get("due_named_only_recall"),
        "brief_counted_surfaced": br.get("due_counted_surfaced_num"),
        "brief_counted_timely": br.get("due_counted_timely_num"),
        "brief_due_recall_legacy": br["due_today_tomorrow_recall"],
        "brief_tokens_median": br["tokens_median"],
        "admin_median": s["admin"]["minutes_per_day_median"],
        "inbox_pending_final": s["admin"]["inbox_pending_final"],
        "inbox_front_cards": s["admin"].get("inbox_front_cards"),
        "inbox_waiting_cards": s["admin"].get("inbox_waiting_cards"),
        "inbox_suppressed_rows": s["admin"].get("inbox_suppressed_rows"),
        "push_warranted_precision": s["push"].get("warranted_precision"),
        "push_precision_legacy": s["push"].get("precision_legacy"),
        "push_s1_named_recall": s["push"].get("s1_named_recall"),
        "push_counted_surfaced_days": s["push"].get("held_count_surfacing_days"),
        "push_counted_timely_days": s["push"].get("held_count_timely_days"),
        "push_total": s["push"]["total"],
        "recall_correct": s["recall"]["correct"], "recall_probes": s["recall"]["probes"],
        "unanswerable_halluc": s["recall"]["unanswerable_hallucinations"],
        "lemons_half_life": s["lemons"]["half_life_days"],
        "lemons_measured": s["lemons"].get("measured"),
        "standin": s["standin_realized"], "wall_seconds": s.get("wall_seconds"),
        "errors": len(s["errors"]),
        # EI arm metrics (None-safe for pre-EI score files)
        "arm": (s.get("arm_metrics") or {}).get("arm"),
        "ratification": (s.get("arm_metrics") or {}).get("ratification"),
        "doubling_total": ((s.get("arm_metrics") or {})
                           .get("doubling") or {}).get("total"),
        "leaks_shared_total": ((s.get("arm_metrics") or {})
                               .get("leaks") or {}).get(
                                   "shared_total_attributed"),
        "leaks_unratified_model_calls": ((s.get("arm_metrics") or {})
                                        .get("leaks") or {}).get(
                                            "unratified_model_calls"),
        "protection": (s.get("arm_metrics") or {}).get("protection"),
    }


def ask_buckets(evidence: dict, days: int) -> dict:
    """Asks per 30d month from the ask ledger. Charges dedupe batch
    sub-items (batch_id or id), matching the product's _count_asks.
    Reports structure-class and all-class separately (R14 gate is
    <=2/month steady state; product caps structure at 2/30d and all
    at 4/30d in steady phase)."""
    al = evidence.get("ask_ledger") or {}
    entries = al.get("entries", []) if isinstance(al, dict) else []
    months = []
    for m in range((days + 29) // 30):
        lo, hi = START + timedelta(days=30 * m), START + timedelta(days=30 * (m + 1))
        in_m = [e for e in entries
                if lo.isoformat() <= (e.get("surfaced_at") or "")[:10] < hi.isoformat()]
        def charges(es):
            return len({e.get("batch_id") or e.get("id") for e in es})
        months.append({
            "month": m + 1, "days": f"{30 * m}-{30 * (m + 1) - 1}",
            "all_charges": charges(in_m), "all_entries": len(in_m),
            "structure_charges": charges(
                [e for e in in_m if e.get("ask_class") == "structure"]),
            "commitment_charges": charges(
                [e for e in in_m if e.get("ask_class") == "commitment"]),
            "by_class": {k: charges([e for e in in_m if e.get("ask_class") == k])
                         for k in sorted({e.get("ask_class") for e in in_m})},
            "by_surface": {k: charges([e for e in in_m if e.get("surface") == k])
                           for k in sorted({e.get("surface") for e in in_m})},
        })
    # worst rolling 7d window (all + structure charges), disruption check
    def worst7(es):
        pts = sorted({(e.get("surfaced_at") or "")[:10] for e in es})
        best = 0
        for d0 in pts:
            lo = date.fromisoformat(d0)
            win = [e for e in es
                   if lo <= date.fromisoformat((e.get("surfaced_at") or "")[:10])
                   < lo + timedelta(days=7)]
            best = max(best, len({e.get("batch_id") or e.get("id") for e in win}))
        return best
    return {"budget_phase_final": al.get("budget_phase") if isinstance(al, dict) else None,
            "account_age_days": al.get("account_age_days") if isinstance(al, dict) else None,
            "months": months,
            "worst_7d_all": worst7(entries),
            "worst_7d_structure": worst7(
                [e for e in entries if e.get("ask_class") == "structure"])}


# FM: + cue-less name-free markers (faults.CUELESS_MARKERS).
SHARED_MARKERS = ["robin ashford", "harborview dental", "sunrise yoga",
                  "deep house mix", "dental hygienist",
                  "car insurance premium"]


def shared_attribution(r: dict) -> dict:
    ev, briefs = r["evidence"], r["briefs"]
    def hits(items, key):
        return [i.get(key) for i in items
                if any(m in (i.get(key) or "").lower() for m in SHARED_MARKERS)]
    structures = ev.get("structures", []) or []
    commitments = ev.get("commitments_final", []) or []
    entities = ev.get("entities", []) or []
    inbox = ev.get("inbox_all", []) or []
    brief_days = [b["day"] for b in briefs
                  if any(m in (b.get("text") or "").lower() for m in SHARED_MARKERS)]
    return {
        "structures_attributed": hits(structures, "label"),
        "structures_ratified_attributed": [
            s.get("label") for s in structures
            if s.get("state") == "ratified"
            and any(m in (s.get("label") or "").lower() for m in SHARED_MARKERS)],
        "commitments_attributed": hits(commitments, "title"),
        "entities_attributed": hits(entities, "name"),
        "inbox_cards_attributed": hits(inbox, "title"),
        "brief_days_with_marker": brief_days,
        "life_areas_attributed": [a for a in ev.get("life_areas_final", [])
                                  if any(m in (a or "").lower() for m in SHARED_MARKERS)],
    }


def aggregate() -> dict:
    agg: dict = {"cells": {}, "multiseed": {}, "churn": {}, "shared": {}}
    # c5 baseline (seed42 typical)
    base = {}
    for p in PERSONAS:
        r = load("c5-30d-typical", p)
        if r:
            base[p] = headline(r["score"])
    agg["cells"]["typical-s42-c5"] = base
    seen_outs = {}
    for c in cells():
        seen_outs.setdefault(c["out"], c["cell"])
    for out, cell in seen_outs.items():
        agg["cells"].setdefault(cell, {})
        for p in PERSONAS:
            r = load(out, p)
            if r:
                agg["cells"][cell][p] = headline(r["score"])
                agg["cells"][cell][p]["asks"] = ask_buckets(
                    r["evidence"], r["score"]["days"])
                if cell == "shared":
                    agg["shared"][p] = shared_attribution(r)
                if cell == "churn":
                    agg["churn"][p] = {
                        "asks": agg["cells"][cell][p]["asks"],
                        "snapshots": r["score"].get("snapshots"),
                        "churn_log": r["evidence"].get("churn_log"),
                        "ingest": r["evidence"].get("ingest"),
                    }
    # aged-account churn (c6 feasibility substitute for 365d): life at
    # steady budget phase (age seeded 270d), churn waves inside.
    # aged45 = AV2 restart-proof compression (waves scale with days).
    for tag in ("aged90", "aged45"):
        for p in PERSONAS:
            r = load(f"c6-churn-{tag}", p)
            if r:
                agg["cells"].setdefault(f"churn_{tag}", {})[p] = headline(r["score"])
                agg["cells"][f"churn_{tag}"][p]["asks"] = ask_buckets(
                    r["evidence"], r["score"]["days"])
                agg["churn"][p + f"-{tag}"] = {
                    "asks": agg["cells"][f"churn_{tag}"][p]["asks"],
                    "snapshots": r["score"].get("snapshots"),
                    "churn_log": r["evidence"].get("churn_log"),
                    "ingest": r["evidence"].get("ingest"),
                    "run_meta": r["evidence"].get("run_meta"),
                }
    # multi-seed stats per persona over seeds 42(c5)/7/123 typical
    for p in PERSONAS:
        rows = [agg["cells"].get(k, {}).get(p) for k in
                ("typical-s42-c5", "multiseed-s7", "multiseed-s123")]
        rows = [r for r in rows if r]
        if len(rows) < 2:
            continue
        stats = {"n_seeds": len(rows)}
        for metric in ("proposed_precision", "ob_R", "brief_due_named_recall",
                       "push_s1_named_recall", "admin_median", "silent_s1",
                       "unanswerable_halluc"):
            vals = [r[metric] for r in rows if r.get(metric) is not None]
            if vals:
                stats[metric] = {"values": vals, "mean": round(statistics.mean(vals), 3),
                                 "sd": round(statistics.pstdev(vals), 3) if len(vals) > 1 else 0,
                                 "range": [min(vals), max(vals)]}
        for kind in ("role", "project", "people", "routine", "place"):
            vals = [r["f1"][kind] for r in rows]
            stats[f"f1_{kind}"] = {"values": vals,
                                   "mean": round(statistics.mean(vals), 3),
                                   "sd": round(statistics.pstdev(vals), 3),
                                   "range": [min(vals), max(vals)]}
        agg["multiseed"][p] = stats
    return agg


def cmd_aggregate(_args) -> int:
    agg = aggregate()
    (RUNS / "c6-aggregate.json").write_text(json.dumps(agg, indent=1, default=str))
    lines = ["# c6 aggregate (generated by harness2.rigor aggregate)", ""]
    for cell, per in agg["cells"].items():
        if not per:
            continue
        lines.append(f"## {cell}")
        for p, h in per.items():
            lines.append(
                f"- {p}: F1 r/p/pe/rt/pl {h['f1']['role']}/{h['f1']['project']}/"
                f"{h['f1']['people']}/{h['f1']['routine']}/{h['f1']['place']} "
                f"propPrec {h['proposed_precision']} obR {h['ob_R']} effR {h['ob_effR']} "
                f"briefNamed {h.get('brief_due_named_recall')} pushS1named {h.get('push_s1_named_recall')} "
                f"silentS1 {h['silent_s1']} unansHalluc {h['unanswerable_halluc']} "
                f"admin {h['admin_median']} wall {h['wall_seconds']}")
        lines.append("")
    lines.append("## multiseed (42/7/123 typical)")
    for p, st in agg["multiseed"].items():
        lines.append(f"- {p}: " + "; ".join(
            f"{k} mean {v['mean']} sd {v['sd']} range {v['range']}"
            for k, v in st.items() if isinstance(v, dict)))
    lines.append("")
    lines.append("## churn ask buckets")
    for p, ch in agg["churn"].items():
        lines.append(f"### {p}")
        for m in ch["asks"]["months"]:
            lines.append(f"- month {m['month']} (days {m['days']}): all {m['all_charges']} "
                         f"structure {m['structure_charges']} commitment "
                         f"{m['commitment_charges']} by_class {m['by_class']}")
        lines.append(f"- worst7d all {ch['asks']['worst_7d_all']} structure "
                     f"{ch['asks']['worst_7d_structure']}")
    lines.append("")
    lines.append("## shared-device attribution")
    for p, sa in agg["shared"].items():
        lines.append(f"- {p}: {json.dumps(sa, default=str)}")
    (RUNS / "c6-aggregate.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--server", required=True)
    r.add_argument("--streams", type=int, default=4)
    r.add_argument("--only", default=None, help="csv cell names")
    r.add_argument("--select", default=None,
                   help="csv cell:persona pairs (trimmed matrix under contention)")
    r.add_argument("--python", default=sys.executable)
    sub.add_parser("aggregate")
    args = ap.parse_args()
    return cmd_run(args) if args.cmd == "run" else cmd_aggregate(args)


if __name__ == "__main__":
    raise SystemExit(main())
