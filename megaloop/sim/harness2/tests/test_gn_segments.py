"""GN segment design: every arm, each segment fits the cap."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness2 import arms  # noqa: E402


def test_gn_segments_fit_and_cover_all_arms():
    segments = arms.gn_segments()
    covered = {c["arm"] for s in segments for c in s["cells"]}
    assert set(arms.ARMS) <= covered
    for seg in segments:
        assert len(seg["cells"]) <= 6
        assert seg["predicted_makespan_s"] <= arms.GN_SEGMENT_BUDGET_S
        assert seg["predicted_makespan_s"] <= arms.GN_SEGMENT_CAP_S
        # Queue is longest-predicted-first for the 2-stream pool.
        predicted = [c["predicted_s"] for c in seg["cells"]]
        assert predicted == sorted(predicted, reverse=True)
        for cell in seg["cells"]:
            assert cell["timeout_s"] == (
                1200 if cell["days"] == 30 else 720)


def test_gn_makespan_lpt():
    cells = [{"predicted_s": s} for s in (600, 500, 400, 300)]
    assert arms.gn_makespan_s(cells) == 900
