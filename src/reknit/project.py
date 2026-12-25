from __future__ import annotations

import os
import platform
import hashlib
import json
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from dataclasses import asdict
from time import perf_counter

from . import __version__
from .config import ProjectConfig, load_config
from .errors import FeatureUnavailableError, InvalidInputError, ProjectClosedError, ReadOnlyError
from .discovery.files import DiscoveryWarning, discover_source_files
from .index.service import IndexRefreshResult, PARSER_VERSION, refresh_index
from .models import DoctorResult, ProjectOverview
from .retrieval.packing import pack_source, token_count
from .review.dependencies import ReviewResult, review_git
from .runtime.selection import select_runtime_probes
from .runtime.compare import compare_probe_selection
from .runtime.orchestrator import ReviewWorkflowResult, run_dependency_change_workflow
from .runtime.repair import RepairLimits

class Project:
    def __init__(self, root: Path, config: ProjectConfig, config_path: Path | None, *, read_only: bool = False):
        self.root = root
        self.config = config
        self.config_path = config_path
        self.read_only = read_only
        self.reknit_dir = root / ".reknit"
        self.index_path = self.reknit_dir / "index.sqlite"
        self._closed = False
        self._discovery_warnings: tuple[DiscoveryWarning, ...] = ()

    def _config_hash(self) -> str:
        payload = json.dumps(asdict(self.config), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _ensure_open(self) -> None:
        if self._closed:
            raise ProjectClosedError("Project is closed. Open it again before querying.")

    def __enter__(self) -> "Project":
        self._ensure_open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True

    def _source_files(self) -> list[Path]:
        result = discover_source_files(self.root, self.config)
        self._discovery_warnings = result.warnings
        return list(result.files)

    def initialize(self) -> Path:
        self._ensure_open()
        if self.read_only:
            raise ReadOnlyError("This project was opened read-only; index creation is disabled.")
        self.reknit_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.index_path)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', '1')")
            connection.commit()
        return self.index_path

    def overview(self) -> ProjectOverview:
        self._ensure_open()
        files = self._source_files()
        revision = None
        indexed = self.index_path.is_file()
        if indexed:
            try:
                with closing(sqlite3.connect(self.index_path)) as connection:
                    row = connection.execute("SELECT value FROM metadata WHERE key='index_revision'").fetchone()
                    revision = row[0] if row else None
            except sqlite3.Error:
                indexed = False
        return ProjectOverview(
            version=1,
            package_version=__version__,
            repository=str(self.root),
            index_path=str(self.index_path),
            config_path=str(self.config_path) if self.config_path else None,
            source_files=len(files),
            indexed=indexed,
            index_revision=revision,
            warnings=tuple(f"{item.code}: {item.message}" for item in self._discovery_warnings),
        )

    def refresh(self, *, force: bool = False) -> ProjectOverview:
        self._ensure_open()
        self.refresh_index(force=force)
        return self.overview()

    def refresh_index(self, *, force: bool = False) -> IndexRefreshResult:
        self._ensure_open()
        if self.read_only:
            raise ReadOnlyError("This project was opened read-only; index refresh is disabled.")
        files = self._source_files()
        return refresh_index(
            self.index_path,
            self.root,
            files,
            force=force,
            discovery_warnings=self._discovery_warnings,
            config_hash=self._config_hash(),
        )

    def doctor(self) -> DoctorResult:
        self._ensure_open()
        writable = True
        if self.read_only:
            writable = False
        else:
            try:
                self.reknit_dir.mkdir(parents=True, exist_ok=True)
                probe = self.reknit_dir / ".write-probe"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except OSError:
                writable = False
        return DoctorResult(
            version=1,
            package_version=__version__,
            executable=sys.executable,
            python=platform.python_version(),
            platform=platform.platform(),
            repository=str(self.root),
            config_path=str(self.config_path) if self.config_path else None,
            git_available=shutil.which("git") is not None,
            sqlite_available=sqlite3.sqlite_version_info >= (3, 0, 0),
            index_directory_writable=writable,
            warnings=(),
        )

    def _future_feature(self, name: str) -> None:
        raise FeatureUnavailableError(
            f"{name} is scheduled for a later implementation phase.",
            action="See the REKNIT Python delivery plan.",
        )

    def _ensure_index(self) -> None:
        if not self.index_path.is_file():
            self.refresh_index()
            return
        with closing(sqlite3.connect(self.index_path)) as connection:
            has_symbols = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbols'"
            ).fetchone() is not None
            outdated = has_symbols and connection.execute(
                "SELECT value FROM metadata WHERE key='parser_version'"
            ).fetchone() != (PARSER_VERSION,)
        if not has_symbols or (outdated and not self.read_only):
            self.refresh_index()

    def _revision_from_index(self, connection: sqlite3.Connection) -> str | None:
        row = connection.execute("SELECT value FROM metadata WHERE key='index_revision'").fetchone()
        return row[0] if row else None

    def _symbol_ids(self, connection: sqlite3.Connection, target: str) -> list[str]:
        rows = connection.execute(
            "SELECT symbol_id FROM symbols WHERE symbol_id=? OR name=? OR qualified_name=?",
            (target, target, target),
        ).fetchall()
        return [row[0] for row in rows]

    def _edge_result(self, target: str, relation: str, *, incoming: bool) -> dict[str, object]:
        self._ensure_index()
        with closing(sqlite3.connect(self.index_path)) as connection:
            symbol_ids = self._symbol_ids(connection, target)
            if incoming:
                rows = connection.execute(
                    "SELECT e.edge_id, e.relation, e.line, e.confidence, e.evidence, e.target_name, f.path, "
                    "e.from_symbol_id, s.name, s.qualified_name "
                    "FROM edges e JOIN files f ON f.file_id=e.file_id "
                    "LEFT JOIN symbols s ON s.symbol_id=e.from_symbol_id "
                    "WHERE e.relation=? AND (e.to_symbol_id IN ({}) OR (e.to_symbol_id IS NULL AND e.target_name=?)) "
                    "ORDER BY f.path, e.line, e.edge_id".format(",".join("?" for _ in symbol_ids) or "NULL"),
                    (relation, *symbol_ids, target),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT e.edge_id, e.relation, e.line, e.confidence, e.evidence, e.target_name, f.path, "
                    "e.to_symbol_id, s.name, s.qualified_name "
                    "FROM edges e JOIN files f ON f.file_id=e.file_id "
                    "LEFT JOIN symbols s ON s.symbol_id=e.to_symbol_id "
                    "WHERE e.relation=? AND e.from_symbol_id IN ({}) "
                    "ORDER BY f.path, e.line, e.edge_id".format(",".join("?" for _ in symbol_ids) or "NULL"),
                    (relation, *symbol_ids),
                ).fetchall()
            return {
                "version": 1,
                "query": target,
                "index_revision": self._revision_from_index(connection),
                "matches": [
                    {
                        "edge_id": row[0],
                        "relation": row[1],
                        "line": row[2],
                        "confidence": row[3],
                        "evidence": row[4],
                        "target_name": row[5],
                        "path": row[6],
                        "related_symbol_id": row[7],
                        "related_name": row[8],
                        "related_qualified_name": row[9],
                    }
                    for row in rows
                ],
            }

    def callers(self, target: str):
        self._ensure_open()
        return self._edge_result(target, "calls", incoming=True)

    find_callers = callers

    def callees(self, target: str):
        self._ensure_open()
        return self._edge_result(target, "calls", incoming=False)

    def dependencies(self, target: str):
        self._ensure_open()
        self._ensure_index()
        with closing(sqlite3.connect(self.index_path)) as connection:
            symbol_ids = self._symbol_ids(connection, target)
            placeholders = ",".join("?" for _ in symbol_ids) or "NULL"
            rows = connection.execute(
                f"SELECT e.edge_id, e.relation, e.line, e.confidence, e.evidence, e.target_name, f.path, e.to_symbol_id, s.name, s.qualified_name "
                f"FROM edges e JOIN files f ON f.file_id=e.file_id LEFT JOIN symbols s ON s.symbol_id=e.to_symbol_id "
                f"WHERE e.from_symbol_id IN ({placeholders}) AND e.relation IN ('imports', 'calls', 'inherits') "
                "ORDER BY f.path, e.line, e.edge_id",
                tuple(symbol_ids),
            ).fetchall()
            return {
                "version": 1,
                "query": target,
                "index_revision": self._revision_from_index(connection),
                "matches": [
                    {
                        "edge_id": row[0], "relation": row[1], "line": row[2], "confidence": row[3],
                        "evidence": row[4], "target_name": row[5], "path": row[6],
                        "related_symbol_id": row[7], "related_name": row[8], "related_qualified_name": row[9],
                    }
                    for row in rows
                ],
            }

    def impact(self, target: str, depth: int = 1):
        self._ensure_open()
        if depth not in (0, 1, 2):
            raise InvalidInputError("Impact depth must be 0, 1, or 2.")
        result = self._edge_result(target, "calls", incoming=True)
        result["depth"] = depth
        result["note"] = "Potential impact based on static call edges; it is not proof of runtime failure."
        return result

    def tests(self, target: str):
        self._ensure_open()
        self._ensure_index()
        with closing(sqlite3.connect(self.index_path)) as connection:
            rows = connection.execute(
                "SELECT DISTINCT f.path FROM files f JOIN symbols s ON s.file_id=f.file_id "
                "WHERE lower(f.path) LIKE '%test%' OR lower(s.name) LIKE ? ORDER BY f.path",
                (f"%{target.lower()}%",),
            ).fetchall()
            return {
                "version": 1,
                "query": target,
                "index_revision": self._revision_from_index(connection),
                "matches": [{"path": row[0], "evidence": "likely-test"} for row in rows],
            }

    def select_runtime_probes(
        self,
        dependencies: list[str] | tuple[str, ...],
        *,
        max_probes: int = 8,
        max_depth: int = 1,
        total_budget_seconds: int = 60,
    ):
        """Use the indexed MAP to select bounded runtime operations."""

        self._ensure_open()
        self._ensure_index()
        return select_runtime_probes(
            self.index_path,
            self.root,
            dependencies,
            max_probes=max_probes,
            max_depth=max_depth,
            total_budget_seconds=total_budget_seconds,
        )

    def compare_runtime_probes(
        self,
        dependencies: list[str] | tuple[str, ...],
        *,
        base_root: str | os.PathLike[str],
        pr_root: str | os.PathLike[str] | None = None,
        base_python: str | os.PathLike[str] | None = None,
        pr_python: str | os.PathLike[str] | None = None,
        base_dependencies: list[str] | tuple[str, ...] = (),
        pr_dependencies: list[str] | tuple[str, ...] = (),
        max_probes: int = 8,
        max_depth: int = 1,
        probe_budget: int = 60,
        timeout: int = 60,
        trace_level: str = "imports",
    ) -> dict[str, object]:
        """Run selected probes against two caller-prepared revision roots."""

        selection = self.select_runtime_probes(dependencies, max_probes=max_probes, max_depth=max_depth, total_budget_seconds=probe_budget)
        return compare_probe_selection(
            selection, base_root=base_root, pr_root=pr_root or self.root,
            base_python=base_python, pr_python=pr_python,
            base_dependencies=base_dependencies, pr_dependencies=pr_dependencies,
            timeout=timeout, trace_level=trace_level,
        )

    def review_dependency_change(
        self,
        *,
        base: str,
        head: str = "HEAD",
        checks: list[str] | tuple[str, ...] = (),
        probe_budget: int = 20,
        backend: str = "docker",
        execute: bool = False,
        allow_unsafe_host: bool = False,
        allow_network: bool = False,
        timeout: int = 600,
        trace_level: str = "imports",
        docker_image: str = "python:3.12-slim",
        python_executable: str | os.PathLike[str] | None = None,
        verify_repairs: bool = False,
        repair_limits: RepairLimits | None = None,
    ) -> ReviewWorkflowResult:
        """Run static analysis and, when explicitly authorized, base/PR runtime verification."""

        return run_dependency_change_workflow(
            self, base=base, head=head, checks=checks, probe_budget=probe_budget,
            backend=backend, execute=execute, allow_unsafe_host=allow_unsafe_host,
            allow_network=allow_network, timeout=timeout, trace_level=trace_level, docker_image=docker_image,
            python_executable=python_executable, verify_repairs=verify_repairs,
            repair_limits=repair_limits,
        )

    def export_graph(self):
        self._ensure_open()
        self._ensure_index()
        with closing(sqlite3.connect(self.index_path)) as connection:
            nodes = connection.execute("SELECT symbol_id, name, qualified_name, kind, start_line, end_line, exported FROM symbols ORDER BY symbol_id").fetchall()
            edges = connection.execute("SELECT edge_id, from_symbol_id, to_symbol_id, target_name, relation, line, confidence, evidence FROM edges ORDER BY edge_id").fetchall()
            return {
                "version": 1,
                "index_revision": self._revision_from_index(connection),
                "nodes": [{"symbol_id": row[0], "name": row[1], "qualified_name": row[2], "kind": row[3], "start_line": row[4], "end_line": row[5], "exported": bool(row[6])} for row in nodes],
                "edges": [{"edge_id": row[0], "from_symbol_id": row[1], "to_symbol_id": row[2], "target_name": row[3], "relation": row[4], "line": row[5], "confidence": row[6], "evidence": row[7]} for row in edges],
            }

    def retrieve(self, query: str, *, budget: int | None = None, depth: int | None = None, full_file: bool = False):
        self._ensure_open()
        started = perf_counter()
        if not query.strip():
            raise InvalidInputError("A retrieval query is required.")
        selected_budget = self.config.default_budget if budget is None else budget
        selected_depth = self.config.default_depth if depth is None else depth
        if not isinstance(selected_budget, int) or selected_budget < 192:
            raise InvalidInputError("Retrieval budget must be an integer >= 192.")
        if selected_depth not in (0, 1, 2):
            raise InvalidInputError("Retrieval depth must be 0, 1, or 2.")
        if self.read_only:
            self._ensure_index()
        else:
            self.refresh_index()
        identifiers = [item for item in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", query) if item.lower() not in {"who", "what", "where", "which", "how", "does", "do", "the", "and", "for", "from", "with", "calls", "call", "imports", "import", "tests", "test"}]
        cache_key = hashlib.sha256(
            json.dumps(
                [str(self.root), self._index_revision(), query, selected_budget, selected_depth, full_file, "whitespace-v1", "python.ast"],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        with closing(sqlite3.connect(self.index_path)) as connection:
            cached = connection.execute("SELECT result_json FROM query_cache WHERE cache_key=?", (cache_key,)).fetchone()
            if cached:
                result = json.loads(cached[0])
                result["cache_hit"] = True
                result["latency_ms"] = round((perf_counter() - started) * 1000, 3)
                return result
            placeholders = ",".join("?" for _ in identifiers) or "NULL"
            symbols = connection.execute(
                f"SELECT s.symbol_id, f.path, s.name, s.qualified_name, s.kind, s.start_line, s.end_line "
                f"FROM symbols s JOIN files f ON f.file_id=s.file_id "
                f"WHERE s.name IN ({placeholders}) OR s.qualified_name IN ({placeholders}) "
                "ORDER BY f.path, s.start_line, s.start_column",
                (*identifiers, *identifiers),
            ).fetchall() if identifiers else []
            symbol_ids = [row[0] for row in symbols]
            edges = []
            related_symbols = []
            if symbol_ids and selected_depth > 0:
                edge_placeholders = ",".join("?" for _ in symbol_ids)
                edges = connection.execute(
                    f"SELECT e.edge_id, e.relation, e.line, e.confidence, e.evidence, e.target_name, f.path, e.from_symbol_id, e.to_symbol_id, "
                    f"sf.name, sf.qualified_name, st.name, st.qualified_name "
                    f"FROM edges e JOIN files f ON f.file_id=e.file_id "
                    f"LEFT JOIN symbols sf ON sf.symbol_id=e.from_symbol_id LEFT JOIN symbols st ON st.symbol_id=e.to_symbol_id "
                    f"WHERE e.from_symbol_id IN ({edge_placeholders}) OR e.to_symbol_id IN ({edge_placeholders}) "
                    "ORDER BY f.path, e.line, e.edge_id LIMIT 100",
                    (*symbol_ids, *symbol_ids),
                ).fetchall()
                related_ids = {row[8] for row in edges if row[8] and row[8] not in symbol_ids} | {row[7] for row in edges if row[7] and row[7] not in symbol_ids}
                if related_ids:
                    related_placeholders = ",".join("?" for _ in related_ids)
                    related_symbols = connection.execute(
                        f"SELECT s.symbol_id, f.path, s.name, s.qualified_name, s.kind, s.start_line, s.end_line FROM symbols s JOIN files f ON f.file_id=s.file_id WHERE s.symbol_id IN ({related_placeholders}) ORDER BY f.path, s.start_line",
                        tuple(related_ids),
                    ).fetchall()
            terms = sorted({item.lower() for item in identifiers if len(item) > 1})
            lexical = []
            if terms:
                term_placeholders = ",".join("?" for _ in terms)
                lexical = connection.execute(
                    f"SELECT DISTINCT lt.term, f.path, lt.line, lt.symbol_id, s.name, s.qualified_name FROM lexical_terms lt JOIN files f ON f.file_id=lt.file_id LEFT JOIN symbols s ON s.symbol_id=lt.symbol_id WHERE lt.term IN ({term_placeholders}) ORDER BY f.path, lt.line, lt.position LIMIT 100",
                    tuple(terms),
                ).fetchall()
            revision = self._revision_from_index(connection)
            discovery_warnings = tuple(f"{item.code}: {item.message}" for item in self._discovery_warnings)

        candidates: list[dict[str, object]] = []
        for row in symbols:
            candidates.append({"role": "definition", "score": 100, "symbol_id": row[0], "path": row[1], "name": row[2], "qualified_name": row[3], "start_line": row[5], "end_line": row[6], "kind": row[4], "evidence": "exact-symbol"})
        for row in related_symbols:
            edge_role = "callee" if any(edge[7] in symbol_ids and edge[8] == row[0] for edge in edges) else "caller"
            candidates.append({"role": edge_role, "score": 60, "symbol_id": row[0], "path": row[1], "name": row[2], "qualified_name": row[3], "start_line": row[5], "end_line": row[6], "kind": row[4], "evidence": "resolved-edge"})
        existing_lines = {(item["path"], item["start_line"]) for item in candidates}
        for row in lexical:
            if (row[1], row[2]) in existing_lines:
                continue
            candidates.append({"role": "lexical-match", "score": 20, "symbol_id": row[3], "path": row[1], "name": row[4], "qualified_name": row[5], "start_line": row[2], "end_line": row[2], "kind": None, "evidence": "lexical-index", "term": row[0]})
        candidates.sort(key=lambda item: (-int(item["score"]), str(item["path"]), int(item["start_line"]), str(item.get("symbol_id") or "")))
        snippets: list[dict[str, object]] = []
        omitted: list[dict[str, object]] = []
        remaining = selected_budget
        seen: set[tuple[str, int, int]] = set()
        for candidate in candidates:
            path = self.root / str(candidate["path"])
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                omitted.append({"path": candidate["path"], "start_line": candidate["start_line"], "reason": "source-unavailable"})
                continue
            start_line = 1 if full_file else int(candidate["start_line"])
            end_line = len(source.splitlines()) if full_file else int(candidate["end_line"])
            identity = (str(candidate["path"]), start_line, end_line)
            if identity in seen:
                continue
            seen.add(identity)
            packed = pack_source(source, start_line, end_line, remaining)
            if packed is None:
                omitted.append({"path": candidate["path"], "start_line": start_line, "end_line": end_line, "reason": "token-budget"})
                continue
            content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            snippets.append({
                "role": candidate["role"], "score": candidate["score"], "path": candidate["path"],
                "symbol_id": candidate.get("symbol_id"), "symbol": candidate.get("qualified_name") or candidate.get("name"),
                "start_line": packed.start_line, "end_line": packed.end_line, "content": packed.content,
                "content_hash": content_hash, "evidence": candidate["evidence"], "truncated": packed.truncated,
            })
            remaining -= packed.tokens
            if remaining <= 0:
                break
        warnings = list(discovery_warnings)
        if not symbols and lexical:
            warnings.append("LEXICAL_FALLBACK: no exact symbol matched; results came from lexical terms.")
        if not candidates:
            warnings.append("NO_CONTEXT: no indexed symbol or lexical match was found.")
        result = {
            "version": 1, "query": query, "index_revision": revision, "tokenizer": "whitespace-v1",
            "token_count": selected_budget - max(remaining, 0), "budget": selected_budget,
            "cache_hit": False, "stale": False, "confidence": "high" if symbols else ("medium" if lexical else "insufficient"),
            "latency_ms": round((perf_counter() - started) * 1000, 3),
            "snippets": snippets,
            "edges": [
                {"edge_id": row[0], "relation": row[1], "line": row[2], "confidence": row[3], "evidence": row[4], "target_name": row[5], "path": row[6], "from_symbol_id": row[7], "to_symbol_id": row[8]}
                for row in edges
            ],
            "tests": [], "omitted": omitted, "warnings": warnings,
        }
        with closing(sqlite3.connect(self.index_path)) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO query_cache(cache_key, index_revision, result_json, created_at) VALUES (?, ?, ?, datetime('now'))",
                (cache_key, revision or "", json.dumps(result, sort_keys=True)),
            )
            connection.commit()
        return result

    def _index_revision(self) -> str | None:
        with closing(sqlite3.connect(self.index_path)) as connection:
            return self._revision_from_index(connection)

    def find_symbol(self, target: str, *, all_matches: bool = False):
        self._ensure_open()
        if not target.strip():
            raise InvalidInputError("A symbol name is required.")
        has_symbol_table = False
        if self.index_path.is_file():
            with closing(sqlite3.connect(self.index_path)) as connection:
                has_symbol_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbols'"
                ).fetchone() is not None
        if not has_symbol_table:
            self.refresh_index()
        with closing(sqlite3.connect(self.index_path)) as connection:
            rows = connection.execute(
                "SELECT s.symbol_id, f.path, s.name, s.qualified_name, s.kind, s.start_line, s.end_line, s.start_column, s.exported "
                "FROM symbols s JOIN files f ON f.file_id=s.file_id "
                "WHERE s.name=? OR s.qualified_name=? ORDER BY f.path, s.start_line, s.start_column",
                (target, target),
            ).fetchall()
            if not rows:
                rows = connection.execute(
                    "SELECT s.symbol_id, f.path, s.name, s.qualified_name, s.kind, s.start_line, s.end_line, s.start_column, s.exported "
                    "FROM symbols s JOIN files f ON f.file_id=s.file_id "
                    "WHERE s.name LIKE ? OR s.qualified_name LIKE ? ORDER BY f.path, s.start_line, s.start_column",
                    (f"%{target}%", f"%{target}%"),
                ).fetchall()
            if not all_matches:
                rows = rows[:1]
            revision_row = connection.execute("SELECT value FROM metadata WHERE key='index_revision'").fetchone()
        return {
            "version": 1,
            "query": target,
            "index_revision": revision_row[0] if revision_row else None,
            "matches": [
                {
                    "symbol_id": row[0],
                    "path": row[1],
                    "name": row[2],
                    "qualified_name": row[3],
                    "kind": row[4],
                    "start_line": row[5],
                    "end_line": row[6],
                    "start_column": row[7],
                    "exported": bool(row[8]),
                }
                for row in rows
            ],
        }

    def review(self, base: str, head: str = "HEAD", **_: object):
        self._ensure_open()
        options = _
        protected = tuple(options.get("protected", options.get("keep", ())))
        if isinstance(protected, str):
            protected = (protected,)
        result = review_git(
            self.root,
            base,
            head,
            protected=protected,
            forward=bool(options.get("forward", False)),
            nearest=bool(options.get("nearest", False)),
            check=options.get("check"),
            sandbox=bool(options.get("sandbox", False)),
            allow_unsafe_host=bool(options.get("allow_unsafe_host", False)),
            timeout=int(options.get("timeout", 60)),
            execute=bool(options.get("execute", False)),
            resolve=bool(options.get("resolve", False)),
            allow_network=bool(options.get("allow_network", False)),
        )
        if bool(options.get("runtime_probes", False)) and result.changed_dependencies:
            selection = self.select_runtime_probes(
                tuple(str(item["name"]) for item in result.changed_dependencies),
                max_probes=int(options.get("max_probes", 8)),
                max_depth=int(options.get("probe_depth", 1)),
                total_budget_seconds=int(options.get("probe_budget", 60)),
            )
            result = ReviewResult(
                result.version, result.base, result.head, result.merge_base, result.manifests,
                result.changed_dependencies, result.protected, result.verification,
                result.source_evidence, result.warnings, selection.to_dict(), result.runtime_evidence,
            )
        source_evidence: list[dict[str, object]] = []
        if result.changed_dependencies:
            self.refresh_index()
            with closing(sqlite3.connect(self.index_path)) as connection:
                for dependency in result.changed_dependencies:
                    package = str(dependency["name"])
                    aliases = {package.lower(), package.lower().replace("-", "_")}
                    rows = connection.execute(
                        "SELECT e.relation, e.line, e.confidence, e.evidence, e.target_name, f.path "
                        "FROM edges e JOIN files f ON f.file_id=e.file_id "
                        "WHERE e.relation='imports' AND lower(e.target_name) IN ({}) ORDER BY f.path, e.line".format(",".join("?" for _ in aliases)),
                        tuple(sorted(aliases)),
                    ).fetchall()
                    if not rows:
                        lexical = connection.execute(
                            "SELECT DISTINCT f.path, lt.line, lt.term FROM lexical_terms lt JOIN files f ON f.file_id=lt.file_id WHERE lt.term IN ({}) ORDER BY f.path, lt.line".format(",".join("?" for _ in aliases)),
                            tuple(sorted(aliases)),
                        ).fetchall()
                        for path, line, term in lexical:
                            source_evidence.append({"dependency": package, "path": path, "line": line, "relation": "lexical", "confidence": "unknown", "evidence": "lexical-index", "term": term, "test_candidate": "test" in path.lower()})
                    else:
                        for relation, line, confidence, evidence, target_name, path in rows:
                            source_evidence.append({"dependency": package, "path": path, "line": line, "relation": relation, "confidence": confidence, "evidence": evidence, "target_name": target_name, "test_candidate": "test" in path.lower()})
            missing = {str(item["name"]) for item in result.changed_dependencies} - {str(item["dependency"]) for item in source_evidence}
            if missing:
                result = ReviewResult(result.version, result.base, result.head, result.merge_base, result.manifests, result.changed_dependencies, result.protected, result.verification, result.source_evidence, result.warnings + tuple(f"UNKNOWN_RELATIONSHIP: no indexed import evidence for {name}." for name in sorted(missing)), result.probe_selection, result.runtime_evidence)
        if source_evidence:
            result = ReviewResult(result.version, result.base, result.head, result.merge_base, result.manifests, result.changed_dependencies, result.protected, result.verification, tuple(source_evidence), result.warnings, result.probe_selection, result.runtime_evidence)
        return result


def open_project(path: str | os.PathLike[str] = ".", *, config_path: str | os.PathLike[str] | None = None, read_only: bool = False) -> Project:
    root = Path(path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise InvalidInputError(f"Repository root is not a directory: {root}")
    config, resolved_config = load_config(root, Path(config_path).expanduser().resolve() if config_path else None)
    return Project(root, config, resolved_config, read_only=read_only)
