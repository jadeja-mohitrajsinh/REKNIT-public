from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reknit import DEFAULT_WEB_URL, build_web_url, open_in_web
from reknit.cli import main
from reknit.errors import InvalidInputError
from reknit.output.report import redact_data, save_report
from reknit.web import normalize_web_url


def _decode_url(url: str) -> dict[str, object]:
    parsed = urlsplit(url)
    encoded = parse_qs(parsed.fragment)["report"][0]
    if encoded.startswith("z:"):
        b64 = encoded[2:]
        padded = b64 + "=" * ((4 - len(b64) % 4) % 4)
        raw = zlib.decompress(base64.urlsafe_b64decode(padded))
    else:
        padded = encoded + "=" * ((4 - len(encoded) % 4) % 4)
        raw = base64.urlsafe_b64decode(padded)
    return json.loads(raw.decode("utf-8"))


class WebBridgeTests(unittest.TestCase):
    def test_normalize_web_url_validates_origin(self):
        self.assertEqual(normalize_web_url("https://reknit.amplify.app/"), DEFAULT_WEB_URL)
        self.assertEqual(normalize_web_url("http://127.0.0.1:5173/"), "http://127.0.0.1:5173")
        with patch.dict(os.environ, {"REKNIT_WEB_URL": "https://example.org/app/"}):
            self.assertEqual(normalize_web_url(), "https://example.org/app")
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "http://example.org", "https://user:pass@example.org"):
            with self.assertRaises(InvalidInputError):
                normalize_web_url(bad)

    def test_redact_preserves_environments_list_but_redacts_secrets(self):
        data = {
            "environment": {"SECRET_KEY": "abc"},
            "environments": [{"status": "READY", "package_manager": "uv", "api_token": "leak"}],
            "password": "hidden",
        }
        redacted = redact_data(data)
        self.assertEqual(redacted["environment"], "[REDACTED]")
        self.assertEqual(redacted["password"], "[REDACTED]")
        self.assertEqual(redacted["environments"][0]["status"], "READY")
        self.assertEqual(redacted["environments"][0]["api_token"], "[REDACTED]")

    def test_build_web_url_round_trips_and_redacts(self):
        payload = {
            "version": 1,
            "status": "STATIC_ONLY",
            "api_token": "super-secret-value",
            "environments": [{"status": "PROVISIONED", "package_manager": "uv", "isolation": "docker"}],
        }
        url = build_web_url(payload, command="review-change")
        self.assertTrue(url.startswith(f"{DEFAULT_WEB_URL}/workspace#report="))
        envelope = _decode_url(url)
        self.assertEqual(envelope["schema"], "reknit.report.v1")
        self.assertEqual(envelope["command"], "review-change")
        self.assertEqual(envelope["result"]["api_token"], "[REDACTED]")
        self.assertEqual(envelope["result"]["environments"][0]["isolation"], "docker")

    def test_build_web_url_rejects_oversized_payload(self):
        huge = {"noise": base64.b64encode(os.urandom(120_000)).decode("ascii")}
        with self.assertRaises(InvalidInputError):
            build_web_url(huge)

    def test_cli_open_flag_keeps_json_stdout_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            stdout, stderr = StringIO(), StringIO()
            with patch("reknit.web.webbrowser.open") as opener:
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(["doctor", "--root", directory, "--format", "json", "--open", "--web-url", "http://127.0.0.1:5173"])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["version"], 1)
            self.assertIn("http://127.0.0.1:5173/workspace#report=", stderr.getvalue())
            opener.assert_called_once()

    def test_cli_open_subcommand_print_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            save_report(report_path, {"version": 1, "status": "ok", "secret_key": "nope"})
            stdout = StringIO()
            with patch("reknit.web.webbrowser.open") as opener:
                with redirect_stdout(stdout):
                    code = main(["open", str(report_path), "--print", "--web-url", "http://localhost:4173"])
            self.assertEqual(code, 0)
            url = stdout.getvalue().strip()
            self.assertTrue(url.startswith("http://localhost:4173/workspace#report="))
            opener.assert_not_called()
            envelope = _decode_url(url)
            self.assertEqual(envelope["result"]["secret_key"], "[REDACTED]")

    def test_open_in_web_honors_print_only(self):
        with patch("reknit.web.webbrowser.open") as opener:
            url = open_in_web({"version": 1, "ok": True}, print_only=True)
        self.assertTrue(url.startswith(f"{DEFAULT_WEB_URL}/workspace#report="))
        opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
