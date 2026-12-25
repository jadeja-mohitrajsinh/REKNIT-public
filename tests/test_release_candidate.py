from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import reknit
import snippetcompat
from reknit.cli import main
from reknit.output.report import save_report
from reknit.schemas import load_schema


class ReleaseCandidateTests(unittest.TestCase):
    def test_canonical_and_legacy_namespaces_import(self):
        self.assertEqual(reknit.__version__, "1.3.1")
        self.assertTrue(hasattr(reknit, "open_project"))
        self.assertEqual(snippetcompat.__version__, "0.1.0")
        self.assertTrue(hasattr(snippetcompat, "__version__"))

    def test_public_runtime_and_report_exports_are_available(self):
        for name in (
            "run_dependency_change_workflow", "RepairCandidate", "RepairLimits",
            "DockerExecutionBackend", "save_report", "load_report",
        ):
            self.assertTrue(hasattr(reknit, name), name)

    def test_shipped_schemas_are_versioned_and_loadable(self):
        for name in (
            "reknit.report.v1.json", "reknit.retrieval.v1.json",
            "reknit.runtime-review.v1.json", "reknit.benchmark.v1.json",
        ):
            schema = load_schema(name)
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertIn("required", schema)

    def test_report_envelope_matches_shipped_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            save_report(path, {"version": 1, "status": "STATIC_ONLY"})
            document = json.loads(path.read_text(encoding="utf-8"))
            schema = load_schema("reknit.report.v1.json")
            self.assertEqual(document["schema"], schema["properties"]["schema"]["const"])
            self.assertIsInstance(document["result"], dict)

    def test_cli_help_and_external_root_work_without_source_execution(self):
        with self.assertRaises(SystemExit) as raised:
            main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        with tempfile.TemporaryDirectory() as directory:
            output = StringIO()
            with redirect_stdout(output):
                code = main(["overview", "--root", directory, "--format", "json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["repository"], str(Path(directory).resolve()))

    def test_review_change_provisioning_failure_has_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname='fixture'\nversion='0.0.0'\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
            output = StringIO()
            with redirect_stdout(output):
                code = main(["review-change", "--root", str(root), "--base", "HEAD", "--head", "HEAD", "--backend", "remote", "--execute", "--format", "json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output.getvalue())["status"], "PROVISIONING_FAILURE")


if __name__ == "__main__":
    unittest.main()
