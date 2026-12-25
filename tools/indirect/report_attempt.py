"""Create an honest case-by-case report from an unchanged benchmark attempt."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def build_report(lock_path: Path, attempt_directory: Path) -> dict:
    locked = json.loads(lock_path.read_text(encoding="utf-8"))
    docker = json.loads((attempt_directory / "docker.json").read_text(encoding="utf-8"))
    docker_log = (attempt_directory / "docker.log").read_text(encoding="utf-8", errors="replace").strip()
    blocked = docker.get("exit") != 0
    reason = "Docker readiness failed before any benchmark case executed." if blocked else "The attempt did not contain a failed Docker readiness stage."
    summary_path = attempt_directory / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
    pins_path = attempt_directory / "replay-pins.json"
    pins = json.loads(pins_path.read_text(encoding="utf-8")) if pins_path.is_file() else {}
    cases = []
    for case in locked["cases"]:
        row = next((item for item in (summary or {}).get("rows", []) if item.get("id") == case["id"]), None)
        verify_path = attempt_directory / f"verify-{case['id']}.json"
        verify = json.loads(verify_path.read_text(encoding="utf-8")) if verify_path.is_file() else None
        chain = case["id"].split("_")[0]
        static_path = attempt_directory / f"static-{case['id']}.json"
        static = json.loads(static_path.read_text(encoding="utf-8")) if static_path.is_file() else {}
        checks = ((static.get("reknit") or {}).get("checks") or [])
        base_run = verify.get("runs", [None, None])[0] if verify else None
        pr_run = verify.get("runs", [None, None])[1] if verify else None
        completed = bool(summary and row and verify and verify.get("verified"))
        scores = row.get("scores", {}) if row else {}
        reknit_score = scores.get("reknit")
        cases.append({
            "id": case["id"],
            "expected": case["expect"],
            "status": "BLOCKED" if blocked else ("COMPLETED" if completed else "INCOMPLETE"),
            "dependency": case["dep"],
            "base_version": case["old"],
            "pr_version": case["next"],
            "failure_phase": "docker-readiness" if blocked else None,
            "reason": reason if blocked else (row.get("details", {}).get("reknit") if row else "No case result recorded."),
            "detection_latency_seconds": None,
            "reknit": {"classification": reknit_score, "detail": row.get("details", {}).get("reknit") if row else None},
            "affected_symbols": [
                {"file": item.get("file"), "line": item.get("line"), "symbol": item.get("symbol"), "kind": item.get("kind")}
                for item in checks
            ],
            "map_relationships": [
                {"file": item.get("file"), "line": item.get("line"), "kind": item.get("kind"), "status": item.get("candidate", {}).get("status")}
                for item in checks
            ],
            "selected_runtime_probes": [],
            "executions": {"base": base_run, "pr": pr_run},
            "dependency_versions": {"base": pins.get(chain, {}).get(case["old"]), "pr": pins.get(chain, {}).get(case["next"])},
            "environment_fingerprints": None,
            "evidence_classification": reknit_score or ("VERIFIED_BREAK" if case["expect"] == "break" and completed else "VERIFIED_SAFE" if completed else "BLOCKED"),
        })
    if summary:
        totals = summary.get("totals", {})
        metrics = {}
        for tool, total in totals.items():
            tp = int(total.get("caught", 0))
            fp = int(total.get("false_alarm", 0))
            fn = int(total.get("missed", 0))
            tn = int(total.get("correct_safe", 0))
            metrics[tool] = {
                "true_positive": tp, "false_positive": fp, "false_negative": fn, "true_negative": tn,
                "precision": round(tp / (tp + fp), 6) if tp + fp else None,
                "recall": round(tp / (tp + fn), 6) if tp + fn else None,
                "false_positive_rate": round(fp / (fp + tn), 6) if fp + tn else None,
                "unknown_outcomes": int(total.get("unknown", 0)),
                "infrastructure_failures": int(total.get("setup_failed", 0)),
            }
        return {
            "version": 1,
            "status": "COMPLETED",
            "benchmark": "original-indirect-eight-case-plus-safe-controls",
            "runner_scope": "The locked runner evaluates REKNIT's locked analyzer, packaged under the historical snippetcompat name, plus the registered comparison tools; it does not invoke src/reknit/runtime/orchestrator.py.",
            "lock_sha256": locked.get("lock_sha256"),
            "rule_hash": locked.get("rule_hash"),
            "attempt_directory": str(attempt_directory),
            "infrastructure_failure": None,
            "metrics": metrics,
            "timing": summary.get("times"),
            "tool_seconds": summary.get("tool_seconds"),
            "cases": cases,
            "decision": summary.get("decision"),
            "verified_pairs": summary.get("verified_pairs"),
            "note": "Blocked cases are excluded from TP/FP/FN/TN metrics. This completed result is the original locked benchmark scope, not validation of the newer runtime orchestrator.",
        }
    return {
        "version": 1,
        "status": "BLOCKED" if blocked else "INCOMPLETE",
        "benchmark": "original-indirect-eight-case-plus-safe-controls",
        "runner_scope": "The locked runner evaluates REKNIT's locked analyzer, packaged under the historical snippetcompat name, plus the registered comparison tools; it does not invoke src/reknit/runtime/orchestrator.py.",
        "lock_sha256": locked.get("lock_sha256"),
        "rule_hash": locked.get("rule_hash"),
        "attempt_directory": str(attempt_directory),
        "infrastructure_failure": {"phase": "docker-readiness", "log": docker_log, "exit": docker.get("exit")},
        "metrics": None,
        "cases": cases,
        "note": "Blocked cases are excluded from TP/FP/FN/TN metrics and must not be reported as detections or misses.",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--lock", type=Path, default=Path(__file__).resolve().parents[2] / "evidence" / "indirect-locked.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = build_report(args.lock, args.attempt)
    output = args.output or args.attempt / "case-report.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(output)
    print(json.dumps({"status": report["status"], "cases": len(report["cases"]), "metrics": report["metrics"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
