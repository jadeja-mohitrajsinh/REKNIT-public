from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterable

from packaging.utils import canonicalize_name

from .models import ProbeCandidate, ProbeSelection
from .api_surface import api_surface_probe
from .application_tests import application_tests


_BINARY_PACKAGES = {"numpy", "scipy", "pillow", "opencv-python", "cryptography", "torch", "tensorflow"}


def _module_for_path(path: str) -> str | None:
    value = path.replace("\\", "/")
    if not value.endswith(".py"):
        return None
    value = value[:-3].strip("/")
    if value.endswith("/__init__"):
        value = value[:-9]
    parts = [part for part in value.split("/") if part and part not in {".", ".."}]
    return ".".join(parts) if parts else None


def _probe_type(path: str, symbol: str, dependency: str, source_line: str) -> tuple[str, int, str]:
    lower_path = path.lower()
    lower_symbol = symbol.lower()
    lower_line = source_line.lower()
    if "test" in lower_path or "fixture" in lower_path:
        return "pytest_collection", 2, "A likely test or fixture can expose collection and initialization failures."
    if any(token in lower_path or token in lower_symbol for token in ("cli", "command", "main")):
        return "cli_help", 2, "The affected path appears to register or expose a CLI entry point."
    if any(token in lower_path or token in lower_symbol for token in ("app", "application", "create_app", "startup", "plugin")):
        return "framework_init", 2, "The affected path resembles application or plugin initialization."
    if any(token in lower_line for token in ("sql", "query", "session", "engine", "database", "connection")):
        return "database_smoke", 4, "The indexed source line contains a database-related operation."
    if canonicalize_name(dependency) in _BINARY_PACKAGES:
        return "binary_import", 3, "The changed package commonly exposes native or ABI-sensitive imports."
    return "import_smoke", 1, "A direct source relationship can be checked with a focused module import."


def _command(probe_type: str, path: str) -> tuple[str, ...]:
    module = _module_for_path(path)
    if probe_type == "pytest_collection":
        return ("python", "-m", "pytest", "--collect-only", "-q", path)
    if probe_type == "cli_help" and module:
        return ("python", "-m", module, "--help")
    if module:
        return ("python", "-c", f"import {module}")
    return ("python", "-c", "pass")


def _candidate_id(dependency: str, probe_type: str, path: str, symbol: str) -> str:
    raw = "|".join((dependency, probe_type, path, symbol))
    return "probe-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def select_runtime_probes(
    index_path: Path,
    root: Path,
    dependencies: Iterable[str],
    *,
    max_probes: int = 8,
    max_depth: int = 1,
    total_budget_seconds: int = 60,
) -> ProbeSelection:
    """Select deterministic, bounded runtime operations from the MAP index."""

    if max_probes < 1 or max_probes > 100:
        raise ValueError("max_probes must be between 1 and 100")
    if max_depth < 0 or max_depth > 3:
        raise ValueError("max_depth must be between 0 and 3")
    if total_budget_seconds < 1:
        raise ValueError("total_budget_seconds must be positive")
    names = tuple(sorted({canonicalize_name(str(item)) for item in dependencies if str(item).strip()}))
    limitations: list[str] = []
    if not names:
        return ProbeSelection(1, (), (), ("No changed dependency names were supplied.",), max_probes, max_depth, total_budget_seconds)
    if not index_path.is_file():
        return ProbeSelection(1, names, (), ("MAP index is not available; refresh the repository index first.",), max_probes, max_depth, total_budget_seconds)

    records: dict[tuple[str, str, str], dict[str, object]] = {}
    candidates: list[ProbeCandidate] = []
    with closing(sqlite3.connect(index_path)) as connection:
        python_paths = [r[0] for r in connection.execute("SELECT path FROM files WHERE path LIKE '%.py' ORDER BY path")]
        for dependency in names:
            aliases = {dependency, dependency.replace("-", "_")}
            aliases.update({"pillow": ("pil",), "pyyaml": ("yaml",), "scikit-learn": ("sklearn",)}.get(dependency, ()))
            test = application_tests(root, python_paths, dependency, aliases)
            if test and test.estimated_cost_seconds <= total_budget_seconds:
                candidates.append(test)
            conditions = " OR ".join("lower(e.target_name)=? OR lower(e.target_name) LIKE ?" for _ in aliases)
            parameters: list[str] = []
            for alias in sorted(aliases):
                parameters.extend((alias, alias + ".%"))
            rows = connection.execute(
                "SELECT e.line, e.target_name, e.confidence, e.evidence, e.from_symbol_id, "
                "f.path, COALESCE(s.name, ''), COALESCE(s.qualified_name, '') "
                "FROM edges e JOIN files f ON f.file_id=e.file_id "
                "LEFT JOIN symbols s ON s.symbol_id=e.from_symbol_id "
                f"WHERE e.relation='imports' AND e.target_name IS NOT NULL AND ({conditions}) "
                "ORDER BY f.path, e.line, e.target_name",
                parameters,
            ).fetchall()
            surface = api_surface_probe(root, dependency, aliases, (str(row[5]) for row in rows))
            if surface:
                candidates.append(surface)
            for line, target, confidence, evidence, source_id, path, symbol, qualified in rows:
                source_path = str(path)
                source_line = ""
                try:
                    source_lines = (root / source_path).read_text(encoding="utf-8").splitlines()
                    source_line = source_lines[int(line) - 1] if int(line) <= len(source_lines) else ""
                except (OSError, UnicodeError, ValueError):
                    limitations.append(f"Could not read source context for {source_path}:{line}.")
                probe_type, cost, reason = _probe_type(source_path, str(symbol or qualified), dependency, source_line)
                key = (dependency, probe_type, source_path)
                score = 100.0 + (20 if confidence == "resolved" else 8 if confidence == "inferred" else 0)
                if "test" in source_path.lower():
                    score += 15
                if probe_type in {"cli_help", "framework_init"}:
                    score += 10
                if probe_type in {"database_smoke", "binary_import"}:
                    score += 5
                score -= cost
                records[key] = {
                    "score": max(float(records.get(key, {}).get("score", 0.0)), score),
                    "line": int(line), "target": str(target), "confidence": str(confidence),
                    "evidence": str(evidence), "source_id": source_id, "path": source_path,
                    "symbol": str(symbol or qualified or "<module>"), "probe_type": probe_type,
                    "cost": cost, "reason": reason, "relationship": "imports",
                }
                frontier = {str(source_id)} if source_id and max_depth else set()
                for distance in range(1, max_depth + 1):
                    if not frontier:
                        break
                    placeholders = ",".join("?" for _ in frontier)
                    caller_rows = connection.execute(
                        f"SELECT e.from_symbol_id, e.line, e.confidence, e.evidence, f.path, "
                        f"COALESCE(s.name, ''), COALESCE(s.qualified_name, '') "
                        f"FROM edges e JOIN files f ON f.file_id=e.file_id "
                        f"LEFT JOIN symbols s ON s.symbol_id=e.from_symbol_id "
                        f"WHERE e.relation='calls' AND e.to_symbol_id IN ({placeholders}) "
                        "ORDER BY f.path, e.line, e.from_symbol_id",
                        tuple(sorted(frontier)),
                    ).fetchall()
                    next_frontier: set[str] = set()
                    for caller_id, caller_line, caller_confidence, caller_evidence, caller_path, caller_symbol, caller_qualified in caller_rows:
                        caller_path = str(caller_path)
                        caller_symbol = str(caller_symbol or caller_qualified or "<module>")
                        caller_source_line = ""
                        try:
                            caller_lines = (root / caller_path).read_text(encoding="utf-8").splitlines()
                            caller_source_line = caller_lines[int(caller_line) - 1] if int(caller_line) <= len(caller_lines) else ""
                        except (OSError, UnicodeError, ValueError):
                            limitations.append(f"Could not read caller context for {caller_path}:{caller_line}.")
                        caller_type, caller_cost, caller_reason = _probe_type(caller_path, caller_symbol, dependency, caller_source_line)
                        caller_key = (dependency, caller_type, caller_path)
                        caller_score = 82.0 - (distance * 15) + (10 if caller_confidence == "resolved" else 0) - caller_cost
                        if "test" in caller_path.lower():
                            caller_score += 12
                        existing = records.get(caller_key)
                        if existing is None or caller_score > float(existing["score"]):
                            records[caller_key] = {
                                "score": caller_score, "line": int(caller_line), "target": caller_symbol,
                                "confidence": str(caller_confidence), "evidence": str(caller_evidence),
                                "source_id": caller_id, "path": caller_path, "symbol": caller_symbol,
                                "probe_type": caller_type, "cost": caller_cost,
                                "reason": f"Caller at graph distance {distance}: {caller_reason}",
                                "relationship": "calls",
                            }
                        if caller_id:
                            next_frontier.add(str(caller_id))
                    frontier = next_frontier
        if not records:
            limitations.append("MAP found no direct import edge for the changed dependencies; dynamic or unresolved relationships may require a manual probe.")

    for (dependency, _probe_type_name, _path), record in records.items():
        path = str(record["path"])
        symbol = str(record["symbol"])
        probe_type = str(record["probe_type"])
        confidence = str(record["confidence"])
        confidence = confidence if confidence in {"resolved", "inferred"} else ("medium" if confidence == "syntax" else "low")
        candidates.append(ProbeCandidate(
            probe_id=_candidate_id(dependency, probe_type, path, symbol),
            probe_type=probe_type,
            target_operation=f"{probe_type} for {path}:{record['line']}",
            command=_command(probe_type, path),
            source_files=(path,), symbols=(symbol,), dependency=dependency,
            relationship=f"{record['relationship']}:{record['target']}", selection_reason=str(record["reason"]),
            evidence_references=({"path": path, "line": record["line"], "relation": "imports", "confidence": record["confidence"], "evidence": record["evidence"]},),
            confidence=confidence, estimated_cost_seconds=int(record["cost"]), score=round(float(record["score"]), 3),
        ))
    candidates.sort(key=lambda item: (-item.score, item.estimated_cost_seconds, item.probe_id))
    selected: list[ProbeCandidate] = []
    budget = total_budget_seconds
    for candidate in candidates:
        if len(selected) >= max_probes:
            break
        if candidate.estimated_cost_seconds > budget and selected:
            continue
        selected.append(candidate)
        budget -= candidate.estimated_cost_seconds
    if not selected:
        limitations.append("No candidate fit the configured probe budget.")
    return ProbeSelection(1, names, tuple(selected), tuple(sorted(set(limitations))), max_probes, max_depth, total_budget_seconds)
