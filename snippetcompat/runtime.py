"""Differential execution of a standalone Python operation in isolated environments."""
import ast
from pathlib import Path
import re


def arguments(source):
    tree = ast.parse(source)
    tests = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.name.startswith(("test_", "Test")) for n in tree.body)
    flags = ["-I", "-B"]
    if tests:
        flags += ["-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"]
    return flags + ["app.py"]


def observe(result):
    text = result.stdout + "\n" + result.stderr
    frames = re.findall(r'(?:File "([^"]+)", line (\d+)|^([^\s:]+\.py):(\d+):)', text, re.M)
    stack = [{"file": (a or c).split("site-packages/")[-1], "line": int(b or d)}
             for a, b, c, d in frames]
    errors = re.findall(r"^(?:E\s+)?((?:[\w.]+(?:Error|Exception|Failure)|Exception):[^\n]*)", text, re.M)
    return {"exit": result.returncode, "stack": stack[-30:],
            "collection_error": "ERROR collecting app.py" in text,
            "exception": errors[-1][:600] if errors else None}


def compare(source, run):
    """run(index, argv) must execute in a prepared sandbox. No expected output is supplied."""
    args = arguments(source)
    before, after = [observe(run(index, args)) for index in (0, 1)]
    result = {"before": before, "after": after, "runner": "pytest" if "-m" in args else "python",
              "status": "unknown", "exit_code": 2}
    if before["exit"]:
        result["reason"] = "Baseline failed"
    elif after["exit"] == 0:
        result.update(status="passed", exit_code=0)
    elif (after["exit"] in (1, 2) and after["exception"] and after["stack"]
          and (after["collection_error"] or any(f["file"].split("/")[-1] == "app.py" for f in after["stack"]))):
        result.update(status="regression", exit_code=1)
    else:
        result["reason"] = "Candidate failed without an attributable application exception"
    return result


def local_replay(script, files, version="3.12"):
    import sys
    import tempfile
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from .trial import materialize, pip_check, run_in_container

    def read_pins(path):
        pins = {}
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.partition("#")[0].strip()
            if not line:
                continue
            req = Requirement(line)
            specs = list(req.specifier)
            name = canonicalize_name(req.name)
            if (req.marker or req.extras or req.url or len(specs) != 1 or specs[0].operator != "=="
                    or "*" in specs[0].version or name in pins):
                raise ValueError("Use one exact name==version per distribution, including transitive pins.")
            pins[name] = specs[0].version
        if not pins:
            raise ValueError("Empty environment lock")
        return pins

    source = script.read_text(encoding="utf-8-sig")
    image = f"python:{version}-slim"
    arguments(source)
    pins = list(map(read_pins, files))
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        app = work / "app"
        app.mkdir()
        (app / "app.py").write_text(source, encoding="utf-8")

        def run(index, args):
            env = work / str(index)
            python = materialize("uv", work, env, Path(sys.executable), pins[index],
                                 sandbox=True, install_timeout=420, image=image)
            pip_check("uv", work, python, sandbox=True, image=image)
            return run_in_container(image, ["/venv/bin/python", *args], work,
                                    mounts=[(app, "/work", "ro"), (env, "/venv", "ro")],
                                    network="none", memory="3g", timeout=180)

        result = compare(source, run)
        result["diff"] = {k:[pins[0].get(k), pins[1].get(k)] for k in sorted(set(pins[0]) | set(pins[1]))
                          if pins[0].get(k) != pins[1].get(k)}
        result["file"] = script.name
        result["image"] = image
        return result
