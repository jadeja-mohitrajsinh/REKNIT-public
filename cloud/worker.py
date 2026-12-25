"""Trusted CodeBuild supervisor. Only the network-disabled test container runs checkout code."""
import json
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import boto3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from snippetcompat.cli import explicit_requirements, resolve
from snippetcompat.discovery import discover
from snippetcompat.manifest import runtime_manifest
from snippetcompat.trial import Incomplete, NoTests, materialize
from tools.local_reviews import unpack, source_lines, ReviewError


class Sandbox:
    major_boundary_search = True
    resolver = Path(sys.executable)
    target = "CPython 3.12 · Linux x86_64"

    def __init__(self, probe=False):
        self.probe = probe
        self.imports = set()

    def suite(self, project, python, work, *, sandbox):
        if self.probe:
            if not self.imports or len(self.imports)>32:
                raise NoTests("No bounded import probe available. Use trusted repository tests for call failures.")
            project = work/"import-probes"
            project.mkdir(exist_ok=True)
            lines = ["import unittest", "class Dependencies(unittest.TestCase):"]
            for symbol,expected in sorted(self.imports):
                module,_,name = symbol.rpartition(".")
                if not all(x.isidentifier() for x in symbol.split(".")) or not module:
                    raise NoTests("Cannot probe this import.")
                lines += [f"    def test_{len(lines)}_{symbol.replace('.', '_')}(self):",
                          "        try:", f"            from {module} import {name}",
                          "        except ImportError as error:",
                          f"            if {expected!r} not in str(error): self.skipTest('different import error')",
                          "            raise",
                          "        except Exception: self.skipTest('unrelated exception')"]
            (project/"test_deps.py").write_text("\n".join(lines))

        if not sandbox:
            raise Incomplete("Hosted tests require isolation.")
        # The host reads a bounded JSON stream. No writable host mounts.
        command = ["docker","run","--rm","--network=none","--read-only","--init",
                   "--cap-drop=ALL","--security-opt=no-new-privileges","--user=65534:65534",
                   "--pids-limit=128","--memory=1g","--cpus=1","--tmpfs=/tmp:size=64m,mode=1777",
                   "--ulimit","fsize=1048576:1048576","--log-driver=none","-e","HOME=/tmp",
                   "-v",f"{project}:/work:ro","-v",f"{python.parent.parent}:/venv:ro",
                   "-v",f"{ROOT}/snippetcompat/_suite.py:/runner.py:ro","-w","/work",
                   "python:3.12-slim","sh","-ec",
                   "/venv/bin/python -I -B /runner.py /tmp/results.json >/dev/null 2>&1; head -c 256000 /tmp/results.json"]
        try:
            proc = subprocess.run(command, capture_output=True, timeout=80, env={"PATH":os.defpath})
            if proc.returncode:
                raise Incomplete("Unittest discovery failed or the test runner stopped.")
            data = json.loads(proc.stdout)
            if (data["status"] not in ("passed","failed") or data["skipped"]
                or not all(isinstance(data[k],list) and all(isinstance(x,str) for x in data[k])
                           for k in ("tests","failures"))
                or (data["status"]=="passed") != (not data["failures"])):
                raise Incomplete("Incomplete or skipped tests.")
            if self.probe and len(data["tests"]) != len(self.imports):
                raise Incomplete("Import probe collection changed.")
            if self.probe and data["failures"] and len(data["failures"]) != len(self.imports):
                raise Incomplete("Only some of the expected import failures reproduced.")
            if not data["tests"]:
                raise NoTests("No unittest tests discovered.")
            return {k:data[k] for k in ("status","tests","failures","skipped")}
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            raise Incomplete("Test execution or result collection incomplete.") from exc


def server_target(root, module, func):
    """Identify an entry point that launches a server even with --help."""
    import ast
    for start in (root, root/"src"):
        stem = start.joinpath(*module.split("."))
        for path in (stem.with_suffix(".py"), stem/"__init__.py"):
            if not path.is_file():
                continue
            for fn in ast.parse(path.read_bytes()).body:
                if isinstance(fn,ast.FunctionDef) and fn.name == func:
                    for call in ast.walk(fn):
                        if (isinstance(call,ast.Call) and ast.unparse(call.func)=="uvicorn.run"
                                and call.args and isinstance(call.args[0],ast.Constant)
                                and re.fullmatch(r"[\w.]+:\w+",str(call.args[0].value))):
                            return call.args[0].value


OPENAPI = """import json, subprocess, sys, time, urllib.request
p = subprocess.Popen([sys.executable,'-m','uvicorn',sys.argv[1],'--host','127.0.0.1','--port','8932'])
try:
    for _ in range(60):
        if p.poll() is not None:
            sys.exit(p.returncode or 1)
        try:
            with urllib.request.urlopen('http://127.0.0.1:8932/openapi.json',timeout=2) as r:
                if r.status == 200 and json.load(r).get('openapi'):
                    print('GET /openapi.json 200')
                    break
        except OSError:
            pass
        time.sleep(.25)
    else:
        sys.exit('No OpenAPI response')
finally:
    p.terminate()
    p.wait(timeout=5)
"""


DOWNLOAD = """import http.server, threading, pathlib, sys, importlib
download=getattr(importlib.import_module(sys.argv[1]),sys.argv[2])
payload=b'BEGIN:VCALENDAR\\r\\nVERSION:2.0\\r\\nEND:VCALENDAR\\r\\n'
class Fixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/calendar')
        self.end_headers()
        self.wfile.write(payload)
with http.server.HTTPServer(('127.0.0.1',0), Fixture) as server:
    threading.Thread(target=server.serve_forever,daemon=True).start()
    path=pathlib.Path('/tmp/review.ics')
    download('http://127.0.0.1:%s/events.ics'%server.server_port,str(path))
    assert path.read_bytes()==payload
    print('Loopback download matched fixture bytes')
"""


def download_target(root,module,func):
    """Match a CLI that directly passes an environment URL to a download helper."""
    import ast
    for start in (root,root/"src"):
        path=start.joinpath(*module.split(".")).with_suffix(".py")
        if not path.is_file():
            continue
        functions={n.name:n for n in ast.parse(path.read_bytes()).body if isinstance(n,ast.FunctionDef)}
        if func not in functions:
            continue
        for statement in functions[func].body:
            call=getattr(statement,"value",None)
            if not (isinstance(call,ast.Call) and isinstance(call.func,ast.Name)
                    and len(call.args)==2 and isinstance(call.args[0],ast.Call)
                    and ast.unparse(call.args[0].func)=="os.getenv"):
                continue
            target=functions.get(call.func.id)
            if (target and target.name.startswith("download") and
                    any(isinstance(n,ast.Call) and ast.unparse(n.func)=="requests.get"
                        for n in ast.walk(target))):
                return target.name


def review_pull(rev, head, work, send):
    import time
    from urllib.request import Request, urlopen
    from snippetcompat.pr import review, toml
    start=time.monotonic()
    pr=rev["pr"]
    base=work/"original"
    base.mkdir()
    send("Fetching the PR base from GitHub")
    url=f"https://codeload.github.com/{rev['full_name']}/zip/{pr['base']}"
    with urlopen(Request(url,headers={"User-Agent":"REKNIT"}),timeout=20) as res:
        archive=res.read(20971521)
    if len(archive)>20971520:
        raise ReviewError("PR base exceeds 20 MiB.")
    unpack(archive,pr["base"],base)
    help_mode=pr["check"]=="help"
    command=["python","-m","pytest","-q","--tb=short"]
    if help_mode:
        def scripts(path):
            return toml(path/"pyproject.toml").get("project",{}).get("scripts",{})
        before,after=scripts(base),scripts(head)
        if len(before)!=1 or before!=after:
            raise ReviewError("CLI help requires one unchanged [project.scripts] entry. Try pytest.")
        entry=next(iter(before.values()))
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*",entry,re.ASCII):
            raise ReviewError("Unsupported CLI entry point.")
        module,func=entry.split(":")
        command=["python","-c",f"from {module} import {func}; raise SystemExit({func}())","--help"]
        target=server_target(base,module,func)
        if target and target==server_target(head,module,func):
            send("Testing server startup and GET /openapi.json instead of CLI help")
            command=["python","-c",OPENAPI,target]
        else:
            target=download_target(base,module,func)
            if target and target==download_target(head,module,func):
                send("Testing download helper with a loopback fixture instead of CLI help")
                command=["python","-c",DOWNLOAD,module,target]
    # Local emulation needs a separate check budget. Native CodeBuild stays at 80s.
    budget=180 if os.environ.get("DOCKER_DEFAULT_PLATFORM")=="linux/arm64" else 80
    args=SimpleNamespace(base=pr["base"],head=rev["sha"],github_repo=rev["full_name"],
        keep=[rev["keep"]] if rev["keep"] else [],check=command,python=None,
        blocking=False,limit=3,timeout=budget,no_dev=help_mode,forward=not pr.get("nearest"),nearest=pr.get("nearest",False))
    if pr["check"]=="forward":
        from snippetcompat.forward import manifest
        _,pins,_=manifest(head)
        args.requirements_mode=True
        args.limit=5
        args.graphics=True
        args.python="3.11"
        if "pytest" not in pins:
            entry=next((m for m in ("main","app","server") if (head/(m+".py")).is_file()
                        and (base/(m+".py")).is_file()),None)
            if not entry:
                raise ReviewError("Include pinned pytest or an importable root main.py, app.py or server.py.")
            args.check=["python","-c",f"import {entry}; from pathlib import Path; "
                        f"assert Path({entry}.__file__).resolve()==Path('{entry}.py').resolve(); "
                        f"print('Imported {entry}.py')"]
    if pr["check"]=="api":
        args.api_changes=True
        args.limit=7
    try:
        result=review(args,snapshots=(base,head),progress=send)
    except subprocess.TimeoutExpired as exc:
        raise ReviewError("Environment preparation timed out.") from exc
    import platform
    result.update(seconds=round(time.monotonic()-start,2),timeout=args.timeout,
                  architecture=platform.machine() if os.environ.get("CODEBUILD_BUILD_ID") else
                  os.environ.get("DOCKER_DEFAULT_PLATFORM","Docker default"))
    return result


def main():
    s3 = boto3.client("s3")
    bucket = os.environ["BUCKET"]
    key = "jobs/"+os.environ["REVIEW_ID"]+"/"
    def load(name):
        return s3.get_object(Bucket=bucket,Key=key+name)["Body"].read()
    rev = json.loads(load("request.json"))
    impact = None
    def send(stage,report=None,state="running",error=None):
        job = dict(state=state,revision=rev,stage=stage,error=error,report=report)
        if impact is not None:
            job["impact"] = impact
        payload = json.dumps(job, ensure_ascii=False).encode()
        if len(payload)>1500000 and impact:
            job["impact"] = {"error":"The review exceeded the map display limit."}
            payload = json.dumps(job, ensure_ascii=False).encode()
        if len(payload)>1500000:
            raise ReviewError("The report exceeds the preview size limit.")
        s3.put_object(Bucket=bucket,Key=key+"result.json",Body=payload)
    try:
        send("Reading the pinned GitHub commit")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            checkout = work/"checkout"
            checkout.mkdir()
            unpack(load("source.zip"), rev["sha"], checkout)
            if rev.get("public") and not rev.get("experiment"):
                from cloud.impact import map_checkout
                send("Mapping imports, callers and affected tests")
                try:
                    impact = map_checkout(checkout)
                except Exception as exc:
                    print("Map unavailable", type(exc).__name__, flush=True)
                    impact = {"error":"Could not index this checkout within the MAP worker limits."}
                if rev.get("mapOnly"):
                    if "error" in impact:
                        raise ReviewError(impact["error"])
                    send("Repository mapped", state="done")
                    return
            if rev.get("pr") and rev.get("public"):
                send("PR review complete",review_pull(rev,checkout,work,send),state="done")
                return
            if rev.get("experiment")=="speaches-678":
                from cloud.speaches_run import run, SHA
                if rev["sha"]!=SHA or rev["full_name"]!="speaches-ai/speaches":
                    raise ReviewError("Incorrect Speaches revision.")
                try:
                    result=run(checkout,send)
                except subprocess.TimeoutExpired as exc:
                    raise ReviewError("Speaches startup experiment timed out. No verification.") from exc
                except subprocess.CalledProcessError as exc:
                    raise ReviewError("Speaches container preparation or execution failed. No verification.") from exc
                send("Startup comparison complete",result,state="done")
                return
            project = (checkout/rev["folder"]).resolve()
            if not project.is_relative_to(checkout) or not project.is_dir():
                raise ReviewError("Invalid Python project directory.")
            filename, requirements = runtime_manifest(project,explicit_requirements)
            if not 1<=len(requirements)<=100:
                raise ReviewError("Select a project with 1–100 runtime requirements.")
            constraints = project/"constraints.txt"
            hard = explicit_requirements(constraints) if constraints.exists() else []
            send("Resolving "+filename+" with uv · Python 3.12")
            uv = shutil.which("uv")
            graph = resolve(uv,requirements,None,{},False,python=Sandbox.resolver,
                            cache=work/"cache",constraints=hard)
            if "candidate" not in graph or len(graph["candidate"])>160:
                raise ReviewError("Cannot resolve a wheel-only baseline of at most 160 packages. Check the pins and Python version.")
            baseline = work/"baseline"
            send("Installing the resolved wheels in Docker")
            materialize(uv,work,baseline,Sandbox.resolver,graph["candidate"],sandbox=True)
            args = SimpleNamespace(path=project,venv=baseline,keep=[rev["keep"]] if rev["keep"] else [],
                    allow_detected_pin=True,limit=12,time_limit=360,max_changes=2,constraints=None,
                    sandbox=True,test="unittest" if rev["test"] else None)
            runner = Sandbox(rev.get("probe",False))
            if runner.probe:
                args.test = "unittest"
            def progress(stage, report):
                if runner.probe:
                    if report["failures"] and all(i["kind"]=="import" and i["baseline"]["status"]=="Import missing"
                                                  for i in report["failures"]):
                        for i in report["failures"]:
                            match = re.search(r" imports (\w+) from ",i["baseline"]["detail"])
                            runner.imports.add((i["symbol"],match[1] if match else i["symbol"].split(".")[-1]))
                    report["verification_scope"]="Isolated dependency imports only"
                    stage=stage.replace("with unittest","with focused import probes")

                source_lines(project,report)
                send(stage,report)
            report = discover(args,resolve,explicit_requirements,progress=progress,executor=runner)
            source_lines(project,report)
            send("Review complete",report,state="done")
    except (ReviewError,ValueError,Incomplete) as exc:
        send("Stopped",state="error",error=str(exc)[-650:])
    except Exception as exc:
        print("Review exception",type(exc).__name__,flush=True)
        send("Stopped",state="error",error="Unable to finish this checkout. No repair verified.")
    finally:
        s3.delete_object(Bucket=bucket,Key=key+"source.zip")


if __name__=="__main__":
    main()
