from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ProjectConfig

SUPPORTED_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
GENERATED_NAMES = {
    ".git", ".reknit", "node_modules", "dist", "build", "coverage", "__pycache__", ".venv", "venv",
    ".tox", ".nox", ".next", ".cache", "generated", "vendor", "target", "out",
}
SECRET_NAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "credentials", "credentials.json", "credentials.py", "secret.py", "secrets.py", "secrets.json",
}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".crt"}


@dataclass(frozen=True)
class DiscoveryWarning:
    path: str | None
    code: str
    message: str

    def to_dict(self) -> dict[str, str | None]:
        return {"path": self.path, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class DiscoveryResult:
    files: tuple[Path, ...] = field(default_factory=tuple)
    warnings: tuple[DiscoveryWarning, ...] = field(default_factory=tuple)


def _relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _is_secret(path: Path) -> bool:
    name = path.name.lower()
    return name in SECRET_NAMES or path.suffix.lower() in SECRET_SUFFIXES


def _is_binary_or_invalid(path: Path) -> bool:
    try:
        data = path.read_bytes()
        if b"\x00" in data:
            return True
        data.decode("utf-8")
        return False
    except (OSError, UnicodeError):
        return True


def discover_source_files(root: Path, config: ProjectConfig) -> DiscoveryResult:
    roots = [root / value for value in config.source_roots] if config.source_roots else [root]
    files: list[Path] = []
    warnings: list[DiscoveryWarning] = []
    excluded_names = GENERATED_NAMES | set(config.excluded)
    seen: set[Path] = set()
    for source_root in roots:
        resolved_root = source_root.resolve(strict=False)
        try:
            resolved_root.relative_to(root)
        except ValueError:
            warnings.append(DiscoveryWarning(str(source_root), "SOURCE_ROOT_OUTSIDE_REPOSITORY", "Source root is outside the repository and was skipped."))
            continue
        if not source_root.exists():
            warnings.append(DiscoveryWarning(_relative(root, source_root), "SOURCE_ROOT_MISSING", "Configured source root does not exist."))
            continue
        for current, directories, names in os.walk(source_root, followlinks=config.follow_symlinks):
            current_path = Path(current)
            pruned: list[str] = []
            for directory in directories:
                candidate = current_path / directory
                if directory in excluded_names:
                    warnings.append(DiscoveryWarning(_relative(root, candidate), "DIRECTORY_EXCLUDED", "Generated or configured directory was excluded."))
                    continue
                if candidate.is_symlink():
                    try:
                        candidate.resolve(strict=False).relative_to(root)
                    except ValueError:
                        warnings.append(DiscoveryWarning(_relative(root, candidate), "SYMLINK_OUTSIDE_REPOSITORY", "Symlink target is outside the repository and was excluded."))
                        continue
                if candidate.is_symlink() and not config.follow_symlinks:
                    warnings.append(DiscoveryWarning(_relative(root, candidate), "SYMLINK_EXCLUDED", "Symlinked directory was excluded by policy."))
                    continue
                pruned.append(directory)
            directories[:] = pruned
            for name in names:
                path = current_path / name
                if path.is_symlink() and not config.follow_symlinks:
                    warnings.append(DiscoveryWarning(_relative(root, path), "SYMLINK_EXCLUDED", "Symlinked file was excluded by policy."))
                    continue
                if path.is_symlink():
                    try:
                        path.resolve(strict=False).relative_to(root)
                    except ValueError:
                        warnings.append(DiscoveryWarning(_relative(root, path), "SYMLINK_OUTSIDE_REPOSITORY", "Symlink target is outside the repository and was excluded."))
                        continue
                if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                    continue
                relative = _relative(root, path)
                if _is_secret(path):
                    warnings.append(DiscoveryWarning(relative, "SECRET_FILE_EXCLUDED", "Credential-like file was excluded by policy."))
                    continue
                try:
                    size = path.stat().st_size
                except OSError as exc:
                    warnings.append(DiscoveryWarning(relative, "FILE_STAT_FAILED", str(exc)))
                    continue
                if size > config.max_file_bytes:
                    warnings.append(DiscoveryWarning(relative, "FILE_TOO_LARGE", f"File exceeds the {config.max_file_bytes}-byte limit."))
                    continue
                if _is_binary_or_invalid(path):
                    warnings.append(DiscoveryWarning(relative, "INVALID_TEXT_EXCLUDED", "File is binary or is not valid UTF-8."))
                    continue
                resolved = path.resolve(strict=False)
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(path)
    return DiscoveryResult(tuple(sorted(files)), tuple(warnings))
