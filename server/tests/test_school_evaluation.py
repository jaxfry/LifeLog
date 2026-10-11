from pathlib import Path

import pytest

from app.services.school_evaluation import evaluate_school_corpus


@pytest.mark.unit
def test_school_v1_corpus_meets_safety_thresholds():
    path = Path(__file__).parents[1] / "evaluations/school/v1/corpus.json"
    result = evaluate_school_corpus(path)
    assert result["passed"] is True
    assert result["schoolwork_precision"] >= 0.95
    assert result["schoolwork_recall"] >= 0.90
    assert result["exact_due_precision"] >= 0.98
    assert result["ambiguous_silent_promotions"] == 0
    assert "audio_noisy" in result["by_modality"]
