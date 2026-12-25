from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from time import perf_counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .models import RuntimeObservation


_BOOTSTRAP = """
import atexit, builtins, json, os, sys
from pathlib import Path

output = Path(os.environ[\"REKNIT_TRACE_OUTPUT\"])
root = Path(os.environ[\"REKNIT_TRACE_ROOT\"]).resolve()
level = os.environ.get(\"REKNIT_TRACE_LEVEL\", \"imports\")
data = {\"imported_modules\": [], \"executed_files\": [], \"function_entries\": [], \"exceptions\": []}

def add(key, value, limit=2000):
    if value and value not in data[key] and len(data[key]) < limit:
        data[key].append(value)

original_import = builtins.__import__
def tracked_import(name, globals=None, locals=None, fromlist=(), level=0):
    add(\"imported_modules\", str(name))
    try:
        return original_import(name, globals, locals, fromlist, level)
    except BaseException as exc:
        data[\"exceptions\"].append({\"type\": type(exc).__name__, \"message\": str(exc)[:500]})
        raise
builtins.__import__ = tracked_import

def trace(frame, event, arg):
    if event == \"call\":
        filename = str(Path(frame.f_code.co_filename).resolve())
        if str(root) in filename:
            add(\"executed_files\", filename)
            add(\"function_entries\", f\"{filename}:{frame.f_lineno}:{frame.f_code.co_name}\")
    elif event == \"exception\" and arg:
        exc_type, exc_value, _ = arg
        data[\"exceptions\"].append({\"type\": getattr(exc_type, \"__name__\", str(exc_type)), \"message\": str(exc_value)[:500]})
    return trace

if level == \"functions\":
    sys.settrace(trace)

@atexit.register
def save():
    output.write_text(json.dumps(data, sort_keys=True), encoding=\"utf-8\")
"""


@dataclass(frozen=True)
class TracedExecution:
    observation: RuntimeObservation
    duration_seconds: float
    backend: str
    isolation: str

    def to_dict(self) -> dict[str, object]:
        return {"observation": self.observation.to_dict(), "duration_seconds": self.duration_seconds, "backend": self.backend, "isolation": self.isolation}


def _redact(value: str) -> str:
    lines = []
    for line in value.splitlines():
        lower = line.lower()
        lines.append("[REDACTED SENSITIVE OUTPUT]" if any(marker in lower for marker in ("password=", "token=", "secret=", "api_key=", "authorization:")) else line)
    return "\n".join(lines)[:20_000]


def _trace_observation(probe_id: str, returncode: int | None, stdout: str, stderr: str, trace: dict[str, object], warning: str | None) -> RuntimeObservation:
    exceptions = trace.get("exceptions") if isinstance(trace.get("exceptions"), list) else []
    first = exceptions[-1] if exceptions else {}
    exception_type = first.get("type") if isinstance(first, dict) else None
    traceback_file = None
    traceback_line = None
    for line in stderr.splitlines():
        if line.strip().startswith("File ") and ", line " in line:
            try:
                traceback_file = line.split('"', 2)[1]
                traceback_line = int(line.rsplit(", line ", 1)[1].split(",", 1)[0])
            except (IndexError, ValueError):
                pass
    status = "passed" if returncode == 0 else ("timeout" if returncode is None else "failed")
    return RuntimeObservation(
        probe_id=probe_id, status=status, returncode=returncode,
        imported_modules=tuple(str(item) for item in trace.get("imported_modules", []) if isinstance(item, str)),
        executed_files=tuple(str(item) for item in trace.get("executed_files", []) if isinstance(item, str)),
        function_entries=tuple(str(item) for item in trace.get("function_entries", []) if isinstance(item, str)),
        exception_type=str(exception_type) if exception_type else None, traceback_file=traceback_file,
        traceback_line=traceback_line, stderr=_redact(stderr), stdout=_redact(stdout), warning=warning,
    )


def run_traced_command(
    command: Iterable[str], *, cwd: str | Path, probe_id: str, timeout: int = 60,
    level: str = "imports", python_executable: str | Path | None = None,
    environment: dict[str, str] | None = None,
) -> TracedExecution:
    """Run one explicit argument-array operation with lightweight tracing.

    The caller owns isolation. The result says ``caller-managed`` so a virtual
    environment is never misrepresented as a security sandbox.
    """

    if level not in {"imports", "functions"}:
        raise ValueError("Tracing level must be 'imports' or 'functions'.")
    args = [str(item) for item in command]
    if not args:
        raise ValueError("A runtime probe command is required.")
    if args[0].lower() in {"python", "python3", "python.exe", "python3.exe"}:
        args[0] = str(python_executable or sys.executable)
    started = perf_counter()
    with tempfile.TemporaryDirectory(prefix="reknit-trace-") as folder:
        trace_dir = Path(folder)
        (trace_dir / "sitecustomize.py").write_text(_BOOTSTRAP, encoding="utf-8")
        trace_output = trace_dir / "trace.json"
        env = dict(os.environ)
        if environment:
            env.update(environment)
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(trace_dir) + (os.pathsep + existing if existing else "")
        env["REKNIT_TRACE_OUTPUT"] = str(trace_output)
        env["REKNIT_TRACE_ROOT"] = str(Path(cwd).resolve())
        env["REKNIT_TRACE_LEVEL"] = level
        try:
            completed = subprocess.run(args, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout, shell=False, check=False)
            returncode: int | None = completed.returncode
            stdout, stderr = completed.stdout, completed.stderr
            warning = None
        except subprocess.TimeoutExpired as exc:
            returncode = None
            stdout, stderr = exc.stdout or "", exc.stderr or ""
            warning = f"TIMEOUT after {timeout}s"
        except OSError as exc:
            returncode = None
            stdout, stderr = "", str(exc)
            warning = f"EXECUTION_ERROR: {type(exc).__name__}"
        try:
            trace = json.loads(trace_output.read_text(encoding="utf-8")) if trace_output.is_file() else {}
        except (OSError, UnicodeError, json.JSONDecodeError):
            trace = {}
            warning = warning or "TRACE_OUTPUT_UNAVAILABLE"
        observation = _trace_observation(probe_id, returncode, stdout, stderr, trace, warning)
        return TracedExecution(observation, round(perf_counter() - started, 6), "local-subprocess", "caller-managed")
