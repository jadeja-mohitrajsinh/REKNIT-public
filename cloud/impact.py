"""Read-only static map of a pinned checkout. No repository build steps."""
import json
import secrets
import subprocess
from pathlib import Path


def map_checkout(checkout, focus=""):
    build = Path(__file__).resolve().parents[1] / "map"
    tag = "reknit-map:review"
    if build.is_dir():
        for image in ("public.ecr.aws/docker/library/node:24-slim", "node:24-slim"):
            result = subprocess.run(["docker", "build", "--build-arg", "NODE_IMAGE="+image,
                                     "-t", tag, "-f", "Dockerfile.map", "."], cwd=build, timeout=100)
            if result.returncode == 0:
                break
        else:
            raise RuntimeError("MAP image unavailable")
    name = "map-" + secrets.token_hex(8)
    command = ["docker", "run", "--rm", "--name", name, "--init", "--network=none",
               "--read-only", "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--memory=1g", "--cpus=2", "--pids-limit=80", "--log-driver=none",
               "--tmpfs=/tmp:size=160m,mode=1777", "-v", str(checkout.resolve())+":/source:ro", tag, focus]
    try:
        data = subprocess.check_output(command, timeout=75, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], timeout=10, check=False)
        raise
    if len(data) > 420000:
        raise ValueError("MAP output too large")
    result = json.loads(data)
    if result.get("version") != 1:
        raise ValueError("Unexpected MAP format")
    return result
