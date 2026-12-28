"""GL measurement: override floor + review routing on c37A.

Frozen c37A snapshots (candidate 81e350b, GC product end state,
8 cells), product classification functions (texture_shape /
judge_drop_override_eligible / drop_needs_second_opinion),
harness2 re-score with projected entity/life/inbox removal for
withdrawn labels (GC projected definition). Arms:
  before     c37 as scored.
  GL-det     texture override rows + texture keep/uncertain
             withdrawn; strong single-source review pool
             withdrawn (review-confirms bound).
  GL-DS      review pool adjudicated by pinned DeepSeek
             escalation prompt (full summary packet).
  GL-GLM     same review items, glm-5p3 (labelled/priced
             comparison only; egress terms unverified,
             synthetic packets only).
  oracle     every live structure matching no truth withdrawn
             (ceiling: duplicate surfaces/ask cards remain).
Labelled limits: end-state counterfactual, summary-as-evidence,
single pack; sticky-drop/uncertain-ask dynamics and day-1
gating are fixture-tested, smoke must prove. Model calls ONLY
via the Fireworks helper, pinned DeepSeek in product.
"""

import copy
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "gl-measure-synthetic")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.inference import (  # noqa: E402
    judge_drop_override_eligible,
    texture_shape,
)
from app.services.model_layer import (  # noqa: E402
    EvidenceItem,
    build_escalation_prompt,
    build_evidence_packet,
    candidates_from_deterministic,
    drop_needs_second_opinion,
    parse_proposals,
)
from harness2.score import norm, score  # noqa: E402

HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.fireworks/bin/chat.py")
DS = "accounts/fireworks/models/deepseek-v4p1-flash-1214"
GLM = "accounts/fireworks/models/glm-5p3"
RUNS = Path.home() / "workspace/lifelog/megaloop/sim/runs"
CELLS = [
    ("fresh p1", "typical_fresh-999-p1-student", "p1-student"),
    ("fresh p2", "typical_fresh-999-p2-nurse", "p2-nurse"),
    ("typ p1", "typical-42-p1-student", "p1-student"),
    ("typ p2", "typical-42-p2-nurse", "p2-nurse"),
    ("ign p3", "ignorer-42-p3-freelancer", "p3-freelancer"),
    ("ign p4", "ignorer-42-p4-parent", "p4-parent"),
    ("shared p1", "shared-7-p1-student", "p1-student"),
    ("shared p2", "shared-7-p2-nurse", "p2-nurse"),
]
KINDS = ("role", "project", "people", "routine", "place")
LIVE = ("candidate", "proposed", "ratified", "dormant")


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
                  "served_model": wrapper.get("served_model"),
                  "input_tokens": usage.get("prompt_tokens"),
                  "output_tokens": usage.get("completion_tokens"),
                  "cost_usd": usage.get("cost"),
                  "wall_s": round(time.time() - started, 1)}


def mean_f1(inf):
    return round(sum(inf[k]["f1"] for k in KINDS) / 5, 3)


def summarize(gt, ev_after):
    inf = score(gt, copy.deepcopy(ev_after))["inference"]
    return {"prec": inf["proposed_precision"],
            "total": inf["proposed_total"],
            "mean_f1": mean_f1(inf),
            "f1_by_kind": {k: inf[k]["f1"] for k in KINDS}}


def classify(s):
    """GL class for a live structure row."""
    pat = s.get("pattern") or {}
    verdict = (pat.get("judge") or {}).get("verdict")
    holds = pat.get("evidence_holds") or []
    tex = texture_shape(s.get("kind"), s.get("label"), holds,
                        bool(pat.get("descriptive_only")))
    if verdict == "uncertain" and tex:
        return "withdraw_texture_keep_uncertain"
    if verdict == "keep" and texture_shape(
            s.get("kind"), s.get("label"),
            [h for h in holds if h != "label_below_floor"],
            bool(pat.get("descriptive_only"))):
        return "withdraw_texture_keep_uncertain"
    if verdict != "drop" or not pat.get("judge_drop_overridden"):
        return "retain"
    if tex:
        return "withdraw_texture_override"
    if judge_drop_override_eligible(
            s.get("kind"), s.get("label"), holds,
            s.get("source_kinds") or (),
            bool(pat.get("descriptive_only"))):
        return "retain_override_eligible"
    item = {"kind": s.get("kind"), "label": s.get("label"),
            "evidence_days": s.get("evidence_day_count"),
            "evidence_holds": holds,
            "source_kinds": s.get("source_kinds") or [],
            "descriptive_only": bool(pat.get("descriptive_only"))}
    if drop_needs_second_opinion(item, strong_evidence=True):
        return "review"
    return "withdraw_no_review"


def apply_gl(ev, review_verdicts=None):
    """review_verdicts None = review confirms drop (GL-det)."""
    ev_after = copy.deepcopy(ev)
    counts = {}
    for s in ev_after["structures"]:
        if s.get("state") not in LIVE:
            continue
        cls = classify(s)
        counts[cls] = counts.get(cls, 0) + 1
        if cls.startswith("withdraw"):
            s["state"] = "withdrawn"
        elif cls == "review":
            verdict = (review_verdicts or {}).get(
                (s.get("label") or "").casefold(), "drop")
            if verdict in ("drop", "merge_into"):
                s["state"] = "withdrawn" if verdict == "drop" \
                    else "merged"
    removed = {norm(s.get("label") or "")
               for s in ev_after["structures"]
               if s.get("state") in ("withdrawn", "merged")}
    live = {norm(s.get("label") or "")
            for s in ev_after["structures"]
            if s.get("state") in LIVE}
    removed -= live
    ev_after["entities"] = [
        e for e in ev_after.get("entities", [])
        if norm(e.get("name") or "") not in removed]
    ev_after["life_areas_final"] = [
        n for n in ev_after.get("life_areas_final", [])
        if norm(n) not in removed]
    ev_after["inbox_all"] = [
        i for i in ev_after.get("inbox_all", [])
        if not any(d and d in norm(i.get("title") or "")
                   for d in removed)]
    return ev_after, counts


def oracle(gt, ev):
    pool = gt["facets"] + gt["routines"] + gt["places"]

    def matches(name):
        n = norm(name)
        if any(norm(a) in n for f in pool
               for a in f.get("aliases", [])):
            return True
        if any(norm(f["label"]) in n for f in pool):
            return True
        owners = {}
        for p in gt["people"]:
            for v in p["names"].values():
                if v:
                    owners.setdefault(norm(v), set()).add(p["id"])
        for p in gt["people"]:
            for v in p["names"].values():
                if not v or owners[norm(v)] != {p["id"]}:
                    continue
                nv = norm(v)
                if len(nv.split()) >= 2 and nv in n:
                    return True
                if len(nv.split()) == 1 and n == nv:
                    return True
        return False

    ev_after = copy.deepcopy(ev)
    for s in ev_after["structures"]:
        if s.get("state") in LIVE and not matches(s.get("label") or ""):
            s["state"] = "withdrawn"
    removed = {norm(s.get("label") or "")
               for s in ev_after["structures"]
               if s.get("state") == "withdrawn"}
    live = {norm(s.get("label") or "")
            for s in ev_after["structures"]
            if s.get("state") in LIVE}
    removed -= live
    ev_after["entities"] = [
        e for e in ev_after.get("entities", [])
        if norm(e.get("name") or "") not in removed]
    ev_after["life_areas_final"] = [
        n for n in ev_after.get("life_areas_final", [])
        if norm(n) not in removed]
    ev_after["inbox_all"] = [
        i for i in ev_after.get("inbox_all", [])
        if not any(d and d in norm(i.get("title") or "")
                   for d in removed)]
    return ev_after


def run_cell(cell):
    label, run, persona = cell
    base = RUNS / (f"smoke-candidate-2026-12-27-81e350b-{run}"
                   "-modelon-cheap-fireworks") / persona
    gt = json.loads(Path(f"{base}-ground-truth.json").read_text())
    ev = json.loads(Path(f"{base}-evidence.json").read_text())
    arms = {"before": summarize(gt, ev),
            "oracle": summarize(gt, oracle(gt, ev))}
    ev_det, counts = apply_gl(ev)
    arms["GL_det"] = {**summarize(gt, ev_det), "counts": counts}
    review_rows = [s for s in ev["structures"]
                   if s.get("state") in LIVE
                   and classify(s) == "review"]
    usages = {}
    if review_rows:
        items, cand_dicts = [], []
        live_rows = [s for s in ev["structures"]
                     if s.get("state") in LIVE]
        for i, s in enumerate(live_rows):
            ref = f"src-{i}"
            summary = s.get("evidence_summary") \
                or s.get("descriptive") or s.get("label") or ""
            items.append(EvidenceItem(
                ref, f"{s.get('label')}: {summary}"[:600],
                source_kind="structure_summary",
                subject_kind="self"))
            pat = s.get("pattern") or {}
            cand_dicts.append({
                "id": f"gl-{i}", "kind": s.get("kind"),
                "label": s.get("label"), "evidence_refs": [ref],
                "count": s.get("evidence_day_count"),
                "source_kinds": s.get("source_kinds") or [],
                "state": s.get("state"),
                "label_source": s.get("label_source"),
                "detector": s.get("detector"),
                "descriptive": s.get("descriptive"),
                "descriptive_only": bool(pat.get("descriptive_only")),
                "evidence_holds": pat.get("evidence_holds") or [],
            })
        packet = build_evidence_packet(
            items,
            candidates=candidates_from_deterministic(cand_dicts))
        review_items = []
        for s in review_rows:
            pat = s.get("pattern") or {}
            review_items.append({
                "kind": s.get("kind"), "label": s.get("label"),
                "state": s.get("state"),
                "detector": s.get("detector"),
                "descriptive": s.get("descriptive"),
                "evidence_holds": pat.get("evidence_holds") or [],
                "evidence_days": s.get("evidence_day_count"),
                "source_kinds": s.get("source_kinds") or [],
                "first_verdict": "drop",
                "first_reason": str(
                    (pat.get("judge") or {}).get("reason") or "")[:200],
            })
        prompt = build_escalation_prompt(review_items, packet)
        for name, model in (("GL_DS", DS), ("GL_GLM", GLM)):
            data, usage = call_model(model, prompt)
            usages[name] = usage
            verdicts = {
                str(v.get("label") or "").casefold():
                v.get("verdict")
                for v in data.get("verdicts") or []
                if isinstance(v, dict)}
            ev_arm, _ = apply_gl(ev, verdicts)
            arms[name] = {
                **summarize(gt, ev_arm),
                "review_verdicts": [
                    {"label": v.get("label"),
                     "verdict": v.get("verdict")}
                    for v in data.get("verdicts") or []]}
    else:
        arms["GL_DS"] = arms["GL_GLM"] = arms["GL_det"]
    row = {"cell": label, "review_items": [
        {"kind": s.get("kind"), "label": s.get("label")}
        for s in review_rows], "arms": arms, "usages": usages}
    print(json.dumps(row), flush=True)
    return row


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_cell, CELLS))
    out = ROOT / "megaloop/impl/GL-measure.json"
    out.write_text(json.dumps(results, indent=1))
    for name in ("before", "GL_det", "GL_DS", "GL_GLM", "oracle"):
        rows = [r["arms"][name] for r in results]
        print(name,
              "prec", round(sum(r["prec"] for r in rows) / 8, 3),
              "range", f"{min(r['prec'] for r in rows)}-"
              f"{max(r['prec'] for r in rows)}",
              ">=.5", sum(r["prec"] >= 0.5 for r in rows), "/8",
              "meanF1", round(sum(r["mean_f1"] for r in rows) / 8, 3),
              "totals", [r["total"] for r in rows],
              "f1_by_kind", {k: round(sum(
                  r["f1_by_kind"][k] for r in rows) / 8, 3)
                  for k in KINDS})
    for name in ("GL_DS", "GL_GLM"):
        costs = [r["usages"][name]["cost_usd"] for r in results
                 if name in r["usages"]
                 and r["usages"][name]["cost_usd"] is not None]
        print(name, "review cost total $", round(sum(costs), 6),
              "cells", len(costs))
    print("wrote", out)


if __name__ == "__main__":
    main()
