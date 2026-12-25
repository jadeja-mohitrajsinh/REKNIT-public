"""One-command clean-room replay. Run on a machine with Python 3.10+ and Linux Docker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

DRIVER = Path(__file__).resolve().parent
ROOT = DRIVER.parents[1]
LOCK = ROOT / "evidence/indirect-locked.json"
RULE = ROOT / "evidence/indirect-decision-rule.md"
EXPECTED = "842147041d4997f3330a18e6d62ca3be1a0f56970fa7ef2023c078a71e24eb01"
RULE_HASH = "4e9d224ac20bb8e314457dddb7dc2cf94b914fcdcd71904dea984fc21d74e54f"
LIMITS = ["--rm", "--init", "--cap-drop=ALL", "--security-opt=no-new-privileges",
          "--pids-limit=256", "--memory=3g", "--cpus=3", "-e", "HOME=/tmp",
          "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "OPENBLAS_NUM_THREADS=1",
          "-e", "OMP_NUM_THREADS=1", "-e", "MPLBACKEND=Agg", "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1"]


def sha(file):
    # Only the two locked inputs use canonical LF. Analyzer snapshots are byte-exact.
    raw = file.read_bytes()
    return hashlib.sha256(raw.replace(b"\r\n", b"\n") if file in (LOCK, RULE) else raw).hexdigest()


def frozen():
    return [{"file":f.name, "sha256":sha(f)} for f in sorted((ROOT / "snippetcompat").iterdir()) if f.is_file()]


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def replay_pins():
    pins = {}
    for case in json.loads(LOCK.read_text())["cases"]:
        key = case["id"].split("_")[0]
        recorded = json.loads((ROOT / "evidence/indirect" / f"env-{key}.json").read_text())
        for version in [case["old"], case["next"]]:
            pins.setdefault(key, {})[version] = recorded[version]["pins"]
    return pins


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="New empty output directory")
    parser.add_argument("--keep-volumes", action="store_true")
    args = parser.parse_args()
    batch = "reknit-indirect-" + uuid.uuid4().hex[:12]
    out = (args.output or ROOT / "release" / batch).resolve()
    out.mkdir(parents=True, exist_ok=False)
    print("Output:", out, flush=True)
    if sha(LOCK) != EXPECTED or sha(RULE) != RULE_HASH:
        raise SystemExit("Matrix or decision rule differs from the registered experiment.")
    start = time.perf_counter()
    before = frozen()
    save(out / "lock.json", {"locked_at":now(), "lock_sha256":sha(LOCK), "rule_hash":sha(RULE),
                             "files":before, "volume":batch})
    save(out / "replay-pins.json", replay_pins())
    os.environ.setdefault("DOCKER_API_VERSION", "1.45")
    images = {"tools":"reknit-indirect:local", "index":"reknit-indirect-index:local"}
    mounts = ["-v", f"{DRIVER}:/driver:ro", "-v", f"{LOCK}:/lock.json:ro", "-v", f"{out}:/out:rw"]
    volumes = []

    def stage(name, *cmd):
        ts, wall = time.perf_counter(), now()
        with (out / f"{name}.log").open("w", encoding="utf-8") as log:
            rc = subprocess.call(["docker", *cmd], stdout=log, stderr=subprocess.STDOUT)
        seconds = round(time.perf_counter()-ts, 3)
        save(out / f"{name}.json", {"start":wall, "finish":now(), "seconds":seconds, "exit":rc})
        print(name, seconds, "s", "exit", rc, flush=True)
        if rc:
            raise SystemExit(f"Failed {name}. Inspect {out / (name+'.log')}")

    def execute(name):
        idx = name == "deptime"
        network = "bridge" if name == "pyupcheck" else "none"
        extra = []
        if name in ("verify", "static"):
            extra.extend(["-v", batch + ":/data:ro"])
        if name == "static":
            extra.extend(["-v", f"{ROOT / 'snippetcompat'}:/frozen/snippetcompat:ro"])
        if idx:
            extra.extend(["-v", batch + "-idx:/tmp"])
        stage(name, "run", *LIMITS, *mounts, *extra, "--network=" + network,
              images["index" if idx else "tools"], "python", "/driver/compare.py", name)

    try:
        stage("docker", "version", "--format", "{{.Server.Version}}")
        for volume in [batch, batch + "-idx"]:
            subprocess.run(["docker", "volume", "create", volume], check=True)
            volumes.append(volume)
        stage("build", "build", "-t", images["tools"], str(DRIVER))
        stage("index-image", "build", "-t", images["index"], "-f", str(DRIVER / "Dockerfile.index"), str(DRIVER))
        stage("index", "run", *LIMITS, "--network=bridge", "-v", batch + "-idx:/tmp",
              images["index"], "deptime", "index", "pull")
        stage("env-build", "run", *LIMITS, *mounts, "--network=bridge", "-v", batch + ":/data",
              images["tools"], "python", "/driver/build_envs.py")
        execute("verify")
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(execute, ["static", "deptime", "pyupcheck"]))
        save(out / "timing.json", {"wall":round(time.perf_counter()-start, 3), "finish":now(),
                                    "unchanged":before == frozen() and sha(LOCK) == EXPECTED})
        subprocess.run([sys.executable, str(DRIVER / "score.py"), str(out)], check=True)
    finally:
        if not args.keep_volumes:
            for volume in volumes:
                subprocess.run(["docker", "volume", "rm", volume], check=False)


if __name__ == "__main__":
    main()
