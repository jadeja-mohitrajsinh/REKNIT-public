"""Advisory dependency PR reviews, shared by the account-free CLI and Actions."""

import ast
import difflib
import json
import re
import shlex
import shutil
import subprocess
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from packaging.utils import canonicalize_name

from .application import project_test, comparable
from .pr_env import UV, Runner, checkout, project_python, toml
from .scan import FAIL, scan_project
from .trial import Incomplete


def changes(old, new):
    return [
        {
            "name": k,
            "before": old["pins"].get(k),
            "after": new["pins"].get(k),
            "kind": "direct" if k in old["direct"] | new["direct"] else "transitive",
        }
        for k in sorted(old["pins"].keys() | new["pins"].keys())
        if old["pins"].get(k) != new["pins"].get(k)
    ]


def failure(log):
    log = re.sub(r":\s*\n(['\"][\w.-]+['\"])", r": \1", log)
    errors = re.findall(
        r"(?m)^(?:E\s+)?((?:\w+\.)*\w+(?:Error|Exception):[^\r\n]+)", log
    )
    return errors[-1].strip()[:400] if errors else ""


def locate(root, env, log, diff):
    """Join a traceback to a caller. Never guess the first call in a multiline statement."""
    error = failure(log)
    kw = re.search(r"unexpected keyword argument ['\"](\w+)['\"]", error)
    frames = re.findall(
        r'(?:File "([^"]+\.py)", line (\d+)|(?:^|\s)([\w./-]+\.py):(\d+))',
        log,
        re.MULTILINE,
    )
    frames = [
        (f or g, int(n or m)) for f, n, g, m in frames if not (f or g).startswith("/")
    ]
    changed = {r["name"] for r in diff}
    package_frames = re.findall(
        r'site-packages/([\w.-]+/[\w./-]+\.py)(?::|", line )(\d+)', log
    )
    chain = list(
        dict.fromkeys(
            canonicalize_name(path.split("/")[0]) for path, _ in package_frames
        )
    )
    matches = []
    scan = scan_project(root, env["env"])
    for row in scan["checks"]:
        status = row["baseline"]
        if status["status"] not in FAIL or (
            not kw and status["status"] != "Import missing"
        ):
            continue
        if not kw and not ("ImportError" in error or "ModuleNotFoundError" in error):
            continue
        refs = status.get("evidence", [])
        names = [canonicalize_name(r["package"]) for r in refs]
        line = row["line"]
        keyword = None
        if kw:
            keyword = kw[1]
            if keyword not in status.get("keywords", []):
                continue
            line = status.get("keyword_lines", {}).get(keyword, line)
        if not line:
            continue
        score = max(
            [
                i
                for i, (file, num) in enumerate(frames, 1)
                if file == row["file"] and num in (line, row["line"])
            ]
            + [0]
        )
        if score:
            matches.append(
                (
                    score,
                    {
                        "file": row["file"],
                        "line": line,
                        "call_line": row["line"],
                        "symbol": row["symbol"],
                        "detail": status["detail"],
                        "keyword": keyword,
                        "chain": names,
                        "versions": {n: env.get("pins", {}).get(n) for n in names},
                        "changed": [n for n in names if n in changed],
                    },
                )
            )
    if matches:
        return max(matches, key=lambda item: item[0])[1]
    # Dynamic targets can still be located from their runtime traceback.
    for file, line in reversed(frames):
        if (
            ".." in file.split("/")
            or not (root / file).is_file()
            or not (root / file).resolve().is_relative_to(root.resolve())
        ):
            continue
        node = None
        if kw:
            tree = ast.parse((root / file).read_bytes())
            found = [
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.Call) and n.lineno == line
                for k in n.keywords
                if k.arg == kw[1]
            ]
            if len(found) == 1:
                node = next(k for k in found[0].keywords if k.arg == kw[1])
        return {
            "file": file,
            "line": node.lineno if node else line,
            "call_line": line,
            "detail": error or "Check failed at this frame",
            "keyword": kw[1] if node else None,
            "chain": chain,
            "versions": {n: env.get("pins", {}).get(n) for n in chain},
            "changed": [n for n in chain if n in changed],
            "dependency_frame": ":".join(package_frames[-1])
            if package_frames
            else None,
            "source": (root / file)
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()[(node.lineno if node else line) - 1]
            .strip()[:200]
            if 0 < line <= len((root / file).read_bytes().splitlines())
            else "",
        }
    return None


def remove_keyword(root, site):
    """Only propose omission of a constant keyword. Preserve the other argument expressions."""
    path = root / site["file"]
    if (
        set(Path(site["file"]).parts) & {"tests", "test"}
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
        or path.name == "conftest.py"
    ):
        return False
    raw = path.read_bytes()
    tree = ast.parse(raw)
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and n.lineno == site["call_line"]
        and any(
            k.arg == site["keyword"] and k.lineno == site["line"] for k in n.keywords
        )
    ]
    if len(calls) != 1:
        return False
    call = calls[0]
    keyword = next(k for k in call.keywords if k.arg == site["keyword"])
    if not isinstance(keyword.value, ast.Constant):
        return False
    lines = raw.splitlines(keepends=True)
    if keyword.lineno != keyword.end_lineno:
        return False
    i = keyword.lineno - 1
    before, after = lines[i][: keyword.col_offset], lines[i][keyword.end_col_offset :]
    if not before.strip() and after.strip() in (b"", b","):
        del lines[i]
    elif after.lstrip().startswith(b","):
        lines[i] = before + after.lstrip()[1:].lstrip(b" \t")
    elif before.rstrip().endswith(b","):
        lines[i] = before.rstrip()[:-1] + after
    else:
        lines[i] = before + after
    new = b"".join(lines)
    call.keywords.remove(keyword)
    if ast.dump(ast.parse(new)) != ast.dump(tree):
        return False
    path.write_bytes(new)
    return True


def patch(original, candidate, files):
    result = []
    for name in sorted(files):
        before, after = original / name, candidate / name
        result.extend(
            difflib.unified_diff(
                before.read_bytes().decode().splitlines(True)
                if before.exists()
                else [],
                after.read_bytes().decode().splitlines(True),
                fromfile="a/" + name if before.exists() else "/dev/null",
                tofile="b/" + name,
            )
        )
    return "".join(result)


def outcome(check):
    log = check["log"]
    passed = re.findall(r"(\d+) passed", log)
    return {
        "exit": check["exit"],
        **({"tests":check["tests"]} if "tests" in check else {}),
        "error": failure(log),
        "passed": int(passed[-1]) if passed else None,
        "summary": next(
            (
                s.strip()[:180]
                for s in log.splitlines()
                if s.strip().lower().startswith("usage:") and not check["exit"]
            ),
            next((s.strip(" =") for s in reversed(log.splitlines()) if s.strip()), "")[
                :180
            ],
        ),
    }


def describe(env):
    return {
        "python": env["python"],
        "resolution": env["mode"],
        "profile": env.get("profile",""),
        "lock_sha256": env["digest"],
    }


def declare_dependency(folder, choice):
    path = folder / "pyproject.toml"
    expected = toml(path)
    requirement = choice["name"] + "==" + choice["before"]
    deps = expected.get("project",{}).get("dependencies")
    if not isinstance(deps,list):
        raise ValueError("No static project dependency list")
    deps.insert(0, requirement)
    path.write_bytes(re.sub(rb"(?m)^dependencies\s*=\s*\[",
                            lambda m: m[0]+b'\n    "'+requirement.encode()+b'",',
                            path.read_bytes(), count=1))
    if toml(path) != expected:
        raise ValueError("Cannot safely edit project dependencies")


def search(report, runner, work, base, head, project, command, timeout, limit):
    """Breadth-first, one observed failure per edit. Never apply edits to a checkout."""
    queue = deque([(project, head, report["location"], [], set())])
    seen = set()
    while queue and len(report["trials"]) < limit:
        parent, env, site, steps, files = queue.popleft()
        remaining = changes(base, env)
        candidates = []
        missing = re.fullmatch(r"ModuleNotFoundError: No module named '(\w+)'",
                               (site or {}).get("detail",""))
        if missing:
            for row in remaining:
                name = row["name"]
                if name == canonicalize_name(missing[1]) and not row["after"] and row["before"]:
                    parents = {p["name"] for p in toml(work/"base"/"uv.lock").get("package",[])
                               if p["name"] in base["direct"] and
                               any(d["name"] == name for d in p.get("dependencies",[]))}
                    site.update(chain=sorted(parents)+[name] if len(parents)==1 else [name],
                                changed=[name])
                    if name not in report["protected"]:
                        candidates.append(dict(row, restore=True))
        if site and site.get("keyword"):
            candidates.append(None)
        pool = list(remaining)
        if report.get("forward"):
            # An unchanged direct caller may need to move with a protected upgrade.
            touched_names = {r["name"] for r in remaining}
            for name in dict.fromkeys((site or {}).get("chain", [])):
                if name in env["direct"] and name in env["pins"] and name not in touched_names:
                    pool.append(dict(name=name,before=env["pins"][name],after=env["pins"][name],caller=True))
        for row in sorted(
            pool, key=lambda r: r["name"] not in (site or {}).get("changed", [])
        ):
            if (
                row["before"]
                and row["after"]
                and row["name"] not in report["protected"]
            ):
                if report.get("forward") or report.get("nearest"):
                    isolated = report.get("nearest") and len(remaining)==1 and site and site.get("file")
                    if not row.get("caller") and not isolated and row["name"] not in (site or {}).get("changed", []):
                        continue
                    from .discovery import pypi_releases, release_steps

                    try:
                        steps_up = release_steps(
                            row["after"], pypi_releases(row["name"])
                        )
                    except Incomplete as exc:
                        report["diagnostic_error"] = str(exc)
                        continue
                    candidates.extend(
                        {"name": row["name"], "before": v, "distance": d}
                        for d, older, v in sorted(steps_up)
                        if (not older or report.get("nearest")) and d <= limit
                    )
                else:
                    candidates.append(row)
        candidates.sort(key=lambda c: (c or {}).get("distance", 0))
        for choice in candidates:
            if len(report["trials"]) >= limit:
                return
            step = (
                f"Remove {site['keyword']}= at {site['file']}:{site.get('original_line', site['line'])}"
                if not choice
                else f"Declare {choice['name']}=={choice['before']} directly"
                if choice.get("restore")
                else f"Try {choice['name']}=={choice['before']}"
            )
            trial = {"steps": steps + [step]}
            folder = work / f"edit-{len(report['trials'])}"
            shutil.copytree(parent, folder)
            touched = set(files)
            try:
                if choice is None:
                    if not remove_keyword(folder, site):
                        shutil.rmtree(folder)
                        continue
                    touched.add(site["file"])
                    candidate = env
                else:
                    if choice.get("restore"):
                        declare_dependency(folder, choice)
                        touched.add("pyproject.toml")
                        candidate = runner.prepare(folder, relock=True)
                    elif (
                        not report.get("forward") and not report.get("nearest")
                        and len(remaining) == 1
                        and base["mode"] == "checked-in uv.lock"
                        and (work / "base" / "pyproject.toml").read_bytes()
                        == (folder / "pyproject.toml").read_bytes()
                    ):
                        candidate = base
                    else:
                        candidate = runner.prepare(
                            folder, upgrade=f"{choice['name']}=={choice['before']}"
                        )
                    delta = changes(env, candidate)
                    if (
                        len(delta) != 1
                        or delta[0]["name"] != choice["name"]
                        or delta[0]["after"] != choice["before"]
                        or candidate["python"] != head["python"]
                    ):
                        raise ValueError(
                            "Resolution would change additional packages or the interpreter"
                        )
                    (folder / "uv.lock").write_bytes(candidate["lock"])
                    touched.add("uv.lock")
                diff = patch(project, folder, touched)
                if not diff or diff in seen:
                    shutil.rmtree(folder)
                    continue
                seen.add(diff)
                trial["diff"] = diff
                trial["changes"] = changes(head, candidate)
                trial["lock_sha256"] = candidate["digest"]
                result = project_test(runner, folder, candidate, command, timeout)
                trial["check"] = outcome(result)
            except (ValueError, subprocess.TimeoutExpired) as exc:
                trial["unavailable"] = str(exc).split("hint:")[0].strip()[:820]
                report["trials"].append(trial)
                continue
            report["trials"].append(trial)
            if result["exit"] == 0:
                if getattr(runner,"pytest",False) and not comparable(report["before"]["check"],report["after"]["check"],result):
                    trial["unavailable"]="Application tests changed or did not reproduce the failure"
                    continue
                count = report["before"]["check"]["passed"]
                if count and (trial["check"]["passed"] or 0) < count:
                    trial["unavailable"] = "Fewer passing tests than the base"
                    continue
                if not getattr(runner,"pytest",False) and not (site and site.get("file")):
                    trial["unavailable"]="No project caller was identified"
                    continue
                report["patch"] = diff
                report["verdict"] = "Repair verified for this check"
                return
            next_site = locate(
                folder, candidate, result["log"], changes(base, candidate)
            )
            if next_site and next_site["file"] in touched:
                name = next_site["file"]
                matcher = difflib.SequenceMatcher(
                    None,
                    (project / name).read_bytes().splitlines(),
                    (folder / name).read_bytes().splitlines(),
                    autojunk=False,
                )
                n = next_site["line"] - 1
                next_site["original_line"] = next(
                    (
                        a + n - b + 1
                        for a, b, size in matcher.get_matching_blocks()
                        if b <= n < b + size
                    ),
                    None,
                )
            trial["location"] = next_site
            if len(trial["steps"]) < 3 and (trial["check"]["error"], next_site) != (
                report["after"]["check"]["error"],
                site,
            ):
                queue.append((folder, candidate, next_site, trial["steps"], touched))


def review(args, *, snapshots=None, progress=lambda message: None):
    with TemporaryDirectory(prefix="reknit-review-") as tmp:
        work = Path(tmp)
        src = work / "base"
        dst = work / "head"
        if snapshots is None:
            base_sha = checkout(args.repo, args.base, src)
            head_sha = checkout(args.repo, args.head, dst)
        else:
            base_sha, head_sha = args.base, args.head
            shutil.copytree(snapshots[0], src)
            shutil.copytree(snapshots[1], dst)
        config = toml(src / ".reknit.toml")
        args.blocking = args.blocking or config.get("blocking") is True
        if set(config) - {"check", "protect", "python", "blocking"}:
            raise ValueError("Unknown .reknit.toml setting")
        command = args.check or config.get("check", ["python", "-m", "pytest", "-q"])
        if isinstance(command, str):
            command = shlex.split(command)
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(c, str) for c in command)
        ):
            raise ValueError("Expected a check command")
        version = args.python or config.get("python")
        if (args.forward and not getattr(args,"api_changes",False)
                and (dst/"requirements.txt").is_file()
                and (getattr(args,"requirements_mode",False) or not (dst/"pyproject.toml").exists())):
            from .forward import forward_review
            result=forward_review(src,dst,command,python=version or "3.11",keep=args.keep,
                                  limit=args.limit,timeout=args.timeout,progress=progress,
                                  graphics=getattr(args,"graphics",False))
            result.update(base=base_sha,head=head_sha,repo=args.github_repo,blocking=args.blocking,
                          no_dev=False,graphics=getattr(args,"graphics",False))
            return result
        if not version:
            pinned = (src/".python-version").exists() or toml(src/"pyproject.toml").get("project",{}).get("requires-python")
            version = "3.11" if getattr(args,"api_changes",False) and not pinned else project_python(src)
        if (dst/".python-version").exists() and project_python(dst) != version:
            raise ValueError("Head Python pin differs from the comparison interpreter")
        keep = config.get("protect", [])
        if not isinstance(keep, list):
            raise TypeError("protect must be an array of package names")
        report = {
            "base": base_sha,
            "head": head_sha,
            "repo": args.github_repo,
            "command": command,
            "uv": UV,
            "protected": sorted(
                {canonicalize_name(n, validate=True) for n in keep + args.keep}
            ),
            "blocking": args.blocking or config.get("blocking") is True,
            "trials": [],
            "verdict": "Inconclusive",
            "limit": args.limit,
            "no_dev": args.no_dev,
            "forward": args.forward,
            "nearest": getattr(args,"nearest",False),
        }
        if getattr(args,"api_changes",False):
            from .api_review import discover
            return discover(work,src,dst,report,version,args.limit,args.timeout,progress)
        progress("Building the base environment")
        runner = Runner(work, version, args.no_dev)
        runner.pytest = (
            command[:3] == ["python", "-m", "pytest"] or command[0] == "pytest"
        )
        try:
            base = runner.prepare(src)
            progress("Building the PR environment")
            head = runner.prepare(dst)
            if base["python"] != head["python"]:
                raise ValueError("Base and head use different Python interpreters")
            report["changes"] = changes(base, head)
            progress("Running the same check on both commits")
            original = project_test(runner, src, base, command, args.timeout)
            updated = project_test(runner, dst, head, command, args.timeout)
            report["before"] = {**describe(base), "check": outcome(original)}
            report["after"] = {**describe(head), "check": outcome(updated)}
            if original["exit"]:
                report["verdict"] = "Inconclusive: base check failed"
            elif not updated["exit"]:
                report["verdict"] = "Check passed on both revisions"
                if (report["before"]["check"]["passed"] or 0) > (
                    report["after"]["check"]["passed"] or 0
                ):
                    report["verdict"] = "Inconclusive: fewer passing tests"
            else:
                report["verdict"] = "Head check failed"
                try:
                    report["location"] = locate(
                        dst, head, updated["log"], report["changes"]
                    )
                except (
                    ValueError,
                    Incomplete,
                    SyntaxError,
                    OSError,
                    RecursionError,
                ) as exc:
                    report["location"] = None
                    report["diagnostic_error"] = str(exc)[:300]
                progress("Testing repair candidates")
                search(
                    report,
                    runner,
                    work,
                    base,
                    head,
                    dst,
                    command,
                    args.timeout,
                    args.limit,
                )
            return report
        finally:
            runner.close()


def summary(report):
    def inline(value):
        return (
            "\x60"
            + str(value).replace("\x60", "'").replace("\n", " ").replace("\r", " ")
            + "\x60"
        )

    def location(site):
        if not site:
            return "Caller unresolved"
        line = site.get("original_line", site["line"])
        label = inline(f"{site['file']}:{line}")
        repo = report.get("repo")
        if repo and re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and line:
            label = f"[{label}](https://github.com/{repo}/blob/{report['head']}/{quote(site['file'])}#L{line})"
        chain = " → ".join(site["chain"])
        return (
            label
            + " "
            + inline(site["detail"])
            + (" via " + inline(chain) if chain else "")
            + (
                " at " + inline(site["dependency_frame"])
                if site.get("dependency_frame")
                else ""
            )
            + (" · " + inline(site["source"]) if site.get("source") else "")
        )

    def result(c):
        return (
            ("PASS" if c["exit"] == 0 else "FAIL")
            + " "
            + inline(c["error"] or c["summary"] or f"exit {c['exit']}")
        )

    lines = ["## REKNIT · " + report["verdict"], ""]
    if "reason" in report:
        return "\n".join(lines + [inline(report["reason"])])
    lines.append(
        "Only this check was replayed " + inline(shlex.join(report["command"]))
    )
    for key, side in [("base", "before"), ("head", "after")]:
        r = report[side]
        lines.append(
            f"- {key} {inline(report[key][:12])} · Python {r['python']} · {r['resolution']} · "
            + result(r["check"])
        )
    if "location" in report:
        lines.extend(["", location(report["location"])])
    for kind in ("direct", "transitive"):
        delta = [
            inline(
                "{} {} → {}".format(
                    d["name"], d["before"] or "absent", d["after"] or "absent"
                )
            )
            for d in report["changes"]
            if d["kind"] == kind
        ]
        lines.extend(
            [
                "",
                f"**{kind.title()} ({len(delta)})** "
                + (", ".join(delta) or "No version changes"),
            ]
        )
    if report["protected"]:
        lines.extend(["", "Protected " + inline(", ".join(report["protected"]))])
    for t in report["trials"]:
        lines.extend(
            [
                "",
                " → ".join(map(inline, t["steps"]))
                + " · "
                + (
                    inline(t["unavailable"])
                    if "unavailable" in t
                    else result(t["check"])
                ),
            ]
        )
        if t.get("location"):
            lines.append(location(t["location"]))
    if "application" in report:
        app=report["application"]
        lines.extend(["","Project pytest: "+app.get("reason","verified")])
        for side in ("base","head","patched"):
            if side in app:
                lines.append("- "+side+" "+result(app[side]))
    if "candidate_patch" in report:
        lines.extend(["","Proposed only. Application verification incomplete.","",
                      "    "+report["candidate_patch"][:4500].replace("\n","\n    ")])
    if "patch" in report:
        lines.extend(
            [
                "",
                "Head still fails. Review this candidate for behavior changes before merging.",
                "First passing repair within the search limits."
                + (
                    " Nearby releases in both directions were allowed." if report.get("nearest") else
                    " This rolls back a dependency upgrade."
                    if report["trials"][-1]["changes"] and not report.get("forward")
                    else ""
                ),
                "",
                "    "
                + report["patch"][:4500].replace("\r\n", "\n").replace("\n", "\n    "),
            ]
        )
        if len(report["patch"]) > 4500:
            lines.append("\nDiff truncated. See the JSON artifact.")
    cmd = [
        "reknit",
        "review",
        "--base",
        report["base"],
        "--head",
        report["head"],
        "--python",
        ".".join(report["before"]["python"].split(".")[:2]) if report.get("trigger") else report["before"]["python"],
        "--check",
        shlex.join(report["command"]),
        "--limit",
        str(report["limit"]),
        "--timeout",
        str(report["timeout"]),
        "--patch",
        "repair.patch",
    ]
    if report.get("scope"):
        i=cmd.index("--check")
        cmd[i:i+2]=["--api-changes"]
        lines.append(report["scope"])
    if report.get("nearest"):
        cmd.append("--nearest")
    elif report.get("forward"):
        cmd.append("--forward")
    if report.get("graphics"):
        cmd.append("--graphics")
    if report.get("no_dev"):
        cmd.append("--no-dev")
    for pkg in report["protected"]:
        cmd.extend(["--keep", pkg])
    return "\n".join(
        lines
        + ["", "Reproduce with both commits fetched", "", "    " + shlex.join(cmd), ""]
    )


def main(args):
    import sys
    import time

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    start = time.monotonic()
    try:
        if not 1 <= args.limit <= 12 or not 1 <= args.timeout <= 600:
            raise ValueError("Expected 1–12 trials and 1–600 seconds per check")
        report = review(args)
    except (
        ValueError,
        Incomplete,
        OSError,
        SyntaxError,
        subprocess.TimeoutExpired,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        report = {
            "verdict": "Inconclusive",
            "reason": str(exc)[-900:],
            "blocking": args.blocking,
        }
    report["seconds"] = round(time.monotonic() - start, 2)
    report["timeout"] = args.timeout
    body = summary(report)
    data = json.dumps(report, indent=2)
    if args.json_out:
        args.json_out.write_text(data + "\n", encoding="utf-8")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as f:
            f.write(body + "\n")
    if args.patch and "patch" in report:
        args.patch.write_bytes(report["patch"].encode())
    print(data if args.format == "json" else body)
    if not report["blocking"] or report["verdict"] == "Check passed on both revisions":
        return 0
    return 2 if report["verdict"].startswith("Inconclusive") else 1
