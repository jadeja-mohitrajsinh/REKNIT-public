"""Choose an existing pytest node using source imports and asserted behavior."""
import ast
import hashlib
from pathlib import Path

from .models import ProbeCandidate
from .pytest_operation import SCRIPT


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (n.name for n in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
            yield from (node.module + "." + n.name for n in node.names)


def application_tests(root, paths, changed, aliases):
    consumers = set()
    tests = []
    for path in paths:
        try:
            tree = ast.parse((root / path).read_bytes())
        except (SyntaxError, ValueError, OSError):
            continue
        dependencies = set(_imports(tree))
        file = Path(path)
        if file.name.startswith("test_") or file.name.endswith("_test.py") or file.name == "tests.py":
            tests.append((path, tree, dependencies))
        elif any(name.split(".")[0].lower() in aliases for name in dependencies):
            module = ".".join(file.with_suffix("").parts).removeprefix("src.").removesuffix(".__init__")
            consumers.add(module)
    ranked = []
    for path, tree, imports in tests:
        direct = {name for name in imports if name.split(".")[0].lower() in aliases}
        related = {mod for mod in consumers if any(i == mod or i.startswith(mod + ".") for i in imports)}
        for parent in [tree, *(n for n in tree.body if isinstance(n, ast.ClassDef))]:
            for fn in parent.body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test"):
                    continue
                names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
                assertions = sum(isinstance(n, ast.Assert) or
                    (isinstance(n, ast.Attribute) and (n.attr.startswith("assert") or n.attr == "raises"))
                    for n in ast.walk(fn))
                prefix = parent.name + "::" if isinstance(parent, ast.ClassDef) else ""
                nodeid = f"{path}::{prefix}{fn.name}"
                hits = sorted(i for i in direct | related if i.split(".")[-1] in names)
                score = 150 + 20 * bool(related or direct) + 10 * bool(hits) + min(3, assertions)
                ranked.append((-score, nodeid, path, fn.lineno, sorted(related | direct)))
    if not ranked:
        return None
    negscore, nodeid, path, line, links = min(ranked)
    reason = "Test module imports " + ", ".join(links) if links else "Fallback to an existing application test ranked by assertions."
    if links and sum(candidate[2] == path for candidate in ranked) > 1:
        nodeid = path
        reason += ". Run this module to cover sibling invocations and assertions."
    return ProbeCandidate(
        "app-test-" + hashlib.sha256((changed + nodeid).encode()).hexdigest()[:16],
        "application_test", nodeid, ("python", "-c", SCRIPT, nodeid),
        (path,), (), changed, "test-import" if links else "suite-fallback", reason,
        ({"path": path, "line": line, "imports": links},) if links else (),
        "medium" if links else "low", 8, -negscore,
    )
