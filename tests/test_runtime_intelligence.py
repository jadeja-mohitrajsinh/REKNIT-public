from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys as _sys
import subprocess

_sys.path.insert(0, str(ROOT / "src"))

from reknit import open_project
from reknit.execution import discover_python_executable
from reknit.execution import DockerExecutionBackend, EnvironmentSpec, LocalVirtualEnvironmentBackend, docker_available
from reknit.runtime import (
    EvidenceStatus,
    ProbeCandidate,
    ProbeSelection,
    compare_fingerprints,
    compare_probe_selection,
    correlate_probe,
    fingerprint_python,
    run_traced_command,
)
from reknit.runtime.orchestrator import run_dependency_change_workflow
from reknit.runtime.repair import (
    RepairCandidate,
    RepairEdit,
    RepairLimits,
    VERIFIED_REPAIR,
    apply_candidate,
    generate_dependency_repair_candidates,
    verify_repair_candidate,
)


class RuntimeIntelligenceTests(unittest.TestCase):
    def test_selects_existing_application_assertion_via_consumer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "client.py").write_text("import httpx\ndef read(url): return httpx.get(url).text\n")
            (root / "test_client.py").write_text(
                "import client\ndef test_read(): assert client.read('example') == 'ok'\n"
            )
            (root / "test_other.py").write_text("def test_constant(): assert 1 == 1\n")
            with open_project(root) as project:
                probe, = project.select_runtime_probes(["httpx"], max_probes=1).candidates
            self.assertEqual(probe.command[-1], "test_client.py::test_read")
            self.assertEqual(probe.evidence_references[0]["imports"], ["client"])
            with (root / "test_client.py").open("a") as stream:
                stream.write("def test_call_signature(): assert callable(client.read)\n")
            with open_project(root) as project:
                project.refresh_index()
                probe, = project.select_runtime_probes(["httpx"], max_probes=1).candidates
            self.assertEqual(probe.command[-1], "test_client.py")

    @staticmethod
    def _docker_image_ready():
        if not docker_available():
            return False
        return subprocess.run(["docker", "image", "inspect", "python:3.12-slim"], capture_output=True, check=False).returncode == 0

    def test_map_selects_deterministic_bounded_probe_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text(
                "import requests\n\n"
                "def main():\n"
                "    return requests.get('https://example.invalid')\n",
                encoding="utf-8",
            )
            (root / "test_app.py").write_text("import requests\n", encoding="utf-8")
            project = open_project(root)
            project.refresh_index()

            first = project.select_runtime_probes(["requests"], max_probes=1, total_budget_seconds=10)
            second = project.select_runtime_probes(["requests"], max_probes=1, total_budget_seconds=10)

            self.assertEqual(first.to_dict(), second.to_dict())
            self.assertEqual(len(first.candidates), 1)
            candidate = first.candidates[0]
            self.assertEqual(candidate.dependency, "requests")
            self.assertEqual(candidate.probe_type, "api_surface")
            self.assertIn("requests.get", [r["api"] for r in candidate.evidence_references])
            self.assertLessEqual(candidate.estimated_cost_seconds, 10)
            self.assertTrue(candidate.evidence_references)

    def test_from_import_resolves_distribution_and_source_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "thumbnail.py").write_text(
                "from PIL import Image as picture\nsize = picture.open\n", encoding="utf-8"
            )
            with open_project(root) as project:
                probe, = project.select_runtime_probes(["Pillow"], max_probes=1).candidates
            self.assertEqual(probe.evidence_references[-1], {
                "path": "thumbnail.py", "line": 2, "api": "PIL.Image.open"
            })

    def test_interpreter_discovery_supports_windows_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = Path(directory)
            executable = environment / "Scripts" / "python.exe"
            executable.parent.mkdir()
            executable.write_text("placeholder", encoding="utf-8")
            self.assertEqual(discover_python_executable(environment), executable)

    def test_interpreter_discovery_accepts_container_bin_layout_on_any_host(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = Path(directory)
            executable = environment / "bin" / "python"
            executable.parent.mkdir()
            executable.write_text("placeholder", encoding="utf-8")
            self.assertEqual(discover_python_executable(environment), executable)

    def test_tracing_observes_imports_and_function_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text(
                "def run():\n    return 7\n\nrun()\n",
                encoding="utf-8",
            )
            result = run_traced_command(
                ("python", "-c", "import app"), cwd=root, probe_id="probe-app", level="functions"
            )
            self.assertEqual(result.observation.status, "passed")
            self.assertIn("app", result.observation.imported_modules)
            self.assertTrue(any(item.endswith(":run") for item in result.observation.function_entries))
            self.assertEqual(result.isolation, "caller-managed")

    def test_compare_correlates_base_pass_and_pr_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "base"
            pr = Path(directory) / "pr"
            base.mkdir()
            pr.mkdir()
            (base / "app.py").write_text("value = 1\n", encoding="utf-8")
            (pr / "app.py").write_text("import missing_dependency\n", encoding="utf-8")
            candidate = ProbeCandidate(
                probe_id="probe-1", probe_type="import_smoke", target_operation="import app",
                command=("python", "-c", "import app"), source_files=("app.py",), symbols=("<module>",),
                dependency="missing-dependency", relationship="imports:missing_dependency",
                selection_reason="direct import", evidence_references=({"path": "app.py", "line": 1},),
                confidence="resolved", estimated_cost_seconds=1, score=100,
            )
            selection = ProbeSelection(1, ("missing-dependency",), (candidate,), (), 1, 1, 1)
            result = compare_probe_selection(selection, base_root=base, pr_root=pr)
            correlation = result["results"][0]["correlation"]
            self.assertEqual(correlation["status"], EvidenceStatus.VERIFIED_REGRESSION)
            self.assertIn(EvidenceStatus.BASELINE_PASS, correlation["evidence_statuses"])
            self.assertIn(EvidenceStatus.PR_FAILURE, correlation["evidence_statuses"])

    def test_correlation_refuses_environment_mismatch(self):
        candidate = ProbeCandidate(
            probe_id="probe-1", probe_type="import_smoke", target_operation="import app",
            command=("python", "-c", "import app"), source_files=("app.py",), symbols=("app",),
            dependency="requests", relationship="imports:requests", selection_reason="direct import",
            evidence_references=({"path": "app.py", "line": 1},),
        )
        result = correlate_probe(
            "requests", candidate, {"status": "passed", "returncode": 0},
            {"status": "failed", "returncode": 1}, parity_differences=("python_version",),
        )
        self.assertEqual(result["status"], EvidenceStatus.ENVIRONMENT_MISMATCH)

    def test_declared_check_parses_quoted_python_code_and_records_evidence(self):
        from reknit.runtime.orchestrator import _command_args, _probe_from_check

        command = 'python -I -B -c "import package; print(1)"'
        self.assertEqual(_command_args(command), ("python", "-I", "-B", "-c", "import package; print(1)"))
        candidate = _probe_from_check(command)
        self.assertEqual(candidate.probe_type, "declared_check")
        self.assertEqual(candidate.evidence_references[0]["kind"], "declared-check")

    def test_fingerprint_comparison_reports_dependency_and_command_differences(self):
        base = fingerprint_python(sys.executable, dependencies=("requests",), command=("python", "-c", "pass"))
        same = fingerprint_python(sys.executable, dependencies=("requests",), command=("python", "-c", "pass"))
        different = fingerprint_python(sys.executable, dependencies=("urllib3",), command=("python", "-c", "other"))
        self.assertEqual(compare_fingerprints(base, same), ())
        self.assertIn("dependency_versions", compare_fingerprints(base, different))
        self.assertIn("command", compare_fingerprints(base, different))

    def test_local_backend_provisions_and_cleans_an_empty_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            backend = LocalVirtualEnvironmentBackend(work_directory=Path(directory))
            environment = backend.provision(EnvironmentSpec(root, "fixture", timeout_seconds=30))
            self.assertEqual(environment.status, "ready")
            self.assertEqual(environment.package_manager, "none")
            self.assertTrue(environment.handle and environment.handle.python.is_file())
            execution = backend.execute(environment, ("python", "-c", "print(17)"), probe_id="empty", timeout=10)
            self.assertEqual(execution.observation.status, "passed")
            self.assertIn("17", execution.observation.stdout)
            owned = environment._owned_directory
            backend.cleanup(environment)
            self.assertFalse(owned and owned.exists())

    @unittest.skipUnless(_docker_image_ready.__func__(), "Docker engine and python:3.12-slim image unavailable")
    def test_docker_backend_executes_and_cleans_when_docker_is_available(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            backend = DockerExecutionBackend(work_directory=Path(directory))
            environment = backend.provision(EnvironmentSpec(root, "fixture", timeout_seconds=30))
            self.assertEqual(environment.status, "ready")
            execution = backend.execute(environment, ("python", "-c", "print(19)"), probe_id="docker", timeout=10)
            self.assertEqual(execution.observation.status, "passed")
            self.assertIn("19", execution.observation.stdout)
            backend.cleanup(environment)
            self.assertIsNone(environment.container_id)

    def test_workflow_blocks_local_execution_without_explicit_host_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname='fixture'\nversion='0.0.0'\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
            project = open_project(root)
            result = project.review_dependency_change(base="HEAD", head="HEAD", backend="local", execute=True)
            self.assertEqual(result.status, "EXECUTION_BLOCKED")

    def test_workflow_retains_static_evidence_when_execution_is_not_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname='fixture'\nversion='0.0.0'\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
            result = open_project(root).review_dependency_change(base="HEAD", head="HEAD", execute=False)
            self.assertEqual(result.status, "STATIC_ONLY")
            self.assertEqual(result.operations, ())

    def test_repair_candidate_is_bounded_and_source_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("requests==2.32.0\n", encoding="utf-8")
            candidates, limitations = generate_dependency_repair_candidates(
                root,
                ({"name": "requests", "base": "requests==2.31.0", "head": "requests==2.32.0", "manifest": "requirements.txt"},),
                RepairLimits(max_candidates=1, max_changed_files=1, max_patch_bytes=200),
            )
            self.assertEqual(limitations, ())
            self.assertEqual(len(candidates), 1)
            evidence = apply_candidate(root, candidates[0], RepairLimits(max_candidates=1, max_changed_files=1, max_patch_bytes=200))
            self.assertEqual(len(evidence), 1)
            self.assertEqual((root / "requirements.txt").read_text(encoding="utf-8"), "requests==2.31.0\n")

    def test_repair_verification_requires_original_failure_and_regression_check(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            pr = work / "pr"
            pr.mkdir()
            (pr / "app.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
            candidate = RepairCandidate(
                "source-fix", "source-compatibility-patch", "Remove the failing operation",
                (RepairEdit("app.py", "raise RuntimeError('broken')", "value = 1"),),
            )
            probe = ProbeCandidate(
                probe_id="failing", probe_type="declared_check", target_operation="import app",
                command=("python", "-c", "import app"), source_files=("app.py",), symbols=(), dependency="fixture",
                relationship="declared-check", selection_reason="test", evidence_references=({"path": "app.py", "line": 1},),
            )
            backend = LocalVirtualEnvironmentBackend(work_directory=work)
            attempt = verify_repair_candidate(
                candidate=candidate, pr_root=pr, backend=backend, work_directory=work,
                revision="HEAD", allow_network=False, timeout=30, failing_probe=probe,
                base_passed=True, pr_failed=True, parity_differences=(),
                checks=("python -c \"import app\"",), limits=RepairLimits(execution_timeout_seconds=15),
            )
            self.assertEqual(attempt.status, VERIFIED_REPAIR)
            self.assertTrue(attempt.original_failure_reproduced)
            self.assertEqual(len(attempt.regression_checks), 1)

    def test_runtime_dashboard_api_returns_actual_static_workflow_report(self):
        from tools.local_api import runtime_review

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname='fixture'\nversion='0.0.0'\n", encoding="utf-8")
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "REKNIT Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
            server = type("Server", (), {"project_root": root})()
            status, payload = runtime_review(server, b'{"base":"HEAD","head":"HEAD","execute":false}')
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "STATIC_ONLY")
            self.assertIn("static_review", payload)


if __name__ == "__main__":
    unittest.main()
