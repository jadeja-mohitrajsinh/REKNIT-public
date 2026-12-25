"""Read installed Python source through distribution records. Never import scan targets."""
import ast
import importlib.util
import inspect
import sys
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from .core import finding


class Uncertain(Exception):
    """Static evidence is insufficient for this symbol."""


@dataclass
class Source:
    package: str
    version: str
    path: str
    tree: ast.Module

    def ref(self, node=None):
        return {"package": self.package, "version": self.version, "path": self.path,
                "line": getattr(node, "lineno", None)}


def import_path(node, module, path):
    if not node.level:
        return node.module
    parent = module if path.endswith("/__init__.py") else module.rpartition(".")[0]
    try:
        return importlib.util.resolve_name("." * node.level + (node.module or ""), parent)
    except (ImportError, ValueError) as exc:
        raise Uncertain("Cannot resolve relative import.") from exc


def literal_exports(tree):
    # Some SDKs publish a fixed name list only at runtime, with an empty
    # TYPE_CHECKING branch. Accept just that narrow shape, never eval the module.
    lists = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, (ast.List, ast.Tuple)) and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.value.elts)):
            lists[node.targets[0].id] = {e.value for e in node.value.elts}
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
                and len(node.orelse) == 1 and len(node.body) == 1 and isinstance(node.body[0], ast.AnnAssign)
                and isinstance(node.body[0].target, ast.Name) and node.body[0].target.id == "__all__"
                and isinstance(node.body[0].value, ast.List) and not node.body[0].value.elts
                and any(isinstance(n, ast.ImportFrom) and n.module == "typing" and any(
                    a.name == "TYPE_CHECKING" and not a.asname for a in n.names) for n in tree.body)):
            stmt = node.orelse[0]
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "__all__"
                    and isinstance(stmt.value, ast.Name)):
                refs = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == stmt.value.id]
                if all(isinstance(n.ctx, ast.Store) or n is stmt.value or
                       any(isinstance(f, ast.For) and f.iter is n for f in tree.body) for n in refs):
                    return lists.get(stmt.value.id)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__"
                                                for t in node.targets):
            if isinstance(node.value, (ast.Tuple, ast.List)) and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.value.elts):
                return {e.value for e in node.value.elts}
    if all(isinstance(n, ast.ImportFrom) and all(a.name != "*" for a in n.names)
           for n in tree.body):
        return {a.asname or a.name for n in tree.body for a in n.names
                if not (a.asname or a.name).startswith("_")}
    return None


def site_packages(venv):
    venv = Path(venv).resolve()
    sites = [p for p in (venv / "Lib/site-packages", *venv.glob("lib/python*/site-packages"))
             if p.is_dir()]
    if len(sites) != 1 or not (venv / "pyvenv.cfg").is_file():
        raise ValueError(f"Expected a virtual environment with one site-packages folder: {venv}")
    return sites[0]


class Environment:
    def __init__(self, venv=None):
        if venv is None:
            self.label = sys.executable
            packages = distributions()
        else:
            venv = Path(venv).resolve()
            self.label = str(venv)
            packages = distributions(path=[str(site_packages(venv))])
        self.modules = {}
        self.cache = {}
        self.import_errors = {}
        self.symbols = {}
        self.packages = {}
        self.requires = {}
        self.module_packages = {}
        for dist in packages:
            pkg_name = canonicalize_name(dist.metadata["Name"])
            self.packages[pkg_name] = dist.version
            reqs = self.requires.setdefault(pkg_name, set())
            for raw in dist.requires or ():
                try:
                    reqs.add(canonicalize_name(Requirement(raw).name))
                except InvalidRequirement:
                    continue
            for file in dist.files or ():
                path = file.as_posix()
                if not path.endswith(".py") or not all(
                        p.isidentifier() for p in path[:-3].split("/")):
                    continue
                module = path[:-3].removesuffix("/__init__").replace("/", ".")
                self.modules.setdefault(module, {})[Path(dist.locate_file(file))] = (dist, path)
                self.module_packages.setdefault(module.partition(".")[0], set()).add(pkg_name)

    def source(self, module):
        if module not in self.cache:
            paths = self.modules.get(module, {})
            if len(paths) != 1:
                raise Uncertain(f"No unique installed Python source for {module}. Check the environment.")
            location, (dist, path) = next(iter(paths.items()))
            try:
                tree = ast.parse(location.read_bytes(), filename=path)
            except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError) as exc:
                raise Uncertain(f"Cannot parse installed source {path}.") from exc
            self.cache[module] = Source(dist.metadata["Name"], dist.version, path, tree)
        return self.cache[module]

    def broken_import(self, src, *, follow_relative=True):
        """Look for a statically absent external name directly required by this file.

        Skip guarded imports and unresolved exports. This is a search for evidence
        of a failure, never a verdict that an import will run successfully.
        """
        key = src.path, follow_relative
        if key in self.import_errors:
            return self.import_errors[key]
        for node in src.tree.body:
            if not isinstance(node, ast.ImportFrom) or node.level or node.module not in self.modules:
                continue
            if node.module.partition(".")[0] == src.path.split("/")[0]:
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                try:
                    dependency, target = self.lookup(node.module, alias.name)
                except Uncertain:
                    continue
                if target is None:
                    detail = f"{src.path} imports {alias.name} from {node.module}, which has no such export."
                    result = finding("Import missing", detail, "downstream_import",
                                     [src.ref(alias), dependency.ref()])
                    self.import_errors[key] = result
                    return result
        if follow_relative:
            # A class module can itself unconditionally import a sibling which
            # depends on a removed name. Bound this walk to one internal edge.
            module = src.path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
            visited = set()
            for node in src.tree.body:
                if not isinstance(node, ast.ImportFrom) or not node.level or not node.module:
                    continue
                try:
                    sibling = self.source(import_path(node, module, src.path))
                except Uncertain:
                    continue
                if sibling.path in visited or sibling.package != src.package:
                    continue
                visited.add(sibling.path)
                problem = self.broken_import(sibling, follow_relative=False)
                if problem:
                    result = {**problem, "evidence": [src.ref(node), *problem["evidence"]]}
                    self.import_errors[key] = result
                    return result
        self.import_errors[key] = None
        return None

    def lookup(self, module, name, depth=0):
        """Resolve a public name to a definition or an absent name in a static module."""
        if depth > 6:
            raise Uncertain("Re-export chain is cyclic or too deep.")
        if (module, name) not in self.symbols:
            self.symbols[module, name] = self._resolve(module, name, depth)
        return self.symbols[module, name]

    def _resolve(self, module, name, depth):
        src = self.source(module)
        bindings = []
        for node in src.tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == name:
                    bindings.append((src, node))
            elif isinstance(node, ast.ImportFrom):
                target = import_path(node, module, src.path)
                for alias in node.names:
                    if alias.name == "*":
                        exports = literal_exports(self.source(target).tree)
                        if exports is None:
                            raise Uncertain("Wildcard re-export has no literal __all__.")
                        if name in exports:
                            bindings.append(self.lookup(target, name, depth + 1))
                    elif (alias.asname or alias.name) == name:
                        if target + "." + alias.name in self.modules:
                            bindings.append((src, node))
                        else:
                            bindings.append(self.lookup(target, alias.name, depth + 1))
            elif isinstance(node, ast.Import):
                if any((a.asname or a.name.split(".")[0]) == name for a in node.names):
                    bindings.append((src, node))
            elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                       for t in node.targets):
                bindings.append((src, node))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
                if node.value is None:
                    raise Uncertain("Annotation alone does not establish a binding.")
                bindings.append((src, node))
            elif any((isinstance(item, ast.Name) and item.id == name and isinstance(item.ctx, (ast.Store, ast.Del)))
                     or (isinstance(item, ast.alias) and (item.asname or item.name) in (name, "*"))
                     or (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and item.name == name)
                     for item in ast.walk(node)):
                raise Uncertain("Conditional or dynamic binding.")
        # Repeating the same re-export through two modules is unambiguous.
        if bindings and all(s is bindings[0][0] and t is bindings[0][1] for s, t in bindings):
            return bindings[0]
        if len(bindings) > 1:
            non_overloads = [(s, n) for s, n in bindings if not is_overload(n)]
            if (non_overloads and all(s is non_overloads[0][0] and t is non_overloads[0][1] for s, t in non_overloads)
                    and not has_variadic_args(non_overloads[0][1])):
                return non_overloads[0]
        if bindings:
            raise Uncertain("Multiple definitions or overloads.")
        if module + "." + name in self.modules:
            return self.source(module + "." + name), ast.Module(body=[], type_ignores=[])
        if name.startswith("__") or any(
                isinstance(n, ast.Name) and n.id in {"exec", "globals", "setattr", "__getattr__"}
                or isinstance(n, ast.FunctionDef) and n.name == "__getattr__"
                for n in ast.walk(src.tree)):
            raise Uncertain("Dynamic module exports cannot be excluded.")
        if src.path.endswith("/__init__.py"):
            raise Uncertain("Package may supply a submodule or lazy export.")
        return src, None


SAFE_DECORATORS = {
    "staticmethod", "classmethod", "cache", "lru_cache",
    "functools.cache", "functools.lru_cache",
    "contextmanager", "asynccontextmanager",
    "contextlib.contextmanager", "contextlib.asynccontextmanager",
}


def _decorator_name(dec):
    if isinstance(dec, ast.Call):
        dec = dec.func
    if isinstance(dec, ast.Name):
        return dec.id
    if isinstance(dec, ast.Attribute) and isinstance(dec.value, ast.Name):
        return f"{dec.value.id}.{dec.attr}"
    return None


def is_overload(node):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    return any(_decorator_name(d) in {"overload", "typing.overload", "typing_extensions.overload"}
               for d in node.decorator_list)


def has_variadic_args(node):
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and bool(node.args.vararg or node.args.kwarg)


def _is_safe_decorated(node):
    names = [_decorator_name(d) for d in node.decorator_list]
    return all(n in SAFE_DECORATORS for n in names), names


def resolve_bases(env, src, cls, depth=0):
    """Yield (src, ClassDef) for cls and its statically resolvable base classes."""
    yield src, cls
    if depth >= 6 or not isinstance(cls, ast.ClassDef):
        return
    module = src.path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    for base in cls.bases:
        target = None
        if isinstance(base, ast.Name):
            same = [b for b in src.tree.body if isinstance(b, ast.ClassDef) and b.name == base.id]
            if len(same) == 1:
                target = (src, same[0])
            else:
                try:
                    target = env.lookup(module, base.id)
                except Uncertain:
                    target = None
        elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            alias = base.value.id
            mods = [import_path(n, module, src.path)
                    for n in src.tree.body if isinstance(n, ast.ImportFrom)
                    for a in n.names if (a.asname or a.name) == alias]
            if len(mods) == 1:
                try:
                    target = env.lookup(mods[0], base.attr)
                except Uncertain:
                    target = None
        if target and isinstance(target[1], ast.ClassDef):
            yield from resolve_bases(env, target[0], target[1], depth + 1)


def constructor(node, env=None, src=None):
    if isinstance(node, ast.ClassDef):
        if node.decorator_list or node.keywords:
            raise Uncertain("Constructor is inherited, decorated or dynamic.")
        methods = [m for m in node.body if isinstance(m, ast.FunctionDef) and m.name == "__init__"]
        if not methods and env is not None and src is not None:
            for b_src, b_cls in resolve_bases(env, src, node):
                if b_cls is node:
                    continue
                if any(isinstance(m, ast.FunctionDef) and m.name == "__new__" for m in b_cls.body):
                    raise Uncertain("Constructor is inherited, decorated or dynamic.")
                b_methods = [m for m in b_cls.body if isinstance(m, ast.FunctionDef) and m.name == "__init__"]
                if len(b_methods) == 1 and not b_cls.decorator_list and not b_cls.keywords:
                    src, node, methods = b_src, b_cls, b_methods
                    break
        if len(methods) != 1:
            raise Uncertain("Constructor is inherited, decorated or dynamic.")
        node = methods[0]
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise Uncertain("No unambiguous, undecorated signature.")
    if node.decorator_list:
        safe, _ = _is_safe_decorated(node)
        if not safe:
            raise Uncertain("No unambiguous, undecorated signature.")
    return node


def check_keywords(src, node, names, *, data_kwargs=False, env=None):
    func = constructor(node, env=env, src=src)
    args = func.args
    accepted = {a.arg for a in args.args + args.kwonlyargs}
    _, decs = _is_safe_decorated(func)
    is_bound = isinstance(node, ast.ClassDef) or ("classmethod" in decs)
    if is_bound and not args.posonlyargs and args.args:
        accepted.discard(args.args[0].arg)
    unsupported = sorted(names - accepted)
    refs = [src.ref(func)]
    if unsupported and not (data_kwargs and args.kwarg):
        if args.kwarg:
            return finding("Unknown", "Cannot trace parameters captured by **kwargs.",
                           "variadic_signature", refs)
        return {**finding("Signature rejects", "Unexpected keyword: " + ", ".join(unsupported),
                          "unexpected_keyword", refs), "keywords": unsupported}
    return finding("Keywords accepted", "The explicit keyword names match the signature.",
                   "keywords_present", refs)


def check_call(src, node, call, *, bound=False, data_kwargs=False, env=None):
    """Bind placeholders so neither default expressions nor argument values are evaluated."""
    if isinstance(node, ast.ClassDef) and not node.decorator_list and not node.keywords:
        # Walk MRO bases when the class defines no custom __init__ or __new__.
        if not any(getattr(member, "name", "") in {"__new__", "__init__"} or
                   (isinstance(member, ast.Name) and member.id in {"__init__", "__new__"})
                   for member in ast.walk(node)):
            if env is not None:
                for b_src, b_cls in resolve_bases(env, src, node):
                    if b_cls is not node and any(isinstance(m, ast.FunctionDef) and m.name == "__init__" for m in b_cls.body):
                        src, node = b_src, b_cls
                        break
            elif len(node.bases) == 1 and isinstance(node.bases[0], ast.Name):
                bases = [b for b in src.tree.body if isinstance(b, ast.ClassDef)
                         and b.name == node.bases[0].id and b.lineno < node.lineno]
                if len(bases) == 1:
                    node = bases[0]
    names = {k.arg for k in call.keywords}
    result = check_keywords(src, node, names, data_kwargs=data_kwargs, env=env)
    if result["status"] != "Keywords accepted":
        return result
    func = constructor(node, env=env, src=src)
    _, decs = _is_safe_decorated(func)
    if "staticmethod" in decs:
        bound = False
    elif "classmethod" in decs:
        bound = True
    args = func.args
    param = inspect.Parameter
    params = []
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    for i, arg in enumerate(positional):
        kind = param.POSITIONAL_ONLY if i < len(args.posonlyargs) else param.POSITIONAL_OR_KEYWORD
        params.append(param(arg.arg, kind, default=param.empty if i < required else None))
    if args.vararg:
        params.append(param(args.vararg.arg, param.VAR_POSITIONAL))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        params.append(param(arg.arg, param.KEYWORD_ONLY, default=param.empty if default is None else None))
    if args.kwarg:
        params.append(param(args.kwarg.arg, param.VAR_KEYWORD))
    count = len(call.args) + int(bound or isinstance(node, ast.ClassDef))
    try:
        if len(names) != len(call.keywords):
            raise TypeError("Repeated keyword argument")
        inspect.Signature(params).bind(*([None] * count), **dict.fromkeys(names))
    except TypeError as exc:
        return finding("Signature rejects", str(exc), "binding_failed", result["evidence"])
    except ValueError as exc:
        raise Uncertain("Cannot reconstruct this Python signature.") from exc
    return finding("Signature accepts", "Explicit arguments bind to this signature.",
                   "arguments_bound", result["evidence"])


def guarded_proxy(node, invocation, init, call):
    """Follow the reviewed Anthropic guard, distinguishing omitted, None and unknown."""
    public = constructor(node)
    defaults = dict(zip((arg.arg for arg in public.args.kwonlyargs), public.args.kw_defaults))
    forwarded = [kw for n in ast.walk(public) if isinstance(n, ast.Call)
                 and ast.unparse(n.func) == "super().__init__" for kw in n.keywords
                 if kw.arg == "proxies" and ast.unparse(kw.value) == "proxies"]
    writes = [n for n in ast.walk(init) if isinstance(n, ast.Assign)
              and ast.unparse(n) == "kwargs['proxies'] = proxies"]
    guards = [n for n in init.body if isinstance(n, ast.If)
              and ast.unparse(n.test) == "proxies is not None"]
    unpacked = [ast.unparse(k.value) for k in call.keywords if k.arg is None]
    if (unpacked != ["kwargs"] or len(forwarded) != 1 or len(writes) != 1 or len(guards) != 1
            or writes[0] not in guards[0].body or writes[0].lineno >= call.lineno):
        raise Uncertain("Cannot establish the proxy forwarding guard.")
    value = next((k.value for k in invocation.keywords if k.arg == "proxies"), defaults.get("proxies"))
    if isinstance(value, ast.Constant) and value.value is None:
        return None
    if isinstance(value, (ast.Constant, ast.Dict, ast.List, ast.Tuple)):
        return writes[0]
    raise Uncertain("The proxies argument may be None at runtime.")


def forwarded_call(env, src, node, invocation):
    """Two reviewed wrapper paths. Read the actual forwarded keyword, not just a version pair."""
    if not isinstance(node, ast.ClassDef):
        return None
    if (src.path, node.name) == ("starlette/testclient.py", "TestClient"):
        if not any(ast.unparse(base) == "httpx.Client" for base in node.bases):
            raise Uncertain("Unrecognized TestClient base.")
        caller, init, target, keyword = src, constructor(node), "super().__init__", "app"
    elif (src.path, node.name) == ("anthropic/_client.py", "Anthropic"):
        if any(k.arg == "http_client" for k in invocation.keywords):
            raise Uncertain("Custom HTTP client may bypass the default wrapper.")
        caller, sync = env.lookup("anthropic._base_client", "SyncAPIClient")
        init, target, keyword = constructor(sync), "SyncHttpxClientWrapper", "proxies"
        if caller.version not in {"0.39.0", "0.40.0"}:
            raise Uncertain("Unreviewed Anthropic default client forwarding.")
    else:
        return None
    calls = [n for n in ast.walk(init) if isinstance(n, ast.Call) and ast.unparse(n.func) == target]
    if len(calls) != 1:
        raise Uncertain("Forwarding path is dynamic or ambiguous.")
    call = calls[0]
    kw = next((k for k in call.keywords if k.arg == keyword), None)
    if any(k.arg is None for k in call.keywords):
        if keyword != "proxies" or caller.version != "0.40.0" or kw is not None:
            raise Uncertain("Cannot bind unpacked arguments to the HTTP client.")
        kw = guarded_proxy(node, invocation, init, call)
    if kw is None:
        return finding("Keyword omitted", f"{target} does not forward {keyword}=.",
                       "keyword_omitted", [caller.ref(call)])
    provider, client = env.lookup("httpx", "Client")
    result = check_keywords(provider, client, {keyword})
    result["evidence"].insert(0, caller.ref(kw))
    result["detail"] = f"{node.name} forwards {keyword}= to httpx.Client. " + result["detail"]
    return result
