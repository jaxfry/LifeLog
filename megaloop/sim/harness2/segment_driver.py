#!/usr/bin/env python3
"""SS segment driver: proof-segment watchdog + timeout attribution.

Replaces the ad-hoc per-cycle drivers in sim/runs/ (c38's driver
let hung cells burn the full 720s with one log line and no phase
attribution, and a segment could sit at the 2100s salvage bound
with queued cells unlabelled until the end).

Contract (D6 proof discipline, enforced here not by vigilance):
- One segment per invocation; cells run at --streams concurrency
  (default 2), longest-predicted first, per-cell TMPDIR/DB.
- Per-cell timeout: SIGUSR1 (runner faulthandler stack dump into
  the cell log) -> SIGTERM (runner salvages partial evidence,
  exit 124) -> SIGKILL after grace. Outcome TIMEOUT with the
  last logged action as phase attribution -- never a silent burn.
- Segment watchdog: warn at --warn-s (default 1500), salvage-kill
  at --kill-s (default 2100 = 35min): running cells get the same
  dump/term/kill sequence labelled KILLED_SALVAGE, queued cells
  labelled CUT_NOT_STARTED. Results JSON always written.
- Predicted vs measured makespan recorded per segment and cell.

Run from the sim dir (shared harness):
  <venv>/python -m harness2.segment_driver --segment S4 \
      --server <frozen>/server --fireworks-helper <chat.py> \
      --out-prefix smoke-ss --streams 2
Custom cell set (verification segments):
  --cells claim_undo:p1-student:7:14,caps_x1:p1-student:2027:14
  (arm:persona:seed:days; label derived)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness2.arms import ss_segments  # noqa: E402

SIM_DIR = Path(__file__).resolve().parent.parent


def extra_for(arm: str) -> tuple[list[str], str]:
    """Runner flags + caps scale per arm (c38 driver mapping)."""
    if arm == "typical-42":
        return ["--actor", "typical", "--profile", "typical"], "14"
    if arm == "ignorer-42":
        return ["--actor", "ignorer", "--profile", "typical"], "14"
    if arm == "shared-hostile":
        return ["--arm", "shared", "--actor", "hostile"], "14"
    if arm == "shared-rubberstamp":
        return ["--arm", "shared", "--actor", "rubberstamp"], "14"
    if arm == "caps_x1":
        return ["--arm", "caps_x1"], "1"
    return ["--arm", arm], "14"


def parse_last_action(log_path: Path) -> str | None:
    """Phase attribution: last `action ...` line in a cell log."""
    try:
        lines = log_path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if "] action " in line:
            return line.split("] action ", 1)[1].rsplit(
                " wall ", 1)[0].strip()
        if "sim day " in line:
            return line.strip()
    return None


def _terminate(proc: subprocess.Popen, *, grace_s: float = 10.0) -> None:
    """Dump stack, salvage partial, then kill. Never just SIGKILL."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGUSR1)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    time.sleep(2)
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=grace_s)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def run_segment(jobs: list[dict], *, streams: int = 2,
                warn_s: float = 1500, kill_s: float = 2100,
                log=lambda msg: print(msg, flush=True)) -> dict:
    """Run jobs [{label, cmd, cwd, env, timeout_s, predicted_s}].

    Returns the results dict (also the JSON the CLI writes).
    """
    t0 = time.time()
    queue = list(jobs)
    running: dict[str, dict] = {}
    done: dict[str, dict] = {}
    warned = False
    killed = False

    def start(job: dict) -> None:
        tmp = job.get("tmpdir")
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp, exist_ok=True)
        env = dict(os.environ, **(job.get("env") or {}))
        if tmp:
            env["TMPDIR"] = tmp
        log_fh = open(job["log_path"], "w")
        proc = subprocess.Popen(
            job["cmd"], cwd=job.get("cwd"), env=env,
            stdout=log_fh, stderr=subprocess.STDOUT,
            start_new_session=True)
        running[job["label"]] = {
            "job": job, "proc": proc, "started": time.time(),
            "log_fh": log_fh}
        log(f"CELL_START {job['label']} "
            f"seg_elapsed={time.time() - t0:.0f}s "
            f"predicted={job.get('predicted_s')}s "
            f"timeout={job['timeout_s']}s")

    def finish(label: str, outcome: str) -> None:
        entry = running.pop(label)
        entry["log_fh"].close()
        job = entry["job"]
        wall = round(time.time() - entry["started"], 1)
        done[label] = {
            "label": label, "arm": job.get("arm"),
            "persona": job.get("persona"),
            "outcome": outcome,
            "rc": entry["proc"].returncode,
            "wall_s": wall,
            "predicted_s": job.get("predicted_s"),
            "timeout_s": job["timeout_s"],
            "last_action": parse_last_action(Path(job["log_path"])),
            "log_path": str(job["log_path"]),
            "out_dir": job.get("out_dir"),
            "score_present": bool(
                job.get("out_dir")
                and list(Path(job["out_dir"]).glob("*-score.json"))),
            "partial_present": bool(
                job.get("out_dir")
                and list(Path(job["out_dir"]).glob(
                    "*-partial-evidence.json"))),
        }
        log(f"CELL_DONE {label} outcome={outcome} "
            f"rc={entry['proc'].returncode} wall={wall:.0f}s "
            f"last_action={done[label]['last_action']}")
        # Timed-out/killed cell TMPDIRs stay for forensics (DB);
        # completed cells clean up after themselves.
        if outcome == "COMPLETED" and job.get("tmpdir"):
            shutil.rmtree(job["tmpdir"], ignore_errors=True)

    while queue or running:
        elapsed = time.time() - t0
        if elapsed >= warn_s and not warned and (queue or running):
            warned = True
            log(f"SEGMENT_WARN elapsed={elapsed:.0f}s "
                f"running={list(running)} "
                f"queued={[j['label'] for j in queue]} "
                f"kill_at={kill_s:.0f}s")
        if elapsed >= kill_s and (queue or running):
            killed = True
            log(f"SEGMENT_KILL_SALVAGE elapsed={elapsed:.0f}s "
                f"running={list(running)} "
                f"queued={[j['label'] for j in queue]}")
            for label in list(running):
                _terminate(running[label]["proc"])
                finish(label, "KILLED_SALVAGE")
            for job in queue:
                done[job["label"]] = {
                    "label": job["label"], "arm": job.get("arm"),
                    "persona": job.get("persona"),
                    "outcome": "CUT_NOT_STARTED", "rc": None,
                    "wall_s": 0, "predicted_s": job.get("predicted_s"),
                    "timeout_s": job["timeout_s"],
                    "last_action": None,
                    "log_path": str(job["log_path"]),
                    "out_dir": job.get("out_dir"),
                    "score_present": False, "partial_present": False}
                log(f"CELL_CUT {job['label']} outcome=CUT_NOT_STARTED")
            queue.clear()
            break
        while queue and len(running) < streams \
                and (time.time() - t0) < kill_s:
            start(queue.pop(0))
        time.sleep(1)
        for label in list(running):
            entry = running[label]
            if entry["proc"].poll() is not None:
                finish(label, "COMPLETED"
                       if entry["proc"].returncode == 0
                       else "FAILED")
            elif time.time() - entry["started"] \
                    >= entry["job"]["timeout_s"]:
                log(f"CELL_TIMEOUT {label} "
                    f"elapsed={time.time() - entry['started']:.0f}s "
                    f"last_action="
                    f"{parse_last_action(Path(entry['job']['log_path']))}")
                _terminate(entry["proc"])
                finish(label, "TIMEOUT")
    wall = round(time.time() - t0, 1)
    return {
        "wall_s": wall, "streams": streams,
        "warn_s": warn_s, "kill_s": kill_s, "killed": killed,
        "cells": [done[j["label"]] for j in jobs],
    }


def build_jobs(cells: list[dict], *, python: str, server: str,
               helper: str, out_prefix: str,
               cell_timeout_s: int | None = None) -> list[dict]:
    jobs = []
    for cell in cells:
        label, arm = cell["label"], cell["arm"]
        log_path = SIM_DIR / "runs" / f"{out_prefix}-{label}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if arm == "aged-90d":
            short = "p1" if cell["persona"].startswith("p1") else "p2"
            out = SIM_DIR / "runs" / f"{out_prefix}-aged" / f"{short}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            cmd = [python, "-m", "harness2.aged_driver",
                   "--persona", cell["persona"], "--server", server,
                   "--out", str(out), "--fireworks-helper", helper]
            out_dir = str(out.parent)
        else:
            extra, caps = extra_for(arm)
            out = SIM_DIR / "runs" / \
                f"{out_prefix}-{label}-modelon-cheap-fireworks"
            cmd = [python, "-m", "harness2.runner", "persona",
                   "--persona", cell["persona"],
                   "--days", str(cell["days"]),
                   "--seed", str(cell["seed"]), *extra,
                   "--caps-scale", caps, "--model-on", "cheap",
                   "--fireworks-helper", helper,
                   "--server", server, "--out", str(out)]
            out_dir = str(out)
        jobs.append({
            "label": label, "arm": arm, "persona": cell["persona"],
            "cmd": cmd, "cwd": str(SIM_DIR), "env": {},
            "timeout_s": cell_timeout_s or cell["timeout_s"],
            "predicted_s": cell.get("predicted_s"),
            "log_path": str(log_path), "out_dir": out_dir,
            "tmpdir": f"/tmp/ss-seg-tmp-{out_prefix}-{label}",
        })
    return jobs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--segment", default=None,
                    help="SS segment name (S1..S8)")
    ap.add_argument("--cells", default=None,
                    help="custom cells arm:persona:seed:days,...")
    ap.add_argument("--streams", type=int, default=2)
    ap.add_argument("--warn-s", type=float, default=1500)
    ap.add_argument("--kill-s", type=float, default=2100,
                    help="segment salvage-kill bound (D6: 35min)")
    ap.add_argument("--cell-timeout-s", type=int, default=None)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--server", required=True)
    ap.add_argument("--fireworks-helper", required=True)
    ap.add_argument("--out-prefix", required=True)
    args = ap.parse_args()

    if args.cells:
        cells = []
        for spec in args.cells.split(","):
            arm, persona, seed, days = spec.split(":")
            cells.append({
                "segment": "custom", "arm": arm, "persona": persona,
                "seed": int(seed), "days": int(days),
                "predicted_s": None,
                "timeout_s": 1200 if int(days) == 30 else 720,
                "label": f"{arm}-{seed}-{persona}"})
        predicted_makespan = None
        seg_name = "custom"
    else:
        seg = [s for s in ss_segments(streams=args.streams)
               if s["segment"] == args.segment][0]
        cells = seg["cells"]
        predicted_makespan = seg["predicted_makespan_s"]
        seg_name = args.segment

    jobs = build_jobs(cells, python=args.python, server=args.server,
                      helper=args.fireworks_helper,
                      out_prefix=args.out_prefix,
                      cell_timeout_s=args.cell_timeout_s)
    print(f"SEGMENT_START {seg_name} streams={args.streams} "
          f"predicted_makespan={predicted_makespan} "
          f"kill_s={args.kill_s} queue={[j['label'] for j in jobs]}",
          flush=True)
    results = run_segment(jobs, streams=args.streams,
                          warn_s=args.warn_s, kill_s=args.kill_s)
    results.update({"segment": seg_name,
                    "predicted_makespan_s": predicted_makespan,
                    "out_prefix": args.out_prefix})
    results_path = SIM_DIR / "runs" / \
        f"{args.out_prefix}-{seg_name}-results.json"
    results_path.write_text(json.dumps(results, indent=1))
    print(f"SEGMENT_END {seg_name} wall={results['wall_s']}s "
          f"predicted={predicted_makespan} killed={results['killed']} "
          f"results={results_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
