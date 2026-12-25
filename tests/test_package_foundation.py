import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reknit import InvalidInputError, ReadOnlyError, open_project
from reknit.execution import run_verification
from reknit.output.report import load_report, save_report
from reknit.cli import main


class PackageFoundationTests(unittest.TestCase):
    def test_reknit_script_targets_public_cli(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["project"]["scripts"]["reknit"], "reknit.cli:main")

    def test_overview_is_read_only_and_counts_supported_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text("print('not executed')\n", encoding="utf-8")
            (root / "ignored.txt").write_text("not source", encoding="utf-8")
            overview = open_project(root).overview()
            self.assertEqual(overview.source_files, 1)
            self.assertFalse(overview.indexed)
            self.assertFalse((root / ".reknit").exists())

    def test_read_only_project_rejects_index_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            project = open_project(directory, read_only=True)
            with self.assertRaises(ReadOnlyError):
                project.refresh_index()
            self.assertFalse((Path(directory) / ".reknit").exists())
            project.doctor()
            self.assertFalse((Path(directory) / ".reknit").exists())

    def test_refresh_creates_only_reknit_owned_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text("value = 1\n", encoding="utf-8")
            project = open_project(root)
            result = project.refresh()
            self.assertTrue(result.indexed)
            self.assertTrue(Path(result.index_path).is_file())
            self.assertEqual(result.source_files, 1)

    def test_incremental_refresh_reuses_byte_identical_renamed_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "old_name.py").write_text("def stable_symbol():\n    return 1\n", encoding="utf-8")
            project = open_project(root)
            project.refresh_index()
            (root / "old_name.py").rename(root / "new_name.py")
            result = project.refresh_index()
            self.assertEqual(result.files_renamed, 1)
            self.assertEqual(result.files_parsed, 0)
            self.assertEqual(project.find_symbol("stable_symbol")["matches"][0]["path"], "new_name.py")

    def test_cli_json_doctor_is_machine_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            from io import StringIO
            from contextlib import redirect_stdout

            output = StringIO()
            with redirect_stdout(output):
                code = main(["doctor", "--root", directory, "--format", "json"])
            self.assertEqual(code, 0)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["version"], 1)
            self.assertTrue(payload["sqlite_available"])

    def test_report_can_be_saved_loaded_and_redacts_sensitive_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            save_report(report, {"version": 1, "status": "ok", "api_token": "do-not-save"})
            document = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(document["schema"], "reknit.report.v1")
            self.assertEqual(load_report(report)["api_token"], "[REDACTED]")

    def test_cli_output_and_report_command_do_not_rerun_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            from contextlib import redirect_stdout
            from io import StringIO

            report = Path(directory) / "doctor.json"
            output = StringIO()
            with redirect_stdout(output):
                code = main(["doctor", "--root", directory, "--format", "json", "--output", str(report)])
            self.assertEqual(code, 0)
            self.assertTrue(report.is_file())
            rendered = StringIO()
            with redirect_stdout(rendered):
                code = main(["report", str(report), "--format", "json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(rendered.getvalue())["version"], 1)

    def test_cli_invalid_config_returns_documented_json_error(self):
        with tempfile.TemporaryDirectory() as directory:
            from contextlib import redirect_stdout
            from io import StringIO

            root = Path(directory)
            (root / ".reknit.toml").write_text("[project\n", encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                code = main(["doctor", "--root", directory, "--format", "json"])
            payload = json.loads(output.getvalue())
            self.assertEqual(code, 2)
            self.assertEqual(payload["error"]["code"], "INVALID_CONFIG")

    def test_python_index_extracts_symbols_and_reuses_unchanged_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text(
                "class Client:\n"
                "    def build(self, value):\n"
                "        from helpers import make_client\n"
                "        return make_client(value)\n",
                encoding="utf-8",
            )
            (root / "helpers.py").write_text("def make_client(value):\n    return value\n", encoding="utf-8")
            (root / "side_effect.py").write_text(
                "from pathlib import Path\nPath('should_not_exist').write_text('bad')\n",
                encoding="utf-8",
            )

            project = open_project(root)
            first = project.refresh_index()
            self.assertEqual(first.files_parsed, 3)
            self.assertGreaterEqual(first.symbols, 5)
            self.assertFalse((root / "should_not_exist").exists())

            symbol = project.find_symbol("build")
            self.assertEqual(symbol["matches"][0]["path"], "app.py")
            self.assertEqual(symbol["matches"][0]["start_line"], 2)

            callees = project.callees("build")
            self.assertEqual(len(callees["matches"]), 1)
            self.assertEqual(callees["matches"][0]["relation"], "calls")
            call = project.callers("make_client")["matches"]
            self.assertEqual(len(call), 1)
            self.assertEqual(call[0]["related_qualified_name"], "Client.build")
            self.assertEqual(call[0]["confidence"], "resolved")
            dependencies = project.dependencies("build")["matches"]
            self.assertEqual(len(dependencies), 2)
            graph = project.export_graph()
            self.assertTrue(graph["nodes"])
            self.assertTrue(graph["edges"])

            second = project.refresh_index()
            self.assertEqual(second.files_parsed, 0)
            self.assertEqual(second.files_reused, 3)
            (root / "helpers.py").write_text("def make_client(value):\n    return {'value': value}\n", encoding="utf-8")
            third = project.refresh_index()
            self.assertEqual(third.files_parsed, 1)
            self.assertEqual(third.files_reused, 2)

            retrieved = project.retrieve("who calls make_client?", budget=192)
            self.assertEqual(retrieved["confidence"], "high")
            self.assertLessEqual(retrieved["token_count"], 192)
            self.assertTrue(retrieved["snippets"])
            self.assertTrue(any(item["role"] == "definition" for item in retrieved["snippets"]))
            self.assertTrue(retrieved["edges"])
            cached = project.retrieve("who calls make_client?", budget=192)
            self.assertTrue(cached["cache_hit"])

            lexical = project.retrieve("return", budget=192)
            self.assertEqual(lexical["confidence"], "medium")
            self.assertTrue(any("LEXICAL_FALLBACK" in item for item in lexical["warnings"]))
            with self.assertRaises(InvalidInputError):
                project.retrieve("make_client", budget=191)

    def test_python_index_records_parse_warning_without_executing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "broken.py").write_text("def broken(:\n    raise RuntimeError('no')\n", encoding="utf-8")
            result = open_project(root).refresh_index()
            self.assertEqual(result.files_parsed, 1)
            self.assertEqual(result.warnings, 1)

    def test_javascript_typescript_index_uses_explicit_fallback_parser(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "client.ts").write_text(
                "export function createClient(value: string) {\n"
                "    return value;\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "adapter.ts").write_text(
                "import { createClient } from './client';\n"
                "export class Adapter extends Base {\n"
                "    build(value: string) { return createClient(value); }\n"
                "}\n",
                encoding="utf-8",
            )
            project = open_project(root)
            result = project.refresh_index()
            self.assertEqual(result.files_seen, 2)
            self.assertGreaterEqual(result.symbols, 3)
            self.assertEqual(project.find_symbol("Adapter")["matches"][0]["kind"], "class")
            callees = project.callees("build")["matches"]
            self.assertEqual(len(callees), 1)
            self.assertEqual(callees[0]["target_name"], "createClient")
            self.assertEqual(callees[0]["confidence"], "resolved")

    def test_malformed_javascript_records_warning_without_failing_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "broken.ts").write_text("export function broken() {\n", encoding="utf-8")
            result = open_project(root).refresh_index()
            self.assertEqual(result.files_parsed, 1)
            self.assertEqual(result.warnings, 1)

    def test_static_dependency_review_compares_git_manifests_without_execution(self):
        result = open_project(ROOT).review("HEAD", "HEAD", keep=("packaging",))
        payload = result.to_dict()
        self.assertIn("pyproject.toml", payload["manifests"])
        self.assertTrue(payload["merge_base"])
        self.assertEqual(payload["changed_dependencies"], [])
        self.assertEqual(payload["verification"]["status"], "not_run")
        self.assertEqual(payload["verification"]["runtime"], "not_run")
        blocked = open_project(ROOT).review("HEAD", "HEAD", check="python -m pytest")
        self.assertEqual(blocked.to_dict()["verification"]["status"], "blocked")
        isolated = open_project(ROOT).review("HEAD", "HEAD", check="python -m pytest", sandbox=True, timeout=30)
        isolated_payload = isolated.to_dict()["verification"]
        self.assertEqual(isolated_payload["status"], "proposed")
        self.assertEqual(isolated_payload["mode"], "isolated-copy")
        self.assertFalse(isolated_payload["executed"])
        resolver_blocked = open_project(ROOT).review("HEAD", "HEAD", resolve=True)
        self.assertEqual(resolver_blocked.to_dict()["verification"]["resolver"]["status"], "blocked")
        with self.assertRaises(ValueError):
            open_project(ROOT).review("HEAD", "HEAD", forward=True, nearest=True)
        with self.assertRaises(ValueError):
            open_project(ROOT).review("HEAD", "HEAD", check="python -m pytest", timeout=0)

    def test_disposable_copy_runner_executes_only_in_temporary_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "marker.txt").write_text("original", encoding="utf-8")
            result = run_verification(root, "python -c print(123)", mode="isolated-copy", timeout=10)
            self.assertEqual(result.status, "check_passed")
            self.assertEqual(result.mode, "isolated-copy")
            self.assertIn("123", result.stdout)
            self.assertEqual((root / "marker.txt").read_text(encoding="utf-8"), "original")

    def test_review_execute_uses_explicit_disposable_copy_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname = 'fixture'\nversion = '0.0.0'\ndependencies = []\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "reknit@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "pyproject.toml"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
            result = open_project(root).review("HEAD", "HEAD", check="python -c print(123)", sandbox=True, execute=True, timeout=10)
            verification = result.to_dict()["verification"]
            self.assertEqual(verification["status"], "check_passed")
            self.assertTrue(verification["executed"])
            self.assertIn("123", verification["execution"]["stdout"])

    def test_dependency_review_maps_changed_package_to_indexed_imports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text(
                "[project]\nname = 'fixture'\nversion = '0.0.0'\ndependencies = ['requests==2.31.0']\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text("import requests\n\ndef call():\n    return requests.get('https://example.invalid')\n", encoding="utf-8")
            (root / "test_app.py").write_text("import requests\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "reknit@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "base"], check=True, capture_output=True)
            base = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            (root / "pyproject.toml").write_text(
                "[project]\nname = 'fixture'\nversion = '0.0.0'\ndependencies = ['requests==2.32.0']\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(root), "add", "pyproject.toml"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "upgrade"], check=True, capture_output=True)
            payload = open_project(root).review(base, "HEAD").to_dict()
            self.assertEqual(payload["changed_dependencies"][0]["name"], "requests")
            self.assertTrue(any(item["path"] == "app.py" and item["relation"] == "imports" for item in payload["source_evidence"]))
            self.assertTrue(any(item["test_candidate"] for item in payload["source_evidence"]))

    def test_discovery_excludes_generated_secret_large_binary_and_symlink_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".reknit.toml").write_text("[project]\nmax_file_bytes = 16\n", encoding="utf-8")
            (root / "main.py").write_text("value = 1\n", encoding="utf-8")
            generated = root / "generated"
            generated.mkdir()
            (generated / "generated.py").write_text("value = 2\n", encoding="utf-8")
            (root / "credentials.py").write_text("token = 'hidden'\n", encoding="utf-8")
            (root / "large.py").write_text("value = 'this is too large'\n", encoding="utf-8")
            (root / "binary.py").write_bytes(b"value = 1\x00\xff")
            try:
                os.symlink(root / "main.py", root / "linked.py")
            except (OSError, NotImplementedError):
                pass

            overview = open_project(root).overview()
            self.assertEqual(overview.source_files, 1)
            warning_text = "\n".join(overview.warnings)
            self.assertIn("DIRECTORY_EXCLUDED", warning_text)
            self.assertIn("SECRET_FILE_EXCLUDED", warning_text)
            self.assertIn("FILE_TOO_LARGE", warning_text)
            self.assertIn("INVALID_TEXT_EXCLUDED", warning_text)


if __name__ == "__main__":
    unittest.main()
