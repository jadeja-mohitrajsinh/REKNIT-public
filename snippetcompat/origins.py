"""Attribute call receivers without executing code. Attribution is not a signature check."""
import ast
import builtins
import sys

SCOPE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
         ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def scope_nodes(scope):
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, SCOPE):
            stack.extend(ast.iter_child_nodes(node))


def call_origins(tree, local):
    """Return origin, reason and optional unambiguous constructor for each call."""
    result, methods = {}, {}
    unknown = ("unresolved", "unknown_receiver", None)
    mutated = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            base = node.value
            while isinstance(base, ast.Attribute):
                base = base.value
            if isinstance(base, ast.Name):
                mutated.add(base.id)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in {"setattr", "delattr"} and node.args and isinstance(node.args[0], ast.Name)):
            mutated.add(node.args[0].id)

    def walk(scope, inherited):
        nodes = list(scope_nodes(scope))
        names = dict(inherited)
        bindings, writes = {}, {}

        def bind(name, value):
            if name:
                writes[name] = writes.get(name, 0) + 1
                bindings[name] = value if writes[name] == 1 else unknown

        for node in nodes:
            if isinstance(node, (ast.ImportFrom, ast.Import)):
                for item in node.names:
                    if isinstance(node, ast.Import):
                        name = item.asname or item.name.partition(".")[0]
                        symbol = item.name if item.asname else name
                    else:
                        name = item.asname or item.name
                        symbol = "" if node.level else f"{node.module}.{item.name}"
                    top = symbol.partition(".")[0]
                    if not top or top in local:
                        origin = "local"
                    elif top in sys.stdlib_module_names:
                        origin = "stdlib"
                    else:
                        origin = "dependency"
                    bind(name, (origin, "indirect_import", symbol))
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                bind(node.name, ("local", "local_definition", None))
            elif isinstance(node, ast.arg):
                bind(node.arg, unknown)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                bind(node.id, unknown)
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
                bind(node.name, unknown)
        names.update(bindings)
        if "*" in names:
            names = {k: unknown for k in names}

        def origin(expr):
            if isinstance(expr, ast.Name):
                if expr.id in names:
                    return names[expr.id]
                if expr.id in vars(builtins):
                    return "builtin", "builtin", None
                return unknown
            if isinstance(expr, (ast.List, ast.Dict, ast.Constant, ast.ListComp, ast.Tuple,
                                 ast.DictComp, ast.Set, ast.SetComp)):
                return "builtin", "literal_receiver", None
            if isinstance(expr, (ast.Call, ast.Subscript)):
                kind, _, _ = origin(expr.func if isinstance(expr, ast.Call) else expr.value)
                return kind, "result_receiver", None
            if isinstance(expr, ast.Attribute):
                kind, reason, symbol = origin(expr.value)
                if reason == "instance_method":
                    return kind, "chained_method", None
                return kind, reason, (symbol + "." + expr.attr if symbol else None)
            return unknown

        # Propagate type-annotated parameters and single unconditional assignments.
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in scope.args.posonlyargs + scope.args.args + scope.args.kwonlyargs:
                if arg.annotation and writes.get(arg.arg, 0) <= 1 and arg.arg not in mutated:
                    kind, reason, symbol = origin(arg.annotation)
                    if kind == "dependency" and reason == "indirect_import" and symbol:
                        names[arg.arg] = kind, "instance_method", (symbol, arg.lineno - 1)
        body = getattr(scope, "body", [])
        for stmt in body if isinstance(body, list) else []:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and writes.get(stmt.target.id) == 1:
                kind, reason, symbol = origin(stmt.annotation)
                if kind == "dependency" and reason == "indirect_import" and symbol:
                    names[stmt.target.id] = kind, "instance_method", (symbol, stmt.lineno)
                continue
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                continue
            target, value = stmt.targets[0], stmt.value
            if not isinstance(target, ast.Name) or writes.get(target.id) != 1:
                continue
            if isinstance(value, ast.Call):
                kind, reason, symbol = origin(value.func)
                if kind == "dependency" and reason == "indirect_import" and symbol:
                    names[target.id] = kind, "instance_method", (symbol, stmt.lineno)
                elif kind == "stdlib":
                    names[target.id] = kind, "stdlib_result", None
                elif kind == "builtin" and isinstance(value.func, ast.Name) and value.func.id in {
                        "input", "str", "list", "dict", "tuple", "set", "int", "bytes"}:
                    names[target.id] = kind, "builtin_result", None
            elif origin(value)[0] == "builtin" and not isinstance(value, ast.Name):
                names[target.id] = "builtin", "literal_receiver", None

        for node in nodes:
            if isinstance(node, ast.Call):
                kind, reason, _ = origin(node.func)
                result[node] = (kind, reason)
                base, path = node.func, []
                while isinstance(base, ast.Attribute):
                    path.append(base.attr)
                    base = base.value
                if path and isinstance(base, ast.Name):
                    _, how, receiver = names.get(base.id, unknown)
                    if how == "instance_method" and receiver[1] < node.lineno and base.id not in mutated:
                        methods[node] = receiver[0], list(reversed(path))
            elif isinstance(node, SCOPE):
                walk(node, names)
    walk(tree, {})
    return result, methods


def inventory(name, origins, rows, key):
    records = []
    for call, (kind, reason) in origins.items():
        row = rows.get(call)
        if row:
            kind = "dependency"
            verdict = row[key]
            if verdict["status"] == "Unknown":
                reason = verdict["detail"] if verdict["reason"] == "insufficient_evidence" else verdict["reason"]
                state = "unknown"
            else:
                state, reason = "checked", verdict["reason"]
        else:
            state = "outside_scope"
        records.append({"file": name, "line": call.lineno, "column": call.col_offset + 1,
                        "origin": kind, "state": state, "reason": reason})
    return sorted(records, key=lambda row: (row["line"], row["column"]))
