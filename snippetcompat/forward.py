"""Forward-only companion search for a single requirements.txt upgrade."""
import csv
import difflib
import re
import subprocess
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name as norm
from packaging.version import Version
from .application import comparable, project_test
from .boundary import prepare
from .discovery import pypi_releases, release_steps
from .pr import changes, describe, outcome
from .pr_env import Runner, toml
from .trial import Incomplete, site_packages


def manifest(root):
    text=(root/"requirements.txt").read_bytes().decode("utf-8")
    ranges, pins = [], {}
    if len(text)>64000:
        raise ValueError("Manifest exceeds the 64 KB review limit")
    for i,line in enumerate(text.splitlines()):
        raw=line.partition("#")[0].strip()
        if not raw:
            continue
        req=Requirement(raw)
        if req.url or req.marker or req.extras:
            raise ValueError("Use plain PyPI requirements without markers or extras")
        name=norm(req.name)
        match=re.fullmatch(r"[\w.-]+\s*==\s*([\w.+!-]+)",raw)
        if match:
            if name in pins:
                raise ValueError("Duplicate pin for "+name)
            pins[name]=(match[1],i)
        else:
            ranges.append(str(req))
    if not pins or len(pins)+len(ranges)>100:
        raise ValueError("Expected 1 to 100 pinned requirements")
    return text,pins,ranges


def unified_patch(text,lines):
    diff=difflib.unified_diff(text.splitlines(True),lines,"a/requirements.txt","b/requirements.txt")
    return "".join(line if line.endswith("\n") else line+"\n\\ No newline at end of file\n" for line in diff)


def owner_chain(log, env):
    # Module names can differ from distribution names. Use installed wheel records.
    modules=list(dict.fromkeys(re.findall(r"site-packages/([\w-]+)(?:/|\.py)",log)))
    owners={m:set() for m in modules}
    for dist in distributions(path=[str(site_packages(env["env"]))]):
        for entry in csv.reader((dist.read_text("RECORD") or "").splitlines()):
            if not entry:
                continue
            key=entry[0].split("/")[0].removesuffix(".py")
            if key in owners:
                owners[key].add(norm(dist.name))
    return list(dict.fromkeys(next(iter(owners[m])) for m in modules if len(owners[m])==1))


def caller(root, log, chain, head, protected):
    frames=re.findall(r'File "([^"]+\.py)", line (\d+)|^([\w./-]+\.py):(\d+)',log,re.M)
    for f,n,g,m in reversed(frames):
        path=(root/(f or g)).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            continue
        lines=path.read_text("utf8",errors="replace").splitlines()
        line=int(n or m)
        if 0<line<=len(lines):
            return dict(file=path.relative_to(root).as_posix(),line=line,call_line=line,
                        source=lines[line-1].strip()[:200],chain=chain,changed=[protected],
                        versions={p:head["pins"].get(p) for p in chain})


def verify_delta(head, candidate, package, target):
    delta=changes(head,candidate)
    if (candidate["python"]!=head["python"] or len(delta)!=1
        or delta[0]["name"]!=package or delta[0]["after"]!=target
        or Version(target)<=Version(head["pins"][package])):
        raise ValueError("Requires an additional version change or a different interpreter")
    return delta


def forward_review(src,dst,command,*,python="3.11",keep=(),limit=6,timeout=60,
                   include=None,graphics=False,progress=lambda message:None):
    start=monotonic()
    if not command or not 1<=limit<=20 or python not in ("3.11","3.12","3.13","3.14"):
        raise ValueError("Invalid operation, Python version or trial budget")
    src,dst=src.resolve(),dst.resolve()
    _,old,old_ranges=manifest(src)
    text,pins,ranges=manifest(dst)
    changed=[k for k in pins if k not in old or old[k][0]!=pins[k][0]]
    if len(changed)!=1 or old.keys()!=pins.keys() or ranges!=old_ranges:
        raise ValueError("Expected exactly one changed pin with unchanged supporting requirements")
    name=changed[0]
    if Version(old[name][0])>=Version(pins[name][0]):
        raise ValueError("Expected a dependency upgrade")
    def sources(root):
        return {p.relative_to(root) for p in root.rglob("*.py") if p.is_file()}
    paths=sources(src)
    if paths!=sources(dst) or any((src/p).read_bytes()!=(dst/p).read_bytes() for p in paths):
        raise ValueError("Cannot isolate a dependency change alongside Python edits")
    config=toml(src/".reknit.toml")
    if not isinstance(config.get("protect",[]),list):
        raise ValueError("Expected a list of protected packages")
    protected={name,*map(norm,keep),*map(norm,config.get("protect",[]))}
    selected=set(pins) if include is None else set(map(norm,include))
    if name not in selected or not selected<=pins.keys():
        raise ValueError("Invalid focused dependency profile")
    if include is None and any((root/f).exists() for root in (src,dst)
                               for f in ("constraints.txt","uv.lock","poetry.lock","Pipfile.lock","pdm.lock")):
        raise ValueError("Additional constraints or project locks require separate replay")
    def requirements(data):
        return [f"{p}=={data[p][0]}" for p in sorted(selected)]+ranges
    pytest=command[:3]==["python","-m","pytest"] or command[0]=="pytest"
    report=dict(command=command,protected=sorted(protected),trials=[],forward=True,
                excluded=sorted(pins.keys()-selected),verdict="Inconclusive",trigger=name,
                limit=limit,timeout=timeout,profile="requirements.txt",location=None)
    with TemporaryDirectory() as tmp:
        work=Path(tmp)
        runner=Runner(work,python,True,graphics=graphics)
        def execute(root,env):
            raw=project_test(runner,root,env,command,timeout)
            return raw,dict(**describe(env),check=outcome(raw),pins=env["pins"])
        try:
            progress("Checking the base operation")
            base=prepare(runner,work,requirements(old),python)
            initial,report["before"]=execute(src,base)
            if initial["exit"]:
                raise ValueError("Base failed: "+initial["log"][-360:])
            progress("Reproducing the upgrade failure")
            head=prepare(runner,work,requirements(pins),python)
            fail,report["after"]=execute(dst,head)
            report["changes"]=changes(base,head)
            if (head["python"]!=base["python"] or head["pins"].get(name)!=pins[name][0]
                    or base["pins"].get(name)!=old[name][0]
                    or any(r["name"]!=name and r["before"] is not None for r in report["changes"])):
                raise ValueError("Expected one installed upgrade, allowing newly required dependencies")
            if pytest and not initial.get("tests",{}).get("count"):
                raise ValueError("No passing project tests in baseline")
            if not fail["exit"]:
                if pytest and initial["tests"].get("passed")!=fail.get("tests",{}).get("passed"):
                    return report
                report["verdict"]="Check passed on both revisions"
                return report
            chain=owner_chain(fail["log"],head)
            site=caller(dst,fail["log"],chain,head,name)
            report["location"]=site
            if not site or not report["after"]["check"]["error"]:
                return report
            site["trigger"]=name
            site["detail"]=report["after"]["check"]["error"]
            queue=[]
            for p in reversed(chain):
                if p not in selected or p in protected:
                    continue
                for distance,older,v in release_steps(head["pins"][p],pypi_releases(p)):
                    if not older and distance<=limit:
                        queue.append((distance,-chain.index(p),p,v))
            report["verdict"]="Head check failed"
            for distance,_,p,v in sorted(queue)[:limit]:
                progress("Testing forward repair "+p+"=="+v)
                trial=dict(steps=["Upgrade "+p+" to "+v],distance=distance)
                report["trials"].append(trial)
                lines=text.splitlines(keepends=True)
                old_version,i=pins[p]
                lines[i]=re.sub(r"(==\s*)"+re.escape(old_version),lambda m:m[1]+v,lines[i],count=1)
                try:
                    proposal={**pins,p:(v,i)}
                    candidate=prepare(runner,work,requirements(proposal)+[
                        f"{k}=={version}" for k,version in head["pins"].items() if k not in selected],python)
                    trial["changes"]=verify_delta(head,candidate,p,v)
                    # Replay the actual proposed manifest with the head checkout.
                    from shutil import copytree
                    edited=work/("trial-"+str(len(report["trials"])))
                    copytree(dst,edited)
                    (edited/"requirements.txt").write_bytes("".join(lines).encode())
                    if manifest(edited)[1]!=proposal:
                        raise ValueError("Patch did not reproduce the proposed pins")
                    raw=project_test(runner,edited,candidate,command,timeout)
                    trial["check"]=outcome(raw)
                    if raw["exit"]:
                        continue
                    if pytest and not comparable(initial,fail,raw):
                        trial["unavailable"]="Test identities or pass coverage changed"
                        continue
                    report["patch"]=unified_patch(text,lines)
                    report["verdict"]="Repair verified for this check"
                    return report
                except (ValueError,Incomplete,subprocess.TimeoutExpired) as exc:
                    trial["unavailable"]=str(exc)[-350:]
            return report
        finally:
            runner.close()
            report["seconds"]=round(monotonic()-start,2)
