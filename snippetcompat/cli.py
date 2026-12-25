import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .core import REVISION, analyze, artifact, finding, indexed_conflict, version_diff
from .recipes import CASES


def interpreter():
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    suffix = {"Windows": "pc-windows-msvc", "Darwin": "apple-darwin",
              "Linux": "unknown-linux-gnu"}.get(platform.system(), "unknown-linux-gnu")
    return {"executable": sys.executable, "python": platform.python_version(),
            "platform": platform.system(), "architecture": platform.machine(),
            "uv_platform": f"{arch}-{suffix}"}


def installed():
    versions, metadata = {}, {}
    for dist in distributions():
        name = dist.metadata.get("Name")
        if name:
            key = canonicalize_name(name)
            versions.setdefault(key, dist.version)
            metadata.setdefault(key, dist.requires or [])
    return versions, metadata


def explicit_requirements(path):
    if path is None:
        return []
    requirements = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if req.url or any(char in line for char in ("`", "$", "\\")):
            raise ValueError(f"Unsupported requirement line: {line}")
        requirements.append(str(req))
    return requirements


PIN = re.compile(r"^([\w.-]+)==([^\s;]+)")


def read_pins(text):
    return {canonicalize_name(match[1]): match[2] for line in text.splitlines()
            if (match := PIN.match(line))}


def resolve(uv, roots, target, baseline, complete, *, python=None, cache=None, constraints=()):
    try:
        with TemporaryDirectory(prefix="snippetcompat-") as directory:
            path = Path(directory)
            (path / "requirements.in").write_text("\n".join(roots) + "\n", encoding="utf-8")
            options = (["--python", str(python), "--no-python-downloads"] if python else
                       ["--python-version", target[0], "--python-platform", target[1]])
            if constraints:
                (path / "constraints.txt").write_text("\n".join(constraints) + "\n", encoding="utf-8")
                options.extend(["--constraints", "constraints.txt"])
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("UV_", "PIP_"))}
            result = subprocess.run(
                [uv, "--no-config", "--no-progress", "pip", "compile", "requirements.in",
                 "--index-url", "https://pypi.org/simple", "--only-binary", ":all:",
                 *options, "--no-header", "--output-file", "resolution.txt",
                 "--cache-dir", str(cache or path / "cache")],
                cwd=path, env=env, text=True, encoding="utf-8", errors="replace",
                capture_output=True, timeout=180, check=False)
            stderr = result.stderr.strip()
            output = (path / "resolution.txt").read_text(encoding="utf-8") if result.returncode == 0 else ""
    except subprocess.TimeoutExpired:
        return {"dependency": finding("Not checked", "uv timed out.", "resolver_timeout"), "error": True}
    except OSError as exc:
        return {"dependency": finding("Not checked", str(exc), "resolver_unavailable"), "error": True}
    report = {"roots": roots, "uv_output": stderr, "resolved_requirements": output}
    if result.returncode:
        missing = re.search(r"no wheels|no compatible|source distribution|no usable wheels|only-binary",
                            stderr, re.I)
        unsatisfied = "No solution found" in stderr and not missing
        reason = "unsatisfiable" if unsatisfied else "missing_wheel" if missing else "resolver_error"
        return {**report, "error": not unsatisfied,
                "dependency": finding("Conflict" if unsatisfied else "Not checked", stderr, reason)}
    pins = read_pins(output)
    diff = version_diff(baseline, pins, complete)
    return {**report, "candidate": pins, "diff": diff,
            "changes": sum(row["kind"] != "unobserved" for row in diff),
            "dependency": finding("Resolved by uv", f"{len(pins)} resolved packages.", "live_uv")}


def repair(args, report, versions, all_versions):
    case = CASES[args.case]
    explicit = explicit_requirements(args.requirements)
    caller = case["caller"]
    if caller not in versions:
        raise ValueError(f"{caller} is missing from the selected baseline")
    if args.candidate not in case["candidates"]:
        raise ValueError("Candidate is outside this case's supported versions")
    fixture = args.baseline == "fixture"
    source_commit = case.get("source_commit")
    if source_commit and not fixture:
        raise ValueError("This case requires --baseline fixture to pin the source checkout")
    uv = shutil.which("uv")
    report["uv_version"] = None
    if not uv:
        report["error"] = finding("Not checked", "uv was not found on PATH.", "resolver_unavailable")
        return 3
    try:
        report["uv_version"] = subprocess.check_output([uv, "--version"], text=True, timeout=10).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        report["error"] = finding("Not checked", str(exc), "resolver_unavailable")
        return 3
    candidate, version = args.candidate.split("==")
    root_name = caller + (f'[{case["extra"]}]' if "extra" in case else "")
    roots = [f"{root_name}=={versions[caller]}", args.candidate, *explicit]
    target = report["target"]
    resolver_baseline = all_versions if args.requirements else versions
    complete = bool(args.requirements)
    if source_commit:
        record = artifact(caller, versions[caller])
        if record.get("source_commit") != source_commit:
            raise ValueError("Pinned source evidence is missing")
        if not target[0].startswith("3.12."):
            raise ValueError("The Speaches checkout requires Python 3.12")
        roots = [*record["requirements"], args.candidate, *explicit]
        resolver_baseline = {key: value for key, value in resolver_baseline.items() if key != caller}
        complete = False
    keep = case["fixture_hold"] if fixture else sorted(set(versions) - {caller, candidate})
    related = [] if fixture else sorted(set(keep) - set(case["managed"]))
    report["scope"] = ("Historical incident fixture" if fixture else
                       "Supplied requirements and case pins" if args.requirements else "Case-scoped resolution")
    if source_commit:
        report["scope"] = ("Pinned source dependency declarations only. Checkout lock, uv overrides, "
                           "and application startup are outside this resolver run.")
        report["source_commit"] = source_commit
    for strategy, held in (("keep", keep), ("related", related)):
        if args.strategy not in {strategy, "compare"}:
            continue
        plan = resolve(uv, roots + [f"{name}=={versions[name]}" for name in held],
                       target, resolver_baseline, complete)
        observed = plan.get("candidate", {**versions, candidate: version})
        if source_commit:
            observed = {**observed, caller: versions[caller]}
        findings = analyze(args.case, observed, target)
        if args.case == "pdf2zh-gradio" and plan["dependency"]["status"] == "Conflict":
            indexed = indexed_conflict(observed, target)
            if indexed.get("edges"):
                plan["dependency"]["edges"] = indexed["edges"]
        findings["dependency"] = plan["dependency"]
        report["plans"].append({"strategy": strategy, "findings": findings, **plan})
    ranked = sorted((plan for plan in report["plans"] if not source_commit and "candidate" in plan and
                     plan["findings"]["call"]["status"] in {"Signature accepts", "Import present"}),
                    key=lambda plan: (plan["strategy"] != "keep", plan["changes"]))
    report["ranked_plans"] = [plan["strategy"] for plan in ranked]
    return 3 if any(plan.get("error") for plan in report["plans"]) else 0


def render(report):
    print(f'{report["title"]} · catalog {report["catalog_revision"]}')
    info = report["interpreter"]
    print(f'{info["executable"]} · Python {info["python"]} · {info["platform"]} {info["architecture"]}')
    print(f'Target: {" / ".join(report["target"])}')
    print(report["issue"])
    print(f'Known baseline versions ({report["baseline_count"]}): ' +
          ", ".join(f"{name}=={version}" for name, version in report["baseline"].items()))
    if report["missing"]:
        print("Missing: " + ", ".join(report["missing"]))
    if "scope" in report:
        print(report["scope"])
    if "uv_version" in report:
        print(report["uv_version"] or "uv unavailable")
    for layer, result in report["findings"].items():
        print(f'{layer}: {result["status"]} · {result["detail"]}')
        for ref in result["evidence"]:
            if ref["path"]:
                line = f':{ref["line"]}' if ref["line"] else ""
                source_label = ref["wheel"] or ref.get("commit") or "Source evidence"
                print(f'  {source_label} · {ref["path"]}{line}')
    if "error" in report:
        print(report["error"]["detail"])
    if report.get("ranked_plans"):
        print(f'Smallest verified change among tested plans: {report["ranked_plans"][0]}')
    for plan in report["plans"]:
        print(f'\n{plan["strategy"]}')
        for layer, result in plan["findings"].items():
            print(f'{layer}: {result["status"]} · {result["detail"]}')
        for row in plan.get("diff", []):
            if row["kind"] != "unobserved":
                print(f'{row["package"]}: {row["before"]} → {row["after"]}')
        if plan.get("candidate"):
            print("Full candidate environment:")
            for name, version in sorted(plan["candidate"].items()):
                print(f"  {name}=={version}" + (" (unobserved in baseline)"
                                                if name not in report["baseline"] else ""))


def main():
    parser = argparse.ArgumentParser(prog="reknit")
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="Run a trusted standalone example against two pinned environments in Docker")
    replay.add_argument("script", type=Path)
    replay.add_argument("--before", type=Path, required=True)
    replay.add_argument("--after", type=Path, required=True)
    replay.add_argument("--python", choices=("3.11", "3.12"), default="3.12")
    replay.add_argument("--format", choices=("text", "json"), default="text")
    scan = commands.add_parser("scan", help="Check Python source against installed package APIs")
    scan.add_argument("path", type=Path, nargs="?", default=Path("."))
    scan.add_argument("--venv", type=Path, help="Inspect this virtual environment instead of the CLI environment")
    scan.add_argument("--compare-venv", type=Path, help="Check the same source against a candidate environment")
    scan.add_argument("--format", choices=("text", "json"), default="text")
    cx = commands.add_parser("complexity", help="Analyze total and detailed Python project complexity (static AST only)")
    cx.add_argument("path", type=Path, nargs="?", default=Path("."))
    cx.add_argument("--top", type=int, default=15, help="Number of top files/hotspots/coupled modules to display")
    cx.add_argument("--output", type=Path, help="Optional file path to write JSON report")
    cx.add_argument("--format", choices=("text", "json"), default="text")
    auto = commands.add_parser("discover", help="Find a local repair using one or two package changes")
    auto.add_argument("path", type=Path, nargs="?", default=Path("."), help="Project directory")
    auto.add_argument("--venv", type=Path, help="Target virtual environment (default: PROJECT/.venv)")
    auto.add_argument("--allow-detected-pin", action="store_true",
                      help="Permit temporary replacements of exact pins on the failing paths")
    auto.add_argument("--max-changes", type=int, choices=(1, 2), default=1,
                      help="Maximum changed packages per plan (default: 1)")
    auto.add_argument("--keep", action="append", default=[], metavar="NAME",
                      help="Never propose changing this package (repeatable)")
    auto.add_argument("--constraints", type=Path, help="Extra hard constraints file")
    auto.add_argument("--limit", type=int, help="Total trials, 1-20 (default: 6 for singles, 12 for pairs)")
    auto.add_argument("--time-limit", type=float, default=120.0,
                      help="Search time budget in seconds (default: 120)")
    auto.add_argument("--sandbox", action="store_true", default=True,
                      help="Require a disposable container sandbox for test execution (default)")
    auto.add_argument("--allow-unsafe-host", action="store_true",
                      help="Explicitly allow running trusted installs/tests on the host when no container sandbox is available")
    auto.add_argument("--test", choices=["unittest"], help="Execute trusted code as your user when --allow-unsafe-host is set.")
    auto.add_argument("--format", choices=("text", "json"), default="text")
    for name in ("doctor", "repair"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--case", required=True, choices=CASES)
        cmd.add_argument("--format", choices=("text", "json"), default="text")
        if name == "repair":
            cmd.add_argument("--candidate", required=True)
            cmd.add_argument("--strategy", choices=("keep", "related", "compare"), default="compare")
            cmd.add_argument("--baseline", choices=("installed", "fixture"), default="installed")
            cmd.add_argument("--python-version")
            cmd.add_argument("--python-platform")
            cmd.add_argument("--requirements", type=Path)
    boundary = commands.add_parser("boundary", help="Test one dependency upgrade and search nearby wheels in Docker")
    boundary.add_argument("repo", type=Path)
    boundary.add_argument("--requirement", required=True, help="Allowed range for the variable dependency")
    boundary.add_argument("--before", required=True)
    boundary.add_argument("--head", required=True)
    boundary.add_argument("--dependency", action="append", default=[])
    boundary.add_argument("--keep", action="append", default=[])
    boundary.add_argument("--python", default="3.11")
    boundary.add_argument("--limit", type=int, default=6)
    boundary.add_argument("--nearest",action="store_true",help="Explicitly permit a downgrade")
    boundary.add_argument("--check", required=True, help="Trusted Python file inside the checkout, executed offline")
    review = commands.add_parser("review", help="Replay a dependency PR in Docker")
    review.add_argument("--repo", type=Path, default=Path("."))
    review.add_argument("--base", required=True)
    review.add_argument("--head", default="HEAD")
    review.add_argument("--github-repo")
    review.add_argument("--check")
    review.add_argument("--api-changes",action="store_true",help="Discover removed enum aliases and unused fixture parameters in isolated dependency probes")
    review.add_argument("--python")
    review.add_argument("--keep", action="append", default=[])
    review.add_argument("--blocking", action="store_true")
    review.add_argument("--graphics",action="store_true",help="Include Linux graphics libraries in forward requirements checks")
    review.add_argument("--no-dev", action="store_true", help="Replay runtime dependencies only")
    modes = review.add_mutually_exclusive_group()
    modes.add_argument("--nearest",action="store_true",help="Allow nearby stable downgrades as well as upgrades")
    modes.add_argument("--forward", action="store_true", help="Try newer stable wheels for changed packages in the traceback")
    review.add_argument("--timeout", type=int, default=120)
    review.add_argument("--limit", type=int, default=6)
    review.add_argument("--format", choices=("text", "json"), default="text")
    for flag in ("summary", "patch", "json-out"):
        review.add_argument("--"+flag, type=Path)
    args = parser.parse_args()
    if args.command == "boundary":
        from .boundary import check_upgrade
        root = args.repo.resolve()
        script = (root / args.check).resolve()
        if not script.is_relative_to(root) or not script.is_file() or script.suffix != ".py":
            parser.error("Choose a Python check inside the checkout")
        try:
            report = check_upgrade(root, args.requirement, args.before, args.head, args.dependency,
                                   ["python", "./"+script.relative_to(root).as_posix()],
                                   python=args.python, keep=args.keep, limit=args.limit, nearest=args.nearest)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            parser.error(str(exc))
        print(json.dumps(report, indent=2))
        return 1 if report["repair"] else 2 if report["verdict"]=="Inconclusive" else 0
    if args.command == "review":
        args.forward = not args.nearest and not args.api_changes
        from .pr import main as review_main
        return review_main(args)
    if args.command == "complexity":
        from .complexity import analyze_project, render_complexity
        try:
            report = analyze_project(args.path, top=max(1, args.top))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.format == "json":
            print(json.dumps(report, indent=2))
        else:
            render_complexity(report, top=max(1, args.top))
        return 0
    if args.command == "replay":
        from .runtime import local_replay
        from .trial import Incomplete
        try:
            report = local_replay(args.script, [args.before, args.after], args.python)
        except (Incomplete, OSError, ValueError, SyntaxError) as exc:
            report = {"status": "unknown", "reason": str(exc), "exit_code": 2}
        if args.format == "json":
            print(json.dumps(report, indent=2))
        else:
            print(report["status"], args.script)
            for name, (old, new) in report.get("diff", {}).items():
                print(name, old, "->", new)
            if report.get("reason"):
                print(report["reason"])
            for phase in ("before", "after"):
                if report.get(phase, {}).get("exception"):
                    print(phase, report[phase]["exception"])
                    for frame in report[phase]["stack"]:
                        print(f'  {frame["file"]}:{frame["line"]}')
        return report["exit_code"]
    if args.command == "discover":
        from .discovery import discover, render_discovery
        args.sandbox = not args.allow_unsafe_host
        if args.test and args.allow_unsafe_host:
            print("Warning: --allow-unsafe-host enabled. Only run trusted code; tests can access your files, "
                  "secrets and network as your OS user.", file=sys.stderr)
        try:
            report = discover(args, resolve, explicit_requirements)
        except (OSError, ValueError) as exc:
            if args.format == "json":
                print(json.dumps({"schema": 1, "status": "Unsupported repository",
                                  "verification": "Unknown", "reason": str(exc), "exit_code": 2}, indent=2))
                return 2
            parser.error(str(exc))
        if args.format == "json":
            print(json.dumps(report, indent=2))
        else:
            render_discovery(report)
        return report["exit_code"]
    if args.command == "scan":
        from .scan import scan_project, render_scan
        try:
            report = scan_project(args.path, args.venv, args.compare_venv)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        if args.format == "json":
            print(json.dumps(report, indent=2))
        else:
            render_scan(report)
        return report["exit_code"]
    case = CASES[args.case]
    info = interpreter()
    versions, metadata = installed()
    fixture = getattr(args, "baseline", None) == "fixture"
    baseline = case["baseline"] if fixture else {k: versions[k] for k in case["baseline"] if k in versions}
    default = case["target"] if fixture else [info["python"], info["uv_platform"]]
    target = [getattr(args, "python_version", None) or default[0],
              getattr(args, "python_platform", None) or default[1]]
    try:
        if not re.fullmatch(r"3\.\d+(?:\.\d+)?", target[0]) or not re.fullmatch(r"[\w.-]+", target[1]):
            raise ValueError("Invalid Python version or platform")
        Version(target[0])
        if len(target[0].split(".")) == 2:
            target[0] += ".0"
        report = {"case_id": args.case, "title": case["title"], "issue": case["issue"],
                  "catalog_revision": REVISION, "interpreter": info, "target": target,
                  "baseline": baseline, "baseline_count": len(baseline),
                  "missing": sorted(set(case["baseline"]) - baseline.keys()), "plans": [],
                  "findings": analyze(args.case, baseline, target, None if fixture else metadata)}
        code = repair(args, report, baseline, versions) if args.command == "repair" else 0
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        render(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
