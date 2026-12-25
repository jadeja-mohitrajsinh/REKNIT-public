from __future__ import annotations

import os
import shutil
import subprocess
import sys
import venv
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class EnvironmentHandle:
    """A local environment handle; this is isolation, not a security sandbox."""

    root: Path
    python: Path
    backend: str = "local-venv"
    isolation: str = "process-and-environment-isolation"

    def to_dict(self) -> dict[str, str]:
        return {"root": str(self.root), "python": str(self.python), "backend": self.backend, "isolation": self.isolation}


def discover_python_executable(environment: str | os.PathLike[str]) -> Path:
    """Find a venv interpreter on Windows, Linux, or macOS without path assumptions."""

    path = Path(environment).expanduser()
    if path.is_file():
        return path
    names = ("python.exe", "python") if os.name == "nt" else ("python", "python3", "python.exe")
    candidates = [path / "Scripts" / name for name in names] + [path / "bin" / name for name in names]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"No Python interpreter found under {path}; checked Scripts and bin layouts.")


def create_local_environment(
    destination: str | os.PathLike[str], *, python_executable: str | os.PathLike[str] | None = None,
    with_pip: bool = False,
) -> EnvironmentHandle:
    """Create a disposable local venv and return its platform-correct interpreter."""

    root = Path(destination).expanduser().resolve()
    if root.exists() and any(root.iterdir()):
        raise FileExistsError(f"Environment destination is not empty: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    requested = str(python_executable or sys.executable)
    if requested == sys.executable:
        venv.EnvBuilder(with_pip=with_pip, clear=False, symlinks=False).create(root)
    else:
        completed = subprocess.run([requested, "-m", "venv", "--without-pip" if not with_pip else "--upgrade-deps", str(root)], capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Unable to create the requested virtual environment.")
    return EnvironmentHandle(root, discover_python_executable(root))


def docker_available() -> bool:
    docker = shutil.which("docker")
    if not docker:
        return False
    completed = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, check=False)
    return completed.returncode == 0 and bool(completed.stdout.strip())
