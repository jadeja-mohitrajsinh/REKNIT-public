"""Static AST-based total and detailed complexity analyzer for Python projects.

Never imports or executes target repository code. Computes per-function, per-file,
and project-wide McCabe cyclomatic complexity, cognitive complexity, nesting depth,
Halstead metrics, maintainability index, risk distribution, and local import coupling.
"""
import ast
import io
import math
import os
import statistics
import sys
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env",
    "build", "dist", "__pycache__", "site-packages", ".aws-sam", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".nox", "release",
}

RISK_BANDS = (
    (5, "low"),
    (10, "moderate"),
    (20, "high"),
)


def _risk_band(cc):
    for upper, label in RISK_BANDS:
        if cc <= upper:
            return label
    return "very_high"


def _grade(mi):
    if mi >= 80:
        return "A"
    if mi >= 65:
        return "B"
    if mi >= 50:
        return "C"
    if mi >= 35:
        return "D"
    return "F"


def _line_counts(raw_bytes):
    """Return (total_lines, sloc, blank_lines, comment_lines, docstring_lines)."""
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    blank = sum(1 for ln in lines if not ln.strip())
    comment_only = set()
    code_lines = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                lineno = tok.start[0]
                if lines[lineno - 1].lstrip().startswith("#"):
                    comment_only.add(lineno)
            elif tok.type not in (
                tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
            ):
                for ln in range(tok.start[0], tok.end[0] + 1):
                    code_lines.add(ln)
    except (tokenize.TokenError, IndentationError):
        pass
    doc_lines = set()
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if (node.body and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and isinstance(node.body[0].value.value, str)):
                    s = node.body[0]
                    for ln in range(s.lineno, (s.end_lineno or s.lineno) + 1):
                        doc_lines.add(ln)
    except SyntaxError:
        pass
    comment_count = len(comment_only)
    doc_count = len(doc_lines - comment_only)
    sloc = max(0, total - blank - comment_count - doc_count)
    return total, sloc, blank, comment_count, doc_count


def _halstead(node):
    """Estimate Halstead metrics (volume, difficulty, effort, bugs) from AST operators & operands."""
    operators = Counter()
    operands = Counter()
    for n in ast.walk(node):
        if isinstance(n, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
                          ast.LShift, ast.RShift, ast.BitOr, ast.BitXor, ast.BitAnd, ast.MatMult,
                          ast.And, ast.Or, ast.Not, ast.Invert, ast.UAdd, ast.USub,
                          ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot,
                          ast.In, ast.NotIn)):
            operators[type(n).__name__] += 1
        elif isinstance(n, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While,
                            ast.Try, ast.ExceptHandler, ast.With, ast.AsyncWith,
                            ast.Return, ast.Yield, ast.YieldFrom, ast.Raise,
                            ast.Assert, ast.Break, ast.Continue, ast.Assign,
                            ast.AugAssign, ast.AnnAssign, ast.Call, ast.Attribute,
                            ast.Subscript, ast.Await)):
            operators[type(n).__name__] += 1
        elif isinstance(n, ast.Name):
            operands[n.id] += 1
        elif isinstance(n, ast.Constant):
            operands[repr(n.value)[:40]] += 1
    n1 = len(operators)
    n2 = len(operands)
    N1 = sum(operators.values())
    N2 = sum(operands.values())
    vocab = n1 + n2
    length = N1 + N2
    if vocab <= 1 or length == 0:
        return {"volume": 0.0, "difficulty": 0.0, "effort": 0.0, "estimated_bugs": 0.0,
                "distinct_operators": n1, "distinct_operands": n2,
                "total_operators": N1, "total_operands": N2}
    volume = length * math.log2(vocab)
    difficulty = (n1 / 2.0) * (N2 / n2) if n2 else 0.0
    effort = difficulty * volume
    bugs = volume / 3000.0
    return {
        "volume": round(volume, 2),
        "difficulty": round(difficulty, 2),
        "effort": round(effort, 2),
        "estimated_bugs": round(bugs, 4),
        "distinct_operators": n1,
        "distinct_operands": n2,
        "total_operators": N1,
        "total_operands": N2,
    }


def _maintainability_index(volume, cyclomatic, sloc):
    """Normalized SEI Maintainability Index clamped to [0, 100]."""
    if sloc <= 0:
        return 100.0
    vol_term = 5.2 * math.log(volume) if volume > 0 else 0.0
    raw = 171.0 - vol_term - 0.23 * cyclomatic - 16.2 * math.log(sloc)
    return round(max(0.0, min(100.0, raw * 100.0 / 171.0)), 1)


def _count_cyclomatic_and_branches(fn_node):
    """Compute McCabe cyclomatic complexity and branch breakdown for a function AST."""
    cc = 1
    branches = Counter()
    stack = list(ast.iter_child_nodes(fn_node))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.If, ast.IfExp)):
            cc += 1
            branches["if" if isinstance(node, ast.If) else "ternary"] += 1
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            cc += 1
            branches["for"] += 1
        elif isinstance(node, ast.While):
            cc += 1
            branches["while"] += 1
        elif isinstance(node, ast.ExceptHandler):
            cc += 1
            branches["except"] += 1
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            cc += len(node.items)
            branches["with"] += len(node.items)
        elif isinstance(node, ast.comprehension):
            cc += 1 + len(node.ifs)
            branches["comprehension"] += 1 + len(node.ifs)
        elif isinstance(node, ast.BoolOp):
            added = max(0, len(node.values) - 1)
            cc += added
            branches["bool_op"] += added
        elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):
            cc += 1
            branches["match_case"] += 1
        elif isinstance(node, ast.Assert):
            cc += 1
            branches["assert"] += 1
        stack.extend(ast.iter_child_nodes(node))
    return cc, dict(branches)


def _cognitive_and_nesting(fn_node):
    """Compute Sonar-style cognitive complexity and max control-flow nesting depth."""
    score = 0
    max_depth = 0
    fn_name = fn_node.name

    def bool_sequences(expr):
        total = 0
        prev = None

        def walk_b(e):
            nonlocal total, prev
            if isinstance(e, ast.BoolOp):
                op = type(e.op)
                if op is not prev:
                    total += 1
                    prev = op
                for v in e.values:
                    walk_b(v)
            else:
                prev = None

        walk_b(expr)
        return total

    def walk(node, depth, is_elif=False):
        nonlocal score, max_depth
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.If):
            if is_elif:
                score += 1
            else:
                score += 1 + depth
                max_depth = max(max_depth, depth + 1)
            score += bool_sequences(node.test)
            inner = depth if is_elif else depth + 1
            for stmt in node.body:
                walk(stmt, inner)
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                walk(node.orelse[0], inner, is_elif=True)
            elif node.orelse:
                score += 1
                for stmt in node.orelse:
                    walk(stmt, inner)
            return
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            score += 1 + depth
            max_depth = max(max_depth, depth + 1)
            if isinstance(node, ast.While):
                score += bool_sequences(node.test)
            for stmt in node.body:
                walk(stmt, depth + 1)
            if node.orelse:
                score += 1
                for stmt in node.orelse:
                    walk(stmt, depth + 1)
            return
        if isinstance(node, ast.ExceptHandler):
            score += 1 + depth
            max_depth = max(max_depth, depth + 1)
            for stmt in node.body:
                walk(stmt, depth + 1)
            return
        if isinstance(node, ast.IfExp):
            score += 1 + depth
            max_depth = max(max_depth, depth + 1)
            score += bool_sequences(node.test)
            for child in (node.body, node.orelse):
                walk(child, depth + 1)
            return
        if isinstance(node, ast.Lambda):
            for child in ast.iter_child_nodes(node):
                walk(child, depth + 1)
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == fn_name:
                score += 1
            elif isinstance(node.func, ast.Attribute) and node.func.attr == fn_name:
                score += 1
        if isinstance(node, ast.BoolOp):
            score += bool_sequences(node)
            for v in node.values:
                if not isinstance(v, ast.BoolOp):
                    walk(v, depth)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, depth)

    for stmt in fn_node.body:
        walk(stmt, 0)
    return score, max_depth


def _analyze_function(file_rel, node, qualname, kind):
    cc, branches = _count_cyclomatic_and_branches(node)
    cog, nesting = _cognitive_and_nesting(node)
    hal = _halstead(node)
    params = (len(node.args.posonlyargs) + len(node.args.args)
              + len(node.args.kwonlyargs)
              + int(bool(node.args.vararg)) + int(bool(node.args.kwarg)))
    end_line = node.end_lineno or node.lineno
    sloc = max(1, end_line - node.lineno + 1)
    return {
        "file": file_rel,
        "line": node.lineno,
        "end_line": end_line,
        "name": qualname,
        "kind": kind,
        "params": params,
        "sloc": sloc,
        "cyclomatic": cc,
        "cognitive": cog,
        "max_nesting": nesting,
        "halstead_volume": hal["volume"],
        "risk": _risk_band(cc),
        "branches": branches,
    }


def _collect_imports(tree, local_roots, sibling_roots=()):
    stdlib_names = set(sys.stdlib_module_names)
    ext, std, loc = set(), set(), set()
    total = 0
    local_all = local_roots | set(sibling_roots)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                total += 1
                top = alias.name.split(".")[0]
                if top in local_all:
                    loc.add(alias.name)
                elif top in stdlib_names:
                    std.add(top)
                else:
                    ext.add(top)
        elif isinstance(node, ast.ImportFrom):
            for _ in node.names:
                total += 1
            if node.level > 0:
                loc.add("." * node.level + (node.module or ""))
            elif node.module:
                top = node.module.split(".")[0]
                if top in local_all:
                    loc.add(node.module)
                elif top in stdlib_names:
                    std.add(top)
                else:
                    ext.add(top)
    return total, sorted(std), sorted(ext), sorted(loc)


def _find_cycles(graph):
    cycles = []
    seen_canonical = set()
    color = {}
    path = []

    def dfs(u):
        color[u] = 1
        path.append(u)
        for v in sorted(graph.get(u, ())):
            if color.get(v) == 1:
                idx = path.index(v)
                cyc = path[idx:]
                canon = min(tuple(cyc[i:] + cyc[:i]) for i in range(len(cyc)))
                if canon not in seen_canonical:
                    seen_canonical.add(canon)
                    cycles.append(list(canon) + [canon[0]])
            elif color.get(v, 0) == 0 and v in graph:
                dfs(v)
        path.pop()
        color[u] = 2

    for node in sorted(graph):
        if color.get(node, 0) == 0:
            dfs(node)
    return cycles


def _python_files(target):
    target = Path(target).resolve()
    if target.is_file() and target.suffix == ".py":
        return target.parent, [target]
    if not target.is_dir():
        raise ValueError(f"Expected a Python file or directory: {target}")
    files = []
    for directory, folders, names in os.walk(target):
        base = Path(directory)
        folders[:] = sorted(d for d in folders if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            if name.endswith(".py"):
                p = base / name
                if not p.is_symlink():
                    files.append(p)
    return target, files


def _module_name(root, file_path):
    rel = file_path.relative_to(root).as_posix()
    if rel.startswith("src/"):
        rel = rel[4:]
    return rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def analyze_project(target, *, top=15):
    """Analyze a Python file or project directory statically and return total + detailed complexity."""
    root, py_files = _python_files(target)
    if not py_files:
        raise ValueError(f"No Python files found under {target}")

    local_roots = set()
    for base in (root, root / "src"):
        if base.is_dir():
            for entry in base.iterdir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                if entry.suffix == ".py":
                    local_roots.add(entry.stem)
                elif entry.is_dir() and any(entry.glob("*.py")):
                    local_roots.add(entry.name)

    sibling_cache = {}
    dir_names = {f.parent for f in py_files}
    for d in dir_names:
        names = set()
        for entry in d.iterdir():
            if entry.name in SKIP_DIRS or entry.name.startswith("."):
                continue
            if entry.suffix == ".py" and entry.stem != "__init__":
                names.add(entry.stem)
            elif entry.is_dir() and any(entry.glob("*.py")):
                names.add(entry.name)
        sibling_cache[d] = names

    module_set = {_module_name(root, f) for f in py_files}
    local_graph = defaultdict(set)
    ext_usage = defaultdict(set)

    file_reports = []
    all_functions = []
    unparsed = []
    tot_lines = tot_sloc = tot_blank = tot_comments = tot_docs = 0
    tot_classes = tot_funcs = tot_async = tot_methods = 0
    tot_imports = 0
    tot_std, tot_ext, tot_loc = set(), set(), set()

    for file_path in py_files:
        rel = file_path.relative_to(root).as_posix()
        mod_name = _module_name(root, file_path)
        try:
            raw = file_path.read_bytes()
            tree = ast.parse(raw, filename=rel)
        except (OSError, ValueError, SyntaxError, RecursionError) as exc:
            msg = f"{type(exc).__name__}: {getattr(exc, 'msg', str(exc))}"
            unparsed.append({"file": rel, "error": msg})
            file_reports.append({"file": rel, "error": msg})
            continue

        lines, sloc, blank, comments, docs = _line_counts(raw)
        tot_lines += lines
        tot_sloc += sloc
        tot_blank += blank
        tot_comments += comments
        tot_docs += docs

        fn_rows = []
        classes = 0

        def walk_defs(body, prefix=None, in_class=False):
            nonlocal classes, tot_classes, tot_funcs, tot_async, tot_methods
            for node in body:
                if isinstance(node, ast.ClassDef):
                    classes += 1
                    tot_classes += 1
                    qname = f"{prefix}.{node.name}" if prefix else node.name
                    walk_defs(node.body, qname, in_class=True)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    is_async = isinstance(node, ast.AsyncFunctionDef)
                    kind = ("async_method" if is_async else "method") if in_class else (
                        "async_function" if is_async else "function")
                    if in_class:
                        tot_methods += 1
                    elif is_async:
                        tot_async += 1
                    else:
                        tot_funcs += 1
                    qname = f"{prefix}.{node.name}" if prefix else node.name
                    fn_rows.append(_analyze_function(rel, node, qname, kind))
                    walk_defs(node.body, qname, in_class=False)

        walk_defs(tree.body)
        all_functions.extend(fn_rows)

        mod_cc, _ = _count_cyclomatic_and_branches(tree)
        total_cc = mod_cc + sum(f["cyclomatic"] for f in fn_rows)
        max_cc = max([mod_cc] + [f["cyclomatic"] for f in fn_rows])
        total_cog = sum(f["cognitive"] for f in fn_rows)
        max_cog = max((f["cognitive"] for f in fn_rows), default=0)
        max_nest = max((f["max_nesting"] for f in fn_rows), default=0)
        hal = _halstead(tree)
        mi = _maintainability_index(hal["volume"], total_cc, sloc)

        sibling_roots = sibling_cache.get(file_path.parent, set())
        imp_total, std_imps, ext_imps, loc_imps = _collect_imports(tree, local_roots, sibling_roots)
        tot_imports += imp_total
        tot_std.update(std_imps)
        tot_ext.update(ext_imps)
        tot_loc.update(loc_imps)
        for pkg in ext_imps:
            ext_usage[pkg].add(rel)

        # Build resolved local import edges for coupling & cycle detection
        pkg_parts = mod_name.split(".")
        if not rel.endswith("/__init__.py") and rel != "__init__.py":
            pkg_parts = pkg_parts[:-1]
        pkg_prefix = ".".join(pkg_parts)
        for target_imp in loc_imps:
            if target_imp.startswith("."):
                level = len(target_imp) - len(target_imp.lstrip("."))
                rest = target_imp.lstrip(".")
                base_parts = pkg_parts[:max(0, len(pkg_parts) - (level - 1))]
                resolved = ".".join([*base_parts, *([rest] if rest else [])])
                candidates = (resolved, ".".join(resolved.split(".")[:-1]))
            else:
                sib_resolved = f"{pkg_prefix}.{target_imp}" if pkg_prefix else target_imp
                candidates = (
                    target_imp,
                    ".".join(target_imp.split(".")[:-1]),
                    sib_resolved,
                    ".".join(sib_resolved.split(".")[:-1]),
                )
            for cand in candidates:
                if cand and cand != mod_name and cand in module_set:
                    local_graph[mod_name].add(cand)
                    break

        file_reports.append({
            "file": rel,
            "module": mod_name,
            "total_lines": lines,
            "sloc": sloc,
            "blank_lines": blank,
            "comment_lines": comments,
            "docstring_lines": docs,
            "classes": classes,
            "functions": len(fn_rows),
            "total_cyclomatic": total_cc,
            "max_cyclomatic": max_cc,
            "total_cognitive": total_cog,
            "max_cognitive": max_cog,
            "max_nesting": max_nest,
            "halstead": hal,
            "maintainability_index": mi,
            "grade": _grade(mi),
            "imports": {"total": imp_total, "stdlib": std_imps, "external": ext_imps, "local": loc_imps},
        })

    cc_values = [f["cyclomatic"] for f in all_functions]
    cog_values = [f["cognitive"] for f in all_functions]
    nest_values = [f["max_nesting"] for f in all_functions]
    mi_values = [f["maintainability_index"] for f in file_reports if "maintainability_index" in f]
    risk_dist = Counter(f["risk"] for f in all_functions)
    parsed_files = [f for f in file_reports if "error" not in f]
    tot_hal_vol = round(sum(f["halstead"]["volume"] for f in parsed_files), 2)
    tot_hal_eff = round(sum(f["halstead"]["effort"] for f in parsed_files), 2)
    tot_hal_bugs = round(sum(f["halstead"]["estimated_bugs"] for f in parsed_files), 4)
    avg_mi = round(statistics.mean(mi_values), 1) if mi_values else 100.0

    # Coupling stats
    fan_in = Counter()
    for src_mod, targets in local_graph.items():
        for t in targets:
            fan_in[t] += 1
    cycles = _find_cycles(local_graph)
    coupling = sorted(
        (
            {
                "module": m,
                "fan_in": fan_in[m],
                "fan_out": len(local_graph.get(m, ())),
                "imports": sorted(local_graph.get(m, ())),
            }
            for m in module_set
            if fan_in[m] or local_graph.get(m)
        ),
        key=lambda r: (-(r["fan_in"] + r["fan_out"]), r["module"]),
    )

    hotspots = sorted(all_functions, key=lambda f: (-f["cognitive"], -f["cyclomatic"], -f["sloc"], f["file"], f["line"]))
    files_sorted = sorted(parsed_files, key=lambda f: (-f["total_cognitive"], -f["total_cyclomatic"], f["file"]))

    return {
        "schema": 1,
        "root": str(root),
        "totals": {
            "files_analyzed": len(parsed_files),
            "unparsed_files": len(unparsed),
            "total_lines": tot_lines,
            "sloc": tot_sloc,
            "blank_lines": tot_blank,
            "comment_lines": tot_comments,
            "docstring_lines": tot_docs,
            "classes": tot_classes,
            "functions_total": len(all_functions),
            "functions": tot_funcs,
            "async_functions": tot_async,
            "methods": tot_methods,
            "cyclomatic": {
                "total": sum(cc_values),
                "average": round(statistics.mean(cc_values), 2) if cc_values else 0.0,
                "median": round(statistics.median(cc_values), 2) if cc_values else 0.0,
                "max": max(cc_values, default=0),
            },
            "cognitive": {
                "total": sum(cog_values),
                "average": round(statistics.mean(cog_values), 2) if cog_values else 0.0,
                "median": round(statistics.median(cog_values), 2) if cog_values else 0.0,
                "max": max(cog_values, default=0),
            },
            "nesting": {
                "average_max": round(statistics.mean(nest_values), 2) if nest_values else 0.0,
                "max": max(nest_values, default=0),
            },
            "halstead": {
                "total_volume": tot_hal_vol,
                "total_effort": tot_hal_eff,
                "estimated_bugs": tot_hal_bugs,
            },
            "maintainability_index": avg_mi,
            "grade": _grade(avg_mi),
            "risk_distribution": {k: risk_dist.get(k, 0) for k in ("low", "moderate", "high", "very_high")},
            "imports": {
                "total_statements": tot_imports,
                "unique_stdlib": len(tot_std),
                "unique_external": len(tot_ext),
                "unique_local": len(tot_loc),
                "circular_local_imports": len(cycles),
            },
        },
        "dependencies": {
            "external_packages": [
                {"name": pkg, "files": len(files), "locations": sorted(files)}
                for pkg, files in sorted(ext_usage.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            ],
            "circular_imports": cycles,
            "module_coupling": coupling[:top],
        },
        "hotspots": hotspots[:top],
        "files": files_sorted,
        "functions": hotspots,
        "unparsed_files": unparsed,
    }


def render_complexity(report, *, top=15):
    """Print a concise, detailed human-readable complexity report."""
    t = report["totals"]
    print(f"REKNIT Complexity | {report['root']}")
    print(f"Overall Grade: {t['grade']} (Maintainability Index: {t['maintainability_index']} / 100)")
    print(f"Files: {t['files_analyzed']} analyzed, {t['unparsed_files']} unparsed")
    print(f"Lines: {t['total_lines']} total | {t['sloc']} SLOC | {t['comment_lines']} comments | "
          f"{t['docstring_lines']} docstrings | {t['blank_lines']} blank")
    print(f"Symbols: {t['classes']} classes | {t['functions_total']} callables "
          f"({t['functions']} funcs, {t['async_functions']} async, {t['methods']} methods)")
    cc, cog, nest = t["cyclomatic"], t["cognitive"], t["nesting"]
    print(f"Cyclomatic: total={cc['total']} avg={cc['average']} median={cc['median']} max={cc['max']}")
    print(f"Cognitive:  total={cog['total']} avg={cog['average']} median={cog['median']} max={cog['max']}")
    print(f"Nesting:    avg_max={nest['average_max']} max={nest['max']}")
    hal = t["halstead"]
    print(f"Halstead:   volume={hal['total_volume']} effort={hal['total_effort']} est_bugs={hal['estimated_bugs']}")
    rd = t["risk_distribution"]
    print(f"Risk bands: low={rd['low']} moderate={rd['moderate']} high={rd['high']} very_high={rd['very_high']}")
    imp = t["imports"]
    print(f"Imports:    {imp['total_statements']} total | {imp['unique_external']} external | "
          f"{imp['unique_stdlib']} stdlib | {imp['circular_local_imports']} circular cycle(s)")
    if report["dependencies"]["circular_imports"]:
        print("\nCircular local imports:")
        for cyc in report["dependencies"]["circular_imports"]:
            print("  " + " -> ".join(cyc))
    print(f"\nTop {min(top, len(report['files']))} complex files:")
    for f in report["files"][:top]:
        print(f"  [{f['grade']} MI={f['maintainability_index']:4.1f}] {f['file']}  "
              f"sloc={f['sloc']} cc={f['total_cyclomatic']}(max {f['max_cyclomatic']}) "
              f"cog={f['total_cognitive']}(max {f['max_cognitive']}) nest={f['max_nesting']}")
    print(f"\nTop {min(top, len(report['hotspots']))} function hotspots:")
    for h in report["hotspots"][:top]:
        print(f"  [{h['risk']:9s}] {h['file']}:{h['line']} {h['name']}  "
              f"cc={h['cyclomatic']} cog={h['cognitive']} nest={h['max_nesting']} params={h['params']} sloc={h['sloc']}")
    if report["dependencies"]["external_packages"]:
        print("\nExternal package coupling (top 15):")
        for pkg in report["dependencies"]["external_packages"][:15]:
            print(f"  {pkg['name']}: {pkg['files']} file(s)")
    if report["unparsed_files"]:
        print("\nUnparsed files:")
        for u in report["unparsed_files"]:
            print(f"  {u['file']}: {u['error']}")
