from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, open_project
from .errors import InvalidInputError, ReKnitError
from .output.report import load_report, save_report
from .runtime.repair import RepairLimits
from .web import open_in_web


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--open", dest="open_web", action="store_true", help="Open the result in the REKNIT web dashboard.")
    parser.add_argument("--web-url", help="Override the REKNIT web dashboard origin (default: REKNIT_WEB_URL or https://reknit.amplify.app).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reknit")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "doctor", "overview"):
        command = commands.add_parser(name)
        _common(command)
    index = commands.add_parser("index")
    _common(index)
    index.add_argument("--force", "--refresh", action="store_true")
    symbol = commands.add_parser("symbol")
    _common(symbol)
    symbol.add_argument("name")
    symbol.add_argument("--all", action="store_true")
    for name in ("callers", "callees", "dependencies", "impact", "tests"):
        command = commands.add_parser(name)
        _common(command)
        command.add_argument("target")
        if name == "impact":
            command.add_argument("--depth", type=int, choices=(0, 1, 2), default=1)
    retrieve = commands.add_parser("retrieve")
    _common(retrieve)
    retrieve.add_argument("query")
    retrieve.add_argument("--tokens", type=int)
    retrieve.add_argument("--depth", type=int, choices=(0, 1, 2))
    retrieve.add_argument("--full-file", action="store_true")
    probes = commands.add_parser("probes")
    _common(probes)
    probes.add_argument("dependencies", nargs="+")
    probes.add_argument("--max-probes", type=int, default=8)
    probes.add_argument("--depth", type=int, choices=(0, 1, 2, 3), default=1)
    probes.add_argument("--budget", type=int, default=60)
    compare = commands.add_parser("compare-probes")
    _common(compare)
    compare.add_argument("dependencies", nargs="+")
    compare.add_argument("--base-root", type=Path, required=True)
    compare.add_argument("--pr-root", type=Path)
    compare.add_argument("--base-python", type=Path)
    compare.add_argument("--pr-python", type=Path)
    compare.add_argument("--max-probes", type=int, default=8)
    compare.add_argument("--depth", type=int, choices=(0, 1, 2, 3), default=1)
    compare.add_argument("--budget", type=int, default=60)
    compare.add_argument("--timeout", type=int, default=60)
    compare.add_argument("--trace-level", choices=("imports", "functions"), default="imports")
    review = commands.add_parser("review")
    _common(review)
    review.add_argument("--base", required=True)
    review.add_argument("--head", default="HEAD")
    review.add_argument("--keep", action="append", default=[])
    review.add_argument("--forward", action="store_true")
    review.add_argument("--nearest", action="store_true")
    review.add_argument("--check")
    review.add_argument("--sandbox", action="store_true")
    review.add_argument("--allow-unsafe-host", action="store_true")
    review.add_argument("--timeout", type=int, default=60)
    review.add_argument("--execute", action="store_true")
    review.add_argument("--resolve", action="store_true")
    review.add_argument("--allow-network", action="store_true")
    review.add_argument("--runtime-probes", action="store_true", help="Attach bounded MAP-guided probe candidates without executing them.")
    review.add_argument("--max-probes", type=int, default=8)
    review.add_argument("--probe-depth", type=int, choices=(0, 1, 2, 3), default=1)
    review.add_argument("--probe-budget", type=int, default=60)
    workflow = commands.add_parser("review-change")
    _common(workflow)
    workflow.add_argument("--base", required=True)
    workflow.add_argument("--head", default="HEAD")
    workflow.add_argument("--check", action="append", default=[])
    workflow.add_argument("--probe-budget", type=int, default=20)
    workflow.add_argument("--backend", choices=("docker", "local", "remote"), default="docker")
    workflow.add_argument("--execute", action="store_true")
    workflow.add_argument("--allow-unsafe-host", action="store_true")
    workflow.add_argument("--allow-network", action="store_true")
    workflow.add_argument("--timeout", type=int, default=600)
    workflow.add_argument("--trace-level", choices=("imports", "functions"), default="imports")
    workflow.add_argument("--docker-image", default="python:3.12-slim")
    workflow.add_argument("--python-executable", type=Path)
    workflow.add_argument("--verify-repairs", action="store_true", help="Verify bounded repair candidates after a runtime regression is reproduced.")
    workflow.add_argument("--max-repair-candidates", type=int, default=3)
    workflow.add_argument("--max-repair-files", type=int, default=1)
    workflow.add_argument("--max-repair-bytes", type=int, default=4096)
    workflow.add_argument("--max-repair-iterations", type=int, default=1)
    report = commands.add_parser("report")
    report.add_argument("path", type=Path)
    report.add_argument("--format", choices=("text", "json"), default="text")
    report.add_argument("--output", type=Path)
    report.add_argument("--open", dest="open_web", action="store_true", help="Open the report in the REKNIT web dashboard.")
    report.add_argument("--web-url", help="Override the REKNIT web dashboard origin (default: REKNIT_WEB_URL or https://reknit.amplify.app).")
    web_open = commands.add_parser("open", help="Open a saved REKNIT JSON report in the web dashboard.")
    web_open.add_argument("path", type=Path)
    web_open.add_argument("--print", dest="print_only", action="store_true", help="Print the web dashboard URL without opening a browser.")
    web_open.add_argument("--web-url", help="Override the REKNIT web dashboard origin (default: REKNIT_WEB_URL or https://reknit.amplify.app).")
    return parser


def _emit(
    value: object,
    output_format: str,
    output_path: Path | None = None,
    *,
    open_web: bool = False,
    web_url: str | None = None,
    command: str | None = None,
) -> None:
    payload = value.to_dict() if hasattr(value, "to_dict") else value
    if output_path is not None:
        if not isinstance(payload, dict):
            raise InvalidInputError("Only object results can be saved as reports.")
        save_report(output_path, payload)
    if output_format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for key, item in payload.items():
            print(f"{key}: {item}")
    if open_web:
        if not isinstance(payload, dict):
            raise InvalidInputError("Only object results can be opened in the web dashboard.")
        url = open_in_web(payload, web_url=web_url, command=command)
        stream = sys.stderr if output_format == "json" else sys.stdout
        print(f"Web dashboard: {url}", file=stream)


def _result_exit_code(payload: object) -> int:
    if not isinstance(payload, dict):
        return 0
    status = str(payload.get("status", ""))
    if status in {"PROVISIONING_FAILURE", "EXECUTION_BLOCKED", "INCONCLUSIVE", "REPAIR_INCONCLUSIVE", "REPAIR_EXECUTION_FAILED", "REPAIR_TEST_FAILED"}:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "open":
            url = open_in_web(load_report(args.path), web_url=args.web_url, command="open", print_only=args.print_only)
            print(url)
            return 0
        if args.command == "report":
            _emit(load_report(args.path), args.format, args.output, open_web=args.open_web, web_url=args.web_url, command="report")
            return 0
        project = open_project(args.root, config_path=args.config)
        emit_kwargs = {"open_web": args.open_web, "web_url": args.web_url, "command": args.command}
        if args.command == "init":
            path = project.initialize()
            _emit({"version": 1, "package_version": __version__, "index_path": str(path)}, args.format, args.output, **emit_kwargs)
        elif args.command == "doctor":
            _emit(project.doctor(), args.format, args.output, **emit_kwargs)
        elif args.command == "overview":
            _emit(project.overview(), args.format, args.output, **emit_kwargs)
        elif args.command == "index":
            _emit(project.refresh_index(force=args.force), args.format, args.output, **emit_kwargs)
        elif args.command == "symbol":
            _emit(project.find_symbol(args.name, all_matches=args.all), args.format, args.output, **emit_kwargs)
        elif args.command == "callers":
            _emit(project.callers(args.target), args.format, args.output, **emit_kwargs)
        elif args.command == "callees":
            _emit(project.callees(args.target), args.format, args.output, **emit_kwargs)
        elif args.command == "dependencies":
            _emit(project.dependencies(args.target), args.format, args.output, **emit_kwargs)
        elif args.command == "impact":
            _emit(project.impact(args.target, depth=args.depth), args.format, args.output, **emit_kwargs)
        elif args.command == "tests":
            _emit(project.tests(args.target), args.format, args.output, **emit_kwargs)
        elif args.command == "retrieve":
            _emit(project.retrieve(args.query, budget=args.tokens, depth=args.depth, full_file=args.full_file), args.format, args.output, **emit_kwargs)
        elif args.command == "probes":
            _emit(project.select_runtime_probes(args.dependencies, max_probes=args.max_probes, max_depth=args.depth, total_budget_seconds=args.budget), args.format, args.output, **emit_kwargs)
        elif args.command == "compare-probes":
            _emit(project.compare_runtime_probes(args.dependencies, base_root=args.base_root, pr_root=args.pr_root, base_python=args.base_python, pr_python=args.pr_python, max_probes=args.max_probes, max_depth=args.depth, probe_budget=args.budget, timeout=args.timeout, trace_level=args.trace_level), args.format, args.output, **emit_kwargs)
        elif args.command == "review":
            _emit(project.review(args.base, args.head, keep=tuple(args.keep), forward=args.forward, nearest=args.nearest, check=args.check, sandbox=args.sandbox, allow_unsafe_host=args.allow_unsafe_host, timeout=args.timeout, execute=args.execute, resolve=args.resolve, allow_network=args.allow_network, runtime_probes=args.runtime_probes, max_probes=args.max_probes, probe_depth=args.probe_depth, probe_budget=args.probe_budget), args.format, args.output, **emit_kwargs)
        elif args.command == "review-change":
            limits = RepairLimits(max_candidates=args.max_repair_candidates, max_changed_files=args.max_repair_files, max_patch_bytes=args.max_repair_bytes, execution_timeout_seconds=min(args.timeout, 60), max_iterations=args.max_repair_iterations)
            result = project.review_dependency_change(base=args.base, head=args.head, checks=tuple(args.check), probe_budget=args.probe_budget, backend=args.backend, execute=args.execute, allow_unsafe_host=args.allow_unsafe_host, allow_network=args.allow_network, timeout=args.timeout, trace_level=args.trace_level, docker_image=args.docker_image, python_executable=args.python_executable, verify_repairs=args.verify_repairs, repair_limits=limits)
            payload = result.to_dict()
            _emit(payload, args.format, args.output, **emit_kwargs)
            return _result_exit_code(payload)
        return 0
    except ReKnitError as exc:
        payload = {"version": 1, "error": exc.to_dict()}
        if getattr(args, "format", "text") == "json":
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            if exc.action:
                print(f"Action: {exc.action}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        payload = {"version": 1, "error": {"code": "INVALID_INPUT", "message": str(exc), "recoverable": True, "action": None}}
        if getattr(args, "format", "text") == "json":
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"INVALID_INPUT: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
