"""Versioned JSON schema resources shipped with REKNIT."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any


def load_schema(name: str) -> dict[str, Any]:
    """Load a bundled schema by its versioned filename."""

    if not name.endswith(".json") or "/" in name or "\\" in name:
        raise ValueError("Schema name must be a simple JSON filename.")
    resource = files(__package__).joinpath(name)
    try:
        value = json.loads(resource.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"Unknown REKNIT schema: {name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"REKNIT schema is not an object: {name}")
    return value


__all__ = ["load_schema"]
