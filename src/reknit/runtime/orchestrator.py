from __future__ import annotations

import json
import shlex
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..execution.backends import DockerExecutionBackend, EnvironmentSpec, ExecutionBackend, LocalVirtualEnvironmentBackend, RemoteSandboxBackend
from ..runtime.correlation import correlate_probe
from ..runtime.models import ProbeCandidate, ProbeSelection
from ..runtime.parity import compare_fingerprints, fingerprint_python
from ..runtime.repair import RepairLimits, generate_dependency_repair_candidates, verify_repair_candidate
from .revisions import materialize_revision


@dataclass(frozen=True)
class ReviewWorkflowResult:
    version: int
    status: str
    backend: str
    base: str
    head: str
    static_review: dict[str, Any]
    probe_selection: dict[str, Any]
    environments: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    operations: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    repairs: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "status": self.status,
            "backend": self.backend,
            "base": self.base,
            "head": self.head,
            "static_review": self.static_review,
            "probe_selection": self.probe_selection,
            "environments": list(self.environments),
            "operations": list(self.operations),
            "repairs": list(self.repairs),
            "warnings": list(self.warnings),
        }

    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)


def _command_args(command: str) -> tuple[str, ...]:
    args = tuple(shlex.split(command, posix=True))
    if not args:
        raise ValueError("Workflow check cannot be empty.")
    if any(token in {"&&", "||", ";", ">", "<", "|"} for token in args):
        raise ValueError("Shell operators are not allowed as separate workflow arguments.")
    return args


def _probe_from_check(command: str) -> ProbeCandidate:
    args = _command_args(command)
    return ProbeCandidate(
        probe_id="check-" + str(abs(hash(args))), probe_type="declared_check",
        target_operation=command, command=args, source_files=(), symbols=(), dependency="__check__",
        relationship="declared-check", selection_reason="Explicit check supplied by the caller.",
        evidence_references=({"kind": "declared-check", "command": command},), confidence="high", estimated_cost_seconds=60, score=0,
    )


def _backend(name: str, *, work_directory: Path, python_executable: str | Path | None) -> ExecutionBackend:
    if name == "local":
        return LocalVirtualEnvironmentBackend(work_directory=work_directory, python_executable=python_executable)
    if name == "docker":
        return DockerExecutionBackend()
    if name == "remote":
        return RemoteSandboxBackend()
    raise ValueError(f"Unsupported execution backend: {name}")


def run_dependency_change_workflow(
    project: Any,
    *,
    base: str,
    head: str = "HEAD",
    checks: Iterable[str] = (),
    probe_budget: int = 20,
    backend: str = "docker",
    execute: bool = False,
    allow_unsafe_host: bool = False,
    allow_network: bool = False,
    timeout: int = 600,
    trace_level: str = "imports",
    docker_image: str = "python:3.12-slim",
    python_executable: str | Path | None = None,
    verify_repairs: bool = False,
    repair_limits: RepairLimits | None = None,
) -> ReviewWorkflowResult:
    """Run the automatic base/PR workflow with explicit security and network policy."""

    static = project.review(base, head, runtime_probes=True, max_probes=20, probe_budget=probe_budget)
    selection_data = static.probe_selection or {"version": 1, "dependencies": [], "candidates": [], "limitations": ["No probe selection was produced."]}
    dependencies = tuple(str(item["name"]) for item in static.changed_dependencies)
    selection = project.select_runtime_probes(dependencies, max_probes=20, max_depth=2, total_budget_seconds=probe_budget) if dependencies else ProbeSelection(1, (), (), ("No changed dependencies were found.",), 20, 2, probe_budget)
    warnings: list[str] = []
    limits = repair_limits or RepairLimits(max_candidates=3, execution_timeout_seconds=min(timeout, 60))
    if not execute:
        warnings.append("Runtime execution was not requested; static analysis and probe selection were retained.")
        return ReviewWorkflowResult(1, "STATIC_ONLY", backend, base, head, static.to_dict(), selection.to_dict(), warnings=tuple(warnings))
    if backend == "local" and not allow_unsafe_host:
        warnings.append("Local venv execution requires allow_unsafe_host=True; a virtual environment is not a security sandbox.")
        return ReviewWorkflowResult(1, "EXECUTION_BLOCKED", backend, base, head, static.to_dict(), selection.to_dict(), warnings=tuple(warnings))

    environments: list[dict[str, Any]] = []
    operations: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="reknit-workflow-") as temporary:
        work = Path(temporary)
        try:
            base_root = materialize_revision(project.root, base, work / "base")
            pr_root = materialize_revision(project.root, head, work / "pr")
            if dependencies:
                from ..project import open_project
                with open_project(pr_root) as head_project:
                    selection = head_project.select_runtime_probes(
                        dependencies, max_probes=20, max_depth=2, total_budget_seconds=probe_budget
                    )
        except (OSError, ValueError) as exc:
            warnings.append(f"Revision materialization failed: {type(exc).__name__}: {exc}")
            return ReviewWorkflowResult(1, "PROVISIONING_FAILURE", backend, base, head, static.to_dict(), selection.to_dict(), warnings=tuple(warnings))
        engine = _backend(backend, work_directory=work, python_executable=python_executable)
        needs_tests = any(probe.probe_type == "application_test" for probe in selection.candidates)
        base_environment = engine.provision(EnvironmentSpec(base_root, base, timeout, allow_network, work / "cache", image=docker_image, application_tests=needs_tests))
        pr_environment = engine.provision(EnvironmentSpec(pr_root, head, timeout, allow_network, work / "cache", image=docker_image, application_tests=needs_tests))
        environments.extend((base_environment.to_dict(), pr_environment.to_dict()))
        if base_environment.status != "ready" or pr_environment.status != "ready":
            warnings.append("At least one revision environment could not be provisioned; no application regression was inferred.")
            engine.cleanup(base_environment)
            engine.cleanup(pr_environment)
            return ReviewWorkflowResult(1, "PROVISIONING_FAILURE", backend, base, head, static.to_dict(), selection.to_dict(), tuple(environments), warnings=tuple(warnings))
        candidates = list(selection.candidates) + [_probe_from_check(command) for command in checks]
        for candidate in candidates:
            try:
                base_run = engine.execute(base_environment, candidate.command, probe_id=candidate.probe_id, timeout=min(timeout, max(1, probe_budget)), trace_level=trace_level)
                pr_run = engine.execute(pr_environment, candidate.command, probe_id=candidate.probe_id, timeout=min(timeout, max(1, probe_budget)), trace_level=trace_level)
                base_fingerprint = fingerprint_python(base_environment.handle.python, dependencies=dependencies, command=candidate.command)
                pr_fingerprint = fingerprint_python(pr_environment.handle.python, dependencies=dependencies, command=candidate.command)
                parity = compare_fingerprints(base_fingerprint, pr_fingerprint)
                correlation = correlate_probe(candidate.dependency, candidate, base_run.observation.to_dict(), pr_run.observation.to_dict(), parity_differences=parity)
                operations.append({
                    "probe": candidate.to_dict(),
                    "base": {"execution": base_run.to_dict(), "fingerprint": base_fingerprint.to_dict()},
                    "pr": {"execution": pr_run.to_dict(), "fingerprint": pr_fingerprint.to_dict()},
                    "correlation": correlation,
                })
            except (OSError, RuntimeError, ValueError) as exc:
                operations.append({"probe": candidate.to_dict(), "status": "EXECUTION_FAILURE", "error": f"{type(exc).__name__}: {exc}"})
        repairs: list[dict[str, Any]] = []
        if verify_repairs:
            repair_candidates, limitations = generate_dependency_repair_candidates(pr_root, static.changed_dependencies, limits)
            warnings.extend(limitations)
            regressions = [item for item in operations if item.get("correlation", {}).get("status") == "VERIFIED_REGRESSION"]
            if not regressions:
                warnings.append("Repair verification was requested, but no verified runtime regression qualified for a repair attempt.")
            for operation in regressions:
                dependency = str(operation["probe"].get("dependency", ""))
                matching = [item for item in repair_candidates if not item.dependency or item.dependency == dependency]
                if not matching:
                    repairs.append({"version": 1, "status": "REPAIR_INCONCLUSIVE", "probe_id": operation["probe"].get("probe_id"), "dependency": dependency, "error": "No bounded repair candidate was generated."})
                    continue
                for candidate in matching[: limits.max_iterations]:
                    base_observation = operation["base"]["execution"]["observation"]
                    pr_observation = operation["pr"]["execution"]["observation"]
                    attempt = verify_repair_candidate(
                        candidate=candidate, pr_root=pr_root, backend=engine, work_directory=work,
                        revision=head, allow_network=allow_network, timeout=timeout,
                        failing_probe=next(item for item in candidates if item.probe_id == operation["probe"]["probe_id"]),
                        base_passed=base_observation.get("status") == "passed" and base_observation.get("returncode") == 0,
                        pr_failed=pr_observation.get("status") == "failed" and pr_observation.get("returncode") not in (None, 0),
                        parity_differences=tuple(operation["correlation"].get("parity_differences", ())),
                        checks=checks, limits=limits,
                    )
                    repair_data = attempt.to_dict()
                    repair_data["probe_id"] = operation["probe"]["probe_id"]
                    repairs.append(repair_data)
                    operation["repair"] = repair_data
                    operation["correlation"] = correlate_probe(
                        dependency, next(item for item in candidates if item.probe_id == operation["probe"]["probe_id"]),
                        base_observation, pr_observation,
                        parity_differences=tuple(operation["correlation"].get("parity_differences", ())),
                        repair=repair_data.get("repaired_operation"),
                    )
        engine.cleanup(base_environment)
        engine.cleanup(pr_environment)
        for environment in environments:
            environment["artifact_directory"] = None
            environment["cleanup"] = "completed; install output retained in report"
    return ReviewWorkflowResult(1, "COMPLETED", backend, base, head, static.to_dict(), selection.to_dict(), tuple(environments), tuple(operations), tuple(warnings), tuple(repairs))
