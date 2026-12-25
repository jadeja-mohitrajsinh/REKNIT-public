"""Offline tests of single and paired search, failure handling and test coverage."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from packaging.requirements import Requirement

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.discovery import (changeable, covering_pairs, discover, evaluate, failure_paths, finish,
                                     plan_roots, release_steps, search_plans, shared_packages)
from snippetcompat.trial import Incomplete, check_suite, run_suite


class DiscoveryTests(unittest.TestCase):
    def test_verification_requires_a_reproduced_failure(self):
        for before, after, expected in [
            ("not run", "not run", "Proposed but untested"),
            ("passed", "passed", "Not checked"),
            ("failed", "passed", "Verified by tests"),
        ]:
            report = {"recommendation": 0, "runtime": {"status": before},
                      "attempts": [{"runtime": {"status": after}}]}
            with self.subTest(before=before):
                self.assertEqual(finish(report, "match", 0)["verification"], expected)

    def test_test_process_does_not_inherit_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", REKNIT_TEST_SECRET="private"):
            project = Path(tmp) / "repo"
            project.mkdir()
            (project / "test_env.py").write_text(
                "import os, unittest\nfrom pathlib import Path\n"
                "class T(unittest.TestCase):\n"
                "    def test_env(self):\n"
                "        self.assertNotIn('REKNIT_TEST_SECRET', os.environ)\n"
                "        self.assertEqual(Path.home(), Path.cwd().parent / 'home')\n")
            self.assertEqual(run_suite(project, Path(sys.executable), Path(tmp))["status"], "passed")

    def test_nearest_releases(self):
        releases = {v: [{"packagetype": "bdist_wheel"}]
                    for v in ("1.1.0", "1.1.1", "1.1.2", "1.2rc1", "1.1.4", "2.0")}
        releases["1.1.3"] = [{"packagetype": "bdist_wheel", "yanked": True}]
        releases["1.1.2.post1"] = [{"packagetype": "sdist"}]
        self.assertEqual([v for _, _, v in sorted(release_steps("1.1.2", releases))],
                         ["1.1.4", "1.1.1", "2.0", "1.1.0"])

    def test_common_source_only(self):
        rows = [{"baseline": {"evidence": [{"package": caller}, {"package": "My_SDK"}]}}
                for caller in ("first", "second")]
        self.assertEqual(shared_packages(rows), {"my-sdk"})
        rows.append({"baseline": {"evidence": []}})
        self.assertEqual(shared_packages(rows), set())

    def test_pins_are_locked_without_permission(self):
        roots = [Requirement("vendor[auth]==2.0")]
        self.assertFalse(changeable("vendor", "2.0", roots, set(), False)[0])
        self.assertFalse(changeable("vendor", "2.0", roots, {"vendor"}, True)[0])
        self.assertFalse(changeable("vendor", "2.1", roots, set(), True)[0])
        self.assertFalse(changeable("vendor", "2.0", roots * 2, set(), True)[0])
        self.assertTrue(changeable("vendor", "2.0", roots, set(), True)[0])

    def test_extras_ranges_and_all_other_versions_retained(self):
        roots = list(map(Requirement, ["a[auth]==1", "a>=1", "b[full]==2"]))
        inputs, edits = plan_roots(roots, {"a": "1", "b": "2", "c": "3"}, {"a": "1.1"})
        self.assertEqual(inputs, ["a[auth]==1.1", "a>=1", "b[full]==2", "a==1.1", "b==2", "c==3"])
        self.assertEqual(edits[0]["before"], "a[auth]==1")

    def test_test_collection_must_match(self):
        with self.assertRaises(Incomplete):
            check_suite({"tests": ["one"]}, {"tests": ["two"], "status": "passed"})
        self.assertFalse(check_suite({"tests": ["one"]}, {"tests": ["one"], "status": "failed"}))

    def test_does_not_treat_empty_or_skipped_suite_as_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            for suite in ["", "import unittest\nclass T(unittest.TestCase):\n"
                          "    @unittest.skip('no')\n    def test_no(self): pass\n"]:
                (project / "test_empty.py").write_text(suite)
                with self.assertRaises(Incomplete):
                    run_suite(project, Path(sys.executable), Path(tmp))

    @patch("snippetcompat.discovery.python_path", return_value="python")
    def test_no_install_if_resolver_needs_an_extra_package(self, _):
        def resolve(*args, **kwargs):
            return {"dependency": {}, "diff": [], "candidate": {"a": "2", "new": "1"}}

        self.assertEqual(evaluate({"updates": {"a": "2"}},
                                  {"baseline": {"a": "1"}, "constraints": []},
                                  None, None, Path("."), "uv", resolve, []),
                         "requires other changes")

    @patch("snippetcompat.discovery.python_path", return_value="python")
    def test_failed_resolver_is_not_a_conflict(self, _):
        def resolve(*args, **kwargs):
            return {"dependency": {"detail": "offline"}, "error": True}

        with self.assertRaisesRegex(Incomplete, "offline"):
            evaluate({"updates": {"a": "2"}}, {"baseline": {"a": "1"}, "constraints": []},
                     None, None, Path("."), "uv", resolve, [])

    def test_unknown_or_new_failure_blocks_recommendation(self):
        before = {"status": "failed", "tests": ["one"]}
        after = {"status": "passed", "tests": ["one"]}
        def resolve(*args, **kwargs):
            return {"candidate": {"a": "2"}, "diff": [], "dependency": {}}

        for issues, unknown in ((0, 1), (1, 0)):
            report = {"baseline": {"a": "1"}, "constraints": [], "runtime": before, "failures": [{}], "sandbox": False}
            scan = {"summary": {"candidate": {"issues": issues}}, "checks": [],
                    "coverage": {"candidate": {}},
                    "changes": {"cleared": 1, "inconclusive": unknown}}
            with tempfile.TemporaryDirectory() as tmp, patch.multiple(
                "snippetcompat.discovery", python_path=lambda v: "python",
                materialize=lambda *args: "python", pip_check=lambda *args: "passed",
                run_suite=lambda *args: after, scan_project=lambda *args: scan
            ):
                def attempt():
                    return evaluate({"updates": {"a": "2"}}, report, None,
                                    None, Path(tmp), "uv", resolve, [])
                if unknown:
                    with self.assertRaises(Incomplete):
                        attempt()
                    report["verification_scope"] = "Isolated dependency imports only"
                    site = {"status": "Unknown", "detail": "missing signature"}
                    row = {"change": "inconclusive", "baseline": site, "candidate": dict(site)}
                    scan["checks"].append(row)
                    self.assertEqual(attempt(), "tests passed")
                    row["candidate"]["detail"] = "missing module"
                    with self.assertRaises(Incomplete):
                        attempt()
                    row["baseline"] = {"status": "Signature accepts"}
                    with self.assertRaises(Incomplete):
                        attempt()
                else:
                    self.assertEqual(attempt(), "static failure")


class CoordinatedTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"file": "app.py", "line": i, "symbol": name, "baseline": {
            "evidence": [{"package": name}, {"package": "shared"}]}}
            for i, name in enumerate(("a", "b"), start=1)]
        self.report = {"attempts": [], "limit": 12, "failures": self.rows}
        self.versions = {"a": [(1, False, "2")],
                         "b": [(1, False, "2"), (1, True, "0"), (2, False, "3")]}

    def test_pair_preserves_extras_ranges_and_unrelated_pins(self):
        roots = list(map(Requirement, ["A[extra]==1", "a>=1", "b==1", "locked==4"]))
        inputs, edits = plan_roots(roots, {"a": "1", "b": "1", "locked": "4"}, {"a": "2", "b": "3"})
        self.assertEqual(inputs, ["A[extra]==2", "a>=1", "b==3", "locked==4", "a==2", "b==3", "locked==4"])
        self.assertEqual([e["after"] for e in edits], ["A[extra]==2", "b==3"])

    @patch("snippetcompat.discovery.shutil.which", return_value="uv")
    def test_full_search_keeps_protected_provider(self, _):
        pins = {"a": "1", "b": "1", "shared": "1"}
        scan = {"summary": {"baseline": {"issues": 2}}, "checks": self.rows,
                "files": 1, "coverage": {"baseline": {}}}
        for row in self.rows:
            row["baseline"]["status"] = "Signature rejects"

        def trial(attempt, *args):
            self.assertNotIn("shared", attempt["updates"])
            return "static match" if len(attempt["updates"]) == 2 else "static failure"

        with tempfile.TemporaryDirectory() as folder, patch("snippetcompat.discovery.target", return_value="test"), patch.multiple(
            "snippetcompat.discovery", snapshot=lambda _: pins, scan_project=lambda *args: scan,
            python_path=lambda _: "python", pip_check=lambda *args: "passed",
            uv_command=lambda *args: "uv",
            pypi_releases=lambda _: {"2": [{"packagetype": "bdist_wheel"}]}, evaluate=trial
        ):
            path = Path(folder)
            (path / "requirements.txt").write_text("a==1\nb==1\nshared==1")
            args = SimpleNamespace(path=path, venv=None, max_changes=2, keep=["shared"],
                                   sandbox=False,
                                   allow_detected_pin=True, test=None, limit=None, constraints=None)
            result = discover(args, None, lambda f: f.read_text().splitlines())
            self.assertEqual(result["blocked"], {"shared": "Protected by --keep"})
            self.assertEqual(result["attempts"][result["recommendation"]]["updates"], {"a": "2", "b": "2"})
            args.keep.append("a")
            self.assertEqual(discover(args, None, lambda f: f.read_text().splitlines())["exit_code"], 1)

    def test_requires_coverage_and_permission_for_each_failure(self):
        paths = failure_paths(self.rows)
        self.assertEqual(covering_pairs(paths, {"a", "b"}), [("a", "b")])
        self.assertFalse(covering_pairs(paths, {"a"}))
        self.assertFalse(covering_pairs(paths + [{"c"}], {"a", "b", "c"}))
        self.assertFalse(covering_pairs(paths + [set()], {"a", "b", "shared"}))

    def test_partial_repairs_need_a_fresh_passing_pair(self):
        def trial(attempt):
            changes = attempt["updates"]
            if len(changes) == 2:
                return "test failure" if changes["b"] == "3" else "conflict"
            attempt["checks"] = [dict(row, change="cleared") for row in self.rows
                                 if changes.get(row["symbol"]) == {"a": "2", "b": "3"}[row["symbol"]]]
            return "test failure"

        search_plans(self.report, self.versions, [("a", "b")], trial)
        pairs = [a for a in self.report["attempts"] if len(a["updates"]) == 2]
        self.assertEqual(pairs[0]["updates"], {"a": "2", "b": "3"})
        self.assertEqual(pairs[0]["status"], "test failure")
        self.assertFalse(any(a["status"] == "tests passed" for a in self.report["attempts"]))

    def test_shared_single_package_wins_before_pairs(self):
        self.versions["shared"] = [(1, True, "0"), (1, False, "2")]
        search_plans(self.report, self.versions, [("a", "b")], lambda _: "tests passed")
        only, = self.report["attempts"]
        self.assertEqual(only["updates"], {"shared": "2"})

    def test_budget_bounds_both_stages(self):
        for limit in range(1, 6):
            self.report.update(limit=limit, attempts=[])
            search_plans(self.report, self.versions, [("a", "b")], lambda _: "conflict")
            self.assertLessEqual(len(self.report["attempts"]), limit)
            self.assertTrue(any(len(a["updates"]) == 2 for a in self.report["attempts"]))

    @patch("snippetcompat.discovery.python_path", return_value="python")
    def test_extra_transitive_change_blocks_pair(self, _):
        def resolve(*args, **kwargs):
            self.assertEqual(kwargs["constraints"], ["c==1"])
            return {"dependency": {}, "diff": [], "candidate": {"a": "2", "b": "2", "c": "2"}}
        report = {"baseline": {"a": "1", "b": "1", "c": "1"}, "constraints": ["c==1"]}
        status = evaluate({"updates": {"a": "2", "b": "2"}}, report, None,
                          None, Path("."), "uv", resolve, [])
        self.assertEqual(status, "requires other changes")

    def test_sandbox_required_falls_back_and_enforces_container_limits(self):
        from snippetcompat.trial import Incomplete, run_suite
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "test_ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_x(self): pass\n")
            with patch("snippetcompat.trial.sandbox_available", return_value=False):
                with self.assertRaises(Incomplete) as ctx:
                    run_suite(proj, Path("python"), root, sandbox=True)
                self.assertIn("static analysis only", str(ctx.exception))
            captured = []
            def fake_run(cmd, **kwargs):
                captured.append((cmd, kwargs))
                out_dir = Path([m.split(":")[0] for m in cmd if ":rw" in m or ":/out:rw" in m][0].rsplit(":", 1)[0])
                # Find the /out mount path (Windows drive letter has ':')
                for i, tok in enumerate(cmd):
                    if tok == "-v" and cmd[i + 1].endswith(":/out:rw"):
                        out_host = Path(cmd[i + 1][:-len(":/out:rw")])
                        (out_host / "results.json").write_text(
                            '{"status": "passed", "tests": ["test_ok.T.test_x"], "skipped": 0, "failures": []}',
                            encoding="utf-8",
                        )
                return type("Proc", (), {"returncode": 0})()
            with (patch("snippetcompat.trial.sandbox_available", return_value=True),
                  patch("snippetcompat.trial.shutil.which", return_value="docker"),
                  patch("snippetcompat.trial.subprocess.run", side_effect=fake_run)):
                res = run_suite(proj, Path("python"), root, sandbox=True)
                self.assertEqual(res["status"], "passed")
                cmd, kw = captured[0]
                self.assertIn("/venv/bin/python", cmd)
                self.assertTrue(any(x.endswith(":/venv:ro") for x in cmd))
                self.assertIn("--network=none", cmd)
                self.assertIn("--memory=1g", cmd)
                self.assertIn("--cpus=1", cmd)
                self.assertIn("--cap-drop=ALL", cmd)
                self.assertIn("--security-opt=no-new-privileges", cmd)
                self.assertEqual(kw["timeout"], 120)

    def test_time_limit_stops_search_cleanly(self):
        self.report["time_limit"] = 0.0
        search_plans(self.report, self.versions, [("a", "b")], lambda _: "conflict")
        self.assertTrue(self.report["time_limit_reached"])
        self.assertEqual(self.report["attempts"], [])


if __name__ == "__main__":
    unittest.main()
