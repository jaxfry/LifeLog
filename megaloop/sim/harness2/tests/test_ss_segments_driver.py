"""SS segment design + driver watchdog/attribution.

Driver tests use synthetic sleep jobs (no model, no server):
a hung cell must time out with phase attribution, and a segment
over its kill bound must salvage running cells and label queued
cells CUT_NOT_STARTED -- never a silent burn (c38).
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness2 import arms, segment_driver  # noqa: E402


def test_ss_segments_fit_budget_and_cover_all_arms():
    for streams in (2, 3, 4):
        segments = arms.ss_segments(streams=streams)
        covered = {c["arm"] for s in segments for c in s["cells"]}
        assert set(arms.ARMS) <= covered
        for seg in segments:
            assert len(seg["cells"]) <= 6
            assert seg["predicted_makespan_s"] \
                <= arms.GN_SEGMENT_BUDGET_S
            predicted = [c["predicted_s"] for c in seg["cells"]]
            assert predicted == sorted(predicted, reverse=True)
    # c38-measured anchors carry no optimism factor.
    s7 = [s for s in arms.ss_segments() if s["segment"] == "S7"][0]
    assert s7["predicted_makespan_s"] == 1279


def _job(tmp_path, label, seconds, timeout_s):
    log_path = tmp_path / f"{label}.log"
    code = (
        "import time; "
        f"print('[p] action day0 23:50 model_lanes_tick wall 0s', "
        "flush=True); "
        f"time.sleep({seconds})")
    return {
        "label": label, "arm": "synthetic", "persona": "p",
        "cmd": [sys.executable, "-c", code],
        "cwd": str(tmp_path), "env": {},
        "timeout_s": timeout_s, "predicted_s": seconds,
        "log_path": str(log_path), "out_dir": str(tmp_path),
        "tmpdir": str(tmp_path / f"tmp-{label}"),
    }


def test_driver_cell_timeout_attributes_phase(tmp_path):
    jobs = [_job(tmp_path, "hung", 60, timeout_s=2),
            _job(tmp_path, "fast", 0.1, timeout_s=30)]
    started = time.time()
    results = segment_driver.run_segment(
        jobs, streams=2, warn_s=100, kill_s=100, log=lambda *_: None)
    assert time.time() - started < 20
    by_label = {c["label"]: c for c in results["cells"]}
    assert by_label["hung"]["outcome"] == "TIMEOUT"
    assert by_label["hung"]["last_action"] == \
        "day0 23:50 model_lanes_tick"
    assert by_label["fast"]["outcome"] == "COMPLETED"


def test_driver_segment_kill_salvages_and_labels_cut(tmp_path):
    jobs = [_job(tmp_path, "a", 60, timeout_s=600),
            _job(tmp_path, "b", 60, timeout_s=600),
            _job(tmp_path, "queued", 0.1, timeout_s=600)]
    started = time.time()
    results = segment_driver.run_segment(
        jobs, streams=2, warn_s=1, kill_s=3, log=lambda *_: None)
    assert time.time() - started < 30
    assert results["killed"] is True
    by_label = {c["label"]: c for c in results["cells"]}
    assert by_label["a"]["outcome"] == "KILLED_SALVAGE"
    assert by_label["b"]["outcome"] == "KILLED_SALVAGE"
    assert by_label["queued"]["outcome"] == "CUT_NOT_STARTED"
