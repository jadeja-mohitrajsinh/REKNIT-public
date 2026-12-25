"""Offline regression tests for the dependency PR review."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.pr import changes, locate, outcome, remove_keyword, summary
from snippetcompat.pr_env import runtime_candidate, validate, project_python, test_flags


class ReviewTest(unittest.TestCase):
    def test_restored_dependency_preserves_manifest(self):
        from snippetcompat.pr import declare_dependency, toml
        path = self.root / "pyproject.toml"
        path.write_text('[project]\ndependencies = ["sdk>=2"]\n[tool.example]\nvalue=1')
        declare_dependency(self.root, {"name":"client","before":"1.5"})
        self.assertEqual(toml(path), {"project":{"dependencies":["client==1.5","sdk>=2"]},
                                      "tool":{"example":{"value":1}}})

    def test_untrusted_archive_rejected(self):
        from snippetcompat.pr_env import offline_wheels
        (self.root/"uv.lock").write_text('[[package]]\nname="mysqlclient"\nversion="2.2.7"\n'
            'sdist={url="https://files.pythonhosted.org/packages/aa/pkg.tar.gz",hash="sha256:bad"}')
        with self.assertRaisesRegex(ValueError,"approved hash"):
            offline_wheels(self.root,"base")

    def test_protected_removed_package(self):
        from snippetcompat.pr import search
        base={"pins":{"client":"1"},"direct":set()}
        head={"pins":{},"direct":set()}
        report={"trials":[],"protected":["client"],
                "location":{"detail":"ModuleNotFoundError: No module named 'client'"}}
        search(report,None,self.root,base,head,self.root,[],1,1)
        self.assertEqual(report["trials"],[])
        self.assertEqual(report["location"]["chain"],["client"])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "caller.py"

    def test_project_version(self):
        (self.root / "pyproject.toml").write_text('[project]\nrequires-python=">=3.13,<3.14"')
        self.assertEqual(project_python(self.root),"3.13")
        pin=self.root / ".python-version"
        pin.write_text("3.13.1")
        self.assertEqual(project_python(self.root),"3.13.1")
        pin.write_text("latest")
        with self.assertRaises(ValueError):
            project_python(self.root)

    def test_optional_pytest(self):
        path=self.root / "pyproject.toml"
        path.write_text('[project.optional-dependencies]\ndev=["pytest>=8"]')
        self.assertEqual(test_flags(self.root),"--extra dev")
        path.write_text('[dependency-groups]\ntest=["pytest"]')
        self.assertEqual(test_flags(self.root),"--group test")

    def test_transitive(self):
        old = {"pins": {"sdk": "1", "client": "2", "gone": "1"}, "direct": {"sdk"}}
        new = {"pins": {"sdk": "2", "client": "3", "added": "1"}, "direct": {"sdk"}}
        self.assertEqual(
            [(d["name"], d["kind"]) for d in changes(old, new)],
            [
                ("added", "transitive"),
                ("client", "transitive"),
                ("gone", "transitive"),
                ("sdk", "direct"),
            ],
        )

    def test_traceback(self):
        self.file.write_text("f(\n    arg=1,\n    bad=True,\n)\n")
        log = "  File \"caller.py\", line 1, in main\nTypeError: f() got an unexpected keyword argument 'bad'"
        with patch("snippetcompat.pr.scan_project", return_value={"checks": []}):
            site = locate(self.root, {"env": None}, log, [])
        self.assertEqual(site["line"], 3)
        self.assertTrue(remove_keyword(self.root, site))
        self.assertEqual(self.file.read_text(), "f(\n    arg=1,\n)\n")

    def test_indirect_rich_trace(self):
        self.file.write_text("api.run()\n")
        log = (
            "│ caller.py:1 in main\n│ /env/lib/site-packages/sdk/run.py:19 in run\n"
            "│ /env/lib/site-packages/client/api.py:84 in render\n"
            "TypeError: render() missing 1 required positional argument: \n'context'"
        )
        with patch("snippetcompat.pr.scan_project", return_value={"checks": []}):
            site = locate(self.root, {"env": None}, log, [{"name": "client"}])
        self.assertEqual(site["chain"], ["sdk", "client"])
        self.assertEqual(site["changed"], ["client"])
        self.assertEqual(site["dependency_frame"], "client/api.py:84")
        self.assertTrue(site["detail"].endswith("'context'"))

    def test_runtime_lock_edit(self):
        manifest = self.root / "pyproject.toml"
        manifest.write_text(
            '[project]\nname="app"\ndependencies=["sdk"]\n[dependency-groups]\ndev=["test"]\n'
        )
        original = manifest.read_bytes()
        lock = self.root / "uv.lock"
        entry = '[[package]]\nname = "{}"\nversion = "1"\nsource = {{registry="https://pypi.org/simple"}}\n'
        lock.write_text(entry.format("sdk") + entry.format("test"))

        def resolve(_):
            self.assertNotIn("dependency-groups", manifest.read_text())
            lock.write_text(entry.format("sdk").replace('"1"', '"2"'))

        with patch("snippetcompat.pr_env.run", side_effect=resolve):
            runtime_candidate("image", self.root, "sdk==2")
        self.assertEqual(manifest.read_bytes(), original)
        self.assertEqual(
            lock.read_text(),
            entry.format("sdk").replace('"1"', '"2"') + entry.format("test"),
        )

    def test_import(self):
        self.file.write_text("from sdk import removed\n")
        row = {
            "file": "caller.py",
            "line": 1,
            "symbol": "sdk.removed",
            "baseline": {
                "status": "Import missing",
                "detail": "removed",
                "evidence": [{"package": "sdk"}],
            },
        }
        with patch("snippetcompat.pr.scan_project", return_value={"checks": [row]}):
            site = locate(
                self.root,
                {"env": None},
                "caller.py:1: in <module>\nE   ImportError: cannot import name 'removed'",
                [{"name": "sdk"}],
            )
        self.assertEqual((site["line"], site["changed"]), (1, ["sdk"]))

    def test_unsafe_edits(self):
        for name, code in [
            ("test_a.py", "f(bad=True)"),
            ("caller.py", "f(bad=change())"),
        ]:
            (self.root / name).write_text(code)
            self.assertFalse(
                remove_keyword(
                    self.root,
                    {"file": name, "line": 1, "call_line": 1, "keyword": "bad"},
                )
            )
            self.assertEqual((self.root / name).read_text(), code)

    def test_unsupported_sources(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname="demo"\ndependencies=["sdk @ file:///path"]'
        )
        with self.assertRaises(ValueError):
            validate(self.root)

    def test_scope(self):
        self.assertEqual(outcome({"log": "2 passed in 1s", "exit": 0})["passed"], 2)
        self.assertIn(
            "Inconclusive", summary({"verdict": "Inconclusive", "reason": "No wheel"})
        )

    def test_api_review_pins_poetry_and_configs(self):
        from snippetcompat.api_review import pins
        (self.root / "poetry.lock").write_text(
            '[[package]]\nname = "Pillow"\nversion = "9.4.0"\n'
            '[[package]]\nname = "pytest"\nversion = "8.3.2"\n'
            '[[package]]\nname = "private"\nversion = "1.0.0"\n'
            'source = {type = "git", url = "https://example.com/p.git"}\n',
            encoding="utf8",
        )
        self.assertEqual(pins(self.root), {"pillow": "9.4.0", "pytest": "8.3.2"})
        (self.root / "poetry.lock").unlink()
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "demo"\ndependencies = ["Pillow==9.5.0"]\n'
            '[project.optional-dependencies]\ndev = ["pytest-asyncio==0.26.0"]\n'
            '[dependency-groups]\ntest = ["pytest==8.4.0"]\n',
            encoding="utf8",
        )
        (self.root / "setup.cfg").write_text(
            "[options]\ninstall_requires =\n    httpx==0.27.2\n"
            "[options.extras_require]\ndocs =\n    sphinx==7.2.6\n",
            encoding="utf8",
        )
        (self.root / "requirements").mkdir()
        (self.root / "requirements" / "dev.txt").write_text("click==8.1.8\n", encoding="utf8")
        self.assertEqual(
            pins(self.root),
            {
                "pillow": "9.5.0",
                "pytest-asyncio": "0.26.0",
                "pytest": "8.4.0",
                "httpx": "0.27.2",
                "sphinx": "7.2.6",
                "click": "8.1.8",
            },
        )


    def test_api_review_pins_pipfile_and_multi_fixture(self):
        from snippetcompat.api_review import edit, fixture_probe, pins, scan
        (self.root / "Pipfile").write_text(
            '[packages]\npillow = "==9.5.0"\n'
            '[dev-packages]\npytest-asyncio = "==0.26.0"\n',
            encoding="utf8",
        )
        self.assertEqual(pins(self.root), {"pillow": "9.5.0", "pytest-asyncio": "0.26.0"})
        (self.root / "Pipfile.lock").write_text(
            '{"default": {"pillow": {"version": "==10.0.0"}, '
            '"local": {"path": ".", "version": "==1.0.0"}}, '
            '"develop": {"pytest-asyncio": {"version": "==1.5.0"}}}',
            encoding="utf8",
        )
        self.assertEqual(pins(self.root), {"pillow": "10.0.0", "pytest-asyncio": "1.5.0"})
        # Multi-file and overlapping same-line unused fixture removals
        (self.root / "a").mkdir()
        (self.root / "b").mkdir()
        (self.root / "a" / "conftest.py").write_text(
            "import pytest\n@pytest.fixture\ndef fix_a(old_one, old_two):\n    return 1\n",
            encoding="utf8",
        )
        (self.root / "b" / "conftest.py").write_text(
            "import pytest\n@pytest.fixture\ndef fix_b(old_one):\n    return 2\n",
            encoding="utf8",
        )
        refs = scan(self.root, set(), {"old_one", "old_two"})
        self.assertEqual(len(refs), 3)
        probe = self.root / "probe"
        probe.mkdir()
        count = fixture_probe(self.root, refs, probe)
        self.assertEqual(count, 2)
        self.assertTrue((probe / "case_0" / "conftest.py").is_file())
        self.assertTrue((probe / "case_1" / "conftest.py").is_file())
        edit(self.root, refs)
        self.assertIn("def fix_a():", (self.root / "a" / "conftest.py").read_text("utf8"))
        self.assertIn("def fix_b():", (self.root / "b" / "conftest.py").read_text("utf8"))


if __name__ == "__main__":
    unittest.main()
