"""Score locked pairs. Unknowns and setup errors cannot earn unique credit."""
from collections import Counter
from datetime import datetime
from pathlib import Path
import json
import re
import sys

from run import EXPECTED, LOCK, RULE, ROOT, RULE_HASH, frozen, save, sha

TOOLS = ("reknit", "mypy", "deptime", "pyupcheck", "import")
ERROR = "setup_failed"
BUCKETS = ("caught", "missed", "break_unknown", "correct_safe", "false_alarm",
           "safe_unknown", "unknown", ERROR, "break_setup_failed", "safe_setup_failed")


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def parse(name, obj, case):
    if not obj or "error" in obj:
        return ERROR, obj.get("error", "Missing result")
    if name in ("import", "mypy"):
        before, after = obj["runs"]
        if any(p["exit"] not in (0, 1) for p in (before, after)):
            return ERROR, "Command failed or timed out"
        if name == "import":
            if before["exit"]:
                return ERROR, "Original imports failed"
            if after["exit"]:
                return ("alarm", "New matching import failure") if re.search(
                    case["error"], after["stderr"], re.I) else ("unknown", "Different exception")
            return "clear", "All top-level imports succeeded"
        old, new = (set(l for l in p["stdout"].splitlines() if ": error:" in l)
                    for p in (before, after))
        if any(p["exit"] and not e for p,e in zip((before,after),(old,new))):
            return ERROR, "No parseable mypy diagnostics"
        delta = new - old
        if any("[import-untyped]" not in l and "[import-not-found]" not in l for l in delta):
            return "alarm", " | ".join(sorted(delta))[:400]
        if any("[import-untyped]" in l or "[import-not-found]" in l for l in old | new):
            return "unknown", "Module missing or type checking skipped"
        return "clear", "No new diagnostic"
    if name == "reknit":
        changes = obj["changes"]
        if changes["introduced"]:
            return "alarm", "New static failure"
        if changes["inconclusive"] or not obj["checks"] or obj["summary"]["candidate"]["unknown"]:
            return "unknown", "No coverage or inconclusive dependency evidence"
        if changes["persistent"]:
            return "unknown", "Failure already present before upgrade"
        return "clear", "No new static failure"
    rc, data = obj.get("exit"), obj.get("parsed", {})
    if rc == 2:
        return "unknown", "No comparison available"
    if rc not in (0, 1) or not data:
        return ERROR, "Tool error or invalid JSON"
    if name == "deptime":
        if not isinstance(data.get("breaks"), int):
            return ERROR, "Unexpected breaks field"
        blocked = [k for k in ("not_covered", "not_indexed", "unresolved", "pins_unread",
                               "skipped", "files_unreadable") if data.get(k)]
        if blocked or len(data.get("checked", [])) != 1:
            return "unknown", ", ".join(blocked) or "No checked upgrade"
        entry = data["checked"][0]
        change = entry["change"]
        if (change["package"], change["from_version"], change["to_version"]) != (
                case["dep"], case["old"], case["next"]) or not entry.get("exact"):
            return "unknown", "Unmatched comparison"
        if data["breaks"] > 0:
            return "alarm", f'{data["breaks"]} break(s)'
        if not entry.get("uses"):
            return "unknown", "Zero direct usages"
        if any(n.get("status") == "unknown" for n in entry.get("notices", [])):
            return "unknown", "Unresolved usage in notices"
        return "clear", "Checked upgrade with no reported breaks"
    results = data.get("results", [])
    if len(results) != 1:
        return "unknown", "No single comparison"
    result = results[0]
    if (result.get("package"), result.get("current_version"), result.get("target_version")) != (
            case["dep"], case["old"], case["next"]):
        return "unknown", "Unmatched comparison"
    if result.get("breaking_count", 0):
        return "alarm", "Breaking finding"
    if result.get("error"):
        return ERROR, "Comparison failed"
    if result.get("no_usages"):
        return "unknown", "Zero direct usages"
    if result.get("unchecked"):
        return "unknown", "Unchecked"
    return "clear", "No breaking finding"


def validate(out, case, proof):
    """Recheck raw process output and all other pins, not just the driver's verdict."""
    envs = load(out / ("env-" + case["id"].split("_")[0] + ".json"))
    a, b = (envs.get(case[key], {}) for key in ("old", "next"))
    dep = case["dep"]
    if not all(v.get("metadata") == "passed" and v.get("pins") for v in (a,b)):
        return False
    if a["pins"].get(dep) != case["old"] or b["pins"] != {**a["pins"], dep:case["next"]}:
        return False
    if not proof.get("verified") or proof["observed"] != case["expect"]:
        return False
    old, new = proof["runs"]
    if old["exit"] != 0:
        return False
    if case["expect"] == "safe":
        return new["exit"] == 0
    return new["exit"] > 0 and bool(re.search(case["error"], new["stdout"] + new["stderr"], re.I))


def decision(rows, unchanged):
    hits = [r["id"] for r in rows if r["scores"]["reknit"] == "caught"
            and all(r["scores"][k] == "missed" for k in TOOLS[1:])]
    incomplete = not unchanged or any(ERROR in r["scores"].values() for r in rows)
    alarms = sum(r["scores"]["reknit"] == "false_alarm" for r in rows)
    passed = len(hits) >= 3 and alarms <= 1 and not incomplete
    return ("CONTINUE" if passed else "STOP"), hits, incomplete


def main(out):
    locked = load(out / "lock.json")
    if sha(LOCK) != EXPECTED or locked["lock_sha256"].lower() != EXPECTED:
        raise ValueError("Case lock changed")
    original = locked if "files" in locked else load(ROOT / "evidence/indirect-start.json")
    hashes = {f["file"]:f["sha256"].lower() for f in original["files"]}
    same = (hashes == {f["file"]:f["sha256"] for f in frozen()}
            and sha(RULE) == original["rule_hash"].lower() == RULE_HASH)
    cases = json.loads(LOCK.read_text())["cases"]
    assert Counter(c["expect"] for c in cases) == {"safe":8,"break":8}
    assert len(set(c["id"] for c in cases)) == 16 and len(set(c["caller"] for c in cases)) >= 6
    stats = {name:Counter(dict.fromkeys(BUCKETS, 0)) for name in TOOLS}
    seconds = Counter()
    rows = []
    for c in cases:
        cid = c["id"]
        proof = load(out / f"verify-{cid}.json")
        ok = validate(out, c, proof)
        static = load(out / f"static-{cid}.json")
        scores, reasons = {}, {}
        for tool in TOOLS:
            raw = load(out / f"{tool}-{cid}.json") if tool in ("deptime","pyupcheck") else static.get(tool,{})
            seconds[tool] += raw.get("seconds", 0)
            verdict, detail = parse(tool, raw, c) if ok else (ERROR, "Invalid or missing runtime pair")
            if verdict == "alarm":
                verdict = "caught" if c["expect"] == "break" else "false_alarm"
            if verdict == "clear":
                verdict = "missed" if c["expect"] == "break" else "correct_safe"
            stats[tool][verdict] += 1
            if verdict in (ERROR, "unknown"):
                stats[tool][c["expect"] + "_" + verdict] += 1
            scores[tool], reasons[tool] = verdict, detail
        rows.append({"id":cid, "expected":c["expect"], "observed":proof.get("observed"),
                     "verified":ok, "scores":scores, "details":reasons})
    verdict, hits, incomplete = decision(rows, same)
    for row in rows:
        row["unique"] = row["id"] in hits
    phases = {k: load(out / (k + ".json")) for k in ("docker", "python-image", "build", "index-image",
                                                       "index", "env-build", "verify", "static", "deptime", "pyupcheck")}
    durations = {k: v["seconds"] for k,v in phases.items() if v}
    if any(v.get("exit") for v in phases.values()):
        raise ValueError("Incomplete phase. Review logs.")
    overall = load(out / "timing.json")
    if not overall:
        end = max(datetime.fromisoformat(v["finish"].replace("Z","+00:00")) for v in phases.values() if "finish" in v)
        def elapsed(start):
            return round((end-datetime.fromisoformat(start.replace("Z","+00:00"))).total_seconds(),3)
        overall = {"gross_from_readiness":elapsed(original["started_utc"]),
                   "from_case_lock":elapsed(locked["locked_at"]), "finish":end.isoformat()}
    summary = {"decision":verdict, "unchanged":same, "unique":hits,
               "verified_pairs":sum(r["verified"] for r in rows),
               "setup_incomplete":incomplete, "times":overall, "stages":durations,
               "tool_seconds":{k:round(v,3) for k,v in seconds.items()}, "totals":stats, "rows":rows}
    save(out / "summary.json", summary)
    print(json.dumps({k:v for k,v in summary.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
