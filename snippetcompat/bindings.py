"""Narrow source-backed checks for wrapped functions and package-created objects."""
import ast

from .installed_api import Uncertain, check_call, has_variadic_args, import_path, is_overload, resolve_bases


def method(cls, name, env=None, src=None):
    bases = list(resolve_bases(env, src, cls)) if (env is not None and src is not None) else [(src, cls)]
    for b_src, b_cls in bases:
        if not isinstance(b_cls, ast.ClassDef) or b_cls.decorator_list or b_cls.keywords:
            raise Uncertain("Dynamic receiver type.")
        if (any(isinstance(n, ast.FunctionDef) and n.name in {"__getattribute__", "__new__"} for n in b_cls.body)
                or any(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del))
                       for stmt in b_cls.body if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                       for n in ast.walk(stmt))):
            raise Uncertain("No unique method on the receiver class.")
        members = [n for n in b_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
        if len(members) > 1:
            concrete = [m for m in members if not is_overload(m)]
            if len(concrete) == 1 and not has_variadic_args(concrete[0]):
                members = concrete
        if len(members) > 1:
            raise Uncertain("No unique method on the receiver class.")
        if len(members) == 1:
            return (b_src, members[0]) if env is not None else members[0]
    raise Uncertain("No unique method on the receiver class.")


def module_of(src):
    return src.path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def child_class(env, src, cls, name):
    """Follow self.resource = resources.Resource(self) or a simple cached property."""
    props = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name]
    if props:
        prop = method(cls, name)
        body = [n for n in prop.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
        if (len(prop.decorator_list) != 1 or not isinstance(prop.decorator_list[0], ast.Name)
                or prop.decorator_list[0].id not in {"property", "cached_property"}
                or len(body) != 1 or not isinstance(body[0], ast.Return)):
            raise Uncertain("Property does not have a single static return.")
        expr = body[0].value
    else:
        init = method(cls, "__init__")
        writes = [n for n in ast.walk(cls) if isinstance(n, ast.Attribute) and n.attr == name
                  and isinstance(n.ctx, (ast.Store, ast.Del)) and isinstance(n.value, ast.Name) and n.value.id == "self"]
        direct = [n for n in init.body if isinstance(n, ast.Assign) and n.targets == writes]
        if len(writes) != 1 or len(direct) != 1 or init.decorator_list:
            raise Uncertain("Receiver attribute is not assigned exactly once.")
        expr = direct[0].value
    if not isinstance(expr, ast.Call):
        raise Uncertain("Receiver attribute is not constructed directly.")
    module = module_of(src)
    if isinstance(expr.func, ast.Name):
        return env.lookup(module, expr.func.id)
    if isinstance(expr.func, ast.Attribute) and isinstance(expr.func.value, ast.Name):
        alias = expr.func.value.id
        modules = [import_path(n, module, src.path) + "." + a.name
                   for n in src.tree.body if isinstance(n, ast.ImportFrom)
                   for a in n.names if (a.asname or a.name) == alias]
        if len(modules) == 1:
            return env.lookup(modules[0], expr.func.attr)
    raise Uncertain("Cannot resolve the class of this attribute.")


def check_method(env, call, receiver, path):
    if len(path) > 6 or any(k.arg is None for k in call.keywords) or any(isinstance(a, ast.Starred) for a in call.args):
        raise Uncertain("Unpacked or deeply nested method call.")
    module, _, name = receiver.rpartition(".")
    src, cls = env.lookup(module, name)
    refs = []
    for part in path[:-1]:
        if not isinstance(cls, ast.ClassDef):
            raise Uncertain("Cannot identify a unique receiver type.")
        refs.append(src.ref(cls))
        src, cls = child_class(env, src, cls, part)
    target_src, target = method(cls, path[-1], env=env, src=src)
    if any(isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del))
           and isinstance(n.value, ast.Name) and n.value.id == "self" and n.attr == path[-1] for n in ast.walk(cls)):
        raise Uncertain("Instance state may replace the method.")
    result = check_call(target_src, target, call, bound=True, env=env)
    result["evidence"] = refs + result["evidence"]
    return result


def check_partial(src, target, call):
    """Only a local function with existing optional keyword defaults overridden."""
    expr = target.value
    if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and expr.func.id == "partial" and len(expr.args) == 1 and isinstance(expr.args[0], ast.Name)
            and any(isinstance(n, ast.ImportFrom) and n.module == "functools" and not n.level and any(
                a.name == "partial" and not a.asname for a in n.names) for n in src.tree.body)):
        raise Uncertain("No unambiguous, undecorated signature.")
    if any(isinstance(n, ast.Name) and n.id in ("partial", expr.args[0].id)
           and isinstance(n.ctx, (ast.Store, ast.Del)) for n in ast.walk(src.tree)):
        raise Uncertain("Partial or its wrapped function may be reassigned.")
    funcs = [n for n in src.tree.body if isinstance(n, ast.FunctionDef)
             and n.name == expr.args[0].id and n.lineno < target.lineno]
    if len(funcs) != 1:
        raise Uncertain("Cannot resolve partial function.")
    func = funcs[0]
    params = func.args
    optional = params.args[len(params.args) - len(params.defaults):]
    supplied = {kw.arg for kw in expr.keywords}
    if (not supplied <= {a.arg for a in optional} or params.posonlyargs
            or supplied.intersection(a.arg for a in params.args[:len(call.args)])):
        raise Uncertain("Partial positional binding needs runtime evidence.")
    result = check_call(src, func, call)
    result["evidence"].insert(0, src.ref(target))
    return result


def check_function(env, src, target, call):
    if isinstance(target, ast.Assign):
        return check_partial(src, target, call)
    if not isinstance(target, ast.FunctionDef) or src.package.lower() != "flask":
        return check_call(src, target, call, env=env)
    # Keyword names here are payload fields. Do not apply this to arbitrary **kwargs.
    returned = target.body[-1]
    if not isinstance(returned, ast.Return) or not target.args.kwarg:
        return check_call(src, target, call)
    value = ast.unparse(returned.value) if returned.value else ""
    if (src.path == "flask/templating.py" and target.name == "render_template"
            and target.args.kwarg.arg == "context" and value == "_render(app, template, context)"):
        return check_call(src, target, call, data_kwargs=True)
    if (src.path == "flask/json/__init__.py" and target.name == "jsonify"
            and value == "current_app.json.response(*args, **kwargs)" and target.args.kwarg.arg == "kwargs"):
        if call.args and call.keywords:
            raise Uncertain("Flask's default JSON provider rejects mixing positional data and keywords.")
        provider, cls = env.lookup("flask.json.provider", "DefaultJSONProvider")
        response = method(cls, "response")
        base, parent = env.lookup("flask.json.provider", "JSONProvider")
        prepare = method(parent, "_prepare_response_obj")
        if ("obj = self._prepare_response_obj(args, kwargs)" not in ast.unparse(response)
                or "return args or kwargs" not in ast.unparse(prepare)):
            raise Uncertain("Could not trace Flask's default JSON payload.")
        verdict = check_call(src, target, call, data_kwargs=True)
        verdict["evidence"].extend([provider.ref(response), base.ref(prepare)])
        if verdict["status"] == "Signature accepts":
            verdict["detail"] = "Keyword fields bind as data with Flask's default JSON provider."
        return verdict
    return check_call(src, target, call)
