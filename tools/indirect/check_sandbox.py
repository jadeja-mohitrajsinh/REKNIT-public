"""Test sandbox plumbing using a benign wheel. Do not patch the application."""
import json
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import snippetcompat.trial as trial

began = time.perf_counter()
row = {"available": trial.sandbox_available()}
with TemporaryDirectory(prefix="reknit-plumbing-", ignore_cleanup_errors=True) as td:
    work = Path(td)
    try:
        python = trial.materialize("uv", work, work / "venv", Path(sys.executable),
                                   {"packaging": "26.0"}, sandbox=True, install_timeout=420)
        row["materialized"] = True
        for name, path in (("mounted_env", "/venv/bin/python"), ("base", "python")):
            result = trial.run_in_container("python:3.12-slim", [path, "-I", "-c",
                "import importlib.util as u;print('missing' if not u.find_spec('packaging') else __import__('packaging').__version__)"],
                work, mounts=[(work / "venv", "/venv", "ro")])
            row[name] = {"code":result.returncode, "value":result.stdout.strip(), "error":result.stderr[:200]}
        row["pip_check"] = trial.pip_check("uv", work, python, sandbox=True)
        project = work / "project"
        project.mkdir()
        (project / "test_wheel.py").write_text(
            "import unittest\nclass Wheel(unittest.TestCase):\n"
            "    def test_installed(self):\n        import packaging\n"
            "        self.assertEqual(packaging.__version__, '26.0')\n")
        row["suite"] = trial.run_suite(project, python, work, sandbox=True)
    except Exception as error:
        row["error"] = str(error)[:500]
row["seconds"] = round(time.perf_counter() - began, 3)
print(json.dumps(row, indent=2))
