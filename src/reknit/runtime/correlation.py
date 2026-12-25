from __future__ import annotations

from typing import Any
import json

from .models import EvidenceStatus, ProbeCandidate


def _passed(value: dict[str, Any] | None) -> bool:
    if value and isinstance(value.get("observation"), dict):
        value = value["observation"]
    return bool(value and value.get("status") in {"passed", "check_passed", "BASELINE_PASS", "REPAIR_PASS", "VERIFIED_REPAIR"} and value.get("returncode", 0) == 0)


def _failed(value: dict[str, Any] | None) -> bool:
    if value and isinstance(value.get("observation"), dict):
        value = value["observation"]
    return bool(value and value.get("status") in {"failed", "check_failed", "PR_FAILURE"} and value.get("returncode") not in (None, 0))


def _trace_matches(dependency: str, observation: dict[str, Any] | None, probe: ProbeCandidate) -> bool:
    if not observation:
        return False
    alias = dependency.lower().replace("-", "_")
    modules = [str(item).lower().replace("-", "_") for item in observation.get("imported_modules", [])]
    text = " ".join(str(item) for item in (observation.get("stderr", ""), observation.get("traceback_file", ""))).lower().replace("-", "_")
    return any(alias in item for item in modules) or alias in text or bool(set(observation.get("executed_files", [])) & set(probe.source_files))


def correlate_probe(
    dependency: str,
    probe: ProbeCandidate,
    base: dict[str, Any] | None,
    pr: dict[str, Any] | None,
    *,
    parity_differences: tuple[str, ...] = (),
    repair: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Correlate one probe without attributing a failure from a dependency name alone."""

    static_match = bool(probe.evidence_references)
    runtime_match = _trace_matches(dependency, pr, probe)
    if parity_differences:
        status = EvidenceStatus.ENVIRONMENT_MISMATCH
        reason = "Base and PR fingerprints differ: " + ", ".join(parity_differences)
    elif _passed(base) and _failed(pr):
        if runtime_match or static_match:
            status = EvidenceStatus.VERIFIED_REGRESSION
            reason = "The base probe passed, the PR probe failed, and the changed dependency has traceable static or runtime evidence."
        else:
            status = EvidenceStatus.INCONCLUSIVE
            reason = "The base passed and PR failed, but the failure could not be connected to the changed dependency."
    elif _failed(base) and _failed(pr):
        status = EvidenceStatus.PRE_EXISTING_FAILURE
        reason = "The operation failed on both revisions; the PR is not sufficient evidence of a new regression."
    elif _passed(base) and _passed(pr):
        status = EvidenceStatus.NO_REGRESSION
        reason = "The comparable operation passed on both revisions."
    else:
        status = EvidenceStatus.INCONCLUSIVE
        reason = "A comparable base/PR result was not available."
    new_failures = []
    if probe.probe_type == "application_test" and not parity_differences:
        def outcomes(observation):
            for line in str((observation or {}).get("stdout", "")).splitlines():
                if line.startswith("REKNIT_TESTS="):
                    try:
                        parsed = json.loads(line.partition("=")[2])
                        return parsed if isinstance(parsed, dict) else {}
                    except ValueError:
                        return {}
            return {}
        left, right = outcomes(base), outcomes(pr)
        comparable = {name for name in left if left[name] == "passed" and name in right}
        new_failures = sorted(name for name in comparable if right[name] == "failed")
        if new_failures and (static_match or runtime_match):
            status = EvidenceStatus.VERIFIED_REGRESSION
            reason = "The same application test passed on base and failed on the PR."
        elif status == EvidenceStatus.NO_REGRESSION and not any(right[name] == "passed" for name in comparable):
            status = EvidenceStatus.INCONCLUSIVE
            reason = "No passing application test could be matched across revisions."
    evidence: list[str] = []
    if static_match:
        evidence.append(EvidenceStatus.STATIC_CONFIRMED)
    if runtime_match:
        evidence.append(EvidenceStatus.RUNTIME_OBSERVED)
    if _passed(base):
        evidence.append(EvidenceStatus.BASELINE_PASS)
    if _failed(pr):
        evidence.append(EvidenceStatus.PR_FAILURE)
    if repair and _passed(repair) and _failed(pr) and not parity_differences:
        status = EvidenceStatus.VERIFIED_REPAIR
        reason = "The repaired operation passed after the PR operation failed, under a comparable environment."
        evidence.append(EvidenceStatus.REPAIR_PASS)
    return {
        "version": 1, "status": status, "dependency": dependency, "probe_id": probe.probe_id,
        "reason": reason, "evidence_statuses": list(dict.fromkeys(evidence)),
        "static_relationship": static_match, "runtime_relationship": runtime_match,
        "parity_differences": list(parity_differences),
        **({"new_test_failures": new_failures} if probe.probe_type == "application_test" else {}),
    }
