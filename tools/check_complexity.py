"""Offline unit tests for the static Python complexity analyzer."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.complexity import analyze_project


class ComplexityTests(unittest.TestCase):
    def test_totals_functions_and_hotspots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                '"""App module."""\n'
                "# comment\n"
                "import os\n"
                "import httpx\n"
                "from helper import run\n\n"
                "class Service:\n"
                "    def handle(self, items, flag=False):\n"
                "        total = 0\n"
                "        for item in items:\n"
                "            if item > 0 and flag:\n"
                "                total += item\n"
                "            elif item < 0:\n"
                "                total -= item\n"
                "        return run(total)\n",
                encoding="utf-8",
            )
            (root / "helper.py").write_text(
                "def run(x):\n    return x * 2\n",
                encoding="utf-8",
            )
            report = analyze_project(root, top=5)
            t = report["totals"]
            self.assertEqual(t["files_analyzed"], 2)
            self.assertEqual(t["unparsed_files"], 0)
            self.assertEqual(t["classes"], 1)
            self.assertEqual(t["functions_total"], 2)
            self.assertEqual(t["methods"], 1)
            self.assertEqual(t["functions"], 1)
            self.assertEqual(t["imports"]["unique_external"], 1)
            self.assertEqual(t["imports"]["unique_stdlib"], 1)
            self.assertEqual(report["hotspots"][0]["name"], "Service.handle")
            self.assertGreaterEqual(report["hotspots"][0]["cyclomatic"], 4)
            self.assertGreater(report["hotspots"][0]["cognitive"], 0)
            self.assertEqual(report["dependencies"]["external_packages"][0]["name"], "httpx")
            self.assertEqual(report["dependencies"]["circular_imports"], [])

    def test_circular_imports_and_unparsed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("import b\ndef fa(): return 1\n", encoding="utf-8")
            (root / "b.py").write_text("import a\ndef fb(): return 2\n", encoding="utf-8")
            (root / "bad.py").write_text("def broken(:\n", encoding="utf-8")
            report = analyze_project(root)
            self.assertEqual(report["totals"]["files_analyzed"], 2)
            self.assertEqual(report["totals"]["unparsed_files"], 1)
            self.assertEqual(len(report["dependencies"]["circular_imports"]), 1)
            self.assertEqual(report["dependencies"]["circular_imports"][0], ["a", "b", "a"])

    def test_no_python_files_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                analyze_project(tmp)


if __name__ == "__main__":
    unittest.main()
