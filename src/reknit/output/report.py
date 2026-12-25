from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..errors import InvalidInputError


def redact_data(value: Any, key: str = "") -> Any:
    lower = key.lower()
    sensitive = ("password", "secret", "token", "api_key", "authorization", "credential")
    if lower == "environment" or any(part in lower for part in sensitive):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(item_key): redact_data(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [redact_data(item, key) for item in value]
    return value


_redact = redact_data


def build_report_envelope(result: dict[str, Any], *, command: str | None = None) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": "reknit.report.v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "package_version": __version__,
        "result": redact_data(result),
    }
    if command:
        document["command"] = command
    return document


def save_report(path: str | Path, result: dict[str, Any]) -> Path:
    destination = Path(path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    document = build_report_envelope(result)
    destination.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return destination


def load_report(path: str | Path) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise InvalidInputError(f"Report path is not a file: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InvalidInputError(f"Unable to read report: {exc}") from exc
    if not isinstance(document, dict):
        raise InvalidInputError("Report must contain a JSON object.")
    if document.get("schema") == "reknit.report.v1":
        result = document.get("result")
        if not isinstance(result, dict):
            raise InvalidInputError("Report envelope does not contain an object result.")
        return result
    return document
