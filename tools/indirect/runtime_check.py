"""Run inside offline Docker with the original environments mounted read-only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, "/frozen")
from snippetcompat.runtime import compare

start = time.monotonic()
for case in json.loads(Path("/lock.json").read_text())["cases"]:
    name = case["id"]
    chain = name.split("_")[0]
    source = case["imports"] + "\n" + case["operation"] + "\n"
    versions = case["old"], case["next"]
    began = time.monotonic()
    with tempfile.TemporaryDirectory() as wd:
        Path(wd, "app.py").write_text(source)

        def run(index, args):
            python = f"/data/{chain}/{versions[index]}/bin/python"
            return subprocess.run([python, *args], cwd=wd, capture_output=True,
                                  text=True, errors="replace", timeout=150)

        try:
            result = compare(source, run)
        except (OSError, subprocess.TimeoutExpired) as exc:
            result = {"status":"setup_failed", "reason":str(exc)}
        result["seconds"] = round(time.monotonic() - began, 3)
        Path("/out", name + ".json").write_text(json.dumps(result, indent=2))
        print(name, result["status"], result.get("after", {}).get("exception"), flush=True)
print("seconds", time.monotonic() - start)
