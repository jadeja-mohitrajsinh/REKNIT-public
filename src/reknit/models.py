from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

RetrievalResult = dict[str, Any]


class Serializable:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)


@dataclass(frozen=True)
class ProjectOverview(Serializable):
    version: int
    package_version: str
    repository: str
    index_path: str
    config_path: str | None
    source_files: int
    indexed: bool
    index_revision: str | None
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DoctorResult(Serializable):
    version: int
    package_version: str
    executable: str
    python: str
    platform: str
    repository: str
    config_path: str | None
    git_available: bool
    sqlite_available: bool
    index_directory_writable: bool
    warnings: tuple[str, ...] = field(default_factory=tuple)
