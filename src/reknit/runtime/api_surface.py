"""Generate a package API check from direct imports and attribute reads."""
import ast
import json
from pathlib import Path

from .models import ProbeCandidate


def api_surface_probe(root: Path, dependency: str, aliases: set[str], paths):
    refs = {}
    for path in sorted(set(paths)):
        try:
            tree = ast.parse((root / path).read_bytes())
        except (OSError, SyntaxError, ValueError):
            continue
        imports = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    module = alias.name if alias.asname else alias.name.split(".")[0]
                    if module.split(".")[0].lower() in aliases:
                        imports[alias.asname or module] = (module, "")
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                if node.module.split(".")[0].lower() in aliases:
                    for alias in node.names:
                        if alias.name != "*":
                            imports[alias.asname or alias.name] = (node.module, alias.name)
                            refs.setdefault((node.module, alias.name, ""), (path, node.lineno))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name):
                binding = imports.get(node.value.id)
                if binding:
                    refs.setdefault((*binding, node.attr), (path, node.lineno))
    if not refs:
        return None
    keys = sorted(refs)[:128]
    script = """import importlib,json,sys
missing=[]
for module,name,attr in json.loads(sys.argv[1]):
    obj=importlib.import_module(module)
    if name:
        try: obj=getattr(obj,name)
        except AttributeError:
            try: obj=importlib.import_module(module+'.'+name)
            except ModuleNotFoundError as e:
                if e.name != module+'.'+name: raise
                missing.append(module+'.'+name)
                continue
    if attr and not hasattr(obj,attr): missing.append('.'.join(filter(None,[module,name,attr])))
print(json.dumps({'missing':missing}))
sys.exit(bool(missing))
"""
    evidence = tuple(dict(path=refs[key][0], line=refs[key][1], api=".".join(filter(None,key))) for key in keys)
    return ProbeCandidate("api-surface-"+dependency, "api_surface", "Resolve imported APIs used by source",
        ("python","-I","-B","-c",script,json.dumps(keys)), tuple(sorted({r["path"] for r in evidence})),
        (), dependency, "imports", "Directly referenced package API names", evidence, "medium", 3, 135)
