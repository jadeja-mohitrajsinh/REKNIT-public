from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Iterable

from .models import EnvironmentFingerprint


def _configuration_hash(environment: dict[str, str] | None) -> str:
    if not environment:
        return ""
    allowed = {key: value for key, value in environment.items() if key in {"PYTHONPATH", "PYTHONHASHSEED", "LANG", "LC_ALL", "TZ"}}
    payload = json.dumps(allowed, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def fingerprint_python(
    python_executable: str | Path | None = None,
    *,
    dependencies: Iterable[str] = (),
    command: Iterable[str] = (),
    environment: dict[str, str] | None = None,
    timeout: int = 10,
    package_manager: str = "",
    lockfile_hash: str = "",
    commit_sha: str = "",
    probe_id: str = "",
) -> EnvironmentFingerprint:
    """Collect comparable interpreter metadata without importing the project."""

    executable = str(python_executable or sys.executable)
    dependency_names = json.dumps([str(name) for name in dependencies])
    script = (
        "import importlib.metadata,json,platform,sys; names=json.loads(sys.argv[1]); "
        "versions={name: (importlib.metadata.version(name) if _has(name) else 'missing') for name in names}; "
        "print(json.dumps({"
        "'python_version':platform.python_version(),"
        "'implementation':platform.python_implementation(),"
        "'os':platform.system(), 'architecture':platform.machine(), 'dependencies':versions}))"
    )
    script = script.replace("(importlib.metadata.version(name) if _has(name) else 'missing')", "(importlib.metadata.version(name) if _present(name) else 'missing')")
    script = "def _present(name):\n import importlib.util\n return importlib.util.find_spec(name.replace('-', '_')) is not None\n" + script
    try:
        completed = subprocess.run([executable, "-c", script, dependency_names], capture_output=True, text=True, timeout=timeout, check=True)
        facts = json.loads(completed.stdout)
        warning = ""
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        facts = {"python_version": platform.python_version(), "implementation": platform.python_implementation(), "os": platform.system(), "architecture": platform.machine()}
        warning = f"Interpreter fingerprint fallback: {type(exc).__name__}"
    return EnvironmentFingerprint(
        version=1, python_executable=str(Path(executable).expanduser()),
        python_version=str(facts["python_version"]), implementation=str(facts["implementation"]),
        os=str(facts["os"]), architecture=str(facts["architecture"]),
        dependency_versions=tuple(sorted((str(name), str(value)) for name, value in dict(facts.get("dependencies", {})).items())),
        environment_hash=_configuration_hash(environment), command=tuple(str(item) for item in command),
        configuration_hash=warning,
        package_manager=package_manager, lockfile_hash=lockfile_hash,
        commit_sha=commit_sha, probe_id=probe_id,
    )


def compare_fingerprints(base: EnvironmentFingerprint, candidate: EnvironmentFingerprint) -> tuple[str, ...]:
    differences: list[str] = []
    for field in ("python_version", "implementation", "os", "architecture", "environment_hash", "configuration_hash", "package_manager"):
        if getattr(base, field) != getattr(candidate, field):
            differences.append(field)
    if base.dependency_versions != candidate.dependency_versions:
        differences.append("dependency_versions")
    if base.command != candidate.command:
        differences.append("command")
    return tuple(differences)
