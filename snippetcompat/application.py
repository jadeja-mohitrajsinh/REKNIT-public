"""Replay real project tests after a scoped migration. Runs only via the Docker runner."""
import json
import subprocess
from packaging.requirements import Requirement


# Pass node IDs through a digest so long suites cannot truncate the identity check.
PYTEST = r"""
import hashlib,json,sys,pytest
wanted=json.loads(sys.argv[1])
hits=set()
def trace(frame,event,arg):
    if event=='line':
        path=frame.f_code.co_filename
        for i,(file,line,func) in enumerate(wanted):
            if path.endswith('/tmp/app/'+file) and (
                frame.f_code.co_name==func if func else frame.f_lineno==line):
                hits.add(i)
    return trace
class Evidence:
    def __init__(self):
        self.passed=[]
        self.failed=[]
        self.collected=[]
    def pytest_collection_finish(self,session):
        self.collected=[item.nodeid for item in session.items]
    def pytest_runtest_logreport(self,report):
        if report.failed:
            self.failed.append(report.nodeid)
        if report.when=='call' and report.passed:
            self.passed.append(report.nodeid)
def digest(ids):
    return hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()
e=Evidence()
if wanted: sys.settrace(trace)
code=pytest.main(sys.argv[2:],plugins=[e])
sys.settrace(None)
print('REKNIT_TESTS',json.dumps(dict(collected=digest(e.collected), passed=digest(e.passed),
      count=len(e.passed), failures=len(e.failed), covered=len(hits)==len(wanted))))
sys.exit(code)
"""


def project_test(runner, root, env, command, timeout, sites=()):
    if command[:3] == ["python","-m","pytest"] or command[0]=="pytest":
        flags=command[3:] if command[0]=="python" else command[1:]
        targets=[[s["file"],s["line"],s.get("function")] for s in sites]
        command=["python","-c",PYTEST,json.dumps(targets),*flags]
        result=runner.check(root,env,command,timeout)
        log,sep,data=result["log"].rpartition("REKNIT_TESTS ")
        if sep:
            try:
                evidence=json.loads(data)
                if isinstance(evidence,dict):
                    result.update(log=log,tests=evidence)
            except ValueError:
                pass
        return result
    return runner.check(root,env,command,timeout)


def comparable(base,head,fixed):
    a,b,c=(x.get("tests") or {} for x in (base,head,fixed))
    return bool(a.get("count") and a.get("collected") and a.get("passed")
                and b.get("failures") and not c.get("failures")
                and a.get("collected")==b.get("collected")==c.get("collected")
                and a.get("passed")==c.get("passed") and a.get("covered") and c.get("covered"))


def metadata(root, work, version):
    if (root/"pyproject.toml").exists():
        if not (root/"uv.lock").exists() and any((root/p).exists() for p in ("poetry.lock","Pipfile.lock","pdm.lock")):
            raise ValueError("Unsupported project lock for application replay")
        return root
    if not (root/"requirements.txt").exists() or any((root/p).exists() for p in
            ("setup.py","setup.cfg","uv.lock","constraints.txt","poetry.lock","Pipfile.lock","Pipfile")):
        raise ValueError("No supported complete project manifest for application replay")
    deps=[]
    for path in sorted(root.glob("requirements*.txt")):
        if path.name not in {"requirements.txt","requirements-dev.txt","requirements_dev.txt",
                             "requirements-test.txt","requirements_test.txt"}:
            raise ValueError("Ambiguous requirements files")
        for line in path.read_text("utf8").splitlines():
            text=line.split("#")[0].strip()
            if not text or text in ("-r requirements.txt","-r ./requirements.txt"):
                continue
            req=Requirement(text)
            if req.url:
                raise ValueError("Direct requirements cannot be replayed")
            deps.append(str(req))
    work.mkdir()
    minor=".".join(version.split(".")[:2])
    (work/"pyproject.toml").write_text('[project]\nname="reknit-app-check"\nversion="1"\n'
        'requires-python="=='+minor+'.*"\ndependencies='+json.dumps(deps),encoding="utf8")
    return work


def verify(runner,work,src,dst,edited,old_sites,sites,package,old,new,version,timeout,progress):
    from .pr import outcome
    command=["python","-m","pytest","-q","--tb=short"]
    evidence={"verified":False,"command":command}
    runner.no_dev=False
    runner.pytest=True
    try:
        progress("Resolving project dependencies and replaying application tests")
        results=[]
        for label,folder,refs,pin in (("base",src,old_sites,old),("head",dst,sites,new),
                                      ("patched",edited,sites,new)):
            if label!="patched":
                env=runner.prepare(metadata(folder,work/("app-"+label),version))
                if env["pins"].get(package)!=pin or "failed offline" in env["mode"]:
                    raise ValueError("Project did not reproduce the selected version or lock")
                if label=="base":
                    interpreter=env["python"]
                elif env["python"]!=interpreter:
                    raise ValueError("Project interpreter changed")
            result=project_test(runner,folder,env,command,timeout,refs)
            results.append(result)
            evidence[label]=dict(outcome(result),resolution=env["mode"],lock_sha256=env["digest"],
                                 python=env["python"])
            if label=="base" and (result["exit"] or not result.get("tests",{}).get("count")):
                raise ValueError("Base project tests did not pass or no tests ran")
            if label=="head":
                first=sites[0]
                if not result["exit"]:
                    raise ValueError("Project tests did not reproduce the failure")
                if first["kind"]=="fixture" and ("fixture '"+first["old"]+"' not found") not in result["log"]:
                    raise ValueError("Project tests did not identify the removed fixture")
                if first["old"] not in result["log"] or (
                    first["kind"]=="enum" and (not result.get("tests",{}).get("covered")
                    or "AttributeError" not in result["log"] or first["file"] not in result["log"])):
                    raise ValueError("Head failure was not tied to the proposed edit")
        if results[-1]["exit"] or not comparable(*results):
            raise ValueError("Application check failed, coverage was missing or test identities changed")
        evidence["verified"]=True
    except (ValueError,OSError,KeyError,TypeError,subprocess.TimeoutExpired) as exc:
        reason=str(exc).partition("\n")[0]
        evidence["reason"]=reason if len(reason)<=240 else reason[:237]+"..."
        if not evidence["reason"]:
            evidence["reason"]="Application check unavailable"
    return evidence
