"""Docker only. Resolve each anchor once, freeze everything except the one upgrade."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import time

DATA = Path("/data")
OUT = Path("/out")
cases = json.loads(Path("/lock.json").read_text())["cases"]
recording = OUT / "replay-pins.json"
expected = json.loads(recording.read_text()) if recording.exists() else {}
os.environ.update(UV_CACHE_DIR="/data/uv", UV_HTTP_TIMEOUT="180", UV_NO_PROGRESS="1",
                  UV_NO_PYTHON_DOWNLOADS="1", UV_LINK_MODE="hardlink")


def run(*cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    if proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout)[-1000:])
    return proc.stdout


def build(case):
    name = case["id"].split("_")[0]
    safe = next(s for s in cases if s["id"] == name + "_safe")
    assert safe["next"] == case["old"] and safe["operation"] == case["operation"]
    base = DATA / name
    base.mkdir(exist_ok=True)
    saved = OUT / f"env-{name}.json"
    row = json.loads(saved.read_text()) if saved.exists() else {}
    for version in [case["old"], case["next"], safe["old"]]:
        if row.get(version, {}).get("pins"):
            continue
        start = time.perf_counter()
        dest = base / version
        python = str(dest / "bin/python")
        try:
            run("uv", "venv", "--clear", "--python", "/usr/local/bin/python", str(dest))
            cmd = ["uv", "pip", "install", "--python", python, "--only-binary", ":all:",
                   case["caller"], *case["extra"], case["dep"] + "==" + version]
            if expected:
                constraint = base / "recorded.txt"
                constraint.write_text("".join(f"{p}=={v}\n" for p,v in expected[name][version].items()))
                cmd += ["-c", str(constraint)]
            elif version != case["old"]:
                cmd += ["-c", str(base / "constraints.txt")]
            run(*cmd)
            run("uv", "pip", "check", "--python", python)
            pins = dict(line.split("==", 1) for line in run("uv", "pip", "freeze", "--python", python).splitlines())
            assert pins[case["dep"]] == version
            if expected and pins != expected[name][version]:
                raise RuntimeError("Pins differ from recorded environment")
            others = {p:v for p,v in pins.items() if p != case["dep"]}
            if version == case["old"]:
                (base / "constraints.txt").write_text("".join(f"{p}=={v}\n" for p,v in others.items()))
            elif pins != {**row[case["old"]]["pins"], case["dep"]: version}:
                raise RuntimeError("Unexpected change outside the upgrade: " + str(set(pins.items()) ^ set(row[case["old"]]["pins"].items())))
            item = {"pins":pins, "metadata":"passed"}
        except Exception as exc:
            item = {"error": str(exc)[:1000]}
        item["seconds"] = round(time.perf_counter() - start, 3)
        if version in row:
            item["earlier"] = row[version]
        row[version] = item
        saved.write_text(json.dumps(row, indent=2))
        print(name, version, item["seconds"], item.get("error", "ready"), flush=True)
        if "error" in item and version == case["old"]:
            break


with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    list(pool.map(build, [c for c in cases if c["expect"] == "break"]))
