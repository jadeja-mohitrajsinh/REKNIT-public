"""Read runtime and development dependency declarations without executing repository code."""
import ast
import configparser
import os
import platform
import re
import sys
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "build", "dist", "__pycache__", "site-packages"}
MANIFEST_NAMES = {"requirements.txt", "pyproject.toml", "uv.lock", "Pipfile", "setup.cfg", "setup.py"}


def _clean_req(line, self_name=None):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if any(c in line for c in ("\n", "\r", "\\", "$", "`")):
        return None
    try:
        req = Requirement(line)
    except InvalidRequirement:
        return None
    if req.url:
        return None
    if self_name and canonicalize_name(req.name) == self_name:
        return None
    return str(req)


def _dedup(items):
    seen, out = set(), []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _parse_requirements_file(path, root, seen=None, warnings=None):
    seen = seen if seen is not None else set()
    warnings = warnings if warnings is not None else []
    resolved = path.resolve()
    if resolved in seen or not resolved.is_file() or not resolved.is_relative_to(root.resolve()):
        return []
    seen.add(resolved)
    reqs = []
    for raw_line in resolved.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-r ", "--requirement ")):
            target = line.split(None, 1)[1].strip()
            inc = (resolved.parent / target).resolve()
            if inc.is_relative_to(root.resolve()) and inc.is_file():
                reqs.extend(_parse_requirements_file(inc, root, seen, warnings))
            else:
                warnings.append(f"Skipped external or missing include: {target}")
            continue
        if line.startswith(("-e ", "--editable ", "-c ", "--constraint ", "-")):
            warnings.append(f"Skipped pip option in {path.name}: {line}")
            continue
        cleaned = _clean_req(line)
        if cleaned:
            reqs.append(cleaned)
        else:
            warnings.append(f"Skipped unsupported requirement in {path.name}: {line}")
    return reqs


def _poetry_constraint_to_pep440(spec):
    spec = spec.strip()
    if not spec or spec == "*":
        return ""
    parts = []
    for token in (t.strip() for t in spec.split(",") if t.strip()):
        if token.startswith("^"):
            ver = token[1:].strip()
            nums = [int(x) for x in re.findall(r"\d+", ver)]
            if not nums:
                continue
            if nums[0] > 0:
                upper = f"{nums[0] + 1}.0.0"
            elif len(nums) > 1 and nums[1] > 0:
                upper = f"0.{nums[1] + 1}.0"
            elif len(nums) > 2:
                upper = f"0.0.{nums[2] + 1}"
            else:
                upper = "1.0.0"
            parts.append(f">={ver},<{upper}")
        elif token.startswith("~"):
            ver = token[1:].strip()
            nums = [int(x) for x in re.findall(r"\d+", ver)]
            if len(nums) >= 2:
                parts.append(f">={ver},<{nums[0]}.{nums[1] + 1}.0")
            elif nums:
                parts.append(f">={ver},<{nums[0] + 1}.0.0")
        elif token[0].isdigit():
            parts.append(f"=={token}")
        else:
            parts.append(token)
    return ",".join(parts)


def _poetry_entry_to_req(name, value):
    if canonicalize_name(name) == "python":
        return None
    if isinstance(value, str):
        ver = _poetry_constraint_to_pep440(value)
        return _clean_req(f"{name}{ver}")
    if isinstance(value, dict):
        if value.get("path") or value.get("git") or value.get("url"):
            return None
        extras = f"[{','.join(value['extras'])}]" if isinstance(value.get("extras"), list) and value["extras"] else ""
        ver = _poetry_constraint_to_pep440(str(value.get("version", "*")))
        markers = f"; {value['markers']}" if isinstance(value.get("markers"), str) else ""
        return _clean_req(f"{name}{extras}{ver}{markers}")
    return None


def _resolve_dep_group(groups, name, seen=None):
    seen = seen if seen is not None else set()
    if name in seen or name not in groups:
        return []
    seen.add(name)
    out = []
    for entry in groups.get(name, []):
        if isinstance(entry, str):
            out.append(entry)
        elif isinstance(entry, dict) and isinstance(entry.get("include-group"), str):
            out.extend(_resolve_dep_group(groups, entry["include-group"], seen))
    return out


def _parse_pyproject(path, warnings):
    data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    self_name = canonicalize_name(project["name"]) if isinstance(project.get("name"), str) else None
    py_req = project.get("requires-python") if isinstance(project.get("requires-python"), str) else None
    runtime, dev, test_deps = [], [], []
    for item in project.get("dependencies", []) if isinstance(project.get("dependencies"), list) else []:
        if isinstance(item, str):
            cleaned = _clean_req(item, self_name)
            if cleaned:
                runtime.append(cleaned)
    opt = project.get("optional-dependencies")
    if isinstance(opt, dict):
        for group_name, entries in opt.items():
            if isinstance(entries, list):
                for item in entries:
                    if isinstance(item, str):
                        cleaned = _clean_req(item, self_name)
                        if cleaned:
                            dev.append(cleaned)
                            if any(k in group_name.lower() for k in ("test", "dev")):
                                test_deps.append(cleaned)
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for group_name in groups:
            for item in _resolve_dep_group(groups, group_name):
                cleaned = _clean_req(item, self_name)
                if cleaned:
                    dev.append(cleaned)
                    if any(k in group_name.lower() for k in ("test", "dev")):
                        test_deps.append(cleaned)
    poetry = data.get("tool", {}).get("poetry") if isinstance(data.get("tool"), dict) else None
    if isinstance(poetry, dict):
        if not self_name and isinstance(poetry.get("name"), str):
            self_name = canonicalize_name(poetry["name"])
        pdeps = poetry.get("dependencies")
        if isinstance(pdeps, dict):
            if not py_req and isinstance(pdeps.get("python"), str):
                py_req = _poetry_constraint_to_pep440(pdeps["python"]) or None
            for pkg, val in pdeps.items():
                req = _poetry_entry_to_req(pkg, val)
                if req:
                    (dev if isinstance(val, dict) and val.get("optional") else runtime).append(req)
        pdev = poetry.get("dev-dependencies")
        if isinstance(pdev, dict):
            for pkg, val in pdev.items():
                req = _poetry_entry_to_req(pkg, val)
                if req:
                    dev.append(req)
                    test_deps.append(req)
        pgroups = poetry.get("group")
        if isinstance(pgroups, dict):
            for group_name, grp in pgroups.items():
                if isinstance(grp, dict) and isinstance(grp.get("dependencies"), dict):
                    for pkg, val in grp["dependencies"].items():
                        req = _poetry_entry_to_req(pkg, val)
                        if req:
                            dev.append(req)
                            if any(k in group_name.lower() for k in ("test", "dev")):
                                test_deps.append(req)
    return py_req, _dedup(runtime), _dedup(dev), _dedup(test_deps)


def _parse_uv_lock(path):
    data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    locked = {}
    for pkg in data.get("package", []):
        if not isinstance(pkg, dict):
            continue
        name, version = pkg.get("name"), pkg.get("version")
        source = pkg.get("source") if isinstance(pkg.get("source"), dict) else {}
        if isinstance(name, str) and isinstance(version, str) and "editable" not in source and "virtual" not in source:
            locked[canonicalize_name(name)] = version
    return locked


def _parse_pipfile(path):
    data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    py_ver = data.get("requires", {}).get("python_version") if isinstance(data.get("requires"), dict) else None
    py_req = f"=={py_ver}.*" if isinstance(py_ver, str) and re.fullmatch(r"\d+\.\d+", py_ver.strip()) else None
    runtime, dev = [], []
    for section, bucket in (("packages", runtime), ("dev-packages", dev)):
        table = data.get(section)
        if not isinstance(table, dict):
            continue
        for name, val in table.items():
            if isinstance(val, str):
                ver = "" if val.strip() == "*" else val.strip()
                cleaned = _clean_req(f"{name}{ver}")
            elif isinstance(val, dict) and not val.get("path") and not val.get("git"):
                ver = "" if str(val.get("version", "*")).strip() == "*" else str(val["version"]).strip()
                extras = f"[{','.join(val['extras'])}]" if isinstance(val.get("extras"), list) and val["extras"] else ""
                cleaned = _clean_req(f"{name}{extras}{ver}")
            else:
                cleaned = None
            if cleaned:
                bucket.append(cleaned)
    return py_req, _dedup(runtime), _dedup(dev)


def _parse_setup_cfg(path):
    cp = configparser.ConfigParser()
    cp.read_string(path.read_text(encoding="utf-8", errors="replace"))
    py_req = cp.get("options", "python_requires", fallback=None)
    if py_req:
        py_req = py_req.strip() or None
    runtime = []
    raw_install = cp.get("options", "install_requires", fallback="")
    for line in raw_install.splitlines():
        cleaned = _clean_req(line)
        if cleaned:
            runtime.append(cleaned)
    dev = []
    if cp.has_section("options.extras_require"):
        for _, val in cp.items("options.extras_require"):
            for line in val.splitlines():
                cleaned = _clean_req(line)
                if cleaned:
                    dev.append(cleaned)
    return py_req, _dedup(runtime), _dedup(dev)


def _ast_eval(node, env):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for elt in node.elts:
            val = _ast_eval(elt, env)
            if val is not None:
                out.append(val)
        return out
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            ks, vs = _ast_eval(k, env), _ast_eval(v, env)
            if isinstance(ks, str) and vs is not None:
                out[ks] = vs
        return out
    return None


def _parse_setup_py_ast(path, warnings):
    """Parse setup.py strictly via AST; never execute untrusted setup.py code."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        warnings.append("setup.py has syntax errors; skipped.")
        return None, [], []
    warnings.append("setup.py parsed statically via AST (never executed).")
    env = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            val = _ast_eval(stmt.value, env)
            if val is not None:
                env[stmt.targets[0].id] = val
    py_req, runtime, dev = None, [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = node.func.id if isinstance(node.func, ast.Name) else (
            node.func.attr if isinstance(node.func, ast.Attribute) else None)
        if func_name != "setup":
            continue
        for kw in node.keywords:
            if kw.arg == "python_requires":
                val = _ast_eval(kw.value, env)
                if isinstance(val, str):
                    py_req = val.strip()
            elif kw.arg == "install_requires":
                val = _ast_eval(kw.value, env)
                if isinstance(val, list):
                    for item in val:
                        if isinstance(item, str):
                            cleaned = _clean_req(item)
                            if cleaned:
                                runtime.append(cleaned)
            elif kw.arg == "extras_require":
                val = _ast_eval(kw.value, env)
                if isinstance(val, dict):
                    for items in val.values():
                        if isinstance(items, list):
                            for item in items:
                                if isinstance(item, str):
                                    cleaned = _clean_req(item)
                                    if cleaned:
                                        dev.append(cleaned)
    return py_req, _dedup(runtime), _dedup(dev)


def _detect_layout(subroot):
    source_dirs, test_dirs = [], []
    if (subroot / "src").is_dir():
        source_dirs.append("src")
    for entry in sorted(subroot.iterdir()):
        if entry.name in SKIP_DIRS or entry.name.startswith("."):
            continue
        if entry.is_dir():
            if entry.name.lower() in {"tests", "test"}:
                test_dirs.append(entry.name)
            elif (entry / "__init__.py").is_file() and entry.name != "src":
                source_dirs.append(entry.name)
        elif entry.suffix == ".py":
            if entry.name.startswith("test_") or entry.name.endswith("_test.py"):
                test_dirs.append(entry.name)
            elif entry.name != "setup.py" and "." not in source_dirs:
                source_dirs.append(".")
    return source_dirs, test_dirs


def _discover_subproject(subroot, repo_root):
    warnings = []
    manifests = []
    py_req = None
    runtime, dev, test_deps, locked = [], [], [], {}

    py_ver_file = subroot / ".python-version"
    if py_ver_file.is_file():
        ver = py_ver_file.read_text(encoding="utf-8", errors="replace").strip().splitlines()[0].strip()
        if ver:
            py_req = f"=={ver}.*" if re.fullmatch(r"\d+\.\d+", ver) else f"=={ver}"

    pyproject = subroot / "pyproject.toml"
    if pyproject.is_file():
        manifests.append("pyproject.toml")
        p_py, p_run, p_dev, p_test = _parse_pyproject(pyproject, warnings)
        py_req = py_req or p_py
        runtime.extend(p_run)
        dev.extend(p_dev)
        test_deps.extend(p_test)

    for req_file in sorted(subroot.glob("requirements*.txt")):
        manifests.append(req_file.name)
        parsed = _parse_requirements_file(req_file, repo_root, warnings=warnings)
        if any(k in req_file.name.lower() for k in ("dev", "test", "doc", "lint", "ci")):
            dev.extend(parsed)
            if any(k in req_file.name.lower() for k in ("dev", "test")):
                test_deps.extend(parsed)
        else:
            runtime.extend(parsed)

    req_dir = subroot / "requirements"
    if req_dir.is_dir():
        for req_file in sorted(req_dir.glob("*.txt")):
            rel = f"requirements/{req_file.name}"
            manifests.append(rel)
            parsed = _parse_requirements_file(req_file, repo_root, warnings=warnings)
            if any(k in req_file.name.lower() for k in ("dev", "test", "doc", "lint", "ci")):
                dev.extend(parsed)
                if any(k in req_file.name.lower() for k in ("dev", "test")):
                    test_deps.extend(parsed)
            else:
                runtime.extend(parsed)

    uv_lock = subroot / "uv.lock"
    if uv_lock.is_file():
        manifests.append("uv.lock")
        locked = _parse_uv_lock(uv_lock)

    pipfile = subroot / "Pipfile"
    if pipfile.is_file():
        manifests.append("Pipfile")
        pf_py, pf_run, pf_dev = _parse_pipfile(pipfile)
        py_req = py_req or pf_py
        runtime.extend(pf_run)
        dev.extend(pf_dev)

    setup_cfg = subroot / "setup.cfg"
    if setup_cfg.is_file():
        manifests.append("setup.cfg")
        sc_py, sc_run, sc_dev = _parse_setup_cfg(setup_cfg)
        py_req = py_req or sc_py
        runtime.extend(sc_run)
        dev.extend(sc_dev)

    setup_py = subroot / "setup.py"
    if setup_py.is_file():
        manifests.append("setup.py")
        sp_py, sp_run, sp_dev = _parse_setup_py_ast(setup_py, warnings)
        py_req = py_req or sp_py
        runtime.extend(sp_run)
        dev.extend(sp_dev)

    source_dirs, test_dirs = _detect_layout(subroot)
    rel = subroot.relative_to(repo_root).as_posix() if subroot != repo_root else "."
    return {
        "path": rel,
        "source_dirs": source_dirs,
        "test_dirs": test_dirs,
        "manifests": manifests,
        "python_requires": py_req,
        "dependencies": _dedup(runtime),
        "dev_dependencies": _dedup(dev),
        "test_dependencies": _dedup(test_deps),
        "locked": locked,
        "warnings": warnings,
    }


def discover_repository(root, python_version=None):
    """Discover layout, Python version, manifests, and monorepo subprojects without running code."""
    root = Path(root).resolve()
    subroots = []
    for directory, folders, files in os.walk(root):
        base = Path(directory)
        folders[:] = sorted(d for d in folders if d not in SKIP_DIRS and not d.startswith("."))
        has_manifest = any(f in MANIFEST_NAMES or (f.startswith("requirements") and f.endswith(".txt")) for f in files)
        if base == root or has_manifest:
            subroots.append(base)
    subprojects = [_discover_subproject(sub, root) for sub in subroots]
    subprojects = [s for s in subprojects if s["manifests"] or s["path"] == "."]
    py_reqs = [s["python_requires"] for s in subprojects if s["python_requires"]]
    return {
        "root": str(root),
        "monorepo": len(subprojects) > 1,
        "python_requires": py_reqs[0] if py_reqs else None,
        "python_version": python_version or platform.python_version(),
        "subprojects": subprojects,
    }


def runtime_manifest(root, read_requirements, python_version=None):
    requirements = root / "requirements.txt"
    if requirements.is_file():
        return requirements.name, read_requirements(requirements)
    path = root / "pyproject.toml"
    if not path.is_file():
        raise ValueError("No root requirements.txt or pyproject.toml was found.")
    with path.open("rb") as file:
        data = tomllib.load(file)
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError("Expected a static [project] table. Poetry-only dependencies are unsupported.")
    dynamic = project.get("dynamic", [])
    if (not isinstance(dynamic, list) or not all(isinstance(s, str) for s in dynamic)
            or {"dependencies", "requires-python"}.intersection(dynamic)):
        raise ValueError("Dynamic dependency or Python declarations cannot be read statically.")
    allowed = project.get("requires-python", "")
    if not isinstance(allowed, str) or not SpecifierSet(allowed).contains(python_version or platform.python_version()):
        raise ValueError(f"Target Python does not satisfy requires-python {allowed}.")
    deps = project.get("dependencies")
    if not isinstance(deps, list) or not deps:
        raise ValueError("No static [project].dependencies to review.")
    roots = []
    for line in deps:
        if not isinstance(line, str) or any(c in line for c in ("\n", "\r", chr(92), "$", chr(96))):
            raise ValueError("Expected one PEP 508 dependency per entry.")
        req = Requirement(line)
        if req.url:
            raise ValueError("Direct URL and local dependencies are unsupported.")
        roots.append(str(req))
    return path.name, roots


def venv_version(venv):
    config = Path(venv) / "pyvenv.cfg"
    if config.is_file():
        for line in config.read_text(encoding="utf-8").splitlines():
            key, _, version = line.partition("=")
            if key.strip() in {"version", "version_info"}:
                return ".".join(version.strip().split(".")[:3])
    raise ValueError("Cannot read the target Python version from pyvenv.cfg.")
