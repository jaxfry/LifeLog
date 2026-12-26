#!/usr/bin/env python3
"""Re-score a finished run from frozen ground truth + saved evidence.
Scorer is independent code; fixing scorer bugs must not require
re-running the (expensive) simulation."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness2 import score as score_mod
from harness2.runner import report


def rescore(run_dir: Path) -> list[dict]:
    scores = []
    for gt_path in sorted(run_dir.glob("*-ground-truth.json")):
        persona = gt_path.name.replace("-ground-truth.json", "")
        gt = json.loads(gt_path.read_text())
        ev = json.loads((run_dir / f"{persona}-evidence.json").read_text())
        ev["briefs"] = json.loads((run_dir / f"{persona}-briefs.json").read_text())
        old = json.loads((run_dir / f"{persona}-score.json").read_text())
        result = score_mod.score(gt, ev)
        for k in ("seed", "profile", "actor", "wall_seconds", "snapshots", "boot", "gt_hash"):
            result[k] = old.get(k)
        (run_dir / f"{persona}-score.json").write_text(json.dumps(result, indent=1, default=str))
        scores.append(result)
    if scores:
        meta = {"tier": "standard (rescored)", "days": scores[0]["days"],
                "seed": scores[0].get("seed"), "profile": scores[0].get("profile"),
                "actor": scores[0].get("actor"),
                "server": (scores[0].get("boot") or {}).get("server", "?"),
                "wall_seconds": sum(s.get("wall_seconds") or 0 for s in scores)}
        (run_dir / "REPORT.md").write_text(report(scores, meta))
    return scores


if __name__ == "__main__":
    for s in rescore(Path(sys.argv[1])):
        print(s["persona"], "silent", s["silent_failures"]["total"],
              "S1", s["silent_failures"]["s1"],
              "obR", s["obligations"]["recall"], "misdated", s["obligations"]["misdated"],
              "dup", s["obligations"]["duplicates"])
