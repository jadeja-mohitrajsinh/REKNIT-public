from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from time import perf_counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..runtime.parity import fingerprint_python
from ..runtime.tracing import TracedExecution, _trace_observation, _BOOTSTRAP, run_traced_command
from .environment import EnvironmentHandle, create_local_environment, docker_available


def _redact_output(value: str) -> str:
    lines = []
    for line in value.splitlines():
        lower = line.lower()
        if any(marker in lower for marker in ("password=", "token=", "secret=", "api_key=", "authorization:")):
            lines.append("[REDACTED SENSITIVE OUTPUT]")
        else:
            lines.append(line)
    return "\n".join(lines)[-20_000:]


@dataclass(frozen=True)
class EnvironmentSpec:
    root: Path
    revision: str
    timeout_seconds: int = 600
    allow_network: bool = False
    cache_directory: Path | None = None
    dependency_files: tuple[str, ...] = ()
    package_manager: str | None = None
    image: str = "python:3.12-slim"
    application_tests: bool = False


@dataclass
class ProvisionedEnvironment:
    status: str
    specification: EnvironmentSpec
    handle: EnvironmentHandle | None = None
    package_manager: str | None = None
    exact: bool = False
    installed_dependencies: dict[str, str] = field(default_factory=dict)
    install_stdout: str = ""
    install_stderr: str = ""
    artifact_directory: Path | None = None
    error: str | None = None
    container_id: str | None = None
    trace_directory: Path | None = None
    _owned_directory: Path | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "revision": self.specification.revision,
            "root": str(self.specification.root),
            "backend": self.handle.backend if self.handle else "none",
            "isolation": self.handle.isolation if self.handle else "none",
            "package_manager": self.package_manager,
            "exact": self.exact,
            "installed_dependencies": dict(self.installed_dependencies),
            "install_stdout": _redact_output(self.install_stdout),
            "install_stderr": _redact_output(self.install_stderr),
            "artifact_directory": str(self.artifact_directory) if self.artifact_directory else None,
            "error": self.error,
            "container_id": self.container_id,
            "trace_directory": str(self.trace_directory) if self.trace_directory else None,
        }


class ExecutionBackend:
    """Backend contract for provisioning, execution, and cleanup."""

    name = "abstract"

    def provision(self, specification: EnvironmentSpec) -> ProvisionedEnvironment:
        raise NotImplementedError

    def execute(self, environment: ProvisionedEnvironment, command: Iterable[str], *, probe_id: str, timeout: int = 60, trace_level: str = "imports") -> TracedExecution:
        raise NotImplementedError

    def cleanup(self, environment: ProvisionedEnvironment) -> None:
        raise NotImplementedError


def _exact_requirement_lines(path: Path) -> bool:
    if not path.is_file():
        return False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith(("#", "-")):
            continue
        if "==" not in line or any(operator in line for operator in (">", "<", "~=", "!=")):
            return False
    return True


def _dependency_files(root: Path) -> tuple[Path, ...]:
    candidates = [root / "uv.lock", root / "requirements.txt", root / "pyproject.toml"]
    return tuple(path for path in candidates if path.is_file())


def _installed_versions(python: Path) -> dict[str, str]:
    script = (
        "import importlib.metadata,json; print(json.dumps({"
        "d.metadata['Name'].lower():d.version for d in importlib.metadata.distributions()}))"
    )
    completed = subprocess.run([str(python), "-I", "-c", script], capture_output=True, text=True, check=False, timeout=30)
    if completed.returncode != 0:
        return {}
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {}
    return {str(key): str(item) for key, item in value.items()}


class LocalVirtualEnvironmentBackend(ExecutionBackend):
    """Local venv backend. It is explicit process isolation, not a sandbox."""

    name = "local-venv"

    def __init__(self, *, work_directory: str | Path | None = None, python_executable: str | Path | None = None):
        self.work_directory = Path(work_directory).resolve() if work_directory else None
        self.python_executable = Path(python_executable).resolve() if python_executable else None

    def provision(self, specification: EnvironmentSpec) -> ProvisionedEnvironment:
        artifact_directory = Path(tempfile.mkdtemp(prefix="reknit-env-", dir=str(self.work_directory) if self.work_directory else None))
        environment_root = artifact_directory / "venv"
        result = ProvisionedEnvironment("provisioning", specification, artifact_directory=artifact_directory, _owned_directory=artifact_directory)
        try:
            handle = create_local_environment(environment_root, python_executable=self.python_executable, with_pip=True)
            result.handle = handle
        except (OSError, RuntimeError, ValueError) as exc:
            result.status = "PROVISIONING_FAILURE"
            result.error = f"virtual environment creation failed: {type(exc).__name__}: {exc}"
            return result
        files = _dependency_files(specification.root)
        if not files:
            result.status = "ready"
            result.package_manager = "none"
            result.exact = True
            return result
        lockfile = specification.root / "uv.lock"
        requirements = specification.root / "requirements.txt"
        pyproject = specification.root / "pyproject.toml"
        manager = specification.package_manager
        if manager is None:
            manager = "uv" if lockfile.is_file() or shutil.which("uv") else "pip"
        result.package_manager = manager
        if manager == "uv" and not shutil.which("uv"):
            result.status = "PROVISIONING_FAILURE"
            result.error = "uv was selected but is unavailable; exact dependency provisioning was not attempted."
            return result
        if manager not in {"uv", "pip"}:
            result.status = "PROVISIONING_FAILURE"
            result.error = f"Unsupported package manager: {manager}"
            return result
        if lockfile.is_file() and manager == "uv":
            command = ["uv", "pip", "sync", "--python", str(handle.python), str(lockfile)]
            result.exact = True
        elif requirements.is_file():
            command = [manager, "pip", "install", "--python", str(handle.python), "-r", str(requirements)] if manager == "uv" else [str(handle.python), "-m", "pip", "install", "-r", str(requirements)]
            result.exact = _exact_requirement_lines(requirements)
        elif pyproject.is_file():
            command = ["uv", "pip", "install", "--python", str(handle.python), str(pyproject)] if manager == "uv" else [str(handle.python), "-m", "pip", "install", str(pyproject)]
            result.exact = False
        else:
            result.status = "PROVISIONING_FAILURE"
            result.error = "No supported dependency source was found."
            return result
        if not specification.allow_network:
            if manager == "uv":
                command.insert(2, "--offline")
            else:
                command.extend(["--no-index"])
        env = {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "WINDIR": os.environ.get("WINDIR", "")}
        if specification.cache_directory:
            specification.cache_directory.mkdir(parents=True, exist_ok=True)
            env["UV_CACHE_DIR"] = str(specification.cache_directory)
            env["PIP_CACHE_DIR"] = str(specification.cache_directory)
        try:
            completed = subprocess.run(command, cwd=str(specification.root), env=env, capture_output=True, text=True, timeout=specification.timeout_seconds, check=False)
            result.install_stdout = completed.stdout
            result.install_stderr = completed.stderr
            if completed.returncode != 0:
                result.status = "PROVISIONING_FAILURE"
                result.error = "Dependency installation failed; this is not an application verdict."
                return result
            result.installed_dependencies = _installed_versions(handle.python)
            result.status = "ready"
            return result
        except subprocess.TimeoutExpired:
            result.status = "PROVISIONING_FAILURE"
            result.error = f"Dependency installation timed out after {specification.timeout_seconds}s."
            return result
        except OSError as exc:
            result.status = "PROVISIONING_FAILURE"
            result.error = f"Dependency installer could not start: {type(exc).__name__}: {exc}"
            return result

    def execute(self, environment: ProvisionedEnvironment, command: Iterable[str], *, probe_id: str, timeout: int = 60, trace_level: str = "imports") -> TracedExecution:
        if environment.status != "ready" or not environment.handle:
            raise RuntimeError("Cannot execute in an unprovisioned environment.")
        return run_traced_command(command, cwd=environment.specification.root, probe_id=probe_id, timeout=timeout, level=trace_level, python_executable=environment.handle.python)

    def cleanup(self, environment: ProvisionedEnvironment) -> None:
        if environment._owned_directory and environment._owned_directory.exists():
            shutil.rmtree(environment._owned_directory, ignore_errors=True)
            environment._owned_directory = None


class DockerExecutionBackend(ExecutionBackend):
    """Persistent per-revision Docker execution with no host fallback."""

    name = "docker"

    def __init__(self, *, image: str = "python:3.12-slim", work_directory: str | Path | None = None, memory: str = "1g", cpus: str = "1", pids_limit: int = 256):
        self.image = image
        self.work_directory = Path(work_directory).resolve() if work_directory else None
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit

    def _docker(self) -> str:
        docker = shutil.which("docker")
        if not docker or not docker_available():
            raise RuntimeError("Docker engine is unavailable; no host fallback was attempted.")
        return docker

    def _exec(self, container_id: str, command: list[str], *, timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        docker = self._docker()
        args = [docker, "exec"]
        for key, value in (env or {}).items():
            args.extend(["--env", f"{key}={value}"])
        args.extend([container_id, *command])
        return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)

    def provision(self, specification: EnvironmentSpec) -> ProvisionedEnvironment:
        if not docker_available():
            return ProvisionedEnvironment("PROVISIONING_FAILURE", specification, package_manager="docker", error="Docker engine is unavailable; no host fallback was attempted.")
        docker = shutil.which("docker")
        artifact_directory = Path(tempfile.mkdtemp(prefix="reknit-docker-", dir=str(self.work_directory) if self.work_directory else None))
        trace_directory = artifact_directory / "trace"
        trace_directory.mkdir()
        (trace_directory / "sitecustomize.py").write_text(_BOOTSTRAP, encoding="utf-8")
        name = f"reknit-{next(tempfile._get_candidate_names())}"
        network = "bridge" if specification.allow_network else "none"
        image = specification.image or self.image
        command = [
            docker, "create", "--name", name, "--workdir", "/workspace", "--network", network,
            "--memory", self.memory, "--cpus", self.cpus, "--pids-limit", str(self.pids_limit),
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
            # Python wheels such as NumPy contain native shared libraries. The
            # venv lives on this ephemeral mount, so it must permit executable
            # mappings while the workspace itself remains read-only.
            "--tmpfs", "/tmp:rw,exec,size=2g", "--tmpfs", "/run:rw,size=64m",
            "--volume", f"{specification.root.resolve()}:/workspace:ro",
            "--volume", f"{trace_directory.resolve()}:/reknit-trace:rw",
            image, "sleep", "infinity",
        ]
        result = ProvisionedEnvironment("provisioning", specification, package_manager="docker", artifact_directory=artifact_directory, trace_directory=trace_directory, _owned_directory=artifact_directory)
        try:
            created = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
            if created.returncode != 0:
                result.status = "PROVISIONING_FAILURE"
                result.error = "Docker container creation failed; this is not an application verdict."
                result.install_stderr = created.stderr
                return result
            container_id = created.stdout.strip()
            result.container_id = container_id
            started = subprocess.run([docker, "start", container_id], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
            if started.returncode != 0:
                result.status = "PROVISIONING_FAILURE"
                result.error = "Docker container start failed; this is not an application verdict."
                result.install_stderr = started.stderr
                return result
            result.handle = EnvironmentHandle(Path("/workspace"), Path("/tmp/reknit-venv/bin/python"), backend="docker", isolation="container-resource-and-filesystem-isolation")
            venv = "/tmp/reknit-venv"
            created_env = self._exec(container_id, ["python", "-m", "venv", venv], timeout=specification.timeout_seconds)
            result.install_stdout = created_env.stdout
            result.install_stderr = created_env.stderr
            if created_env.returncode != 0:
                result.status = "PROVISIONING_FAILURE"
                result.error = "Docker virtual environment creation failed; this is not an application verdict."
                return result
            root = specification.root
            lockfile = root / "uv.lock"
            requirements = root / "requirements.txt"
            pyproject = root / "pyproject.toml"
            if lockfile.is_file():
                result.exact = True
                if not specification.allow_network:
                    result.status = "PROVISIONING_FAILURE"
                    result.error = "uv.lock requires an image containing uv or explicit network access to install uv."
                    return result
                uv_ready = self._exec(container_id, [venv + "/bin/python", "-m", "pip", "install", "uv"], timeout=specification.timeout_seconds)
                if uv_ready.returncode != 0:
                    result.status = "PROVISIONING_FAILURE"
                    result.error = "uv.lock requires uv inside the Docker image; installation failed."
                    result.install_stderr += uv_ready.stderr
                    return result
                install = ["uv", "pip", "sync", "--python", venv + "/bin/python", "/workspace/uv.lock"]
            elif specification.application_tests and (root / "poetry.lock").is_file() and pyproject.is_file():
                # Build from a disposable copy because the source mount is read-only.
                prepare = self._exec(container_id, ["python", "-c",
                    "import pathlib,shutil,tomllib; p=pathlib.Path('/workspace'); "
                    "shutil.copytree(p,'/tmp/test-project'); "
                    "pkgs=tomllib.loads((p/'poetry.lock').read_text())['package']; "
                    "pathlib.Path('/tmp/test-constraints').write_text(''.join("
                    "x['name']+'=='+x['version']+'\\n' for x in pkgs)); "
                    "print(' '.join(sorted({x['name'] for x in pkgs if x['name'].startswith('pytest-')})))"
                ], timeout=specification.timeout_seconds)
                if prepare.returncode:
                    result.status = "PROVISIONING_FAILURE"
                    result.error = prepare.stderr
                    return result
                install = [venv + "/bin/python", "-m", "pip", "install", "--no-cache-dir",
                           "-c", "/tmp/test-constraints", "/tmp/test-project", "pytest", *prepare.stdout.split()]
            elif requirements.is_file():
                result.exact = _exact_requirement_lines(requirements)
                install = [venv + "/bin/python", "-m", "pip", "install", "--no-cache-dir", "-r", "/workspace/requirements.txt"]
                if specification.application_tests:
                    for name in ("requirements-dev.txt", "requirements-test.txt"):
                        if (root / name).is_file():
                            install.extend(["-r", "/workspace/" + name])
                    install.append("pytest")
                    result.exact = False
            elif pyproject.is_file():
                result.exact = False
                install = [venv + "/bin/python", "-m", "pip", "install", "--no-cache-dir", "/workspace"]
            else:
                result.package_manager = "none"
                result.exact = True
                result.status = "ready"
                return result
            if not specification.allow_network:
                if install[0] == "uv":
                    install.insert(2, "--offline")
                else:
                    install.extend(["--no-index"])
            installed = self._exec(container_id, install, timeout=specification.timeout_seconds)
            result.install_stdout += installed.stdout
            result.install_stderr += installed.stderr
            if installed.returncode != 0:
                result.status = "PROVISIONING_FAILURE"
                result.error = "Docker dependency installation failed; this is not an application verdict."
                return result
            versions = self._exec(container_id, [venv + "/bin/python", "-I", "-c", "import importlib.metadata,json; print(json.dumps({d.metadata['Name'].lower():d.version for d in importlib.metadata.distributions()}))"], timeout=30)
            try:
                result.installed_dependencies = json.loads(versions.stdout) if versions.returncode == 0 else {}
            except json.JSONDecodeError:
                result.installed_dependencies = {}
            result.status = "ready"
            return result
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
            result.status = "PROVISIONING_FAILURE"
            result.error = f"Docker provisioning failed: {type(exc).__name__}: {exc}"
            return result

    def execute(self, environment: ProvisionedEnvironment, command: Iterable[str], *, probe_id: str, timeout: int = 60, trace_level: str = "imports") -> TracedExecution:
        if environment.status != "ready" or not environment.container_id or not environment.trace_directory:
            raise RuntimeError(environment.error or "Docker environment is not ready.")
        args = [str(item) for item in command]
        if args and args[0].lower() in {"python", "python3", "python.exe", "python3.exe"}:
            args[0] = "/tmp/reknit-venv/bin/python"
        trace_name = re.sub(r"[^A-Za-z0-9_.-]", "_", probe_id) + ".json"
        env = {"PYTHONPATH": "/reknit-trace", "REKNIT_TRACE_OUTPUT": f"/reknit-trace/{trace_name}", "REKNIT_TRACE_ROOT": "/workspace", "REKNIT_TRACE_LEVEL": trace_level}
        started = perf_counter()
        try:
            completed = self._exec(environment.container_id, args, timeout=timeout, env=env)
            returncode: int | None = completed.returncode
            warning = None
        except subprocess.TimeoutExpired as exc:
            returncode = None
            completed = subprocess.CompletedProcess(args, -1, exc.stdout or "", exc.stderr or "")
            warning = f"TIMEOUT after {timeout}s; container was terminated"
            docker = shutil.which("docker")
            if docker and environment.container_id:
                subprocess.run([docker, "kill", environment.container_id], capture_output=True, check=False)
        trace_path = environment.trace_directory / trace_name
        try:
            trace = json.loads(trace_path.read_text(encoding="utf-8")) if trace_path.is_file() else {}
        except (OSError, UnicodeError, json.JSONDecodeError):
            trace = {}
            warning = warning or "TRACE_OUTPUT_UNAVAILABLE"
        observation = _trace_observation(probe_id, returncode, completed.stdout or "", completed.stderr or "", trace, warning)
        return TracedExecution(observation, round(perf_counter() - started, 6), "docker", "container-resource-and-filesystem-isolation")

    def cleanup(self, environment: ProvisionedEnvironment) -> None:
        docker = shutil.which("docker")
        if docker and environment.container_id:
            subprocess.run([docker, "rm", "--force", environment.container_id], capture_output=True, check=False)
            environment.container_id = None
        if environment._owned_directory and environment._owned_directory.exists():
            shutil.rmtree(environment._owned_directory, ignore_errors=True)
            environment._owned_directory = None


class RemoteSandboxBackend(ExecutionBackend):
    name = "remote-sandbox"

    def provision(self, specification: EnvironmentSpec) -> ProvisionedEnvironment:
        return ProvisionedEnvironment("PROVISIONING_FAILURE", specification, package_manager="remote", error="No remote sandbox provider is configured.")

    def execute(self, environment: ProvisionedEnvironment, command: Iterable[str], *, probe_id: str, timeout: int = 60, trace_level: str = "imports") -> TracedExecution:
        raise RuntimeError(environment.error or "Remote sandbox is unavailable.")

    def cleanup(self, environment: ProvisionedEnvironment) -> None:
        return None
