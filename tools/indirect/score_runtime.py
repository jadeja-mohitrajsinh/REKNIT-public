"""Evaluate saved differential outputs only after both runs have finished."""
from collections import Counter
from pathlib import Path
import json
import re
from run import EXPECTED, LOCK, sha

if sha(LOCK) != EXPECTED:
    raise ValueError("Changed matrix")
out = LOCK.parent / "runtime"
rows = {}
totals = Counter(dict.fromkeys(["caught", "missed", "unknown", "false_alarm", "correct_safe", "setup_failed"], 0))
for case in json.loads(LOCK.read_text())["cases"]:
    name = case["id"]
    result = json.loads((out / (name+".json")).read_text())
    status = result["status"]
    old, new = result.get("before", {}), result.get("after", {})
    if status in ("setup_failed", "unknown"):
        score = status
    elif old["exit"] != 0:
        score = "unknown"
    elif case["expect"] == "safe":
        score = "correct_safe" if new["exit"] == 0 and status == "passed" else "false_alarm"
    elif (new["exit"] > 0 and status == "regression"
          and re.search(case["error"], new.get("exception") or "", re.I)):
        score = "caught"
    else:
        score = "missed"
    rows[name] = score
    totals[score] += 1
summary = {"matrix":EXPECTED, "mode":"supplied operation, recorded environments", "totals":totals, "rows":rows}
print(json.dumps(summary, indent=2))
(out / "summary.json").write_text(json.dumps(summary, indent=2)+"\n")
