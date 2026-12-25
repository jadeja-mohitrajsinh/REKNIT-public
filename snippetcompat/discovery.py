"""Bounded search for single and coordinated repairs across observed failures."""
import json
import shutil
import time
from itertools import combinations, product
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .scan import FAIL, render_coverage, scan_project
from .manifest import runtime_manifest, venv_version
from .trial import (Incomplete, NoTests, check_suite, materialize, pip_check, python_path,
                    run_suite, sandbox_available, snapshot, target, uv_command)


def release_steps(current, releases):
    """Distance is the number of adjacent stable, non-yanked wheel releases."""
    base = Version(current)
    versions = {base}
    for raw, files in releases.items():
        try:
            version = Version(raw)
        except InvalidVersion:
            continue
        if not version.is_prerelease and not version.is_devrelease and any(
                f["packagetype"] == "bdist_wheel" and not f.get("yanked") for f in files):
            versions.add(version)
    ordered = sorted(versions)
    index = ordered.index(base)
    return [(abs(i - index), v < base, str(v)) for i, v in enumerate(ordered) if v != base]


def pypi_releases(package):
    try:
        with urlopen(f"https://pypi.org/pypi/{package}/json", timeout=20) as response:
            return json.load(response)["releases"]
    except (OSError, ValueError, KeyError) as exc:
        raise Incomplete(f"Cannot read PyPI releases for {package}: {type(exc).__name__}") from exc


def failure_paths(failures):
    return [{canonicalize_name(ref["package"]) for ref in row["baseline"]["evidence"]}
            for row in failures]


def shared_packages(failures):
    paths = failure_paths(failures)
    return set.intersection(*paths) if paths else set()


def covering_pairs(paths, allowed):
    """A pair must touch every failing path. Never expand into unrelated pins."""
    return [(a, b) for a, b in combinations(sorted(allowed), 2)
            if all(a in path or b in path for path in paths)]


def exact_pin(req):
    return any(s.operator in ("==", "===") and "*" not in s.version for s in req.specifier)


def changeable(package, version, roots, keep, allow_pin):
    """Only an unmarked, single exact baseline pin may be replaced, and only by opt-in."""
    if package in keep:
        return False, "Protected by --keep"
    pins = [r for r in roots if canonicalize_name(r.name) == package and exact_pin(r)]
    if not pins:
        return True, None
    if not allow_pin:
        return False, "Exact project pin. Use --allow-detected-pin to try a temporary replacement."
    if len(pins) != 1 or pins[0].marker or str(pins[0].specifier) != f"=={version}":
        return False, "Ambiguous or mismatched exact pin"
    return True, None


def plan_roots(roots, pins, updates):
    requirements, edits = [], []
    for req in roots:
        package = canonicalize_name(req.name)
        if package in updates and exact_pin(req):
            extra = "[" + ",".join(sorted(req.extras)) + "]" if req.extras else ""
            requirements.append(f"{req.name}{extra}=={updates[package]}")
            edits.append({"before": str(req), "after": requirements[-1]})
        else:
            requirements.append(str(req))
    requirements.extend(f"{k}=={v}" for k, v in (pins | updates).items())
    return requirements, edits


def unchanged_unknowns(attempt):
    """Count only identical unknown evidence at the same compared source sites."""
    return sum(row["baseline"]["status"] == "Unknown" and row["baseline"] == row["candidate"]
               for row in attempt["checks"] if row["change"] == "inconclusive")


def trial_verdict(report, attempt, issues):
    """Decide using the measured before/after results of a resolved trial."""
    runtime = report["runtime"]
    if runtime["status"] != "not run" and not check_suite(runtime, attempt["runtime"]):
        return "test failure"
    if issues:
        return "static failure"
    retained = 0
    # Identical unknowns cannot prove project compatibility. Only a focused
    # probe that reproduces the failing import can support this narrow verdict.
    if (runtime["status"] == "failed" and runtime["tests"]
            and report.get("verification_scope") == "Isolated dependency imports only"):
        retained = unchanged_unknowns(attempt)
        attempt["unchanged_unknowns"] = retained
    if (attempt["scan"]["inconclusive"] != retained
            or attempt["scan"]["cleared"] != len(report["failures"])):
        raise Incomplete("Unresolved static checks or changed coverage.")
    return "static match" if runtime["status"] == "not run" else "tests passed"


def evaluate(attempt, report, project, venv, work, uv, resolve, roots, *, executor=None):
    updates = attempt["updates"]
    pins = report["baseline"]
    inputs, edits = plan_roots(roots, pins, updates)
    attempt["proposed_edits"] = edits
    if len(updates) == 1:
        attempt["proposed_edit"] = edits[0] if edits else None
    base_python = executor.resolver if executor else python_path(venv)
    result = resolve(uv, inputs, None, pins, True, python=base_python,
                     constraints=report["constraints"], cache=work / "cache")
    attempt["resolution"] = result["dependency"]
    if result.get("error"):
        raise Incomplete(result["dependency"]["detail"])
    if "candidate" not in result:
        return "conflict"
    attempt["diff"] = result["diff"]
    if result["candidate"] != pins | updates:
        return "requires other changes"
    with TemporaryDirectory(dir=work) as tmp:
        trial = Path(tmp) / "venv"
        sb = {"sandbox": True} if report.get("sandbox", True) else {}
        python = materialize(uv, work, trial, base_python, result["candidate"], **sb)
        attempt["pip_check"] = pip_check(uv, work, python, **sb)
        compared = scan_project(project, venv, trial)
        attempt["scan"] = compared["changes"]
        attempt["coverage"] = compared["coverage"]["candidate"]
        attempt["checks"] = [r for r in compared["checks"] if "change" in r]
        if report["runtime"]["status"] != "not run":
            attempt["runtime"] = (executor.suite if executor else run_suite)(project, python, work, **sb)
        return trial_verdict(report,attempt,compared["summary"]["candidate"]["issues"])


def finish(report, status, code):
    # A passing test suite that was already green cannot demonstrate a repair.
    report["verification"] = "Not checked"
    if report["recommendation"] is not None:
        best = report["attempts"][report["recommendation"]]
        if best["runtime"]["status"] != "passed":
            report["verification"] = "Proposed but untested"
        elif report["runtime"]["status"] == "failed":
            report["verification"] = "Verified by tests"
        else:
            status = "Candidate passed, but the baseline tests did not reproduce the failure."
    report.update(status=status, exit_code=code)
    return report


PASS = {"tests passed", "static match"}


def site(check):
    return (check["file"], check["line"], check.get("column"), check["symbol"])


def search_plans(report, versions, pairs, evaluate_plan):
    """Use single trials to prioritize pairs. A pair must still pass a full fresh trial."""
    limit = report["limit"]
    time_limit = report.get("time_limit")
    started = time.monotonic()
    attempts = report["attempts"]
    failures = report["failures"]
    common = shared_packages(failures)
    paths = failure_paths(failures)
    queue = sorted((distance, down, name, version) for name, choices in versions.items()
                   for distance, down, version in choices)
    report["available"] = len(queue) + sum(len(versions[a]) * len(versions[b]) for a, b in pairs)

    def expired():
        if time_limit is not None and (time.monotonic() - started) >= time_limit:
            report["time_limit_reached"] = True
            return True
        return False

    def run(*choices):
        updates = {name: v for _, _, name, v in choices}
        trial = {"updates": updates, "steps": sum(c[0] for c in choices),
                 "downgrades": sum(c[1] for c in choices), "runtime": {"status": "not run"}}
        if len(choices) == 1:
            trial["package"], trial["version"] = next(iter(updates.items()))
        attempts.append(trial)
        try:
            trial["status"] = evaluate_plan(trial)
        except Incomplete as exc:
            trial.update(status="inconclusive", reason=str(exc))
        return trial

    # In pair mode reserve room for independent controls and a joint trial.
    singles = [c for c in queue if c[2] in common]
    # In hosted reviews reserve single-package trials across a major boundary.
    # A removed API may be dozens of patch releases away. Still rank passing
    # changes by the actual version distance and test singles before pairs.
    budget = max(1, limit // 3) if pairs else limit
    if report.get("major_boundary_search"):
        if pairs:
            budget = max(budget, limit // 2)
        boundaries = []
        for name in sorted(common & versions.keys()):
            base = Version(report["baseline"][name])
            older = [c for c in singles if c[2] == name and Version(c[3]).major < base.major]
            if older:
                boundaries.append(older[0])
        nearest = singles[:max(1,budget - len(boundaries))]
        singles = list(dict.fromkeys(nearest + sorted(boundaries) + singles))
    for choice in singles[:budget]:
        if expired():
            return
        if run(choice)["status"] in PASS and pairs:
            return
    if not pairs or len(attempts) >= limit or expired():
        return

    covered = set()
    for choice in queue:
        if len(attempts) >= max(2, limit * 2 // 3) or len(attempts) >= limit - 1 or expired():
            break
        name = choice[2]
        if name in common or name in covered:
            continue
        trial = run(choice)
        if trial["status"] in PASS:
            return
        cleared = {site(r) for r in trial.get("checks", []) if r["change"] == "cleared"}
        if all(site(row) in cleared for row, path in zip(failures, paths) if name in path):
            covered.add(name)

    controls = {(a["package"], a["version"]): {site(r) for r in a.get("checks", [])
                                                if r["change"] == "cleared"} for a in attempts}
    nearest = {name: [c for c in queue if c[2] == name][:limit] for name in versions}

    def priority(pair):
        a, b = pair
        cleared = controls.get(a[2:], set()) | controls.get(b[2:], set())
        return (-len(cleared), a[0] + b[0], a[1] + b[1], a, b)

    joint = (p for a, b in pairs for p in product(nearest[a], nearest[b]))
    for a, b in sorted(joint, key=priority)[:limit - len(attempts)]:
        if run(a, b)["status"] in PASS:
            return


def discover(args, resolve, read_requirements, *, progress=None, executor=None):
    project = args.path.resolve()
    venv = (args.venv or project / ".venv").resolve()
    limit = args.limit if args.limit is not None else 6 * args.max_changes
    if not project.is_dir() or not 1 <= limit <= 20:
        raise ValueError("Choose a project directory and a limit from 1 to 20.")
    version = venv_version(venv) if not (project / "requirements.txt").is_file() and (project / "pyproject.toml").is_file() else None
    manifest, requirements = runtime_manifest(project, read_requirements, version)
    roots = [Requirement(r) for r in requirements]
    constraints = project / "constraints.txt"
    hard = read_requirements(constraints) if constraints.exists() else []
    if args.constraints:
        hard.extend(read_requirements(args.constraints))
    pins = snapshot(venv)
    keep = {canonicalize_name(name, validate=True) for name in args.keep}
    if keep - pins.keys():
        raise ValueError("Unknown --keep package: " + ", ".join(sorted(keep - pins.keys())))
    scan = scan_project(project, venv)
    failures = [r for r in scan["checks"] if r["baseline"]["status"] in FAIL]
    report = {"schema": 1, "baseline": pins, "manifest": manifest, "requirements": list(map(str, roots)),
              "constraints": hard, "keep": sorted(keep), "summary": scan["summary"]["baseline"],
              "failures": failures, "blocked": {}, "attempts": [], "limit": limit,
              "time_limit": getattr(args, "time_limit", 120), "time_limit_reached": False,
              "max_changes": args.max_changes, "sandbox": getattr(args, "sandbox", True),
              "runtime": {"status": "not run"}, "recommendation": None,
              "ranking": "Fewest changed packages, then total release steps, then fewest downgrades."}
    if getattr(executor, "major_boundary_search",False):
        report["major_boundary_search"] = True
    report["files"] = scan["files"]
    report["coverage"] = scan["coverage"]["baseline"]
    report["unknowns"] = [r for r in scan["checks"] if r["baseline"]["status"] == "Unknown"]
    if progress:
        progress("Checking the original environment", report)
    if not failures:
        if scan["exit_code"]:
            return finish(report, "Insufficient evidence", 3)
        return finish(report, "No supported failure detected", 0)
    paths = failure_paths(failures)
    shared = shared_packages(failures) & pins.keys()
    if not shared and args.max_changes == 1:
        return finish(report, "No single package implicated in every failure", 1)
    implicated = shared if args.max_changes == 1 else set.union(*paths) & pins.keys()
    allowed = set()
    for name in sorted(implicated):
        permitted, reason = changeable(name, pins[name], roots, keep, args.allow_detected_pin)
        if permitted:
            allowed.add(name)
        else:
            report["blocked"][name] = reason
    pairs = covering_pairs(paths, allowed) if args.max_changes == 2 else []
    candidates = (allowed & shared) | {n for pair in pairs for n in pair}
    if not candidates:
        return finish(report, "No permitted change set covers every failure", 1)
    uv = shutil.which("uv")
    if not uv:
        return finish(report, "uv unavailable", 3)
    try:
        with TemporaryDirectory(prefix="reknit-discover-") as directory:
            work = Path(directory)
            if work.is_relative_to(project):
                raise ValueError("Run with a temporary directory outside the project.")
            python = python_path(venv)
            report["uv"] = uv_command(uv, work, "--version")
            report["target"] = executor.target if executor else target(python, work)
            sb = {"sandbox": True} if report["sandbox"] else {}
            report["baseline_check"] = pip_check(uv, work, python, **sb)
            if args.test:
                if report["sandbox"] and not sandbox_available():
                    report["runtime"] = {
                        "status": "not run",
                        "reason": "No container sandbox (Docker) is available; static analysis only.",
                    }
                    args.test = None
                else:
                    if progress:
                        progress("Reproducing the failures with unittest", report)
                    replay = python if executor else materialize(uv, work, work / "baseline", python, pins, **sb)
                    try:
                        report["runtime"] = (executor.suite if executor else run_suite)(project, replay, work, **sb)
                    except NoTests as exc:
                        report["runtime"]["reason"] = str(exc)
            if progress:
                progress("Looking up compatible releases", report)
            versions = {name: release_steps(pins[name], pypi_releases(name))
                        for name in sorted(candidates)}

            def evaluate_plan(trial):
                if progress:
                    changes = " + ".join(f"{k} {v}" for k, v in trial["updates"].items())
                    progress(f'Trial {len(report["attempts"])} · {changes}', report)
                return evaluate(trial, report, project, venv, work, uv, resolve, roots,
                                **({"executor": executor} if executor else {}))

            search_plans(report, versions, pairs, evaluate_plan)
    except Incomplete as exc:
        return finish(report, str(exc), 3)
    matches = [(len(a["updates"]), a["steps"], a["downgrades"], i)
               for i, a in enumerate(report["attempts"]) if a["status"] in PASS]
    if matches:
        report["recommendation"] = min(matches)[-1]
        return finish(report, "Smallest passing change among tested plans" if report["runtime"]["status"] != "not run"
                      else "Smallest static match among tested plans. Runtime not run.", 0)
    if report.get("time_limit_reached"):
        return finish(report, f"Search stopped at {report['time_limit']}s time limit", 3)
    if not report["attempts"] or any(a["status"] == "inconclusive" for a in report["attempts"]):
        return finish(report, "Search incomplete", 3)
    return finish(report, "No passing change in the tested candidates", 1)


def render_discovery(report):
    print(f'REKNIT | {len(report["baseline"])} installed packages | {report["ranking"]}')
    print(f'Runtime declarations: {report["manifest"]} (lockfiles not replayed)')
    render_coverage(report["coverage"])
    for row in report["failures"]:
        print(f'{row["file"]}:{row["line"]} {row["symbol"]} - {row["baseline"]["detail"]}')
    for row in report["unknowns"]:
        print(f'{row["file"]}:{row["line"]} {row["symbol"]} - Unknown: {row["baseline"]["detail"]}')
    for name, reason in report["blocked"].items():
        print(f'{name}: {reason}')
    if "target" in report:
        print(report["target"])
    print(f'Baseline tests: {report["runtime"]["status"]}')
    if report["runtime"].get("reason"):
        print(report["runtime"]["reason"])
    for option in report["attempts"]:
        label = " + ".join(f"{k}=={v}" for k, v in option["updates"].items())
        scan = option.get("scan")
        detail = f' | {scan["cleared"]}/{len(report["failures"])} cleared' if scan else ""
        print(f'{label}  {option["status"]}{detail}')
        if "reason" in option:
            print("  " + option["reason"])
        elif option["status"] == "conflict":
            print(option["resolution"]["detail"])
    print(f'Repair verification: {report["verification"]}')
    print(report["status"])
    if report["recommendation"] is not None:
        best = report["attempts"][report["recommendation"]]
        for diff in best["diff"]:
            print(f'{diff["package"]}: {diff["before"]} -> {diff["after"]}')
        print(f'{len(report["baseline"]) - len(best["diff"])} other versions unchanged')
        print(f'uv pip check passed | {best["scan"]["cleared"]} static issue(s) cleared')
        if "tests" in best["runtime"]:
            print(f'{len(best["runtime"]["tests"])} unittest tests passed')
    print("Review only. No changes applied.")
