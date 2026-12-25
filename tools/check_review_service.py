"""Offline checks for the local GitHub review boundary and evidence."""
import io
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_reviews import LocalReviews, ReviewError, source_lines, unpack
from snippetcompat.manifest import discover_repository, runtime_manifest
from snippetcompat.cli import explicit_requirements

SHA = "d" * 40


def archive(name, mode=stat.S_IFREG, *, suffix=SHA, comment=b""):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        out.comment = comment
        info = zipfile.ZipInfo(f"fixture-{suffix}/{name}")
        info.external_attr = mode << 16
        out.writestr(info, b"import demo\nclient = demo.Client(removed=True)\n")
    return data.getvalue()


class ReviewBoundary(unittest.TestCase):
    def test_static_project_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "pyproject.toml"
            path.write_text('[project]\nrequires-python=">=3.11"\ndynamic=["version"]\n'
                            'dependencies=["Example[foo]==1", "b; python_version < \'3.14\'"]\n'
                            '[project.optional-dependencies]\ntest=["extra"]\n')
            name, roots = runtime_manifest(root, explicit_requirements, "3.12.1")
            self.assertEqual(name, "pyproject.toml")
            self.assertEqual(roots, ["Example[foo]==1", 'b; python_version < "3.14"'])
            with self.assertRaises(ValueError):
                runtime_manifest(root, explicit_requirements, "3.10")
            for spec in ['dynamic=["dependencies"]', 'dependencies=["a @ https://example.org/a"]',
                         'dependencies=["a\\nb"]', 'dependencies=[]', 'dependencies=1']:
                path.write_text("[project]\n" + spec)
                with self.assertRaises(ValueError):
                    runtime_manifest(root, explicit_requirements)
            (root / "requirements.txt").write_text("preferred==1")
            self.assertEqual(runtime_manifest(root, explicit_requirements), ("requirements.txt", ["preferred==1"]))

    def test_short_github_root_needs_exact_archive_comment(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for suffix, comment in [(SHA[:7], b""), (SHA[:7], (SHA[:7]+"a"*33).encode()),
                                    ("a"*7, SHA.encode()), (SHA, b"x"*40)]:
                with self.subTest(suffix=suffix, comment=comment), self.assertRaises(ReviewError):
                    unpack(archive("app.py", suffix=suffix, comment=comment), SHA, path)
            unpack(archive("app.py", suffix=SHA[:7], comment=SHA.encode()), SHA, path)
            self.assertTrue((path / "app.py").is_file())

    def test_reject_wrong_revision_and_nonregular_paths(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for name in ("../escape.py", "C:/escape.py", "..\\escape.py", "x:alternate", "dir/../../x"):
                with self.subTest(name=name), self.assertRaises(ReviewError):
                    unpack(archive(name), SHA, path)
            with self.assertRaises(ReviewError):
                unpack(archive("app.py", stat.S_IFLNK), SHA, path)
            # Safe intra-repo symlink is accepted (skipped without writing outside); escaping symlink is rejected.
            with tempfile.TemporaryDirectory() as safe_root:
                safe_path = Path(safe_root)
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as out:
                    info_ok = zipfile.ZipInfo(f"fixture-{SHA}/docs/link.md")
                    info_ok.external_attr = stat.S_IFLNK << 16
                    out.writestr(info_ok, b"../README.md")
                    info_file = zipfile.ZipInfo(f"fixture-{SHA}/README.md")
                    info_file.external_attr = stat.S_IFREG << 16
                    out.writestr(info_file, b"ok")
                unpack(buf.getvalue(), SHA, safe_path)
                self.assertTrue((safe_path / "README.md").is_file())
            buf_bad = io.BytesIO()
            with zipfile.ZipFile(buf_bad, "w") as out:
                info_bad = zipfile.ZipInfo(f"fixture-{SHA}/docs/evil")
                info_bad.external_attr = stat.S_IFLNK << 16
                out.writestr(info_bad, b"../../outside")
            with self.assertRaises(ReviewError):
                unpack(buf_bad.getvalue(), SHA, path)
            with self.assertRaises(ReviewError):
                unpack(archive("app.py"), "0" * 40, path)
            self.assertEqual(list(path.iterdir()), [])

    def test_source_line_from_pinned_archive(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            unpack(archive("src/app.py"), SHA, path)
            report = {"failures": [{"file": "src/app.py", "line": 2}]}
            source_lines(path, report)
            self.assertEqual(report["failures"][0]["source"], "client = demo.Client(removed=True)")

    def test_no_implicit_execution_or_arbitrary_commit(self):
        service = LocalReviews("gh")
        service.repos = {1: {}}
        service.revisions = {1: {"id": 1, "sha": SHA, "packages": ["demo"]}}
        body = {"id": 1, "sha": SHA, "keep": ""}
        for override in ({}, {"test": "false"}, {"test": True, "sha": "HEAD"},
                         {"test": False, "keep": "different"}, {"test": True, "id": 2}):
            with self.assertRaises(ReviewError):
                service.start(body | override)
        with patch("local_reviews.threading.Thread") as thread:
            service.start(body | {"test": False})
            thread.return_value.start.assert_called_once()
            self.assertFalse(service.job["test"])
            with self.assertRaises(ReviewError):
                service.start(body | {"test": True})

    def test_discover_repository_all_manifests_and_monorepo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".python-version").write_text("3.12\n", encoding="utf-8")
            (root / "src" / "pkg").mkdir(parents=True)
            (root / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests" / "test_pkg.py").write_text("import pytest\n", encoding="utf-8")
            (root / "pyproject.toml").write_text(
                '[project]\nname="my-pkg"\nrequires-python=">=3.11"\n'
                'dependencies=["httpx>=0.27"]\n'
                '[project.optional-dependencies]\nall=["my-pkg[extra]"]\nextra=["rich>=13"]\n'
                '[dependency-groups]\ntest=["pytest>=8"]\n',
                encoding="utf-8",
            )
            (root / "uv.lock").write_text(
                '[[package]]\nname="httpx"\nversion="0.28.0"\n'
                '[[package]]\nname="my-pkg"\nversion="0.1.0"\nsource={editable="."}\n',
                encoding="utf-8",
            )
            sub_a = root / "services" / "api"
            sub_a.mkdir(parents=True)
            (sub_a / "requirements.txt").write_text("-r base.txt\n-e .\n", encoding="utf-8")
            (sub_a / "base.txt").write_text("fastapi>=0.110\n", encoding="utf-8")
            (sub_a / "setup.py").write_text(
                'raise RuntimeError("must never execute")\n'
                'from setuptools import setup\n'
                'DEPS = ["uvicorn>=0.29"]\n'
                'setup(name="api", install_requires=DEPS, python_requires=">=3.10")\n',
                encoding="utf-8",
            )
            sub_b = root / "services" / "worker"
            sub_b.mkdir(parents=True)
            (sub_b / "setup.cfg").write_text(
                "[options]\npython_requires = >=3.11\ninstall_requires =\n    celery>=5.3\n"
                "[options.extras_require]\ndev =\n    pytest>=8\n",
                encoding="utf-8",
            )
            (sub_b / "Pipfile").write_text('[packages]\nredis = "*"\n[dev-packages]\nipdb = "*"\n', encoding="utf-8")
            (sub_b / "pyproject.toml").write_text(
                '[tool.poetry.dependencies]\npython = "^3.11"\nclick = "^8.1.0"\n',
                encoding="utf-8",
            )
            info = discover_repository(root, "3.12.10")
            self.assertTrue(info["monorepo"])
            self.assertEqual(info["python_requires"], "==3.12.*")
            by_path = {s["path"]: s for s in info["subprojects"]}
            self.assertIn(".", by_path)
            self.assertIn("services/api", by_path)
            self.assertIn("services/worker", by_path)
            root_sub = by_path["."]
            self.assertEqual(root_sub["source_dirs"], ["src"])
            self.assertEqual(root_sub["test_dirs"], ["tests"])
            self.assertEqual(root_sub["dependencies"], ["httpx>=0.27"])
            self.assertEqual(root_sub["dev_dependencies"], ["rich>=13", "pytest>=8"])
            self.assertEqual(root_sub["locked"], {"httpx": "0.28.0"})
            self.assertEqual(by_path["services/api"]["dependencies"], ["fastapi>=0.110", "uvicorn>=0.29"])
            self.assertIn("setup.py parsed statically via AST (never executed).", by_path["services/api"]["warnings"])
            self.assertIn("celery>=5.3", by_path["services/worker"]["dependencies"])
            self.assertIn("redis", by_path["services/worker"]["dependencies"])
            self.assertIn("click<9.0.0,>=8.1.0", by_path["services/worker"]["dependencies"])
            self.assertEqual(by_path["services/worker"]["dev_dependencies"], ["ipdb", "pytest>=8"])


if __name__ == "__main__":
    unittest.main()
