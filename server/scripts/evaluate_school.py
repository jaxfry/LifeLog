import json
from pathlib import Path

from app.services.school_evaluation import evaluate_school_corpus


def main() -> int:
    path = Path(__file__).parents[1] / "evaluations/school/v1/corpus.json"
    result = evaluate_school_corpus(path)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
