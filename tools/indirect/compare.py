"""Execute one benchmark stage in Docker. No code from a GitHub checkout runs."""
import ast
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

OUT = Path("/out")
CASES = json.loads(Path("/lock.json").read_text())["cases"]
stage = sys.argv[1]
if stage == "static":
    sys.path.insert(0, "/frozen")
    from snippetcompat.scan import scan_project


def command(argv, wd, timeout=150):
    started = time.perf_counter()
    try:
        p = subprocess.run(argv, cwd=wd, capture_output=True, text=True,
                           errors="replace", timeout=timeout)
        result = {"exit":p.returncode, "stdout":p.stdout, "stderr":p.stderr}
    except (OSError, subprocess.TimeoutExpired) as exc:
        result = {"exit":-1, "error":str(exc)}
    return {**result, "seconds":round(time.perf_counter()-started, 3)}


def probe(case, path, py, imports_only):
    if imports_only:
        assert all(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.parse(case["imports"]).body)
        return command([py, "-I", "-B", "-c", case["imports"]], path)
    if case["mode"] == "pytest":
        return command([py, "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "app.py"], path)
    return command([py, "-I", "-B", "app.py"], path)


def verify(case, path, executables):
    runs = [probe(case, path, py, False) for py in executables]
    if runs[0]["exit"] != 0 or runs[1]["exit"] < 0:
        state = "setup_failed"
    elif runs[1]["exit"] == 0:
        state = "safe"
    elif re.search(case["error"], runs[1]["stdout"] + runs[1]["stderr"], re.I):
        state = "break"
    else:
        state = "wrong_failure"
    return {"observed":state, "verified":case["expect"] == state, "runs":runs}


def static(case, project, py):
    runs = [probe(case, project, p, True) for p in py]
    result = {"import":{"runs":runs, "seconds":sum(r["seconds"] for r in runs)}}
    start = time.perf_counter()
    try:
        report = scan_project(project, *(Path(p).parent.parent for p in py))
        result["reknit"] = {k:report[k] for k in ("coverage", "summary", "changes", "checks")}
    except Exception as exc:
        result["reknit"] = {"error": repr(exc)}
    result["reknit"]["seconds"] = round(time.perf_counter()-start, 3)
    runs = [command(["mypy", "--no-error-summary", "--no-pretty", "--show-error-codes",
                     "--no-incremental", "--cache-dir=/dev/null", "--check-untyped-defs",
                     "--python-executable", p, "app.py"], project) for p in py]
    result["mypy"] = {"runs":runs, "seconds":sum(r["seconds"] for r in runs)}
    return result


def baseline(case, project):
    if stage == "deptime":
        args = ["deptime", "check-upgrade", str(project), "--package", case["dep"], "--from",
                case["old"], "--to", case["next"], "--format", "json"]
    else:
        args = ["pyupcheck", "check", case["dep"], case["next"], "-d", str(project), "--deep", "-f", "json"]
    row = command(args, project, timeout=240)
    buf = row.get("stdout", "")
    for match in re.finditer(r"(?m)^\s*\{", buf):
        try:
            row["parsed"] = json.JSONDecoder().raw_decode(buf[match.start():].lstrip())[0]
            del row["stdout"]
            break
        except json.JSONDecodeError:
            continue
    return row


def one(c):
    name = c["id"].split("_")[0]
    metadata = OUT / f"env-{name}.json"
    inputs = json.loads(metadata.read_text()) if metadata.exists() else {}
    versions = [c["old"], c["next"]]
    if not all("pins" in inputs.get(v,{}) for v in versions):
        return {"error":"Missing validated environment"}
    if inputs[versions[1]]["pins"] != {**inputs[versions[0]]["pins"], c["dep"]:versions[1]}:
        return {"error":"A second package changed"}
    py = [f"/data/{name}/{v}/bin/python" for v in versions]
    with TemporaryDirectory(prefix=c["id"] + "-") as td:
        project = Path(td)
        (project / "app.py").write_text(c["imports"] + "\n" + c["operation"] + "\n")
        (project / "requirements.txt").write_text("\n".join([c["dep"]+"=="+c["old"], c["caller"], *c["extra"]]) + "\n")
        if stage == "verify":
            return verify(c, project, py)
        if stage == "static":
            return static(c, project, py)
        return baseline(c, project)


for case in CASES:
    cid = case["id"]
    if len(sys.argv) > 2 and cid not in sys.argv[2:]:
        continue
    started = time.perf_counter()
    try:
        row = one(case)
    except Exception as exc:
        row = {"error":repr(exc)}
    row["elapsed"] = round(time.perf_counter()-started, 3)
    (OUT / f"{stage}-{cid}.json").write_text(json.dumps(row, indent=2))
    print(stage, cid, row.get("error", row.get("observed", row.get("exit", "complete"))), row["elapsed"], flush=True)
