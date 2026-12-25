from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class EvidenceStatus:
    STATIC_CONFIRMED = "STATIC_CONFIRMED"
    RUNTIME_OBSERVED = "RUNTIME_OBSERVED"
    BASELINE_PASS = "BASELINE_PASS"
    PR_FAILURE = "PR_FAILURE"
    REPAIR_PASS = "REPAIR_PASS"
    VERIFIED_REGRESSION = "VERIFIED_REGRESSION"
    VERIFIED_REPAIR = "VERIFIED_REPAIR"
    STATIC_ONLY = "STATIC_ONLY"
    INCONCLUSIVE = "INCONCLUSIVE"
    ENVIRONMENT_MISMATCH = "ENVIRONMENT_MISMATCH"
    PRE_EXISTING_FAILURE = "PRE_EXISTING_FAILURE"
    NO_REGRESSION = "NO_REGRESSION"


@dataclass(frozen=True)
class EnvironmentFingerprint:
    """Comparable execution metadata without storing raw environment values."""

    version: int
    python_executable: str
    python_version: str
    implementation: str
    os: str
    architecture: str
    dependency_versions: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    environment_hash: str = ""
    command: tuple[str, ...] = field(default_factory=tuple)
    configuration_hash: str = ""
    package_manager: str = ""
    lockfile_hash: str = ""
    commit_sha: str = ""
    probe_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "python_executable": self.python_executable,
            "python_version": self.python_version,
            "implementation": self.implementation,
            "os": self.os,
            "architecture": self.architecture,
            "dependency_versions": {key: value for key, value in self.dependency_versions},
            "environment_hash": self.environment_hash,
            "command": list(self.command),
            "configuration_hash": self.configuration_hash,
            "package_manager": self.package_manager,
            "lockfile_hash": self.lockfile_hash,
            "commit_sha": self.commit_sha,
            "probe_id": self.probe_id,
        }


@dataclass(frozen=True)
class ProbeCandidate:
    """A bounded operation selected from MAP evidence."""

    probe_id: str
    probe_type: str
    target_operation: str
    command: tuple[str, ...]
    source_files: tuple[str, ...]
    symbols: tuple[str, ...]
    dependency: str
    relationship: str
    selection_reason: str
    evidence_references: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    confidence: str = "low"
    estimated_cost_seconds: int = 1
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe_id": self.probe_id,
            "probe_type": self.probe_type,
            "target_operation": self.target_operation,
            "command": list(self.command),
            "source_files": list(self.source_files),
            "symbols": list(self.symbols),
            "dependency": self.dependency,
            "relationship": self.relationship,
            "selection_reason": self.selection_reason,
            "evidence_references": list(self.evidence_references),
            "confidence": self.confidence,
            "estimated_cost_seconds": self.estimated_cost_seconds,
            "score": self.score,
        }


@dataclass(frozen=True)
class ProbeSelection:
    version: int
    dependencies: tuple[str, ...]
    candidates: tuple[ProbeCandidate, ...]
    limitations: tuple[str, ...] = field(default_factory=tuple)
    max_probes: int = 0
    max_depth: int = 0
    total_budget_seconds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "dependencies": list(self.dependencies),
            "candidates": [item.to_dict() for item in self.candidates],
            "limitations": list(self.limitations),
            "limits": {
                "max_probes": self.max_probes,
                "max_depth": self.max_depth,
                "total_budget_seconds": self.total_budget_seconds,
            },
        }


@dataclass(frozen=True)
class RuntimeObservation:
    """Observed behavior from one operation; never implies complete coverage."""

    probe_id: str
    status: str
    returncode: int | None
    imported_modules: tuple[str, ...] = field(default_factory=tuple)
    executed_files: tuple[str, ...] = field(default_factory=tuple)
    function_entries: tuple[str, ...] = field(default_factory=tuple)
    exception_type: str | None = None
    traceback_file: str | None = None
    traceback_line: int | None = None
    stderr: str = ""
    stdout: str = ""
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe_id": self.probe_id,
            "status": self.status,
            "returncode": self.returncode,
            "imported_modules": list(self.imported_modules),
            "executed_files": list(self.executed_files),
            "function_entries": list(self.function_entries),
            "exception_type": self.exception_type,
            "traceback_file": self.traceback_file,
            "traceback_line": self.traceback_line,
            "stderr": self.stderr,
            "stdout": self.stdout,
            "warning": self.warning,
        }
