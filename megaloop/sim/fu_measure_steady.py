"""FU steady-state variant: judge ALL live structures in c35 snapshots
as if the judge gate had run before any ratification/projection,
then remove entities/life-areas/merge+ask cards naming dropped
labels. Labelled counterfactual, not a smoke result. See
fu_measure.py for limits; model via helper only, pinned model.
"""

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fu_measure import (  # noqa: E402
    CELLS, RUNS, call_model, mean_f1,
)
from app.services.model_layer import (  # noqa: E402
    EvidenceItem, ValidationResult, build_escalation_prompt,
    build_evidence_packet, build_judge_prompt,
    candidates_from_deterministic, standing_judge_items,
)
from harness2.score import norm, score  # noqa: E402


def main() -> None:
    results = []
    for arm, run, persona in CELLS:
        base = RUNS / run / persona
        gt = json.loads(Path(f"{base}-ground-truth.json").read_text())
        ev = json.loads(Path(f"{base}-evidence.json").read_text())
        before = score(gt, copy.deepcopy(ev))["inference"]
        rows = [s for s in ev["structures"]
                if s.get("state") in ("candidate", "proposed",
                                      "ratified", "dormant")]
        items, cand_dicts = [], []
        for i, s in enumerate(rows):
            ref = f"src-{i}"
            summary = s.get("evidence_summary") \
                or s.get("descriptive") or s.get("label") or ""
            items.append(EvidenceItem(
                ref, f"{s.get('label')}: {summary}"[:600],
                source_kind="structure_summary", subject_kind="self"))
            pat = s.get("pattern") or {}
            cand_dicts.append({
                "id": f"fu-{i}", "kind": s.get("kind"),
                "label": s.get("label"), "evidence_refs": [ref],
                "count": s.get("evidence_day_count"),
                "source_kinds": s.get("source_kinds") or [],
                # as-if pre-ratification: every live row is standing
                "state": "proposed",
                "label_source": "mechanical",
                "detector": s.get("detector"),
                "descriptive": s.get("descriptive"),
                "evidence_holds": pat.get("evidence_holds") or [],
            })
        packet = build_evidence_packet(
            items, candidates=candidates_from_deterministic(cand_dicts))
        standing = standing_judge_items(packet)
        judge_data, usage = call_model(build_judge_prompt(
            ValidationResult(), packet, standing))
        verdicts = {}
        for v in judge_data.get("verdicts") or []:
            if isinstance(v, dict):
                verdicts[(str(v.get("kind") or "").casefold(),
                          str(v.get("label") or "").casefold())] = v
                verdicts.setdefault(
                    ("", str(v.get("label") or "").casefold()), v)
        uncertain = [i for i in standing
                     if (verdicts.get((i["kind"].casefold(),
                                       i["label"].casefold()))
                         or verdicts.get(("", i["label"].casefold()))
                         or {}).get("verdict") == "uncertain"]
        esc_usage = None
        if uncertain:
            esc_data, esc_usage = call_model(build_escalation_prompt(
                [{k: i.get(k) for k in (
                    "kind", "label", "state", "detector", "descriptive",
                    "evidence_holds", "evidence_days", "source_kinds")}
                 for i in uncertain], packet))
            for v in esc_data.get("verdicts") or []:
                if isinstance(v, dict):
                    verdicts[(str(v.get("kind") or "").casefold(),
                              str(v.get("label") or "").casefold())] = v
                    verdicts[("", str(v.get("label") or "")
                              .casefold())] = v
        counts = {"keep": 0, "drop": 0, "merge_into": 0,
                  "uncertain": 0, "no_verdict": 0}
        dropped = set()
        ev_after = copy.deepcopy(ev)
        for s in ev_after["structures"]:
            if s.get("state") not in ("candidate", "proposed",
                                      "ratified", "dormant"):
                continue
            v = verdicts.get((str(s.get("kind")).casefold(),
                              str(s.get("label")).casefold())) \
                or verdicts.get(("", str(s.get("label")).casefold()))
            verdict = (v or {}).get("verdict")
            counts[verdict if verdict in counts else "no_verdict"] += 1
            if verdict == "drop":
                s["state"] = "withdrawn"
                dropped.add(norm(s.get("label") or ""))
            elif verdict == "merge_into":
                s["state"] = "merged"
                dropped.add(norm(s.get("label") or ""))
            elif verdict == "uncertain":
                s["state"] = "candidate"
        kept_labels = {norm(s.get("label") or "")
                       for s in ev_after["structures"]
                       if s.get("state") in ("candidate", "proposed",
                                             "ratified", "dormant")}
        dropped -= kept_labels
        ev_after["entities"] = [
            e for e in ev_after["entities"]
            if norm(e.get("name") or "") not in dropped]
        ev_after["life_areas_final"] = [
            n for n in ev_after["life_areas_final"]
            if norm(n) not in dropped]
        ev_after["inbox_all"] = [
            i for i in ev_after["inbox_all"]
            if i.get("kind") not in ("structure_merge", "ask_pipeline",
                                     "entity_merge")
            or not any(d and d in norm(i.get("title") or "")
                       for d in dropped)]
        after = score(gt, ev_after)["inference"]
        row = {"arm": arm, "persona": persona, "live": len(rows),
               "verdicts": counts, "judge_usage": usage,
               "escalation_usage": esc_usage,
               "before": {"precision": before["proposed_precision"],
                          "total": before["proposed_total"],
                          "mean_f1": mean_f1(before)},
               "steady": {"precision": after["proposed_precision"],
                          "total": after["proposed_total"],
                          "mean_f1": mean_f1(after)},
               "dropped": sorted(dropped)}
        results.append(row)
        print(json.dumps(row), flush=True)
    out = Path(__file__).resolve().parents[1] / "impl/FU-measure-steady.json"
    out.write_text(json.dumps(results, indent=1))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
