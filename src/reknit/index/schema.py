from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 2


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def ensure_schema(connection: sqlite3.Connection, root: Path) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT '')"
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(metadata)")}
    if "updated_at" not in columns:
        connection.execute("ALTER TABLE metadata ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            file_id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            content_hash TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            line_count INTEGER NOT NULL,
            language TEXT NOT NULL,
            parser TEXT NOT NULL,
            parse_status TEXT NOT NULL,
            last_revision TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS symbols (
            symbol_id TEXT PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            qualified_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            parent_id TEXT,
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL,
            start_column INTEGER NOT NULL,
            exported INTEGER NOT NULL,
            fingerprint TEXT
        );
        CREATE INDEX IF NOT EXISTS symbols_name_idx ON symbols(name);
        CREATE INDEX IF NOT EXISTS symbols_qualified_idx ON symbols(qualified_name);
        CREATE TABLE IF NOT EXISTS "references" (
            reference_id INTEGER PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
            source_symbol_id TEXT,
            name TEXT NOT NULL,
            relation TEXT NOT NULL,
            line INTEGER NOT NULL,
            column_number INTEGER NOT NULL,
            evidence TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS edges (
            edge_id INTEGER PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
            from_symbol_id TEXT,
            to_symbol_id TEXT,
            target_name TEXT,
            relation TEXT NOT NULL,
            line INTEGER NOT NULL,
            confidence TEXT NOT NULL,
            evidence TEXT NOT NULL,
            revision TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS warnings (
            warning_id INTEGER PRIMARY KEY,
            file_id INTEGER REFERENCES files(file_id) ON DELETE CASCADE,
            line INTEGER,
            code TEXT NOT NULL,
            message TEXT NOT NULL,
            severity TEXT NOT NULL,
            revision TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lexical_terms (
            term TEXT NOT NULL,
            file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
            line INTEGER NOT NULL,
            symbol_id TEXT,
            position INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS lexical_terms_term_idx ON lexical_terms(term);
        CREATE TABLE IF NOT EXISTS query_cache (
            cache_key TEXT PRIMARY KEY,
            index_revision TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    set_metadata(connection, "schema_version", str(SCHEMA_VERSION))
    set_metadata(connection, "repository_root", str(root))


def set_metadata(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO metadata(key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, utc_now()),
    )
