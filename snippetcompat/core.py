"""Shared analysis of the bounded catalog and local distribution metadata."""
import json
from functools import lru_cache
from importlib.resources import files

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .recipes import CASES

REVISION = "2026-12-22.3"


@lru_cache
def resource(name):
    path = files("snippetcompat").joinpath(name + ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def artifact(name, version):
    return resource("artifacts").get(f"{name}=={version}", {})


def evidence(record, path, line=None):
    source_url = None
    wheel = record.get("wheel", "")
    if path and path.endswith(".py"):
        if wheel.startswith("gradio-"):
            tag = wheel.split("-")[1]
            source_url = f"https://github.com/gradio-app/gradio/blob/gradio%40{tag}/{path}"
        elif wheel.startswith("httpx-"):
            tag = wheel.split("-")[1]
            source_url = f"https://github.com/encode/httpx/blob/{tag}/{path}"
    commit = record.get("source_commit")
    if commit and path:
        source_url = f'https://github.com/{record["source_repository"]}/blob/{commit}/{path}'
    if source_url and line:
        source_url += f"#L{line}"
    return {"url": record.get("url"), "source_url": source_url, "wheel": record.get("wheel"),
            "commit": commit, "sha256": record.get("source_hashes", {}).get(path, record.get("sha256")),
            "path": path, "line": line}


def marker_environment(target, extra=""):
    version, platform = target
    env = default_environment()
    if platform in {"windows", "linux", "macos"}:
        platform = {"windows": "x86_64-pc-windows-msvc", "linux": "x86_64-unknown-linux-gnu",
                    "macos": "aarch64-apple-darwin"}[platform]
    if "darwin" in platform:
        system, sys_platform, os_name = "Darwin", "darwin", "posix"
    elif "windows" in platform:
        system, sys_platform, os_name = "Windows", "win32", "nt"
    else:
        system, sys_platform, os_name = "Linux", "linux", "posix"
    machine = platform.split("-")[0]
    if system == "Darwin" and machine == "aarch64":
        machine = "arm64"
    if system == "Windows" and machine == "x86_64":
        machine = "AMD64"
    env.update(python_version=".".join(version.split(".")[:2]), python_full_version=version,
               sys_platform=sys_platform, platform_system=system, platform_machine=machine,
               os_name=os_name, extra=extra)
    return env


def requirement_edges(name, version, target, extra="", metadata=None):
    record = artifact(name, version)
    requirements = record.get("requirements", []) if metadata is None else metadata
    for raw in requirements:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker and not req.marker.evaluate(marker_environment(target, extra)):
            continue
        yield {"from": f"{name}=={version}", "to": canonicalize_name(req.name),
               "specifier": str(req.specifier), "requirement": raw, "extra": extra,
               "evidence": evidence(record, record.get("metadata_path"))}


def finding(status, detail, reason, refs=()):
    return {"status": status, "detail": detail, "reason": reason, "evidence": list(refs)}


def declared(case, versions, target, metadata):
    caller, provider = case["caller"], case["provider"]
    record = artifact(caller, versions.get(caller))
    raw = metadata.get(caller) if metadata is not None else None
    if not versions.get(provider) or (not record and raw is None):
        return finding("Unknown", "Exact package metadata or version is unavailable.",
                       "metadata_unavailable")
    edges = [edge for edge in requirement_edges(caller, versions.get(caller), target,
                                                case.get("extra", ""), raw)
             if edge["to"] == provider]
    if not edges:
        return finding("Relationship undeclared", "No active dependency edge was found.",
                       "no_active_edge")
    allowed = all(SpecifierSet(edge["specifier"]).contains(versions[provider], prereleases=True)
                  for edge in edges)
    result = finding("Allowed" if allowed else "Excluded",
                     f'{provider} {versions[provider]} · ' + ", ".join(e["requirement"] for e in edges),
                     "active_requirement", [edge["evidence"] for edge in edges])
    result["edges"] = edges
    return result


def calls(case, versions, proxy_mode="default"):
    caller, provider = case["caller"], case["provider"]
    source = artifact(caller, versions.get(caller))
    dependency = artifact(provider, versions.get(provider))
    path, method, keyword = case["call"]
    dest, definition = case["definition"]
    source_facts = source.get("sources", {}).get(path, {})
    target_facts = dependency.get("sources", {}).get(dest, {})
    target = case.get("call_target", "translate_btn.click" if method == "click" else "super().__init__")
    matches = [entry for entry in source_facts.get("calls", [])
               if entry[0] == target and entry[1] == keyword]
    guards = [entry for entry in source_facts.get("guards", [])
              if entry[0] == "proxies is not None" and "'proxies'" in entry[1]]
    signature = next((item for item in target_facts.get("definitions", [])
                      if item[0] == definition), None)
    transport = next((entry for entry in source_facts.get("calls", [])
                      if entry[0] == "super().__init__" and entry[1] == "transport"
                      and entry[3] == "transport"), None)
    if caller == "starlette" and signature and not matches and transport:
        return finding("Signature accepts", "The TestClient forwards transport= and omits app=.",
                       "keyword_omitted", [evidence(source, path, transport[2]),
                                           evidence(dependency, dest, signature[3])])
    if guards and caller == "anthropic":
        matches = []
    if not signature or (not matches and not guards):
        return finding("Unknown", "No supported static call trace for this version pair.",
                       "unsupported_trace")
    line = matches[0][2] if matches else guards[0][2]
    refs = [evidence(source, path, line), evidence(dependency, dest, signature[3])]
    if guards and not matches and proxy_mode == "default":
        return finding("Signature accepts", "The default path omits proxies; explicitly supplied proxies follow a separate path.",
                       "keyword_omitted", refs)
    if signature[2] and keyword not in signature[1]:
        return finding("Unknown", f"Cannot trace {keyword} through a variadic parameter.",
                       "variadic_signature", refs)
    compatible = keyword in signature[1]
    return finding("Signature accepts" if compatible else "Signature rejects",
                   f"{caller} forwards {keyword}= via {target}; {provider} {versions[provider]} "
                   + ("accepts it." if compatible else "has no such parameter."),
                   "keyword_present" if compatible else "keyword_removed", refs)


def imports(versions):
    gradio = artifact("gradio", versions.get("gradio"))
    hub = artifact("huggingface-hub", versions.get("huggingface-hub"))
    oauth = gradio.get("sources", {}).get("gradio/oauth.py", {})
    root = hub.get("sources", {}).get("huggingface_hub/__init__.py")
    imported = next((item for item in oauth.get("imports", []) if item[0] == "huggingface_hub"), None)
    if imported is None or not root:
        return finding("Unknown", "Exact import or export evidence is unavailable.", "missing_import_evidence")
    _, symbol, line = imported
    export = root["exports"].get(symbol)
    return finding("Import present" if export else "Import missing",
                   f"gradio.oauth imports huggingface_hub.{symbol}.", "indexed_exports",
                   [evidence(gradio, "gradio/oauth.py", line),
                    evidence(hub, "huggingface_hub/__init__.py", export)])


def recorded_runtime(case, versions, target, proxy_mode):
    caller = case["caller"]
    label = ("In-process TestClient request" if caller == "starlette" else
             "SyncAPIClient explicit proxy construction" if proxy_mode == "explicit" else
             "Anthropic default client construction")
    if caller in {"starlette", "anthropic"} and target[1] == "x86_64-pc-windows-msvc":
        for record in resource("runtime"):
            if (record["caller"], record["caller_version"], record["httpx"], record["python"]) != (
                caller, versions.get(caller), versions.get("httpx"), target[0]
            ):
                continue
            check = record["checks"][label]
            detail = check.get("result", check.get("detail"))
            return {**finding("Smoke-tested" if check["outcome"] == "pass" else "Smoke test failed",
                f'{label} · {detail} · Python {record["python"]} on {record["platform"]}',
                "recorded_scoped_smoke"), "record": record, "scope": label,
                "command": f"python tools/smoke_httpx.py {caller}"}
    return finding("Not run", case["runtime"], "runtime_not_run")


def analyze(case_id, versions, target, metadata=None, proxy_mode="default"):
    case = CASES[case_id]
    result = {"declared": declared(case, versions, target, metadata),
              "call": calls(case, versions, proxy_mode),
              "dependency": finding("Not checked", "No resolver attempt for this view.", "not_resolved"),
              "runtime": recorded_runtime(case, versions, target, proxy_mode)}
    if metadata is not None and case.get("source_commit"):
        result["call"] = finding("Unknown",
            "Installed version metadata alone cannot identify the exact Speaches checkout.",
            "source_identity_unverified")
    if case_id == "pdf2zh-gradio":
        result["import"] = imports(versions)
    return result


def version_diff(baseline, candidate, complete=False):
    names = sorted(set(baseline) | set(candidate)) if complete else sorted(candidate)
    return [{"package": name, "before": baseline.get(name), "after": candidate.get(name),
             "kind": ("added" if complete else "unobserved") if name not in baseline else
                     "removed" if name not in candidate else "changed"}
            for name in names if baseline.get(name) != candidate.get(name)]


def baseline_for(case, baseline_id):
    if baseline_id == "incident":
        return case["baseline"]
    if baseline_id == "unknown":
        return {case["caller"]: case["baseline"][case["caller"]]}
    return case.get("alternates", {})[baseline_id]


def indexed_conflict(versions, target):
    edges = [edge for name in ("gradio", "fastapi")
             for edge in requirement_edges(name, versions.get(name), target)
             if edge["to"] == "starlette"]
    if len(edges) == 2:
        upper = any(spec.operator == "<" and spec.version == "1.0"
                    for edge in edges for spec in SpecifierSet(edge["specifier"]))
        lower = any(spec.operator == ">=" and spec.version == "1.6.0"
                    for edge in edges for spec in SpecifierSet(edge["specifier"]))
        if upper and lower:
            return {**finding("Conflict", "The active Starlette intervals do not overlap.",
                              "disjoint_starlette_intervals"), "edges": edges}
    return finding("Not checked", "A complete resolution has not been checked.", "not_resolved")


def source_fixture_resolution(case, baseline_id, version):
    if not case.get("source_commit") or baseline_id != "incident":
        return None
    capture = resource("recorded_speaches")
    if capture.get("source_commit") != case["source_commit"] or capture.get("target") != case["target"]:
        return None
    record = capture["records"].get(version)
    if not record or record["candidate"].get(case["provider"]) != version:
        return None
    return {**record, "target": capture["target"], "date": capture["date"]}


def hosted_plan(case_id, baseline_id, candidate_id, strategy):
    case = CASES[case_id]
    baseline = baseline_for(case, baseline_id)
    target = case["target"]
    report = {"case_id": case_id, "title": case["title"], "issue": case["issue"],
              "catalog_revision": REVISION, "baseline_id": baseline_id,
              "target": target, "baseline": baseline, "baseline_count": len(baseline),
              "candidate_id": candidate_id, "strategy": strategy,
              "findings": analyze(case_id, baseline, target,
                                  proxy_mode="explicit" if baseline_id == "explicit" else "default"),
              "plans": []}
    if case.get("source_commit"):
        report["source_commit"] = case["source_commit"]
    if strategy != "analyze":
        name, version = candidate_id.split("==")
        proposed = {**baseline, name: version}
        findings = analyze(case_id, proposed, target,
                           proxy_mode="explicit" if baseline_id == "explicit" else "default")
        dependency = indexed_conflict(proposed, target) if case_id == "pdf2zh-gradio" else findings["dependency"]
        if case_id != "pdf2zh-gradio" and findings["declared"]["status"] == "Allowed":
            dependency = finding("Indexed constraints pass",
                f'The caller\'s active {case["provider"]} requirement accepts this version. Transitive resolution was not run.',
                "indexed_direct_requirement")
        keep = {"strategy": "keep", "findings": {**findings, "dependency": dependency},
                "diff": version_diff(baseline, proposed)}
        if dependency["status"] == "Conflict" and baseline_id == "incident":
            keep["uv_output"] = resource("recorded").get("keep_uv_output", "")
        source_run = source_fixture_resolution(case, baseline_id, version)
        if source_run:
            findings["dependency"] = finding("Recorded uv resolution",
                f'{len(source_run["candidate"])} packages · {source_run["date"]} · '
                "Pinned source declarations only. Checkout lock and uv overrides were excluded.",
                "recorded_source_only_uv")
            keep.update(source_run, findings=findings,
                        diff=version_diff(baseline, source_run["candidate"]))
        report["plans"].append(keep)
        if strategy == "compare" and case_id == "pdf2zh-gradio" and baseline_id == "incident":
            recorded = resource("recorded")
            if recorded and recorded["candidate"].get(name) == version and recorded["target"] == target:
                findings = analyze(case_id, recorded["candidate"], target)
                findings["dependency"] = finding("Recorded uv resolution",
                    f'{len(recorded["candidate"])} packages · {recorded["date"]} · {recorded["uv_version"]}',
                    "recorded_uv")
                report["plans"].append({"strategy": "related", "findings": findings,
                    "diff": version_diff(baseline, recorded["candidate"]), **recorded})
    report["ranked_plans"] = [plan["strategy"] for plan in report["plans"]
                              if plan["findings"]["dependency"]["reason"] == "recorded_uv"
                              and plan["findings"]["call"]["status"] == "Signature accepts"]
    report["reply"] = issue_reply(report)
    return report


def issue_reply(report):
    base = report["findings"]
    lines = [f'### {report["title"]}', "", ", ".join(f"{k}=={v}" for k, v in report["baseline"].items()),
             f'- Declared range: {base["declared"]["detail"]}',
             f'- Downstream call: {base["call"]["detail"]}']
    if "import" in base:
        lines.append(f'- Import: {base["import"]["status"]} · {base["import"]["detail"]}')
    for plan in report["plans"]:
        dependency = plan["findings"]["dependency"]
        lines.append(f'- {report["candidate_id"]} / {plan["strategy"]}: '
                     f'{dependency["status"]} · {dependency["detail"]}')
        lines.extend(f'  - {edge["from"]} → {edge["requirement"]}' for edge in dependency.get("edges", []))
        lines.extend(f'  - {row["package"]}: {row["before"]} → {row["after"]}'
                     for row in plan.get("diff", []) if row["kind"] == "changed")
    for plan in report["plans"]:
        lines.append(f'- Runtime / {plan["strategy"]}: {plan["findings"]["runtime"]["detail"]}')
    lines.extend(["", base["runtime"]["detail"], "", f'[Incident]({report["issue"]})'])
    refs = {ref["url"]: ref["wheel"] or ref["path"]
            for layer in base.values() for ref in layer["evidence"] if ref["url"]}
    for plan in report["plans"]:
        refs.update({ref["url"]: ref["wheel"] or ref["path"] for layer in plan["findings"].values()
                     for ref in layer["evidence"] if ref["url"]})
    for findings in [base, *(plan["findings"] for plan in report["plans"])]:
        for layer in findings.values():
            for ref in layer["evidence"]:
                if ref.get("source_url"):
                    refs[ref["source_url"]] = ref["path"]
    lines.extend(f'- [{name}]({url})' for url, name in refs.items())
    return "\n".join(lines)
