from __future__ import annotations

import configparser
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from ..execution.policy import plan_verification
from ..execution.runner import run_verification
from .resolver import resolve_requirements

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib


MANIFEST_NAMES = ("pyproject.toml", "requirements.txt", "requirements-dev.txt", "requirements-test.txt", "setup.cfg", "uv.lock", "poetry.lock")


@dataclass(frozen=True)
class ReviewResult:
    version: int
    base: str
    head: str
    merge_base: str | None
    manifests: tuple[str, ...]
    changed_dependencies: tuple[dict[str, Any], ...]
    protected: tuple[str, ...]
    verification: dict[str, Any]
    source_evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    probe_selection: dict[str, Any] | None = None
    runtime_evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "base": self.base,
            "head": self.head,
            "merge_base": self.merge_base,
            "manifests": list(self.manifests),
            "changed_dependencies": list(self.changed_dependencies),
            "protected": list(self.protected),
            "verification": self.verification,
            "source_evidence": list(self.source_evidence),
            "warnings": list(self.warnings),
            "probe_selection": self.probe_selection,
            "runtime_evidence": list(self.runtime_evidence),
        }


def _requirement_map(path: str, text: str) -> tuple[dict[str, str], list[str]]:
    warnings: list[str] = []
    requirements: dict[str, str] = {}
    if path == "pyproject.toml":
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            return {}, [f"{path}: invalid TOML: {exc}"]
        project = data.get("project") if isinstance(data.get("project"), dict) else {}
        values = project.get("dependencies", []) if isinstance(project.get("dependencies"), list) else []
        optional = project.get("optional-dependencies", {}) if isinstance(project.get("optional-dependencies"), dict) else {}
        for group in optional.values():
            if isinstance(group, list):
                values.extend(item for item in group if isinstance(item, str))
        for value in values:
            if not isinstance(value, str):
                continue
            try:
                requirement = Requirement(value)
            except InvalidRequirement:
                warnings.append(f"{path}: unsupported requirement: {value}")
                continue
            requirements[canonicalize_name(requirement.name)] = str(requirement)
        return requirements, warnings
    if path == "setup.cfg":
        parser = configparser.ConfigParser()
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            return {}, [f"{path}: invalid configuration: {exc}"]
        raw = parser.get("options", "install_requires", fallback="")
        values = [line.strip() for line in raw.splitlines() if line.strip()]
    elif path in ("uv.lock", "poetry.lock"):
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            return {}, [f"{path}: invalid TOML: {exc}"]
        packages = data.get("package", []) if isinstance(data.get("package"), list) else []
        values = [f"{item.get('name')}=={item.get('version')}" for item in packages if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("version"), str)]
    else:
        values = []
        for line in text.splitlines():
            cleaned = line.split(" #", 1)[0].strip()
            if not cleaned or cleaned.startswith("-"):
                continue
            values.append(cleaned)
    for value in values:
        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            warnings.append(f"{path}: unsupported requirement: {value}")
            continue
        requirements[canonicalize_name(requirement.name)] = str(requirement)
    return requirements, warnings


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "git command failed"
        raise ValueError(detail)
    return completed.stdout.strip()


def _revision_file(root: Path, revision: str, path: str) -> str | None:
    completed = subprocess.run(["git", "-C", str(root), "show", f"{revision}:{path}"], capture_output=True, text=True, encoding="utf-8", check=False)
    if completed.returncode != 0:
        return None
    return completed.stdout


def _exact_version(value: str | None) -> Version | None:
    if not value:
        return None
    try:
        requirement = Requirement(value)
        exact = [item.version for item in requirement.specifier if item.operator == "==" and "*" not in item.version]
        return Version(exact[0]) if len(exact) == 1 else None
    except (InvalidRequirement, InvalidVersion):
        return None


def review_git(
    root: Path,
    base: str,
    head: str = "HEAD",
    *,
    protected: tuple[str, ...] = (),
    forward: bool = False,
    nearest: bool = False,
    check: str | None = None,
    sandbox: bool = False,
    allow_unsafe_host: bool = False,
    timeout: int = 60,
    execute: bool = False,
    resolve: bool = False,
    allow_network: bool = False,
) -> ReviewResult:
    if not base.strip() or not head.strip():
        raise ValueError("Both base and head revisions are required.")
    if forward and nearest:
        raise ValueError("Forward and nearest review strategies are mutually exclusive.")
    _git(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    _git(root, "rev-parse", "--verify", f"{head}^{{commit}}")
    merge_base = _git(root, "merge-base", base, head)
    protected_names = tuple(sorted(canonicalize_name(item) for item in protected))
    changed: list[dict[str, Any]] = []
    manifests: list[str] = []
    warnings: list[str] = []
    head_requirements: list[str] = []
    for manifest in MANIFEST_NAMES:
        base_text = _revision_file(root, base, manifest)
        head_text = _revision_file(root, head, manifest)
        if base_text is None and head_text is None:
            continue
        manifests.append(manifest)
        base_map, base_warnings = _requirement_map(manifest, base_text or "")
        head_map, head_warnings = _requirement_map(manifest, head_text or "")
        head_requirements.extend(head_map.values())
        warnings.extend(base_warnings)
        warnings.extend(head_warnings)
        for name in sorted(set(base_map) | set(head_map)):
            before, after = base_map.get(name), head_map.get(name)
            if before == after:
                continue
            if before is None:
                change = "added"
            elif after is None:
                change = "removed"
            else:
                change = "changed"
            item = {"name": name, "base": before, "head": after, "change": change, "protected": name in protected_names, "manifest": manifest}
            if forward and _exact_version(after) is not None and _exact_version(before) is not None and _exact_version(after) < _exact_version(before):
                item["forward_violation"] = True
                warnings.append(f"FORWARD_DOWNGRADE: {name} moves from {before} to {after} under forward strategy.")
            changed.append(item)
    if not manifests:
        warnings.append("No supported dependency manifest was found at either revision.")
    protected_changes = [item for item in changed if item["protected"]]
    if protected_changes:
        warnings.append("Protected dependency constraints changed.")
    strategy = "forward" if forward else ("nearest" if nearest else "static")
    plan = plan_verification(check, sandbox=sandbox, allow_unsafe_host=allow_unsafe_host, timeout=timeout, execute=execute)
    resolver = resolve_requirements(head_requirements, timeout=timeout, allow_network=allow_network) if resolve else None
    verification = {
        **plan.to_dict(),
        "scope": "static manifest comparison",
        "strategy": strategy,
        "resolver": resolver.to_dict() if resolver else "not_run",
        "runtime": "not_run",
    }
    if check and plan.status == "blocked":
        warnings.append("CHECK_BLOCKED: explicit execution policy was not supplied.")
    elif check:
        warnings.append("CHECK_NOT_RUN: execution policy was recorded, but no runner executed the command.")
    if execute and plan.status == "ready" and check:
        execution = run_verification(root, check, mode=plan.mode, timeout=timeout)
        verification["execution"] = execution.to_dict()
        verification["status"] = execution.status
        verification["executed"] = True
        warnings = [item for item in warnings if not item.startswith("CHECK_NOT_RUN:")]
    return ReviewResult(1, base, head, merge_base, tuple(manifests), tuple(changed), protected_names, verification, (), tuple(warnings))
