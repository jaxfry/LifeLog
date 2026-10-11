"""Run the repeatable, non-destructive Grade 12 School release gates."""

import argparse
import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from app.services.school_evaluation import evaluate_school_corpus

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent


@dataclass
class GateResult:
    name: str
    passed: bool
    command: list[str]
    return_code: int


def _run(name: str, command: list[str], cwd: Path, environment: dict[str, str] | None = None) -> GateResult:
    print(f"\n[{name}]")
    result = subprocess.run(command, cwd=cwd, env=environment, check=False)
    return GateResult(name, result.returncode == 0, command, result.returncode)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--postgres",
        action="store_true",
        help="Run tests against TEST_DATABASE_URL (the test fixture drops all app tables afterward)",
    )
    parser.add_argument(
        "--signed-ios",
        action="store_true",
        help="Also require the local Xcode project build/test gate",
    )
    arguments = parser.parse_args()
    results: list[GateResult] = []

    corpus = evaluate_school_corpus(SERVER / "evaluations/school/v1/corpus.json")
    results.append(GateResult("school extraction corpus", bool(corpus["passed"]), [], 0 if corpus["passed"] else 1))
    print(json.dumps({key: value for key, value in corpus.items() if key != "cases"}, indent=2))

    test_environment = os.environ.copy()
    if arguments.postgres:
        test_url = test_environment.get("TEST_DATABASE_URL")
        if not test_url or "test" not in test_url.casefold():
            raise SystemExit("--postgres requires an explicit TEST_DATABASE_URL containing 'test'")
    else:
        test_environment.pop("TEST_DATABASE_URL", None)
    results.extend(
        [
            _run("backend tests", ["uv", "run", "pytest", "-q"], SERVER, test_environment),
            _run("backend lint", ["uv", "run", "--with", "ruff", "ruff", "check", "."], SERVER),
            _run("web lint", ["npm", "run", "lint"], ROOT / "web"),
            _run("web production build", ["npm", "run", "build"], ROOT / "web"),
            _run("web dependency audit", ["npm", "audit", "--omit=dev", "--audit-level=high"], ROOT / "web"),
            _run(
                "Swift syntax",
                [
                    "swiftc",
                    "-parse",
                    *[str(path) for path in sorted((ROOT / "ios/LifeLog").glob("*.swift"))],
                    *[str(path) for path in sorted((ROOT / "ios/LifeLogTests").glob("*.swift"))],
                ],
                ROOT,
            ),
        ]
    )
    if arguments.signed_ios:
        ios_environment = os.environ.copy()
        ios_environment["DEVELOPER_DIR"] = "/Applications/Xcode.app/Contents/Developer"
        results.append(
            _run(
                "signed iOS build/tests",
                [
                    "xcodebuild",
                    "-project",
                    "ios/LifeLog.xcodeproj",
                    "-scheme",
                    "LifeLog",
                    "-destination",
                    "platform=iOS Simulator,name=iPhone 16",
                    "test",
                ],
                ROOT,
                ios_environment,
            )
        )
    summary = {"passed": all(item.passed for item in results), "gates": [asdict(item) for item in results]}
    print("\n" + json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
