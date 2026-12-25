"""Run only via the opt-in test subprocess in a trusted checkout copy."""
import json
import sys
import unittest
from pathlib import Path


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.names = []

    def startTest(self, test):
        self.names.append(test.id())
        super().startTest(test)


def _install_tracer(project_root):
    root = project_root.resolve()
    stdlib_dir = Path(sys.executable).resolve().parent
    records = {}

    def in_project(filename):
        if not filename or filename.startswith("<"):
            return None
        try:
            p = Path(filename).resolve()
            if p.is_relative_to(root):
                return p.relative_to(root).as_posix()
        except OSError:
            return None
        return None

    def is_external(frame):
        filename = frame.f_code.co_filename
        if not filename or filename.startswith("<"):
            return False
        mod = frame.f_globals.get("__name__", "")
        top = mod.partition(".")[0]
        if not top or top in sys.stdlib_module_names or top == "unittest":
            return False
        return in_project(filename) is None

    active = {}

    def tracer(frame, event, arg):
        if event == "call":
            caller = frame.f_back
            if caller is not None:
                rel = in_project(caller.f_code.co_filename)
                if rel and is_external(frame):
                    key = (rel, caller.f_lineno, frame.f_globals.get("__name__", ""),
                           getattr(frame.f_code, "co_qualname", frame.f_code.co_name))
                    active[id(frame)] = key
                    records.setdefault(key, {"outcome": "returned", "exception": None})
            return tracer
        if event == "exception":
            key = active.get(id(frame))
            if key and isinstance(arg, tuple) and arg[0] is not None:
                exc_name = arg[0].__name__
                if exc_name in {"TypeError", "AttributeError", "ImportError", "ModuleNotFoundError"}:
                    records[key] = {"outcome": "exception", "exception": exc_name}
        elif event == "return":
            active.pop(id(frame), None)
        return tracer

    return tracer, records


if __name__ == "__main__":
    output = Path(sys.argv[1])
    trace_enabled = "--trace" in sys.argv[2:]
    sys.argv = sys.argv[:1]
    loader = unittest.TestLoader()
    suite = loader.discover(".")
    if loader.errors:
        sys.exit(2)
    result = Results()
    tracer = records = None
    if trace_enabled:
        tracer, records = _install_tracer(Path.cwd())
        sys.settrace(tracer)
    try:
        suite.run(result)
    finally:
        if trace_enabled:
            sys.settrace(None)
    # Keep tracebacks, captured output and argument values out of the report.
    data = {"status": "passed" if result.wasSuccessful() else "failed",
            "tests": sorted(result.names), "skipped": len(result.skipped) + len(result.expectedFailures),
            "failures": [t.id() for t, _ in result.failures + result.errors]}
    if trace_enabled and records is not None:
        data["traced_calls"] = [
            {"file": k[0], "line": k[1], "module": k[2], "symbol": k[3],
             "outcome": v["outcome"], "exception": v["exception"]}
            for k, v in sorted(records.items())
        ]
    output.write_text(json.dumps(data), encoding="utf-8")
