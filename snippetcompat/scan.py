"""Project-local, static checks for direct calls and named imports."""
import ast
import os
import sys
from pathlib import Path

from .core import finding
from .installed_api import Environment, Uncertain, forwarded_call
from .bindings import check_function, check_method
from .origins import SCOPE, call_origins, inventory, scope_nodes

SKIP = {"build", "dist", "node_modules", "venv", "__pycache__", "site-packages"}
FAIL = {"Import missing", "Signature rejects", "Syntax error"}
FALLBACK_EXCEPTIONS = {
    "Signature rejects": {"TypeError", "Exception", "BaseException"},
    "Import missing": {"ImportError", "ModuleNotFoundError", "AttributeError", "Exception", "BaseException"},
}


def _handler_names(handler):
    if handler.type is None:
        return {"Exception", "BaseException"}
    elts = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = set()
    for elt in elts:
        if isinstance(elt, ast.Name):
            names.add(elt.id)
        elif isinstance(elt, ast.Attribute):
            names.add(elt.attr)
    return names


def _guarded_nodes(tree):
    """Map AST nodes inside try-bodies to the set of exception names caught by their handlers."""
    guarded = {}

    def walk(node, caught):
        if isinstance(node, ast.Try) or (hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)):
            inner = caught | {n for h in node.handlers for n in _handler_names(h)}
            for stmt in node.body:
                walk(stmt, inner)
            for branch in (*node.handlers, *node.orelse, *node.finalbody):
                walk(branch, caught)
            return
        if caught and isinstance(node, (ast.Call, ast.alias)):
            guarded[node] = caught
        for child in ast.iter_child_nodes(node):
            walk(child, caught)

    walk(tree, set())
    return guarded


def _apply_fallback(result, caught):
    needed = FALLBACK_EXCEPTIONS.get(result["status"], set())
    if caught & needed:
        return {**finding("Handled by fallback",
                          f"{result['detail']} Caught by enclosing try/except.",
                          "handled_by_fallback", result.get("evidence", [])),
                "source": result.get("source", "static")}
    return result


def python_files(path):
    if path.is_file() and path.suffix == ".py":
        yield path
        return
    if not path.is_dir() or (path / "pyvenv.cfg").exists():
        raise ValueError("Choose a Python file or a project directory, not a virtual environment.")

    def fail(error):
        raise error

    for directory, folders, files in os.walk(path, onerror=fail):
        base = Path(directory)
        folders[:] = sorted(d for d in folders if d not in SKIP and not d.startswith(".")
                            and not (base / d / "pyvenv.cfg").exists()
                            and (base / d).resolve().is_relative_to(path)
                            and not (base / d).is_symlink())
        for name in sorted(files):
            file = base / name
            if file.suffix == ".py" and not file.is_symlink():
                yield file


def sites(scope, local, inherited=None):
    aliases = dict(inherited or {})
    bound, imports, calls, nested, assignments = set(), [], [], [], []
    for node in scope_nodes(scope):
        if isinstance(node, SCOPE):
            nested.append(node)
            if hasattr(node, "name"):
                bound.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            bound.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for item in node.names:
                if isinstance(node, ast.Import):
                    name = item.asname or item.name.split(".")[0]
                    symbol = item.name if item.asname else name
                else:
                    name = item.asname or item.name
                    symbol = f"{node.module}.{item.name}" if not node.level else ""
                if node not in getattr(scope, "body", ()) or not symbol or name == "*":
                    bound.add(name)
                    continue
                if name in aliases and aliases[name][0] != symbol:
                    bound.add(name)
                aliases[name] = (symbol, node.lineno)
                if isinstance(node, ast.ImportFrom) and symbol.split(".")[0] not in local:
                    imports.append((item, symbol))
        elif isinstance(node, ast.Assign):
            assignments.extend((target.id, node.value) for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.Call):
            calls.append(node)
    for item, symbol in imports:
        yield item, symbol, None

    def indirect(value):
        # Report a possible dependency call without guessing a runtime target.
        dynamic = (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                   and value.func.id == "getattr" and value.args)
        base = value.args[0] if dynamic else value
        while isinstance(base, ast.Attribute):
            base = base.value
        if isinstance(base, ast.Name) and base.id in aliases:
            symbol = aliases[base.id][0]
            if symbol.partition(".")[0] not in local:
                return symbol + (".<dynamic>" if dynamic else ".<indirect>")

    indirect_names = {name: indirect(value) for name, value in assignments}
    for call in calls:
        if isinstance(call.func, ast.Call):
            possible = indirect(call.func)
        elif isinstance(call.func, ast.Name):
            possible = indirect_names.get(call.func.id)
        else:
            possible = None
        if possible:
            yield call, possible, "Indirect call target requires runtime evidence."
            continue
        base, parts = call.func, []
        while isinstance(base, ast.Attribute):
            parts.append(base.attr)
            base = base.value
        if not isinstance(base, ast.Name) or base.id not in aliases:
            continue
        prefix, line = aliases[base.id]
        symbol = ".".join([prefix, *reversed(parts)])
        if "." not in symbol or symbol.split(".")[0] in local:
            continue
        problem = None
        if base.id in bound or "*" in bound or call.lineno < line:
            problem = "The import may be shadowed or rebound."
        elif any(k.arg is None for k in call.keywords) or any(isinstance(a, ast.Starred) for a in call.args):
            problem = "Unpacked arguments require runtime evidence."
        yield call, symbol, problem
    inherited_names = {k: (v, sys.maxsize if k in bound or "*" in bound else line)
                       for k, (v, line) in aliases.items()}
    for child in nested:
        yield from sites(child, local, inherited_names)


def inspect_site(env, node, symbol, problem):
    module, _, name = symbol.rpartition(".")
    try:
        if problem:
            raise Uncertain(problem)
        src, target = env.lookup(module, name)
        if target is None:
            return finding("Import missing", f"{name} is absent from {module}.",
                           "no_static_export", [src.ref()])
        if isinstance(node, ast.alias):
            return env.broken_import(src) or finding(
                "Import present", "Static binding found.", "binding_found", [src.ref(target)])
        result = check_function(env, src, target, node)
        if result["status"] == "Signature accepts":
            forwarded = forwarded_call(env, src, target, node)
            if forwarded is not None:
                return forwarded
        return result
    except Uncertain as exc:
        return finding("Unknown", str(exc), "insufficient_evidence")


def summary(rows, key):
    statuses = [row[key]["status"] for row in rows]
    issues = sum(s in FAIL for s in statuses)
    unknown = statuses.count("Unknown")
    return {"issues": issues, "unknown": unknown, "matched": len(rows) - issues - unknown}


def affected_scope(envs):
    """Return changed packages, transitively affected packages, and their top-level modules."""
    base = envs["baseline"].packages
    cand = envs["candidate"].packages
    changed = {
        pkg: {"before": base.get(pkg), "after": cand.get(pkg)}
        for pkg in sorted(set(base) | set(cand))
        if base.get(pkg) != cand.get(pkg)
    }
    affected = set(changed)
    growing = True
    while growing:
        growing = False
        for env in envs.values():
            for pkg, deps in env.requires.items():
                if pkg not in affected and (deps & affected):
                    affected.add(pkg)
                    growing = True
    modules = {
        mod
        for env in envs.values()
        for mod, pkgs in env.module_packages.items()
        if pkgs & affected
    }
    return changed, affected, modules


def coverage(rows, key, totals, calls, *, changed_modules=None):
    """Count all syntactic sites, including local and standard library code."""
    result = {"unparsed_files": sum(row["kind"] == "parse" for row in rows)}
    for kind, found in totals.items():
        statuses = [row[key]["status"] for row in rows if row["kind"] == kind]
        unknown = statuses.count("Unknown")
        result[kind + "s"] = {"found": found, "checked": len(statuses) - unknown,
                              "unknown": unknown, "outside_scope": found - len(statuses)}
    result["origins"] = {kind: sum(r["origin"] == kind for r in calls)
                         for kind in ("dependency", "stdlib", "builtin", "local", "unresolved")}
    deps = [r for r in calls if r["origin"] == "dependency"]
    result["dependency_calls"] = {"found": len(deps), **{
        state: sum(r["state"] == state for r in deps)
        for state in ("checked", "unknown", "outside_scope")}}
    if changed_modules is not None:
        changed = [r for r in calls if r.get("affected")]
        result["changed_dependency_calls"] = {"found": len(changed), **{
            state: sum(r["state"] == state for r in changed)
            for state in ("checked", "unknown", "outside_scope")}}
    return result


def render_coverage(counts):
    kinds = ("changed_dependency_calls", "dependency_calls", "calls", "imports")
    for kind in kinds:
        if kind not in counts:
            continue
        n = counts[kind]
        print(f'  {n["checked"]}/{n["found"]} {kind.replace("_", " ")} checked · {n["unknown"]} unknown · '
              f'{n["outside_scope"]} outside scope')
    print("  Call origins: " + ", ".join(f"{n} {kind}" for kind,n in counts["origins"].items()))
    if counts["unparsed_files"]:
        print(f'  {counts["unparsed_files"]} unparsed file(s) excluded from coverage')


def scan_project(path, venv=None, compare_venv=None, *, changed_only=True):
    path = Path(path).resolve()
    root = path if path.is_dir() else path.parent
    files = list(python_files(path))
    if not files:
        raise ValueError(f"No Python files found under {path}")
    envs = {"baseline": Environment(venv)}
    changed_packages, changed_modules = None, None
    if compare_venv:
        envs["candidate"] = Environment(compare_venv)
        changed_packages, _, changed_modules = affected_scope(envs)
    local = set(sys.stdlib_module_names)
    for base in (root, root / "src"):
        if base.is_dir():
            local.update(f.stem for f in base.iterdir() if f.is_dir() or f.suffix == ".py")
    rows = []
    calls = {key: [] for key in envs}
    totals = {"call": 0, "import": 0}
    for file in files:
        name = file.relative_to(root).as_posix()
        try:
            tree = ast.parse(file.read_bytes(), filename=name)
        except (OSError, ValueError, SyntaxError, RecursionError) as exc:
            issue = (finding("Syntax error", exc.msg, "syntax_error") if isinstance(exc, SyntaxError)
                     else finding("Unknown", "Could not read Python source.", "read_error"))
            rows.append({"file": name, "line": getattr(exc, "lineno", None), "symbol": "<source>",
                         "kind": "parse", **{key: issue for key in envs}})
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                totals["call"] += 1
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                totals["import"] += len(node.names)
        by_node = {}
        guarded = _guarded_nodes(tree)
        origins, methods = call_origins(tree, local - sys.stdlib_module_names)
        for node, symbol, problem in sites(tree, local):
            if changed_only and changed_modules is not None and symbol.partition(".")[0] not in changed_modules:
                continue
            row = {"file": name, "line": node.lineno, "column": node.col_offset + 1,
                   "kind": "call" if isinstance(node, ast.Call) else "import", "symbol": symbol}
            caught = guarded.get(node, set())
            for key, env in envs.items():
                result = inspect_site(env, node, symbol, problem)
                result.setdefault("source", "static")
                result = _apply_fallback(result, caught)
                if isinstance(node, ast.Call) and result["reason"] == "unexpected_keyword" and len(result["evidence"]) == 1:
                    result["keyword_lines"] = {k.arg: k.lineno for k in node.keywords if k.arg in result["keywords"]}
                row[key] = result
            rows.append(row)
            by_node[node] = row
        for node, (receiver, path) in methods.items():
            if node in by_node or (changed_only and changed_modules is not None
                                   and receiver.partition(".")[0] not in changed_modules):
                continue
            row = {"file": name, "line": node.lineno, "column": node.col_offset + 1,
                   "kind": "call", "symbol": receiver + "()." + ".".join(path)}
            caught = guarded.get(node, set())
            for key, env in envs.items():
                try:
                    verdict = check_method(env, node, receiver, path)
                except Uncertain as exc:
                    verdict = finding("Unknown", str(exc), "insufficient_evidence")
                verdict.setdefault("source", "static")
                row[key] = _apply_fallback(verdict, caught)
            rows.append(row)
            by_node[node] = row
        for key in envs:
            inv = inventory(name, origins, by_node, key)
            if changed_modules is not None:
                for item in inv:
                    if (item["file"], item["line"], item["column"]) in {
                        (r["file"], r["line"], r["column"]) for r in by_node.values()
                    }:
                        item["affected"] = True
            calls[key].extend(inv)
    rows.sort(key=lambda r: (r["file"], r["line"] or 0, r.get("column", 0)))
    counts = {key: summary(rows, key) for key in envs}
    exit_code = 0
    if any(s["issues"] for s in counts.values()):
        exit_code = 1
    elif not rows or any(s["unknown"] for s in counts.values()):
        exit_code = 3
    report = {"schema": 1, "scope": ("Calls affected by changed dependencies" if compare_venv and changed_only
                                      else "Static named imports, direct calls and supported wrappers"),
              "runtime": "Not run", "resolution": "Not run", "files": len(files),
              "environments": {key: env.label for key, env in envs.items()},
              "coverage": {key: coverage(rows, key, totals, calls[key], changed_modules=changed_modules)
                           for key in envs},
              "call_sites": calls,
              "summary": counts, "checks": rows, "exit_code": exit_code}
    if changed_packages is not None:
        report["changed_packages"] = changed_packages
    if compare_venv:
        changes = {"cleared": 0, "introduced": 0, "persistent": 0, "inconclusive": 0}
        for row in rows:
            before, after = row["baseline"]["status"], row["candidate"]["status"]
            if "Unknown" in (before, after):
                change = "inconclusive"
            elif before in FAIL:
                change = "persistent" if after in FAIL else "cleared"
            elif after in FAIL:
                change = "introduced"
            else:
                continue
            changes[change] += 1
            row["change"] = change
        report["changes"] = changes
    return report


def merge_runtime_trace(report, runtime_result, key="baseline"):
    """Resolve static Unknown call sites using opt-in runtime trace evidence, labeling each result 'runtime'."""
    traced = {}
    for entry in runtime_result.get("traced_calls", []):
        traced.setdefault((entry["file"], entry["line"]), []).append(entry)
    if not traced:
        return report
    by_site = {}
    for row in report["checks"]:
        if row["kind"] != "call" or row[key]["status"] != "Unknown":
            continue
        hits = traced.get((row["file"], row["line"]))
        if not hits:
            continue
        exc_hits = [h for h in hits if h["outcome"] == "exception"]
        if exc_hits:
            exc = exc_hits[0]
            status = "Import missing" if exc["exception"] in {"ImportError", "ModuleNotFoundError"} else "Signature rejects"
            row[key] = {**finding(status, f"Runtime call to {exc['module']}.{exc['symbol']} raised {exc['exception']}.",
                                  "runtime_exception"), "source": "runtime"}
        else:
            hit = hits[0]
            row[key] = {**finding("Signature accepts", f"Runtime call to {hit['module']}.{hit['symbol']} succeeded.",
                                  "runtime_trace"), "source": "runtime"}
        by_site[(row["file"], row["line"], row["column"])] = row[key]
    for site in report["call_sites"].get(key, []):
        verdict = by_site.get((site["file"], site["line"], site["column"]))
        if verdict:
            site["state"] = "checked"
            site["reason"] = verdict["reason"]
            site["source"] = "runtime"
        else:
            site.setdefault("source", "static")
    report["summary"][key] = summary(report["checks"], key)
    dep_calls = [r for r in report["call_sites"][key] if r["origin"] == "dependency"]
    cov = report["coverage"][key]
    cov["dependency_calls"] = {"found": len(dep_calls), **{
        state: sum(r["state"] == state for r in dep_calls)
        for state in ("checked", "unknown", "outside_scope")}}
    counts = report["summary"]
    report["exit_code"] = (1 if any(s["issues"] for s in counts.values())
                           else (3 if not report["checks"] or any(s["unknown"] for s in counts.values()) else 0))
    return report


def render_scan(report):
    print(f'REKNIT | {report["files"]} Python file(s) | {report["scope"]}')
    for key, env in report["environments"].items():
        total = report["summary"][key]
        print(f'{key}: {env}')
        render_coverage(report["coverage"][key])
        print(f'  {total["issues"]} issue(s), {total["unknown"]} unknown, {total["matched"]} matched')
    if "changes" in report:
        print("Comparison: " + ", ".join(f"{v} {k}" for k, v in report["changes"].items()))
    for row in report["checks"]:
        if all(row[k]["status"] not in FAIL | {"Unknown"} for k in report["environments"]):
            continue
        label = f' [{row["change"]}]' if "change" in row else ""
        print(f'\n{row["file"]}:{row["line"] or "?"}  {row["symbol"]}{label}')
        for key in report["environments"]:
            result = row[key]
            print(f'  {key}: {result["status"]} - {result["detail"]}')
            for kw, line in result.get("keyword_lines", {}).items():
                print(f'    {kw}= at {row["file"]}:{line}')
            for ref in result["evidence"]:
                line = f':{ref["line"]}' if ref["line"] else ""
                print(f'    {ref["package"]}=={ref["version"]}  {ref["path"]}{line}')
    if not report["checks"]:
        print("Unknown: no supported third-party imports or calls found.")
    print("Dependency resolution and runtime tests were not run.")
