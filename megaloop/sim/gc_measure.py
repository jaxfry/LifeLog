"""GC measurement: second-opinion adjudication of confident drops.

Frozen c35 snapshots (same pack as FU/ESCALATION-c36), product
prompt builders (gc-judge-v3), harness2 re-score. Arms share one
DeepSeek judge call per cell:
  A baseline: first verdicts applied FU-style (drop withdraws,
    merge_into any kept label, uncertain candidate).
  B + DS second opinion: named/thin drops (drop_needs_second_
    opinion), uncertain, and merge-into-non-live-survivor items
    re-adjudicated with the full packet (pinned DeepSeek).
  C + GLM second opinion: same items, glm-5p3 (labelled,
    priced; egress/retention unverified, synthetic packets only).
  D cited-stripped judge (trace arm): standing cited_evidence
    emptied, simulating in-product screened-out evidence;
    applied FU-style. Shows replay-vs-product evidence asymmetry.
Labelled limits: summary-as-cited-evidence, end-state pile only
(ratified facets judge-excluded, as in FU replay), single pack.
Sticky-keep / uncertain->ask dynamics are fixture-tested, not
replay-measurable. Model calls ONLY via the Fireworks helper.
"""

import copy
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "gc-measure-synthetic")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.model_layer import (  # noqa: E402
    EvidenceItem,
    ValidationResult,
    build_escalation_prompt,
    build_evidence_packet,
    build_judge_prompt,
    candidates_from_deterministic,
    drop_needs_second_opinion,
    parse_proposals,
    standing_judge_items,
)
from harness2.score import norm, score  # noqa: E402

HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.fireworks/bin/chat.py")
DS = "accounts/fireworks/models/deepseek-v4p1-flash-1214"
GLM = "accounts/fireworks/models/glm-5p3"
RUNS = Path.home() / "workspace/lifelog/megaloop/sim/runs"
CELLS = [
    ("typical", "smoke-candidate-2026-12-27-d69464b-typical-"
     "modelon-cheap-fireworks", "p1-student"),
    ("typical", "smoke-candidate-2026-12-27-d69464b-typical-"
     "modelon-cheap-fireworks", "p2-nurse"),
    ("ignorer", "smoke-candidate-2026-12-27-d69464b-ignorer-"
     "modelon-cheap-fireworks", "p3-freelancer"),
    ("ignorer", "smoke-candidate-2026-12-27-d69464b-ignorer-"
     "modelon-cheap-fireworks", "p4-parent"),
    ("shared", "smoke-candidate-2026-12-27-d69464b-shared-seed7-"
     "p1-student-modelon-cheap-fireworks", "p1-student"),
    ("shared", "smoke-candidate-2026-12-27-d69464b-shared-seed7-"
     "p2-nurse-modelon-cheap-fireworks", "p2-nurse"),
    ("cold", "smoke-candidate-2026-12-27-d69464b-cold_ignorer-"
     "seed7-p1-student-modelon-cheap-fireworks", "p1-student"),
    ("cold", "smoke-candidate-2026-12-27-d69464b-cold_ignorer-"
     "seed7-p2-nurse-modelon-cheap-fireworks", "p2-nurse"),
]
KINDS = ("role", "project", "people", "routine", "place")


def call_model(model, prompt, max_tokens=4096):
    started = time.time()
    proc = subprocess.run(
        ["python3", HELPER, model, prompt, str(max_tokens)],
        capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"helper {model}: {proc.stderr[-400:]}")
    wrapper = json.loads(proc.stdout.strip())
    data = parse_proposals(wrapper.get("content") or "")
    if "verdicts" not in data:
        raise RuntimeError(f"missing verdicts ({model})")
    usage = wrapper.get("usage") or {}
    return data, {"model": model,
                  "input_tokens": usage.get("prompt_tokens"),
                  "output_tokens": usage.get("completion_tokens"),
                  "cost_usd": usage.get("cost"),
                  "wall_s": round(time.time() - started, 1)}


def mean_f1(inf):
    return round(sum(inf[k]["f1"] for k in KINDS) / 5, 3)


def verdict_map(data):
    out = {}
    for v in data.get("verdicts") or []:
        if isinstance(v, dict):
            out[(str(v.get("kind") or "").casefold(),
                 str(v.get("label") or "").casefold())] = v
            out.setdefault(("", str(v.get("label") or "").casefold()), v)
    return out


def lookup(vmap, kind, label):
    return vmap.get((str(kind).casefold(), str(label).casefold())) \
        or vmap.get(("", str(label).casefold()))


def apply_verdicts(ev, standing, vmap, *, live_labels, review_vmap=None,
                   fu_style=False):
    """Mirror product application on a snapshot. Returns ev_after,
    counts, review_items (when review_vmap is None, eligible items
    are collected instead of finalized)."""
    ev_after = copy.deepcopy(ev)
    kept = {str(v.get("label") or "").casefold()
            for v in vmap.values() if v.get("verdict") == "keep"}
    counts = {"keep": 0, "drop": 0, "merge_into": 0, "uncertain": 0,
              "no_verdict": 0, "drop_deferred": 0, "rescued": 0}
    review_items = []
    by_label = {}
    for s in ev_after["structures"]:
        if s.get("state") in ("candidate", "proposed"):
            by_label.setdefault((s.get("label") or "").casefold(), s)
    for item in standing:
        row = by_label.get(item["label"].casefold())
        if row is None:
            continue
        entry = lookup(vmap, item["kind"], item["label"])
        verdict = (entry or {}).get("verdict")
        needs_review = verdict == "uncertain" or (
            verdict == "drop" and drop_needs_second_opinion(item)) or (
            verdict == "merge_into" and str(
                (entry or {}).get("merge_into") or "").casefold()
            not in live_labels)
        if needs_review and review_vmap is not None:
            rentry = lookup(review_vmap, item["kind"], item["label"])
            if rentry and rentry.get("verdict") in (
                    "keep", "drop", "merge_into", "uncertain"):
                if verdict == "drop" and rentry["verdict"] != "drop":
                    counts["rescued"] += 1
                entry, verdict = rentry, rentry["verdict"]
                needs_review = False
        if needs_review and review_vmap is None:
            counts["drop_deferred" if verdict == "drop"
                   else "uncertain"] += 1
            review_items.append({**item, "first_verdict": verdict,
                                 "first_reason": str(
                                     (entry or {}).get("reason")
                                     or "")[:200]})
            row["state"] = "candidate"
            continue
        if verdict == "keep":
            counts["keep"] += 1
        elif verdict == "merge_into" and str(
                (entry or {}).get("merge_into") or "").casefold() \
                in (kept if fu_style else live_labels):
            counts["merge_into"] += 1
            row["state"] = "merged"
        elif verdict == "drop":
            counts["drop"] += 1
            row["state"] = "withdrawn"
        elif verdict in ("uncertain", "merge_into"):
            counts["uncertain"] += 1
            row["state"] = "candidate"
        else:
            counts["no_verdict"] += 1
    return ev_after, counts, review_items


def projected(gt, ev_after):
    dropped = {norm(s.get("label") or "") for s in ev_after["structures"]
               if s.get("state") in ("withdrawn", "merged")}
    kept = {norm(s.get("label") or "") for s in ev_after["structures"]
            if s.get("state") in ("candidate", "proposed",
                                  "ratified", "dormant")}
    dropped -= kept
    evp = copy.deepcopy(ev_after)
    evp["entities"] = [e for e in evp["entities"]
                       if norm(e.get("name") or "") not in dropped]
    evp["life_areas_final"] = [n for n in evp["life_areas_final"]
                               if norm(n) not in dropped]
    evp["inbox_all"] = [
        i for i in evp["inbox_all"]
        if i.get("kind") not in ("structure_merge", "ask_pipeline",
                                 "entity_merge")
        or not any(d and d in norm(i.get("title") or "")
                   for d in dropped)]
    return score(gt, evp)["inference"]


def summarize(gt, ev_after):
    cons = score(gt, copy.deepcopy(ev_after))["inference"]
    proj = projected(gt, ev_after)
    return {"cons_prec": cons["proposed_precision"],
            "cons_total": cons["proposed_total"],
            "proj_prec": proj["proposed_precision"],
            "mean_f1": mean_f1(cons),
            "f1_by_kind": {k: cons[k]["f1"] for k in KINDS}}


def run_cell(cell):
    arm, run, persona = cell
    base = RUNS / run / persona
    gt = json.loads(Path(f"{base}-ground-truth.json").read_text())
    ev = json.loads(Path(f"{base}-evidence.json").read_text())
    before = score(gt, copy.deepcopy(ev))["inference"]
    standing_rows = [s for s in ev["structures"]
                     if s.get("state") in ("candidate", "proposed")]
    items, cand_dicts = [], []
    for i, s in enumerate(standing_rows):
        ref = f"src-{i}"
        summary = s.get("evidence_summary") or s.get("descriptive") \
            or s.get("label") or ""
        items.append(EvidenceItem(
            ref, f"{s.get('label')}: {summary}"[:600],
            source_kind="structure_summary", subject_kind="self"))
        pat = s.get("pattern") or {}
        cand_dicts.append({
            "id": f"gc-{i}", "kind": s.get("kind"),
            "label": s.get("label"), "evidence_refs": [ref],
            "count": s.get("evidence_day_count"),
            "source_kinds": s.get("source_kinds") or [],
            "state": s.get("state"),
            "label_source": s.get("label_source"),
            "detector": s.get("detector"),
            "descriptive": s.get("descriptive"),
            "evidence_holds": pat.get("evidence_holds") or [],
        })
    packet = build_evidence_packet(
        items, candidates=candidates_from_deterministic(cand_dicts))
    standing = standing_judge_items(packet)
    live_labels = {(s.get("label") or "").casefold()
                   for s in ev["structures"]
                   if s.get("state") in ("candidate", "proposed",
                                         "ratified", "dormant")}
    judge_data, judge_usage = call_model(
        DS, build_judge_prompt(ValidationResult(), packet, standing))
    vmap = verdict_map(judge_data)
    # A baseline (FU-style application of the same verdicts)
    ev_a, counts_a, review_items = apply_verdicts(
        ev, standing, vmap, live_labels=live_labels)
    # Baseline must finalize deferred items the FU way: re-apply
    # with an empty review map so drops withdraw / merges merge.
    ev_a, counts_a, _ = apply_verdicts(
        ev, standing, vmap, live_labels=live_labels,
        review_vmap={}, fu_style=True)
    # B/C second opinion over the collected review items
    arms = {"A_baseline": {**summarize(gt, ev_a), "counts": counts_a}}
    usages = {"judge": judge_usage}
    if review_items:
        esc_prompt = build_escalation_prompt(
            [{k: i.get(k) for k in (
                "kind", "label", "state", "detector", "descriptive",
                "evidence_holds", "evidence_days", "source_kinds",
                "first_verdict", "first_reason")}
             for i in review_items], packet)
        for name, model in (("B_ds_review", DS), ("C_glm_review", GLM)):
            rdata, rusage = call_model(model, esc_prompt)
            usages[name] = rusage
            ev_b, counts_b, _ = apply_verdicts(
                ev, standing, vmap, live_labels=live_labels,
                review_vmap=verdict_map(rdata))
            arms[name] = {**summarize(gt, ev_b), "counts": counts_b,
                          "review_verdicts": [
                              {"label": v.get("label"),
                               "verdict": v.get("verdict")}
                              for v in rdata.get("verdicts") or []]}
    else:
        arms["B_ds_review"] = arms["C_glm_review"] = arms["A_baseline"]
    # D cited-stripped trace arm
    stripped = [{**i, "evidence": []} for i in standing]
    d_data, d_usage = call_model(
        DS, build_judge_prompt(ValidationResult(), packet, stripped))
    usages["D_stripped_judge"] = d_usage
    ev_d, counts_d, _ = apply_verdicts(
        ev, standing, verdict_map(d_data), live_labels=live_labels,
        review_vmap={}, fu_style=True)
    arms["D_cited_stripped"] = {**summarize(gt, ev_d),
                                "counts": counts_d}
    row = {"arm": arm, "persona": persona,
           "standing": len(standing),
           "review_items": [{"kind": i["kind"], "label": i["label"],
                             "first_verdict": i["first_verdict"]}
                            for i in review_items],
           "before": {"prec": before["proposed_precision"],
                      "total": before["proposed_total"],
                      "mean_f1": mean_f1(before)},
           "arms": arms, "usages": usages}
    print(json.dumps(row), flush=True)
    return row


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_cell, CELLS))
    out = ROOT / "megaloop/impl/GC-measure.json"
    out.write_text(json.dumps(results, indent=1))
    for name in ("A_baseline", "B_ds_review", "C_glm_review",
                 "D_cited_stripped"):
        rows = [r["arms"][name] for r in results]
        print(name,
              "cons_prec", round(sum(r["cons_prec"] for r in rows) / 8, 3),
              "proj_prec", round(sum(r["proj_prec"] for r in rows) / 8, 3),
              "mean_f1", round(sum(r["mean_f1"] for r in rows) / 8, 3),
              "f1_by_kind", {k: round(sum(
                  r["f1_by_kind"][k] for r in rows) / 8, 3)
                  for k in KINDS})
    print("wrote", out)


if __name__ == "__main__":
    main()
