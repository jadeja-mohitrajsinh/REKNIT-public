"""Connect local REKNIT CLI/library reports to the web dashboard via URL fragments."""

from __future__ import annotations

import base64
import json
import os
import webbrowser
import zlib
from typing import Any
from urllib.parse import urlencode, urlsplit

from .errors import InvalidInputError
from .output.report import build_report_envelope, redact_data

DEFAULT_WEB_URL = "https://reknit.amplify.app"
MAX_URL_LENGTH = 100_000


def normalize_web_url(web_url: str | None = None) -> str:
    raw = (web_url or os.environ.get("REKNIT_WEB_URL") or DEFAULT_WEB_URL).strip()
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise InvalidInputError(f"Unsupported web URL: {raw!r}. Use an http(s) origin.")
    if parsed.username or parsed.password:
        raise InvalidInputError("Web URL must not contain embedded credentials.")
    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise InvalidInputError("Plain http web URLs are allowed only for localhost.")
    base_path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{base_path}"


def _envelope(payload: dict[str, Any], *, command: str | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise InvalidInputError("Only JSON object reports can be opened in the web dashboard.")
    if payload.get("schema") == "reknit.report.v1" and isinstance(payload.get("result"), dict):
        document = redact_data(payload)
        if command and not document.get("command"):
            document["command"] = command
        return document
    return build_report_envelope(payload, command=command)


def build_web_url(
    result: dict[str, Any],
    *,
    web_url: str | None = None,
    command: str | None = None,
) -> str:
    origin = normalize_web_url(web_url)
    document = _envelope(result, command=command)
    raw_bytes = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
    compressed = zlib.compress(raw_bytes, level=9)
    b64_raw = base64.urlsafe_b64encode(raw_bytes).rstrip(b"=").decode("ascii")
    b64_zip = "z:" + base64.urlsafe_b64encode(compressed).rstrip(b"=").decode("ascii")
    encoded = b64_zip if len(b64_zip) < len(b64_raw) else b64_raw
    fragment = urlencode({"report": encoded})
    url = f"{origin}/workspace#{fragment}"
    if len(url) > MAX_URL_LENGTH:
        raise InvalidInputError(
            "Report exceeds the browser URL handoff limit (100 KB compressed). "
            "Save it with --output report.json and load it directly in /workspace.",
            action="Run with --output report.json and click 'Open CLI report (.json)' in the workspace.",
        )
    return url


def open_in_web(
    result: dict[str, Any],
    *,
    web_url: str | None = None,
    command: str | None = None,
    print_only: bool = False,
) -> str:
    url = build_web_url(result, web_url=web_url, command=command)
    if not print_only:
        webbrowser.open(url)
    return url
