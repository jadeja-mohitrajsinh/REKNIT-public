from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .correlation import correlate_probe
from .models import ProbeSelection
from .parity import compare_fingerprints, fingerprint_python
from .tracing import run_traced_command


def compare_probe_selection(
    selection: ProbeSelection,
    *,
    base_root: str | Path,
    pr_root: str | Path,
    base_python: str | Path | None = None,
    pr_python: str | Path | None = None,
    base_dependencies: Iterable[str] = (),
    pr_dependencies: Iterable[str] = (),
    timeout: int = 60,
    trace_level: str = "imports",
) -> dict[str, object]:
    """Run selected operations against two prepared revisions.

    Environment construction is deliberately outside this function. Callers
    must prepare the two exact dependency environments using a trusted local
    backend or a security-grade remote backend before invoking it.
    """

    results: list[dict[str, object]] = []
    for candidate in selection.candidates:
        base_fingerprint = fingerprint_python(base_python, dependencies=base_dependencies, command=candidate.command)
        pr_fingerprint = fingerprint_python(pr_python, dependencies=pr_dependencies, command=candidate.command)
        differences = compare_fingerprints(base_fingerprint, pr_fingerprint)
        base_run = run_traced_command(candidate.command, cwd=base_root, probe_id=candidate.probe_id, timeout=timeout, level=trace_level, python_executable=base_python)
        pr_run = run_traced_command(candidate.command, cwd=pr_root, probe_id=candidate.probe_id, timeout=timeout, level=trace_level, python_executable=pr_python)
        correlation = correlate_probe(candidate.dependency, candidate, base_run.observation.to_dict(), pr_run.observation.to_dict(), parity_differences=differences)
        results.append({
            "probe": candidate.to_dict(),
            "base": {"execution": base_run.to_dict(), "fingerprint": base_fingerprint.to_dict()},
            "pr": {"execution": pr_run.to_dict(), "fingerprint": pr_fingerprint.to_dict()},
            "correlation": correlation,
        })
    return {
        "version": 1,
        "selection": selection.to_dict(),
        "results": results,
        "limitations": [
            "Probe comparison assumes the caller prepared exact dependency environments.",
            "Runtime tracing observes selected operations only; it is not complete coverage.",
        ],
    }
