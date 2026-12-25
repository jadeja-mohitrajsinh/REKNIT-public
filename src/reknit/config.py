from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigurationError

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib


@dataclass(frozen=True)
class ProjectConfig:
    source_roots: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    test_command: str | None = None
    default_budget: int = 1200
    default_depth: int = 1
    execute_tests: bool = False
    allow_network: bool = False
    max_file_bytes: int = 1_048_576
    follow_symlinks: bool = False


def load_config(root: Path, config_path: Path | None = None) -> tuple[ProjectConfig, Path | None]:
    path = config_path or root / ".reknit.toml"
    if not path.exists():
        return ProjectConfig(), None
    if not path.is_file():
        raise ConfigurationError(f"Configuration path is not a file: {path}")
    try:
        raw: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"Unable to read configuration: {exc}") from exc
    project = raw.get("project", {})
    retrieval = raw.get("retrieval", {})
    safety = raw.get("safety", {})
    if not all(isinstance(section, dict) for section in (project, retrieval, safety)):
        raise ConfigurationError("project, retrieval, and safety sections must be tables")
    roots = project.get("source_roots", [])
    excluded = project.get("exclude", [])
    if not isinstance(roots, list) or not all(isinstance(value, str) for value in roots):
        raise ConfigurationError("project.source_roots must be an array of strings")
    if not isinstance(excluded, list) or not all(isinstance(value, str) for value in excluded):
        raise ConfigurationError("project.exclude must be an array of strings")
    budget = retrieval.get("default_budget", 1200)
    depth = retrieval.get("default_depth", 1)
    if not isinstance(budget, int) or budget < 192:
        raise ConfigurationError("retrieval.default_budget must be an integer >= 192")
    if depth not in (0, 1, 2):
        raise ConfigurationError("retrieval.default_depth must be 0, 1, or 2")
    max_file_bytes = project.get("max_file_bytes", 1_048_576)
    if not isinstance(max_file_bytes, int) or max_file_bytes < 1:
        raise ConfigurationError("project.max_file_bytes must be an integer >= 1")
    follow_symlinks = project.get("follow_symlinks", False)
    if not isinstance(follow_symlinks, bool):
        raise ConfigurationError("project.follow_symlinks must be a boolean")
    return (
        ProjectConfig(
            source_roots=tuple(roots),
            excluded=tuple(excluded),
            test_command=project.get("test_command"),
            default_budget=budget,
            default_depth=depth,
            execute_tests=bool(safety.get("execute_tests", False)),
            allow_network=bool(safety.get("allow_network", False)),
            max_file_bytes=max_file_bytes,
            follow_symlinks=follow_symlinks,
        ),
        path,
    )
