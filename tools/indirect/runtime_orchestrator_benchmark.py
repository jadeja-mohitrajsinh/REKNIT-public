"""Run the preserved dependency cases through REKNIT's canonical runtime workflow.

This is a separate experiment from the locked ``snippetcompat`` benchmark. It
uses the same case matrix and recorded dependency pins, but invokes
``src/reknit.runtime.orchestrator`` with an explicit declared operation inside
isolated base and PR Docker environments.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "evidence" / "indirect-locked.json"
PINS = ROOT / "release" / "v1.3-original-benchmark" / "replay-pins.json"
sys.path.insert(0, str(ROOT / "src"))

from reknit import open_project


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "git command failed")
    return result.stdout.strip()


def write_requirements(root: Path, pins: dict[str, str]) -> None:
    (root / "requirements.txt").write_text(
        "".join(f"{name}=={version}\n" for name, version in sorted(pins.items())),
        encoding="utf-8",
    )


def check_command(case: dict[str, object]) -> str:
    source = f"{case['imports']}\n{case['operation']}"
    if case.get("mode") == "pytest":
        return shlex.join(("python", "-I", "-B", "-m", "pytest", "-q", "app.py"))
    return shlex.join(("python", "-I", "-B", "-c", source))


def classify(expected: str, result: dict[str, object]) -> str:
    correlations = [
        item.get("correlation", {})
        for item in result.get("operations", [])
        if isinstance(item, dict)
    ]
    statuses = {str(item.get("status")) for item in correlations}
    if expected == "break":
        return "caught" if "VERIFIED_REGRESSION" in statuses else ("unknown" if not statuses else "missed")
    return "correct_safe" if "NO_REGRESSION" in statuses else ("false_alarm" if "VERIFIED_REGRESSION" in statuses else "unknown")


def run_case(case: dict[str, object], pins: dict[str, dict[str, dict[str, str]]], *, image: str, timeout: int) -> dict[str, object]:
    name = str(case["id"]).split("_", 1)[0]
    old = str(case["old"])
    new = str(case["next"])
    with tempfile.TemporaryDirectory(prefix=f"reknit-runtime-{name}-") as directory:
        root = Path(directory)
        source = f"{case['imports']}\n{case['operation']}\n"
        (root / "app.py").write_text(source, encoding="utf-8")
        write_requirements(root, pins[name][old])
        git(root, "init")
        git(root, "config", "user.email", "reknit-runtime@example.invalid")
        git(root, "config", "user.name", "REKNIT Runtime Benchmark")
        git(root, "add", ".")
        git(root, "commit", "-m", "base dependency environment")
        base = git(root, "rev-parse", "HEAD")
        write_requirements(root, pins[name][new])
        git(root, "add", "requirements.txt")
        git(root, "commit", "-m", "dependency upgrade")
        head = git(root, "rev-parse", "HEAD")
        started = time.perf_counter()
        result = open_project(root).review_dependency_change(
            base=base,
            head=head,
            checks=(check_command(case),),
            backend="docker",
            execute=True,
            allow_network=True,
            timeout=timeout,
            docker_image=image,
        ).to_dict()
        result.update({
            "case": case["id"],
            "expected": case["expect"],
            "classification": classify(str(case["expect"]), result),
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        })
        return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--image", default="python:3.12-slim")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    cases = json.loads(LOCK.read_text(encoding="utf-8"))["cases"]
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    selected = [case for case in cases if not args.case or case["id"] in args.case]
    if not selected:
        raise SystemExit("No benchmark cases selected.")
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for case in selected:
        print(f"running {case['id']}", flush=True)
        row = run_case(case, pins, image=args.image, timeout=args.timeout)
        (args.output / f"{case['id']}.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
        rows.append(row)
        print(f"{case['id']}: {row['classification']}", flush=True)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["classification"]] = counts.get(row["classification"], 0) + 1
    summary = {
        "version": 1,
        "benchmark": "original-indirect-eight-case-plus-safe-controls",
        "runner": "reknit.runtime.orchestrator",
        "image": args.image,
        "cases": len(rows),
        "classifications": counts,
        "rows": [{"case": row["case"], "expected": row["expected"], "classification": row["classification"]} for row in rows],
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
