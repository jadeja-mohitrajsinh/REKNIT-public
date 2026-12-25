"""Standalone REKNIT Python package foundation."""

__version__ = "1.3.1"

from .errors import (
    ConfigurationError,
    FeatureUnavailableError,
    IndexStaleError,
    InvalidConfigError,
    InvalidInputError,
    ReadOnlyError,
    ReKnitError,
)
from .index.service import IndexRefreshResult
from .models import DoctorResult, ProjectOverview, RetrievalResult
from .project import Project, open_project
from .review.dependencies import ReviewResult
from .output.report import load_report, save_report
from .web import DEFAULT_WEB_URL, build_web_url, open_in_web
from .execution import (
    DockerExecutionBackend,
    EnvironmentSpec,
    ExecutionBackend,
    LocalVirtualEnvironmentBackend,
    ProvisionedEnvironment,
    RemoteSandboxBackend,
)
from .runtime import EvidenceStatus, EnvironmentFingerprint, ProbeCandidate, ProbeSelection, RuntimeObservation
from .runtime.orchestrator import ReviewWorkflowResult, run_dependency_change_workflow
from .runtime.repair import RepairAttempt, RepairCandidate, RepairEdit, RepairLimits

__all__ = [
    "ConfigurationError",
    "DoctorResult",
    "FeatureUnavailableError",
    "IndexStaleError",
    "InvalidConfigError",
    "InvalidInputError",
    "IndexRefreshResult",
    "Project",
    "ProjectOverview",
    "ReadOnlyError",
    "RetrievalResult",
    "ReviewResult",
    "save_report",
    "load_report",
    "DEFAULT_WEB_URL",
    "build_web_url",
    "open_in_web",
    "EnvironmentSpec",
    "ExecutionBackend",
    "ProvisionedEnvironment",
    "DockerExecutionBackend",
    "LocalVirtualEnvironmentBackend",
    "RemoteSandboxBackend",
    "EvidenceStatus",
    "EnvironmentFingerprint",
    "ProbeCandidate",
    "ProbeSelection",
    "RuntimeObservation",
    "ReviewWorkflowResult",
    "run_dependency_change_workflow",
    "RepairAttempt",
    "RepairCandidate",
    "RepairEdit",
    "RepairLimits",
    "ReKnitError",
    "open_project",
]
