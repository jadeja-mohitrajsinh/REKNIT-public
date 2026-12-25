"""Bounded dependency-only probes. Never import a checkout or its dependencies on the host."""
import ast
import configparser
import itertools
import json
import re
import shutil
from pathlib import Path

from packaging.utils import canonicalize_name
from .pr_env import Runner, toml


def _poetry_pins(lock):
    rows = []
    for pkg in toml(lock).get("package", []):
        source = pkg.get("source")
        if source and source.get("type") not in (None, "legacy"):
            continue
        if source and source.get("type") == "legacy" and source.get("url", "").rstrip("/") != "https://pypi.org/simple":
            continue
        name, version = pkg.get("name"), pkg.get("version")
        if isinstance(name, str) and isinstance(version, str):
            rows.append((name, version))
    return rows


def _pipfile_lock_pins(lock):
    data = json.loads(lock.read_text("utf8"))
    rows = []
    for section in ("default", "develop"):
        for name, meta in data.get(section, {}).items():
            if not isinstance(meta, dict):
                continue
            if any(k in meta for k in ("git", "path", "file", "ref", "hg", "bzr", "svn")):
                continue
            ver = meta.get("version")
            if isinstance(ver, str) and ver.startswith("=="):
                rows.append((name, ver[2:].strip()))
    return rows


def pins(root):
    """Read literal exact pins only. No setup.py evaluation or includes."""
    result = {}
    lock = root / "uv.lock"
    poetry_lock = root / "poetry.lock"
    pipfile_lock = root / "Pipfile.lock"
    if lock.exists():
        rows = [(p["name"], p["version"]) for p in toml(lock)["package"]
                if p.get("source") == {"registry": "https://pypi.org/simple"}]
    elif poetry_lock.exists():
        rows = _poetry_pins(poetry_lock)
    elif pipfile_lock.exists():
        rows = _pipfile_lock_pins(pipfile_lock)
    else:
        values = []
        req_files = set()
        for pattern in ("requirements*.txt", "requirements/*.txt"):
            for file in sorted(root.glob(pattern)):
                if file.is_file() and not file.is_symlink():
                    req_files.add(file)
        for file in sorted(req_files):
            values.extend(line.partition("#")[0].strip() for line in file.read_text("utf8").splitlines())
        pipfile = root / "Pipfile"
        if pipfile.is_file() and not pipfile.is_symlink():
            pdata = toml(pipfile)
            for section in ("packages", "dev-packages"):
                for k, v in pdata.get(section, {}).items():
                    if isinstance(v, str) and v.strip().startswith("=="):
                        values.append(f"{k}{v.strip()}")
                    elif isinstance(v, dict) and isinstance(v.get("version"), str) and v["version"].strip().startswith("=="):
                        if not any(x in v for x in ("git", "path", "file")):
                            values.append(f"{k}{v['version'].strip()}")
        pyproject = toml(root / "pyproject.toml")
        project = pyproject.get("project", {})
        values.extend(project.get("dependencies", []))
        for group in project.get("optional-dependencies", {}).values():
            values.extend(group)
        for group in pyproject.get("dependency-groups", {}).values():
            values.extend(entry for entry in group if isinstance(entry, str))
        poetry = pyproject.get("tool", {}).get("poetry", {})
        for table in (poetry.get("dependencies", {}), *(g.get("dependencies", {}) for g in poetry.get("group", {}).values())):
            for k, v in table.items():
                if k.lower() == "python":
                    continue
                if isinstance(v, str) and re.fullmatch(r"[0-9][\w.+!]*", v.strip(), re.ASCII):
                    values.append(f"{k}=={v.strip()}")
                elif isinstance(v, dict) and isinstance(v.get("version"), str) and re.fullmatch(r"[0-9][\w.+!]*", v["version"].strip(), re.ASCII):
                    values.append(f"{k}=={v['version'].strip()}")
        setup_cfg = root / "setup.cfg"
        if setup_cfg.is_file() and not setup_cfg.is_symlink():
            cfg = configparser.ConfigParser()
            cfg.read(setup_cfg, encoding="utf8")
            if cfg.has_option("options", "install_requires"):
                values.extend(line.partition("#")[0].strip() for line in cfg.get("options", "install_requires").splitlines())
            if cfg.has_section("options.extras_require"):
                for _, raw_deps in cfg.items("options.extras_require"):
                    values.extend(line.partition("#")[0].strip() for line in raw_deps.splitlines())
        if (root / "setup.py").is_file() and not (root / "setup.py").is_symlink():
            tree = ast.parse((root / "setup.py").read_bytes())
            values.extend(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
        rows = [m.groups() for value in values if isinstance(value, str)
                if (m := re.fullmatch(r"([\w.-]+)\s*==\s*([\w.+!]+)", value, re.ASCII))]
    for name, version in rows:
        key = canonicalize_name(name, validate=True)
        if not re.fullmatch(r"[0-9][\w.+!]*", version, re.ASCII):
            continue
        if result.setdefault(key, version) != version:
            result[key] = None
    return result


def files_for(env,name):
    for record in env["env"].rglob("*.dist-info/RECORD"):
        if canonicalize_name(record.parent.name.split("-")[0]) != name:
            continue
        for line in record.read_text("utf8").splitlines():
            path=line.partition(",")[0]
            if re.fullmatch(r"(?:\w+/)*\w+\.py",path,re.ASCII):
                file=record.parent.parent/path
                if file.is_file():
                    yield file, path[:-3].replace("/",".").removesuffix(".__init__")


def fixtures(files):
    names=set()
    for file,_ in files:
        if file.stat().st_size>1_000_000:
            continue
        raw=file.read_bytes()
        if b"fixture" not in raw:
            continue
        try:
            tree=ast.parse(raw)
        except SyntaxError:
            continue
        for fn in tree.body:
            if isinstance(fn,(ast.FunctionDef,ast.AsyncFunctionDef)) and is_fixture(fn):
                names.add(fn.name)
    return names


def is_fixture(fn):
    for dec in fn.decorator_list:
        target=dec.func if isinstance(dec,ast.Call) else dec
        if ast.unparse(target).split(".")[-1]=="fixture":
            return True
    return False


def scan(root,modules,removed):
    """Candidates carry spans from parsed source, never text offsets from a traceback."""
    refs=[]
    for file in sorted(root.rglob("*.py")):
        if file.stat().st_size>1_000_000:
            continue
        raw=file.read_bytes()
        try:
            tree=ast.parse(raw.decode("utf8"))
        except (SyntaxError,UnicodeError):
            continue
        imports={}
        for node in tree.body:
            if isinstance(node,ast.ImportFrom) and not node.level and node.module:
                for a in node.names:
                    imports[a.asname or a.name]=node.module+"."+a.name
            if isinstance(node,ast.Import):
                for a in node.names:
                    imports[a.asname or a.name.split(".")[0]]=a.name if a.asname else a.name.split(".")[0]
        name=file.relative_to(root).as_posix()
        # Invalidate a binding only within scopes which can replace it.
        parents={child:parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        scopes=(ast.Module,ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef,ast.Lambda)
        hidden={}
        for binding in ast.walk(tree):
            scope=parents.get(binding)
            if scope is None:
                continue
            while not isinstance(scope,scopes):
                scope=parents[scope]
            names=hidden.setdefault(scope,set())
            if isinstance(binding,(ast.Import,ast.ImportFrom)):
                for alias in binding.names:
                    key=alias.asname or alias.name.split(".")[0]
                    if key=="*":
                        names.update(imports)
                    elif binding not in tree.body or getattr(binding,"level",0):
                        names.add(key)
                    elif key in imports:
                        # Multiple imports under the same name are ambiguous.
                        seen=hidden.setdefault(None,set())
                        if key in seen:
                            names.add(key)
                        seen.add(key)
            elif isinstance(binding,ast.arg):
                names.add(binding.arg)
            elif isinstance(binding,ast.Name) and isinstance(binding.ctx,(ast.Store,ast.Del)):
                names.add(binding.id)
            elif isinstance(binding,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,
                                     ast.ExceptHandler,ast.MatchAs,ast.MatchStar)):
                names.add(binding.name)
            elif isinstance(binding,ast.MatchMapping):
                names.add(binding.rest)
        def shadowed(node,key):
            while node is not None:
                if key in hidden.get(node,()):
                    return True
                node=parents.get(node)
            return False
        for node in ast.walk(tree):
            if not isinstance(node,ast.Attribute) or not isinstance(node.ctx,ast.Load):
                continue
            prefix=ast.unparse(node.value)
            first,_,tail=prefix.partition(".")
            mod=imports.get(first,"")+("."+tail if tail else "")
            if shadowed(node,first) or mod not in modules or not node.attr.isupper() or node.lineno!=node.end_lineno:
                continue
            refs.append(dict(file=name,line=node.lineno,start=node.end_col_offset-len(node.attr.encode()),
                             end=node.end_col_offset,module=mod,old=node.attr,kind="enum"))
        for fn in tree.body:
            if not isinstance(fn,(ast.FunctionDef,ast.AsyncFunctionDef)) or not is_fixture(fn):
                continue
            args=fn.args.args
            if fn.args.defaults or fn.args.posonlyargs or fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs:
                continue
            used={n.id for n in ast.walk(fn) if isinstance(n,ast.Name)}
            for i,arg in enumerate(args):
                if (arg.arg not in removed or arg.arg in used or arg.lineno!=arg.end_lineno
                        or (len(args)==1 and b"," in raw.splitlines()[arg.lineno-1][arg.end_col_offset:].split(b")")[0])):
                    continue
                start,end=arg.col_offset,arg.end_col_offset
                if len(args)>1:
                    other=args[i+1] if i+1<len(args) else args[i-1]
                    if other.lineno!=arg.lineno or other.end_lineno!=arg.lineno:
                        continue
                    if i+1<len(args):
                        end=other.col_offset
                    else:
                        start=other.end_col_offset
                refs.append(dict(file=name,line=arg.lineno,start=start,end=end,old=arg.arg,
                                 arg_start=arg.col_offset,function=fn.name,kind="fixture",new=""))
        if len(refs)>512:
            raise ValueError("Too many candidate references for scoped review")
    return refs


# Only installed packages execute in this interpreter. The checkout isn't on sys.path.
INSPECT = """import importlib,enum,json
for mod,attr in json.load(open('refs.json')):
 try:
    obj=getattr(importlib.import_module(mod),attr)
    if isinstance(obj,enum.Enum) and isinstance(obj.value,(int,str)):
        print('ENUM',json.dumps([mod,attr,type(obj).__name__,obj.name,obj.value]))
 except (ImportError,AttributeError):
    pass
"""
CHECK = """import importlib,json
for mod,path,expected in json.load(open('refs.json')):
 obj=importlib.import_module(mod)
 for part in path.split('.'):
    obj=getattr(obj,part)
 assert [type(obj).__name__,obj.name,obj.value]==expected
print('Matched base enum identity and value')
"""


def edit(root,selected):
    by_line={}
    for ref in selected:
        by_line.setdefault((ref["file"],ref["line"]),[]).append(ref)
    for (file,lineno),refs in by_line.items():
        path=root/file
        lines=path.read_bytes().splitlines(True)
        i=lineno-1
        ordered=sorted(refs,key=lambda r:(r["start"],r["end"]))
        if all(r["kind"]=="fixture" for r in ordered):
            tree=ast.parse(b"".join(lines))
            matches=[f for f in tree.body if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef))
                     and f.name==ordered[0]["function"] and any(a.lineno==lineno for a in f.args.args)]
            if len(matches)!=1:
                raise ValueError("Ambiguous fixture edit")
            args=matches[0].args.args
            drop={(r["arg_start"],r["old"]) for r in ordered}
            indexes=[n for n,a in enumerate(args) if a.lineno==lineno and (a.col_offset,a.arg) in drop]
            if len(indexes)!=len(ordered):
                raise ValueError("Fixture arguments changed")
            # Delete disjoint runs independently, including just one adjacent comma.
            spans=[]
            for _,group in itertools.groupby(enumerate(indexes),lambda pair:pair[1]-pair[0]):
                run=[n for _,n in group]
                left,right=run[0],run[-1]
                start,end=args[left].col_offset,args[right].end_col_offset
                if right+1<len(args) and args[right+1].lineno==lineno:
                    end=args[right+1].col_offset
                elif left and args[left-1].lineno==lineno:
                    start=args[left-1].end_col_offset
                elif len(run)!=len(args):
                    raise ValueError("Unsafe multiline fixture edit")
                spans.append((start,end))
            for start,end in reversed(spans):
                lines[i]=lines[i][:start]+lines[i][end:]
            args[:]=[a for n,a in enumerate(args) if n not in indexes]
            if ast.dump(ast.parse(b"".join(lines)))!=ast.dump(tree):
                raise ValueError("Unexpected fixture changes")
            path.write_bytes(b"".join(lines))
            continue
        if any(a["end"]>b["start"] for a,b in zip(ordered,ordered[1:])):
            raise ValueError("Overlapping candidate edits")
        for ref in reversed(ordered):
            lines[i]=lines[i][:ref["start"]]+ref["new"].encode()+lines[i][ref["end"]:]
        ast.parse(b"".join(lines))
        path.write_bytes(b"".join(lines))


def fixture_probe(root,refs,dest):
    for child in list(dest.glob("case_*"))+[dest/"conftest.py",dest/"test_probe.py"]:
        if child.is_dir():
            shutil.rmtree(child)
        elif child.exists():
            child.unlink()
    if isinstance(refs,dict):
        refs=[refs]
    by_file={}
    for r in refs:
        by_file.setdefault(r["file"],[]).append(r["function"])
    expected_tests=0
    for idx,(file,fn_names) in enumerate(sorted(by_file.items())):
        unique_names=list(dict.fromkeys(fn_names))
        tree=ast.parse((root/file).read_bytes())
        fns=[f for f in tree.body if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef)) and f.name in unique_names]
        used={n.id for fn in fns for n in ast.walk(fn) if isinstance(n,ast.Name)}
        imports=[n for n in tree.body if isinstance(n,(ast.Import,ast.ImportFrom))
                 and any((a.asname or a.name.split(".")[0]) in used for a in n.names)]
        src="from __future__ import annotations\n"+"\n".join(ast.unparse(n) for n in imports+fns)
        sub=dest if len(by_file)==1 else dest/f"case_{idx}"
        sub.mkdir(exist_ok=True)
        (sub/"conftest.py").write_text(src,encoding="utf8")
        tests="\n".join(f"def test_fixture_{j}({fn.name}):\n    pass\n" for j,fn in enumerate(fns))
        if len(fns)==1:
            tests=f"def test_fixture({fns[0].name}):\n    pass\n"
        (sub/"test_probe.py").write_text(tests,encoding="utf8")
        expected_tests+=len(fns)
    return expected_tests


def discover(work,src,dst,report,version,limit,timeout,progress):
    from .pr import changes,describe,outcome,patch
    old,new=pins(src),pins(dst)
    targets=[n for n in old if old[n] and new.get(n) and old[n]!=new[n]]
    if len(targets)!=1:
        raise ValueError("API discovery requires one changed exact package pin on both sides")
    package=targets[0]
    runner=Runner(work,version,True)
    try:
        def prepare(side,requirements):
            progress("Building isolated "+side+" API environment")
            meta=work/("metadata-"+side)
            meta.mkdir()
            deps=[package+"=="+requirements[package]]
            if package.startswith("pytest-") and requirements.get("pytest"):
                deps.append("pytest=="+requirements["pytest"])
            minor=".".join(version.split(".")[:2])
            (meta/"pyproject.toml").write_text('[project]\nname="api-check"\nversion="1"\nrequires-python="=='+minor+'.*"\ndependencies='+json.dumps(deps))
            env=runner.prepare(meta)
            env["mode"]="Scoped resolution · "+", ".join(deps)
            return env

        base,head=prepare("base",old),prepare("head",new)
        if base["python"]!=head["python"]:
            raise ValueError("Interpreter mismatch")
        report.update(changes=changes(base,head),scope="Dependency API only. No full application or project resolution.",
                      protected=sorted(set(report["protected"])|{package}))
        before=list(files_for(base,package))
        after=list(files_for(head,package))
        removed=fixtures(before)-fixtures(after)
        modules={m for _,m in before}
        refs=scan(dst,modules,removed)
        baseline=scan(src,modules,removed)
        def identity(r):
            return tuple(r.get(k) for k in ("file","kind","module","function","old"))
        if not refs or list(map(identity,refs))!=list(map(identity,baseline)):
            raise ValueError("No stable supported API references across these revisions")
        probe=work/"probe"
        probe.mkdir()
        keys=sorted({(r["module"],r["old"]) for r in refs if r["kind"]=="enum"})
        def write(data):
            (probe/"refs.json").write_text(json.dumps(data))
        def inspect(env):
            write(keys)
            run=runner.check(probe,env,["python","-I","-c",INSPECT],timeout)
            if run["exit"]:
                raise ValueError("Could not inspect installed enum members")
            return {(m,k):[cls,member,v] for line in run["log"].splitlines() if line.startswith("ENUM ")
                    for m,k,cls,member,v in [json.loads(line[5:])]}
        progress("Comparing installed APIs and caller references")
        values=inspect(base) if keys else {}
        current=inspect(head) if keys else {}
        candidates=[]
        baseline_sites=[]
        for ref,prior in zip(refs,baseline):
            if ref["kind"]=="enum":
                key=ref["module"],ref["old"]
                if key not in values or key in current:
                    continue
                cls,member,value=values[key]
                if not (cls.isidentifier() and member.isidentifier()):
                    continue
                ref.update(new=cls+"."+member,expected=values[key])
            baseline_sites.append(prior)
            candidates.append(ref)
        if not candidates or len(candidates)>8:
            raise ValueError("No removed enum or unused fixture within the eight-site limit")
        fixture=candidates[0]["kind"]=="fixture"
        if fixture and not all(r["kind"]=="fixture" for r in candidates):
            raise ValueError("Ambiguous mixed fixture and enum scope")
        if not fixture and any(r["kind"]=="fixture" for r in candidates):
            raise ValueError("Ambiguous mixed fixture and enum scope")
        expected_tests=len({(r["file"],r["function"]) for r in candidates}) if fixture else 0
        command=["python","-m","pytest","-q","--tb=short"] if fixture else ["python","-I","-c",CHECK]
        report["command"]=command
        report["scope"]+=(" Extracted fixture setup and teardown." if fixture else " Installed enum identity and value at selected caller references.")
        report["sites"]=candidates
        def check(root,env,selected):
            if fixture:
                fixture_probe(root,candidates,probe)
            else:
                rows=[]
                for r in candidates:
                    symbol=r["new"] if r in selected else r["old"]
                    origin=baseline_sites[candidates.index(r)] if root==src else r
                    line=(root/r["file"]).read_bytes().splitlines()[origin["line"]-1]
                    shift=sum(len(s["new"].encode())-(s["end"]-s["start"]) for s in selected
                              if s["file"]==r["file"] and s["line"]==r["line"] and s["start"]<r["start"])
                    start=origin["start"]+shift
                    if line[start:start+len(symbol.encode())]!=symbol.encode():
                        raise ValueError("Reference drifted")
                    rows.append((r["module"],symbol,r["expected"]))
                write(rows)
            return runner.check(probe,env,command,timeout)
        original,broken=check(src,base,()),check(dst,head,())
        report["before"]={**describe(base),"check":outcome(original)}
        report["after"]={**describe(head),"check":outcome(broken)}
        first=candidates[0]
        error=("fixture '"+first["old"]+"' not found") if fixture else ("has no attribute '"+first["old"]+"'")
        if (original["exit"] or not broken["exit"] or error not in broken["log"]
                or fixture and outcome(original)["passed"]!=expected_tests):
            report["verdict"]="Inconclusive: expected transition was not reproduced"
            return report
        report["after"]["check"]["error"]=error
        report["verdict"]="Head check failed"
        report["location"]=dict(file=first["file"],line=first["line"],detail=error,chain=[package],
                                source=(dst/first["file"]).read_text("utf8").splitlines()[first["line"]-1].strip()[:200])
        progress("Testing bounded source edits")
        sizes = ([len(candidates), *range(1, len(candidates))] if len(candidates) > 3
                 else list(range(1, len(candidates) + 1)))
        for size in sizes:
            for selected in itertools.combinations(candidates, size):
                if len(report["trials"])>=limit:
                    return report
                folder=work/f"candidate-{len(report['trials'])}"
                shutil.copytree(dst,folder)
                edit(folder,selected)
                result=check(folder,head,selected)
                diff=patch(dst,folder,{r["file"] for r in selected})
                report["trials"].append(dict(steps=[f"{r['file']}:{r['line']} {r['old']} → {r['new'] or 'remove unused fixture parameter'}" for r in selected],
                                             changes=[],check=outcome(result),diff=diff,lock_sha256=head["digest"]))
                if not result["exit"] and (not fixture or outcome(result)["passed"]==expected_tests):
                    from .application import verify
                    app=verify(runner,work,src,dst,folder,baseline_sites,candidates,package,
                               old[package],new[package],version,timeout,progress)
                    report["application"]=app
                    if app["verified"]:
                        report.update(patch=diff,verdict="Repair verified by application tests")
                    else:
                        report.update(candidate_patch=diff,verdict="Proposed edit only - application unverified")
                    return report
        return report
    finally:
        runner.close()
