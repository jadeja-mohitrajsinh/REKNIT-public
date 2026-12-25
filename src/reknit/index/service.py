from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from ..discovery.files import DiscoveryWarning
from .javascript import parse_javascript
from .python_ast import ParsedFile, parse_python
from .schema import ensure_schema, set_metadata

PARSER_VERSION = "python.ast.qualified-imports+javascript.regex"


@dataclass(frozen=True)
class IndexRefreshResult:
    version: int
    revision: str
    files_seen: int
    files_parsed: int
    files_reused: int
    files_deleted: int
    files_renamed: int
    symbols: int
    references: int
    warnings: int
    discovery_warnings: tuple[dict[str, str | None], ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "revision": self.revision,
            "files_seen": self.files_seen,
            "files_parsed": self.files_parsed,
            "files_reused": self.files_reused,
            "files_deleted": self.files_deleted,
            "files_renamed": self.files_renamed,
            "symbols": self.symbols,
            "references": self.references,
            "warnings": self.warnings,
            "discovery_warnings": list(self.discovery_warnings),
        }


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _revision(files: list[tuple[str, str]], config_hash: str = "") -> str:
    digest = hashlib.sha256()
    digest.update(config_hash.encode("ascii"))
    for path, content_hash in files:
        digest.update(path.encode("utf-8"))
        digest.update(content_hash.encode("ascii"))
    return digest.hexdigest()


def _line_count(source: str) -> int:
    return source.count("\n") + (1 if source else 0)


def _language(path: Path) -> str:
    if path.suffix.lower() == ".py":
        return "Python"
    if path.suffix.lower() in {".ts", ".tsx", ".mts", ".cts"}:
        return "TypeScript"
    if path.suffix.lower() in {".js", ".jsx", ".mjs", ".cjs"}:
        return "JavaScript"
    return "Unknown"


def _parse_source(path: Path, source: str) -> ParsedFile:
    if path.suffix.lower() == ".py":
        return parse_python(path, source)
    if path.suffix.lower() in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}:
        return parse_javascript(path, source)
    return ParsedFile(status="excluded", parser="unsupported")


def _lexical_rows(source: str, symbols: tuple[object, ...]) -> list[tuple[str, int, str | None, int]]:
    rows: list[tuple[str, int, str | None, int]] = []
    symbol_ranges = [
        (item.start_line, item.end_line, item.local_id, item.name)  # type: ignore[attr-defined]
        for item in symbols
    ]
    for line_number, line in enumerate(source.splitlines(), start=1):
        for position, match in enumerate(re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", line)):
            term = match.group(0).lower()
            symbol_id = next(
                (local_id for start, end, local_id, name in symbol_ranges if start <= line_number <= end and name == match.group(0)),
                None,
            )
            rows.append((term, line_number, symbol_id, position))
    return rows


def _resolve_edges(connection: sqlite3.Connection) -> None:
    symbols: dict[str, list[str]] = {}
    for symbol_id, name, qualified_name in connection.execute("SELECT symbol_id, name, qualified_name FROM symbols"):
        if symbol_id not in symbols.setdefault(name, []):
            symbols[name].append(symbol_id)
        if symbol_id not in symbols.setdefault(qualified_name, []):
            symbols[qualified_name].append(symbol_id)
    edges = connection.execute("SELECT edge_id, target_name FROM edges WHERE target_name IS NOT NULL").fetchall()
    for edge_id, target_name in edges:
        candidates = symbols.get(target_name, [])
        if not candidates and "." in target_name:
            candidates = symbols.get(target_name.rsplit(".", 1)[-1], [])
        if len(candidates) == 1:
            connection.execute("UPDATE edges SET to_symbol_id=?, confidence='resolved' WHERE edge_id=?", (candidates[0], edge_id))
        elif len(candidates) > 1:
            connection.execute("UPDATE edges SET confidence='inferred' WHERE edge_id=?", (edge_id,))
        else:
            connection.execute("UPDATE edges SET confidence='unknown' WHERE edge_id=?", (edge_id,))


def refresh_index(
    index_path: Path,
    root: Path,
    files: list[Path],
    *,
    force: bool = False,
    discovery_warnings: tuple[DiscoveryWarning, ...] = (),
    config_hash: str = "",
) -> IndexRefreshResult:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    inventory: list[tuple[Path, str, str]] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        inventory.append((path, source, _file_hash(path)))
    revision = _revision([(path.relative_to(root).as_posix(), content_hash) for path, _, content_hash in inventory], config_hash)
    parsed_count = reused_count = deleted_count = renamed_count = warning_count = 0
    with closing(sqlite3.connect(index_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        ensure_schema(connection, root)
        parser = connection.execute("SELECT value FROM metadata WHERE key='parser_version'").fetchone()
        force = force or parser != (PARSER_VERSION,)
        old_paths = {row[0] for row in connection.execute("SELECT path FROM files")}
        current_paths = {path.relative_to(root).as_posix() for path, _, _ in inventory}
        old_rows = connection.execute("SELECT file_id, path, content_hash FROM files").fetchall()
        deleted_rows = [row for row in old_rows if row[1] not in current_paths]
        deleted_by_hash: dict[str, list[tuple[int, str]]] = {}
        for file_id, path, content_hash in deleted_rows:
            deleted_by_hash.setdefault(content_hash, []).append((file_id, path))
        moved_old_paths: set[str] = set()
        for path, _, content_hash in inventory:
            relative = path.relative_to(root).as_posix()
            if relative in old_paths:
                continue
            matches = deleted_by_hash.get(content_hash, [])
            if len(matches) == 1:
                file_id, old_path = matches[0]
                connection.execute("UPDATE files SET path=?, last_revision=? WHERE file_id=?", (relative, revision, file_id))
                moved_old_paths.add(old_path)
                renamed_count += 1
        for deleted in (old_paths - current_paths) - moved_old_paths:
            connection.execute("DELETE FROM files WHERE path=?", (deleted,))
            deleted_count += 1
        for path, source, content_hash in inventory:
            relative = path.relative_to(root).as_posix()
            old = connection.execute("SELECT file_id, content_hash, parse_status FROM files WHERE path=?", (relative,)).fetchone()
            if old and old[1] == content_hash and not force:
                reused_count += 1
                connection.execute("UPDATE files SET last_revision=? WHERE path=?", (revision, relative))
                continue
            parsed = _parse_source(path, source)
            parsed_count += 1
            if old:
                file_id = old[0]
                connection.execute("DELETE FROM symbols WHERE file_id=?", (file_id,))
                connection.execute('DELETE FROM "references" WHERE file_id=?', (file_id,))
                connection.execute("DELETE FROM edges WHERE file_id=?", (file_id,))
                connection.execute("DELETE FROM warnings WHERE file_id=?", (file_id,))
                connection.execute("DELETE FROM lexical_terms WHERE file_id=?", (file_id,))
                connection.execute(
                    "UPDATE files SET content_hash=?, byte_size=?, line_count=?, language=?, parser=?, parse_status=?, last_revision=? WHERE file_id=?",
                    (content_hash, len(source.encode("utf-8")), _line_count(source), _language(path), parsed.parser, parsed.status, revision, file_id),
                )
            else:
                cursor = connection.execute(
                    "INSERT INTO files(path, content_hash, byte_size, line_count, language, parser, parse_status, last_revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (relative, content_hash, len(source.encode("utf-8")), _line_count(source), _language(path), parsed.parser, parsed.status, revision),
                )
                file_id = cursor.lastrowid
            for symbol in parsed.symbols:
                connection.execute(
                    "INSERT INTO symbols(symbol_id, file_id, name, qualified_name, kind, parent_id, start_line, end_line, start_column, exported) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (symbol.local_id, file_id, symbol.name, symbol.qualified_name, symbol.kind, symbol.parent_local_id, symbol.start_line, symbol.end_line, symbol.start_column, int(symbol.exported)),
                )
            for reference in parsed.references:
                connection.execute(
                    'INSERT INTO "references"(file_id, source_symbol_id, name, relation, line, column_number, evidence) VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (file_id, reference.source_symbol_local_id, reference.name, reference.relation, reference.line, reference.column, reference.evidence),
                )
                connection.execute(
                    "INSERT INTO edges(file_id, from_symbol_id, target_name, relation, line, confidence, evidence, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (file_id, reference.source_symbol_local_id, reference.name, reference.relation, reference.line, "syntax", reference.evidence, revision),
                )
            for term, line, symbol_id, position in _lexical_rows(source, parsed.symbols):
                connection.execute(
                    "INSERT INTO lexical_terms(term, file_id, line, symbol_id, position) VALUES (?, ?, ?, ?, ?)",
                    (term, file_id, line, symbol_id, position),
                )
            for line, code, message in parsed.warnings:
                connection.execute(
                    "INSERT INTO warnings(file_id, line, code, message, severity, revision) VALUES (?, ?, ?, ?, ?, ?)",
                    (file_id, line, code, message, "warning", revision),
                )
                warning_count += 1
        _resolve_edges(connection)
        set_metadata(connection, "index_revision", revision)
        set_metadata(connection, "parser_version", PARSER_VERSION)
        set_metadata(connection, "configuration_hash", config_hash)
        set_metadata(connection, "last_refresh_status", "complete")
        symbol_count = connection.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        reference_count = connection.execute('SELECT COUNT(*) FROM "references"').fetchone()[0]
        connection.commit()
    return IndexRefreshResult(
        1,
        revision,
        len(inventory),
        parsed_count,
        reused_count,
        deleted_count,
        renamed_count,
        symbol_count,
        reference_count,
        warning_count,
        tuple(item.to_dict() for item in discovery_warnings),
    )
