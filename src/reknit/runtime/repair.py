"""Bounded, evidence-preserving repair candidate generation and verification."""

from __future__ import annotations

import ast
import json
import shlex
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from ..execution.backends import EnvironmentSpec, ExecutionBackend
from ..runtime.models import ProbeCandidate


REPAIR_CANDIDATE = "REPAIR_CANDIDATE"
REPAIR_REJECTED = "REPAIR_REJECTED"
REPAIR_EXECUTION_FAILED = "REPAIR_EXECUTION_FAILED"
REPAIR_TEST_FAILED = "REPAIR_TEST_FAILED"
REPAIR_PASS = "REPAIR_PASS"
VERIFIED_REPAIR = "VERIFIED_REPAIR"
REPAIR_INCONCLUSIVE = "REPAIR_INCONCLUSIVE"


@dataclass(frozen=True)
class RepairLimits:
    max_candidates: int = 3
    max_changed_files: int = 1
    max_patch_bytes: int = 4096
    execution_timeout_seconds: int = 60
    max_iterations: int = 1
    max_regression_checks: int = 8

    def to_dict(self) -> dict[str, int]:
        return {
            "max_candidates": self.max_candidates,
            "max_changed_files": self.max_changed_files,
            "max_patch_bytes": self.max_patch_bytes,
            "execution_timeout_seconds": self.execution_timeout_seconds,
            "max_iterations": self.max_iterations,
            "max_regression_checks": self.max_regression_checks,
        }


@dataclass(frozen=True)
class RepairEdit:
    path: str
    expected: str
    replacement: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "expected": self.expected, "replacement": self.replacement}


@dataclass(frozen=True)
class RepairCandidate:
    candidate_id: str
    kind: str
    description: str
    edits: tuple[RepairEdit, ...]
    dependency: str = ""
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "kind": self.kind,
            "description": self.description,
            "dependency": self.dependency,
            "rationale": self.rationale,
            "edits": [item.to_dict() for item in self.edits],
        }


@dataclass(frozen=True)
class RepairAttempt:
    candidate: RepairCandidate
    status: str
    evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    original_failure_reproduced: bool = False
    repaired_operation: dict[str, Any] | None = None
    regression_checks: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    parity_differences: tuple[str, ...] = field(default_factory=tuple)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "status": self.status,
            "candidate": self.candidate.to_dict(),
            "evidence": list(self.evidence),
            "original_failure_reproduced": self.original_failure_reproduced,
            "repaired_operation": self.repaired_operation,
            "regression_checks": list(self.regression_checks),
            "parity_differences": list(self.parity_differences),
            "error": self.error,
        }


def _safe_relative(path: str) -> str:
    value = PurePosixPath(path.replace("\\", "/"))
    if value.is_absolute() or not value.parts or ".." in value.parts or "." in value.parts:
        raise ValueError(f"Unsafe repair path: {path}")
    return value.as_posix()


def _candidate_bytes(candidate: RepairCandidate) -> int:
    return sum(len(edit.expected.encode("utf-8")) + len(edit.replacement.encode("utf-8")) for edit in candidate.edits)


def validate_candidate(root: Path, candidate: RepairCandidate, limits: RepairLimits) -> tuple[RepairEdit, ...]:
    if not candidate.edits:
        raise ValueError("A repair candidate must contain at least one edit.")
    if len(candidate.edits) > limits.max_changed_files:
        raise ValueError("Repair candidate exceeds the maximum changed-file limit.")
    if _candidate_bytes(candidate) > limits.max_patch_bytes:
        raise ValueError("Repair candidate exceeds the maximum patch-size limit.")
    validated: list[RepairEdit] = []
    for edit in candidate.edits:
        relative = _safe_relative(edit.path)
        path = (root / relative).resolve()
        if root.resolve() not in path.parents:
            raise ValueError(f"Repair path escapes the revision root: {edit.path}")
        if not path.is_file():
            raise ValueError(f"Repair target does not exist: {edit.path}")
        text = path.read_text(encoding="utf-8")
        if not edit.expected or text.count(edit.expected) != 1:
            raise ValueError(f"Repair target is not uniquely matched: {edit.path}")
        validated.append(RepairEdit(relative, edit.expected, edit.replacement))
    return tuple(validated)


def _validate_source(path: Path) -> None:
    if path.suffix == ".py":
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    elif path.suffix == ".toml":
        tomllib.loads(path.read_text(encoding="utf-8"))


def apply_candidate(root: Path, candidate: RepairCandidate, limits: RepairLimits) -> tuple[dict[str, Any], ...]:
    edits = validate_candidate(root, candidate, limits)
    evidence: list[dict[str, Any]] = []
    for edit in edits:
        path = (root / edit.path).resolve()
        original = path.read_text(encoding="utf-8")
        updated = original.replace(edit.expected, edit.replacement, 1)
        path.write_text(updated, encoding="utf-8")
        _validate_source(path)
        evidence.append({
            "path": edit.path,
            "operation": "replace-once",
            "expected_sha256": __import__("hashlib").sha256(original.encode("utf-8")).hexdigest(),
            "result_sha256": __import__("hashlib").sha256(updated.encode("utf-8")).hexdigest(),
        })
    return tuple(evidence)


def generate_dependency_repair_candidates(
    pr_root: Path,
    changed_dependencies: Iterable[dict[str, Any]],
    limits: RepairLimits,
) -> tuple[tuple[RepairCandidate, ...], tuple[str, ...]]:
    """Generate only exact, one-file dependency-constraint rollback candidates."""

    candidates: list[RepairCandidate] = []
    limitations: list[str] = []
    for item in changed_dependencies:
        if len(candidates) >= limits.max_candidates:
            limitations.append("Maximum repair candidate limit reached.")
            break
        before, after = item.get("base"), item.get("head")
        manifest = item.get("manifest")
        name = str(item.get("name", "dependency"))
        if not isinstance(before, str) or not isinstance(after, str) or not isinstance(manifest, str):
            limitations.append(f"{name}: no reversible dependency constraint was available.")
            continue
        path = pr_root / manifest
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            limitations.append(f"{name}: dependency manifest is unavailable in the PR revision.")
            continue
        if text.count(after) != 1:
            limitations.append(f"{name}: the PR constraint was not uniquely found in {manifest}.")
            continue
        candidate_id = f"constraint-revert-{len(candidates) + 1}"
        candidates.append(RepairCandidate(
            candidate_id=candidate_id,
            kind="dependency-constraint-adjustment",
            description=f"Restore {name} from {after} to the base constraint {before}.",
            dependency=name,
            rationale="The candidate is a one-file, exact reversal of the dependency change under review.",
            edits=(RepairEdit(manifest, after, before),),
        ))
    return tuple(candidates), tuple(limitations)


def verify_repair_candidate(
    *,
    candidate: RepairCandidate,
    pr_root: Path,
    backend: ExecutionBackend,
    work_directory: Path,
    revision: str,
    allow_network: bool,
    timeout: int,
    failing_probe: ProbeCandidate,
    base_passed: bool,
    pr_failed: bool,
    parity_differences: tuple[str, ...],
    checks: Iterable[str],
    limits: RepairLimits,
) -> RepairAttempt:
    """Apply and execute one candidate in a fresh backend environment."""

    if not base_passed or not pr_failed:
        return RepairAttempt(candidate, REPAIR_INCONCLUSIVE, error="The original base-pass/PR-failure precondition was not established.")
    if parity_differences:
        return RepairAttempt(candidate, REPAIR_INCONCLUSIVE, parity_differences=parity_differences, error="Environment parity was not established before repair verification.")
    candidate_root = work_directory / "repairs" / candidate.candidate_id
    try:
        candidate_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(pr_root, candidate_root)
        edit_evidence = apply_candidate(candidate_root, candidate, limits)
    except (OSError, UnicodeError, ValueError, SyntaxError, tomllib.TOMLDecodeError) as exc:
        return RepairAttempt(candidate, REPAIR_REJECTED, error=f"{type(exc).__name__}: {exc}")

    environment = backend.provision(EnvironmentSpec(candidate_root, f"{revision}:{candidate.candidate_id}", timeout, allow_network, work_directory / "cache"))
    try:
        if environment.status != "ready":
            return RepairAttempt(candidate, REPAIR_EXECUTION_FAILED, evidence=edit_evidence, error=environment.error or "Repair environment provisioning failed.")
        repaired = backend.execute(environment, failing_probe.command, probe_id=f"repair-{candidate.candidate_id}", timeout=min(timeout, limits.execution_timeout_seconds))
        repaired_data = repaired.to_dict()
        if repaired.observation.status != "passed":
            return RepairAttempt(candidate, REPAIR_TEST_FAILED, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, error="The original failing operation still failed after the candidate was applied.")
        check_results: list[dict[str, Any]] = []
        check_values = list(checks)[: limits.max_regression_checks]
        if not check_values:
            return RepairAttempt(candidate, REPAIR_INCONCLUSIVE, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, error="The operation passed, but no regression check was supplied for independent verification.")
        for index, command in enumerate(check_values):
            if any(operator in command for operator in ("&&", "||", ";", ">", "<", "|")):
                return RepairAttempt(candidate, REPAIR_REJECTED, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, error=f"Shell operators are not allowed in regression checks: {command}")
            try:
                check_args = tuple(shlex.split(command, posix=True))
            except ValueError as exc:
                return RepairAttempt(candidate, REPAIR_REJECTED, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, error=f"Invalid regression check: {exc}")
            if not check_args:
                return RepairAttempt(candidate, REPAIR_REJECTED, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, error="Regression checks cannot be empty.")
            check_probe = ProbeCandidate(
                probe_id=f"repair-{candidate.candidate_id}-check-{index + 1}", probe_type="repair_regression_check",
                target_operation=command, command=check_args, source_files=(), symbols=(), dependency="__check__",
                relationship="repair-check", selection_reason="Explicit regression check supplied by the caller.", confidence="high",
            )
            check_run = backend.execute(environment, check_probe.command, probe_id=check_probe.probe_id, timeout=min(timeout, limits.execution_timeout_seconds))
            check_results.append({"command": command, "execution": check_run.to_dict()})
            if check_run.observation.status != "passed":
                return RepairAttempt(candidate, REPAIR_TEST_FAILED, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, regression_checks=tuple(check_results), error=f"Regression check failed: {command}")
        return RepairAttempt(candidate, VERIFIED_REPAIR, evidence=edit_evidence, original_failure_reproduced=True, repaired_operation=repaired_data, regression_checks=tuple(check_results))
    except (OSError, RuntimeError, ValueError) as exc:
        return RepairAttempt(candidate, REPAIR_EXECUTION_FAILED, evidence=edit_evidence, error=f"{type(exc).__name__}: {exc}")
    finally:
        backend.cleanup(environment)


def attempts_to_dict(attempts: Iterable[RepairAttempt]) -> list[dict[str, Any]]:
    return [attempt.to_dict() for attempt in attempts]
