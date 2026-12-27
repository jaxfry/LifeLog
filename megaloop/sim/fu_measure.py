"""FU measurement: real pinned-cheap judge over c35 standing piles.

Replays the FU product judge (build_judge_prompt +
standing_judge_items) against frozen c35 evidence snapshots
(typical/ignorer/shared/cold), applies verdicts to the snapshot
(drop/merge -> withdrawn/merged, uncertain -> escalation call ->
still uncertain candidate), and re-scores with harness2.score.

Labelled limits: snapshots carry no raw evidence items, so each
structure's evidence_summary/descriptive stands in as its cited
evidence (richer than a citation in aggregation, poorer in raw
text). Conservative variant removes only judged structures;
projected variant also removes entities/life-areas/merge+ask cards
naming a dropped label (steady state: junk never ratified, never
projected, never asked). Model calls ONLY via the Fireworks helper
with the pinned model. Synthetic only.
"""

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "fu-measure-synthetic")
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
    parse_proposals,
    standing_judge_items,
)
from harness2.score import norm, score  # noqa: E402

HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.fireworks/bin/chat.py")
MODEL = "accounts/fireworks/models/deepseek-v4p1-flash-1214"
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
# Fireworks pre-flight rates in server/app/services/cost_controls.py
PRICE_IN, PRICE_OUT = 0.15, 0.60  # USD per million tokens


def call_model(prompt: str, max_tokens: int = 4096) -> tuple[dict, dict]:
    started = time.time()
    proc = subprocess.run(
        ["python3", HELPER, MODEL, prompt, str(max_tokens)],
        capture_output=True, text=True, timeout=300)
    wall = time.time() - started
    if proc.returncode != 0:
        raise RuntimeError(f"helper failed: {proc.stderr[-500:]}")
    raw = proc.stdout.strip()
    wrapper = json.loads(raw)
    content = wrapper.get("content") or raw
    data = parse_proposals(content)
    if "verdicts" not in data:
        raise RuntimeError(f"judge reply missing verdicts: {content[:300]}")
    usage_raw = wrapper.get("usage") or {}
    usage = {"input_tokens": usage_raw.get("prompt_tokens"),
             "output_tokens": usage_raw.get("completion_tokens"),
             "cost_usd": usage_raw.get("cost"),
             "wall_s": round(wall, 1)}
    if usage["cost_usd"] is None and usage["input_tokens"]:
        usage["cost_usd"] = round(
            (usage["input_tokens"] * PRICE_IN
             + (usage["output_tokens"] or 0) * PRICE_OUT) / 1_000_000, 6)
    return data, usage


def mean_f1(inf: dict) -> float:
    return round(sum(inf[k]["f1"] for k in
                     ("role", "project", "people", "routine", "place"))
                 / 5, 3)


def main() -> None:
    results = []
    for arm, run, persona in CELLS:
        base = RUNS / run / persona
        gt = json.loads(Path(f"{base}-ground-truth.json").read_text())
        ev = json.loads(Path(f"{base}-evidence.json").read_text())
        before = score(gt, copy.deepcopy(ev))["inference"]
        # Standing pile = candidate/proposed structures. Ratified
        # junk (typical actor already accepted it) is NOT judged in
        # product either; projected variant shows steady state.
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
                "id": f"fu-{i}", "kind": s.get("kind"),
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
        prompt = build_judge_prompt(ValidationResult(), packet, standing)
        judge_data, usage = call_model(prompt)
        verdicts = {}
        for v in judge_data.get("verdicts") or []:
            if isinstance(v, dict):
                verdicts[(str(v.get("kind") or "").casefold(),
                          str(v.get("label") or "").casefold())] = v
                verdicts.setdefault(
                    ("", str(v.get("label") or "").casefold()), v)
        counts = {"keep": 0, "drop": 0, "merge_into": 0,
                  "uncertain": 0, "no_verdict": 0}
        uncertain = []
        for item in standing:
            v = verdicts.get((item["kind"].casefold(),
                              item["label"].casefold())) or verdicts.get(
                              ("", item["label"].casefold()))
            verdict = (v or {}).get("verdict")
            if verdict in counts:
                counts[verdict] += 1
            else:
                counts["no_verdict"] += 1
            if verdict == "uncertain":
                uncertain.append(item)
        esc_usage = None
        if uncertain:
            esc_prompt = build_escalation_prompt(
                [{k: i.get(k) for k in (
                    "kind", "label", "state", "detector", "descriptive",
                    "evidence_holds", "evidence_days", "source_kinds")}
                 for i in uncertain], packet)
            esc_data, esc_usage = call_model(esc_prompt)
            for v in esc_data.get("verdicts") or []:
                if isinstance(v, dict):
                    verdicts[(str(v.get("kind") or "").casefold(),
                              str(v.get("label") or "").casefold())] = v
                    verdicts[("", str(v.get("label") or "")
                              .casefold())] = v
        dropped_labels = set()
        ev_after = copy.deepcopy(ev)
        for s in ev_after["structures"]:
            if s.get("state") not in ("candidate", "proposed"):
                continue
            v = verdicts.get((str(s.get("kind")).casefold(),
                              str(s.get("label")).casefold())) \
                or verdicts.get(("", str(s.get("label")).casefold()))
            verdict = (v or {}).get("verdict")
            if verdict == "drop":
                s["state"] = "withdrawn"
                dropped_labels.add(norm(s.get("label") or ""))
            elif verdict == "merge_into":
                s["state"] = "merged"
                dropped_labels.add(norm(s.get("label") or ""))
            elif verdict == "uncertain":
                s["state"] = "candidate"
        conservative = score(gt, copy.deepcopy(ev_after))["inference"]
        # Projected steady state: dropped labels never ratified /
        # projected / asked. Also judge ratified structures? No --
        # only remove surfaces naming a dropped standing label, plus
        # merge/ask cards (they ask about unratified junk).
        ev_proj = copy.deepcopy(ev_after)
        kept_labels = {norm(s.get("label") or "")
                       for s in ev_after["structures"]
                       if s.get("state") in ("candidate", "proposed",
                                             "ratified", "dormant")}
        dropped_labels -= kept_labels
        ev_proj["entities"] = [
            e for e in ev_proj["entities"]
            if norm(e.get("name") or "") not in dropped_labels]
        ev_proj["life_areas_final"] = [
            n for n in ev_proj["life_areas_final"]
            if norm(n) not in dropped_labels]
        ev_proj["inbox_all"] = [
            i for i in ev_proj["inbox_all"]
            if i.get("kind") not in ("structure_merge", "ask_pipeline",
                                     "entity_merge")
            or not any(d and d in norm(i.get("title") or "")
                       for d in dropped_labels)]
        projected = score(gt, ev_proj)["inference"]
        row = {
            "arm": arm, "persona": persona,
            "standing": len(standing), "verdicts": counts,
            "judge_usage": usage, "escalation_usage": esc_usage,
            "before": {"precision": before["proposed_precision"],
                       "total": before["proposed_total"],
                       "mean_f1": mean_f1(before)},
            "conservative": {
                "precision": conservative["proposed_precision"],
                "total": conservative["proposed_total"],
                "mean_f1": mean_f1(conservative)},
            "projected": {"precision": projected["proposed_precision"],
                          "total": projected["proposed_total"],
                          "mean_f1": mean_f1(projected)},
            "dropped": sorted(dropped_labels),
            "verdict_list": [
                {"kind": v.get("kind"), "label": v.get("label"),
                 "verdict": v.get("verdict"),
                 "merge_into": v.get("merge_into"),
                 "reason": v.get("reason")}
                for v in verdicts.values()],
        }
        seen_labels = set()
        deduped = []
        for v in row["verdict_list"]:
            key = (v["label"] or "").casefold()
            if key not in seen_labels:
                seen_labels.add(key)
                deduped.append(v)
        row["verdict_list"] = deduped
        results.append(row)
        print(json.dumps(row), flush=True)
    out = ROOT / "megaloop/impl/FU-measure.json"
    out.write_text(json.dumps(results, indent=1))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
