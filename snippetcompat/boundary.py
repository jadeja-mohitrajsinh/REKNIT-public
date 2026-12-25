"""Discover one-pin repairs for a controlled upgrade on an unchanged checkout."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .discovery import pypi_releases, release_steps
from .pr import changes, locate, outcome
from .pr_env import Runner
from .trial import Incomplete


def neighbors(requirement, current, releases):
    for distance, older, version in sorted(release_steps(current, releases)):
        if requirement.specifier.contains(version):
            yield distance, version


def prepare(runner, work, deps, python):
    # Only generated metadata enters the networked resolver. Never copy checkout code here.
    folder = work / uuid4().hex
    folder.mkdir()
    (folder/"pyproject.toml").write_text(
        '[project]\nname="reknit-operation"\nversion="1"\nrequires-python="=='
        + python + '.*"\ndependencies=' + json.dumps(deps) + '\n', encoding="utf8")
    return runner.prepare(folder)


def check_upgrade(root, requirement, before, head, dependencies, command, *,
                  python="3.11", keep=(), limit=6, timeout=60, nearest=False):
    started = monotonic()
    req = Requirement(requirement)
    name = canonicalize_name(req.name)
    deps = [Requirement(d) for d in dependencies]
    if (req.url or req.marker or req.extras or not command or not 1 <= limit <= 20
            or python not in ("3.11","3.12","3.13","3.14")
            or any(d.url or canonicalize_name(d.name)==name for d in deps)
            or not Version(before)<Version(head)
            or not all(req.specifier.contains(v) for v in (before,head))):
        raise ValueError("Use two increasing allowed releases and separate PyPI requirements.")
    root = Path(root).resolve(strict=True)
    report = dict(requirement=requirement, package=name, before=before, head=head,
                  nearest=nearest,dependencies=dependencies, command=command, protected=list(keep),
                  verdict="Inconclusive", runs=[], repair=None, limit=limit)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        runner = Runner(work, python, True)
        def attempt(version, phase, freeze=None):
            pins = dependencies if freeze is None else [
                f"{p}=={v}" for p,v in freeze["pins"].items() if p!=name]
            row = dict(phase=phase, version=version)
            report["runs"].append(row)
            env = prepare(runner, work, [f"{name}=={version}", *pins], python)
            if env["pins"].get(name)!=version:
                raise ValueError("Requested version was not installed")
            if freeze and (env["python"]!=freeze["python"] or
                           [d["name"] for d in changes(freeze,env)]!=[name]):
                raise ValueError("Additional package or interpreter change")
            raw = runner.check(root, env, command, timeout)
            row.update(pins=env["pins"], python=env["python"], check=outcome(raw),
                       output=raw["log"].strip()[-1400:])
            return env, raw
        try:
            base, first = attempt(before,"baseline")
            if first["exit"]:
                report["reason"]="Baseline failed"
                return report
            broken, fail = attempt(head,"upgrade",base)
            if fail["exit"]==0:
                report["verdict"]="No failure in this operation"
                return report
            site = locate(root,broken,fail["log"],changes(base,broken))
            report["location"]=site
            if not site or not report["runs"][-1]["check"]["error"]:
                report["reason"]="No attributable application exception"
                return report
            if name in {canonicalize_name(k) for k in keep}:
                report["reason"]="Changed package is protected"
                return report
            for distance,version in neighbors(req,head,pypi_releases(name)):
                if not nearest and Version(version)<=Version(head):
                    continue
                if len(report["runs"])-2>=limit:
                    break
                try:
                    env,result=attempt(version,"candidate",broken)
                except (ValueError,subprocess.TimeoutExpired,Incomplete) as exc:
                    report["runs"][-1]["unavailable"]=str(exc)[-280:]
                    continue
                if not result["exit"]:
                    report.update(verdict="Verified for this operation",
                                  repair=changes(broken,env)[0],distance=distance,
                                  direction="forward" if Version(version)>Version(head) else "downgrade")
                    break
            if not report["repair"]:
                report["reason"]="No passing single-pin candidate within the search budget"
        except (ValueError,subprocess.TimeoutExpired,Incomplete) as exc:
            report["reason"]=str(exc)[-400:]
        finally:
            runner.close()
            report["seconds"]=round(monotonic()-started,2)
    return report
