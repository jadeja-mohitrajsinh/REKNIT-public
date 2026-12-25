"""Validate one REKNIT distribution in a clean virtual environment."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def python_in(venv: Path) -> Path:
    candidates = (venv / "Scripts" / "python.exe", venv / "Scripts" / "python", venv / "bin" / "python")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError(f"Cannot find the virtual-environment interpreter under {venv}")


def run(command: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, cwd=str(cwd), env=env, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(command)}\n{result.stdout}\n{result.stderr}")
    return result


def validate(artifact: Path) -> dict[str, object]:
    artifact = artifact.resolve()
    if artifact.suffix not in {".whl", ".gz"}:
        raise ValueError("Artifact must be a wheel or source distribution.")
    with tempfile.TemporaryDirectory(prefix="reknit-release-verify-") as directory:
        root = Path(directory)
        venv = root / "venv"
        outside = root / "outside"
        outside.mkdir()
        (outside / "app.py").write_text("def public_function():\n    return 1\n", encoding="utf-8")
        run(["git", "init", str(outside)], cwd=outside)
        run(["git", "-C", str(outside), "config", "user.email", "release@example.invalid"], cwd=outside)
        run(["git", "-C", str(outside), "config", "user.name", "REKNIT Release Test"], cwd=outside)
        run(["git", "-C", str(outside), "add", "app.py"], cwd=outside)
        run(["git", "-C", str(outside), "commit", "-m", "release fixture"], cwd=outside)
        run([sys.executable, "-m", "venv", str(venv)], cwd=root)
        executable = python_in(venv)
        run([str(executable), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", str(artifact)], cwd=outside)
        probe = run([str(executable), "-c", "import reknit, snippetcompat, sys; print(reknit.__version__); print(reknit.__file__); print(snippetcompat.__file__); print(sys.executable)"], cwd=outside)
        lines = probe.stdout.splitlines()
        if len(lines) < 4 or lines[0] != "1.3.1":
            raise RuntimeError(f"Installed package version/API probe failed:\n{probe.stdout}")
        if str(Path(__file__).resolve().parents[1]) in lines[1]:
            raise RuntimeError("Installed import resolved to the source checkout.")
        console = venv / ("Scripts" if os.name == "nt" else "bin") / ("reknit.exe" if os.name == "nt" else "reknit")
        help_result = run([str(console), "--help"], cwd=outside)
        overview = run([str(executable), "-m", "reknit.cli", "overview", "--root", str(outside), "--format", "json"], cwd=outside)
        indexed = run([str(executable), "-m", "reknit.cli", "index", "--root", str(outside), "--format", "json"], cwd=outside)
        retrieved = run([str(executable), "-m", "reknit.cli", "retrieve", "public_function", "--root", str(outside), "--format", "json"], cwd=outside)
        reviewed = run([str(executable), "-m", "reknit.cli", "review", "--root", str(outside), "--base", "HEAD", "--head", "HEAD", "--format", "json"], cwd=outside)
        workflow = run([str(executable), "-m", "reknit.cli", "review-change", "--root", str(outside), "--base", "HEAD", "--head", "HEAD", "--backend", "docker", "--format", "json"], cwd=outside)
        report = outside / "report.json"
        report.write_text(json.dumps({"schema": "reknit.report.v1", "generated_at": "release-test", "package_version": "1.3.1", "result": json.loads(indexed.stdout)}), encoding="utf-8")
        rendered = run([str(executable), "-m", "reknit.cli", "report", str(report), "--format", "json"], cwd=outside)
        return {
            "artifact": str(artifact),
            "artifact_type": "wheel" if artifact.suffix == ".whl" else "sdist",
            "installed_version": lines[0],
            "installed_reknit": lines[1],
            "installed_snippetcompat": lines[2],
            "help": help_result.returncode == 0,
            "overview": json.loads(overview.stdout)["repository"] == str(outside.resolve()),
            "index": json.loads(indexed.stdout)["files_seen"] >= 1,
            "retrieval": bool(json.loads(retrieved.stdout).get("snippets")),
            "review": json.loads(reviewed.stdout)["base"] == "HEAD",
            "review_change": json.loads(workflow.stdout)["status"] == "STATIC_ONLY",
            "report": json.loads(rendered.stdout)["version"] == 1,
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("artifact", type=Path)
    args = parser.parse_args()
    print(json.dumps(validate(args.artifact), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
