"""Explicit execution policy, environment discovery, and runners."""

from .environment import EnvironmentHandle, create_local_environment, discover_python_executable, docker_available
from .backends import DockerExecutionBackend, EnvironmentSpec, ExecutionBackend, LocalVirtualEnvironmentBackend, ProvisionedEnvironment, RemoteSandboxBackend
from .policy import VerificationPlan, plan_verification
from .runner import ExecutionResult, run_verification

__all__ = [
    "EnvironmentHandle", "ExecutionResult", "VerificationPlan", "create_local_environment",
    "discover_python_executable", "docker_available", "plan_verification", "run_verification",
    "DockerExecutionBackend", "EnvironmentSpec", "ExecutionBackend", "LocalVirtualEnvironmentBackend",
    "ProvisionedEnvironment", "RemoteSandboxBackend",
]
