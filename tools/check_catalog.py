"""Check labeled findings across accepted, rejected and Unknown paths."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.core import analyze, baseline_for, hosted_plan
from snippetcompat.recipes import CASES

ROWS = [
    ("pdf2zh-gradio", "incident", {}, "declared", "Allowed"),
    ("pdf2zh-gradio", "incident", {}, "call", "Signature rejects"),
    ("pdf2zh-gradio", "incident", {}, "import", "Import missing"),
    ("pdf2zh-gradio", "incident", {"gradio": "5.35.0"}, "call", "Signature accepts"),
    ("pdf2zh-gradio", "incident", {"gradio": "5.35.0"}, "import", "Import present"),
    ("pdf2zh-gradio", "unknown", {}, "call", "Unknown"),
    ("pdf2zh-gradio", "unknown", {}, "declared", "Unknown"),
    ("pdf2zh-gradio", "unknown", {}, "import", "Unknown"),
    ("pdf2zh-gradio", "incident", {"gradio": "5.36.0"}, "declared", "Excluded"),
    ("pdf2zh-gradio", "incident", {"gradio": "5.36.0"}, "call", "Unknown"),
    ("pdf2zh-gradio", "incident", {}, "runtime", "Not run"),
    ("anthropic-httpx", "incident", {}, "call", "Signature rejects"),
    ("anthropic-httpx", "incident", {"httpx": "0.27.2"}, "call", "Signature accepts"),
    ("anthropic-httpx", "updated", {}, "call", "Signature accepts"),
    ("anthropic-httpx", "explicit", {}, "call", "Signature rejects"),
    ("anthropic-httpx", "explicit", {"httpx": "0.27.2"}, "call", "Signature accepts"),
    ("anthropic-httpx", "incident", {}, "declared", "Allowed"),
    ("anthropic-httpx", "unknown", {}, "call", "Unknown"),
    ("starlette-httpx", "incident", {}, "call", "Signature rejects"),
    ("starlette-httpx", "incident", {"httpx": "0.27.2"}, "call", "Signature accepts"),
    ("starlette-httpx", "updated", {}, "call", "Signature accepts"),
    ("starlette-httpx", "incident", {}, "declared", "Allowed"),
    ("starlette-httpx", "unknown", {}, "call", "Unknown"),
    ("starlette-httpx", "unknown", {}, "declared", "Unknown"),
    ("speaches-gradio", "incident", {}, "declared", "Allowed"),
    ("speaches-gradio", "incident", {}, "call", "Signature rejects"),
    ("speaches-gradio", "incident", {"gradio": "5.49.1"}, "call", "Signature accepts"),
    ("speaches-gradio", "incident", {}, "runtime", "Not run"),
    ("speaches-gradio", "unknown", {}, "call", "Unknown"),
]


if __name__ == "__main__":
    for case_id, scenario, override, layer, expected in ROWS:
        case = CASES[case_id]
        versions = {**baseline_for(case, scenario), **override}
        result = analyze(case_id, versions, case["target"],
                         proxy_mode="explicit" if scenario == "explicit" else "default")
        actual = result[layer]["status"]
        print(json.dumps({"case": case_id, "scenario": scenario, "versions": versions,
                          "layer": layer, "expected": expected, "actual": actual}))
        assert expected == actual, (case_id, scenario, expected, actual)
    sdk = CASES["anthropic-httpx"]
    sdk_call = analyze("anthropic-httpx", sdk["baseline"], sdk["target"])["call"]
    assert sdk_call["evidence"][0]["line"] == 860
    assert "SyncHttpxClientWrapper" in sdk_call["detail"]
    report = hosted_plan("pdf2zh-gradio", "incident", "gradio==5.35.0", "compare")
    assert [p["findings"]["dependency"]["status"] for p in report["plans"]] == [
        "Conflict", "Recorded uv resolution"]
    assert len(report["plans"][1]["candidate"]) == 135
    speaches = CASES["speaches-gradio"]
    current = analyze("speaches-gradio", speaches["baseline"], speaches["target"],
                      {"speaches": ["gradio>=5.49.1"]})
    assert current["declared"]["status"] == "Allowed"
    assert current["call"]["reason"] == "source_identity_unverified"
    report = hosted_plan("speaches-gradio", "incident", "gradio==5.49.1", "keep")
    assert report["source_commit"] == speaches["source_commit"]
    assert report["plans"][0]["findings"]["call"]["status"] == "Signature accepts"
    assert report["plans"][0]["findings"]["dependency"]["reason"] == "recorded_source_only_uv"
    assert report["ranked_plans"] == []
    assert report["plans"][0]["candidate"]["gradio"] == "5.49.1"
    assert len(json.dumps(report).encode()) < 64 * 1024
    assert report["plans"][0]["findings"]["runtime"]["status"] == "Not run"
