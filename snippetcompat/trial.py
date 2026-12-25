"""Disposable, wheel-only candidate environments and opt-in trusted unittest runs."""
import json
import os
import shutil
import subprocess
import tempfile
from importlib.metadata import distributions
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import Version

from .installed_api import site_packages
from .scan import SKIP


class Incomplete(Exception):
    """Missing tools, test collection or environmental evidence."""


class NoTests(Incomplete):
    """Discovery succeeded but found no tests to compare."""


def python_path(venv):
    venv = Path(venv)
    # A host-created venv uses Scripts on Windows and bin on POSIX. A Docker
    # venv mounted into a Windows workspace still has the Linux bin layout, so
    # do not use the host OS as the only discriminator.
    candidates = (
        venv / "Scripts" / "python.exe",
        venv / "Scripts" / "python",
        venv / "bin" / "python",
        venv / "bin" / "python3",
    )
    for path in candidates:
        if path.is_file():
            return path
    raise ValueError(f"Python executable missing from {venv}; checked Scripts and bin layouts")


def snapshot(venv):
    config = (venv / "pyvenv.cfg").read_text(encoding="utf-8").lower().replace(" ", "")
    if "include-system-site-packages=true" in config:
        raise ValueError("Use an isolated virtual environment without system packages.")
    pins = {}
    for dist in distributions(path=[str(site_packages(venv))]):
        name = canonicalize_name(dist.metadata["Name"], validate=True)
        if name in pins or dist.read_text("direct_url.json") or Version(dist.version).local:
            raise ValueError(f"{name}: discovery requires unique, index-installed packages")
        pins[name] = str(Version(dist.version))
    return dict(sorted(pins.items()))


def run(command, directory, *, test_home=None, timeout=120):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("UV_", "PIP_", "PYTHON")) and k != "VIRTUAL_ENV"}
    if "-I" in command:
        bin_dir = Path(command[0]).parent
        if test_home is not None:
            # Do not pass developer credentials or config paths into test code.
            # File and network access still use the current OS account.
            env = {k: v for k, v in env.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "TZ"}}
            env["PATH"] = os.defpath
            env.update(dict.fromkeys(("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR",
                                      "APPDATA", "LOCALAPPDATA"), str(test_home)))
        env["VIRTUAL_ENV"] = str(bin_dir.parent)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    try:
        return subprocess.run(command, cwd=directory, env=env, capture_output=True,
                              timeout=timeout, text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Incomplete(f"{Path(command[0]).name}: {type(exc).__name__}") from exc


def uv_command(uv, work, *args, timeout=120):
    result = run([uv, "--no-config", "--no-progress", "--no-python-downloads",
                  "--cache-dir", str(work / "cache"), *args], work, timeout=timeout)
    if result.returncode:
        raise Incomplete(result.stderr.strip()[-1400:] or "uv command failed")
    return (result.stdout or result.stderr).strip()


def target(python, work):
    proc = run([str(python), "-I", "-B", "-S", "-c",
                "import platform; print(platform.python_implementation(), platform.python_version(), "
                "platform.system(), platform.machine())"], work)
    if proc.returncode or not proc.stdout.strip():
        raise Incomplete("Cannot identify target Python.")
    return proc.stdout.strip()


def pip_check(uv, work, python, *, sandbox=False, image="python:3.12-slim"):
    if sandbox:
        if not sandbox_available():
            raise Incomplete("No container sandbox (Docker) is available; static analysis only.")
        proc = run_in_container(
            image,
            ["python", "-I", "-m", "pip", "--python", "/venv/bin/python", "check"],
            work,
            mounts=[(Path(python).parent.parent, "/venv", "ro")],
            network="none",
        )
        if proc.returncode:
            raise Incomplete(proc.stderr.strip()[-1400:] or "pip check failed in container")
        return "passed"
    uv_command(uv, work, "pip", "check", "--python", str(python))
    return "passed"


def materialize(uv, work, venv, base_python, pins, *, install_timeout=420, sandbox=False,
                memory="1g", cpus="1", image="python:3.12-slim"):
    if sandbox:
        if not sandbox_available():
            raise Incomplete("No container sandbox (Docker) is available; static analysis only.")
        venv.mkdir(parents=True, exist_ok=True)
        cache_dir = work / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        pkg_args = [f"{key}=={value}" for key, value in pins.items()]
        script = (
            # Avoid Linux symlinks on Windows bind mounts. pip's --python runs
            # in the selected interpreter without seeding pip into each lock.
            "python -m venv --copies --without-pip /venv && "
            "if [ -L /venv/lib64 ]; then unlink /venv/lib64; fi && "
            "python -I -m pip --python /venv/bin/python install --no-cache-dir --only-binary :all: --no-deps "
            '--index-url https://pypi.org/simple -- "$@"'
        )
        proc = run_in_container(
            image,
            ["sh", "-c", script, "install", *pkg_args],
            work,
            mounts=[(venv, "/venv", "rw"), (cache_dir, "/tmp/cache", "rw")],
            network="bridge",
            memory=memory,
            cpus=cpus,
            timeout=install_timeout,
        )
        if proc.returncode:
            raise Incomplete(proc.stderr.strip()[-1400:] or "sandboxed install failed")
        return venv / "bin/python"
    uv_command(uv, work, "venv", "--python", str(base_python), str(venv))
    python = python_path(venv)
    # All versions were compiled first. Never let the install choose a different graph.
    uv_command(uv, work, "pip", "install", "--python", str(python), "--only-binary", ":all:",
               "--no-deps", "--index-url", "https://pypi.org/simple",
               *(f"{key}=={value}" for key, value in pins.items()), timeout=install_timeout)
    if snapshot(venv) != pins:
        raise Incomplete("Installed versions differ from the compiled candidate.")
    if target(python, work) != target(base_python, work):
        raise Incomplete("Candidate interpreter differs from baseline.")
    return python


def ignored(directory, names):
    base = Path(directory)
    return [n for n in names if n.startswith(".") or n in SKIP or (base / n).is_symlink()
            or (base / n / "pyvenv.cfg").exists()
            or getattr(base / n, "is_junction", lambda: False)()]


def sandbox_available():
    """Return True only if a live Docker container daemon is reachable."""
    docker = shutil.which("docker")
    if not docker:
        return False
    try:
        proc = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"],
                              capture_output=True, timeout=20, text=True)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_in_container(image, command, workdir, *, mounts=(), network="none",
                     memory="1g", cpus="1", timeout=120):
    """Run a command inside a disposable, secret-free container with resource limits."""
    docker = shutil.which("docker")
    if not docker:
        raise Incomplete("No container sandbox (Docker) is available; static analysis only.")
    cmd = [
        docker, "run", "--rm", "--init",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=256", f"--memory={memory}", f"--cpus={cpus}",
        f"--network={network}",
        "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-w", "/work",
    ]
    for host_path, container_path, mode in mounts:
        cmd.extend(["-v", f"{Path(host_path).resolve()}:{container_path}:{mode}"])
    cmd.append(image)
    cmd.extend(command)
    try:
        env = {k: os.environ[k] for k in ("PATH", "DOCKER_API_VERSION") if k in os.environ}
        return subprocess.run(cmd, cwd=workdir, env=env,
                              capture_output=True, timeout=timeout, text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Incomplete(f"sandboxed container: {type(exc).__name__}") from exc


def run_suite(project, python, work, *, trace=False, sandbox=False,
              memory="1g", cpus="1", timeout=120):
    if sandbox and not sandbox_available():
        raise Incomplete("No container sandbox (Docker) is available; static analysis only.")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        copy = Path(tmp) / "project"
        shutil.copytree(project, copy, ignore=ignored)
        output_dir = Path(tmp) / "out"
        output_dir.mkdir()
        output = output_dir / "results.json"
        if sandbox:
            suite_script = Path(__file__).with_name("_suite.py")
            shutil.copy2(suite_script, copy / "_reknit_suite.py")
            cmd = ["/venv/bin/python", "-I", "-B", "/work/_reknit_suite.py", "/out/results.json"]
            if trace:
                cmd.append("--trace")
            proc = run_in_container(
                "python:3.12-slim", cmd, work,
                mounts=[(copy, "/work", "ro"), (output_dir, "/out", "rw"),
                        (Path(python).parent.parent, "/venv", "ro")],
                network="none", memory=memory, cpus=cpus, timeout=timeout,
            )
        else:
            home = Path(tmp) / "home"
            home.mkdir()
            cmd = [str(python), "-I", "-B", str(Path(__file__).with_name("_suite.py")), str(output)]
            if trace:
                cmd.append("--trace")
            proc = run(cmd, copy, test_home=home, timeout=timeout)
        if proc.returncode or not output.exists():
            raise Incomplete("unittest discovery or test runner failed.")
        result = json.loads(output.read_text(encoding="utf-8"))
        if result["skipped"]:
            raise Incomplete("Some tests were skipped or marked as expected failures.")
        if not result["tests"]:
            if result["status"] != "passed":
                raise Incomplete("The test suite failed before any test ran.")
            raise NoTests("No unittest tests discovered. Only static evidence is available.")
        return result


def check_suite(before, after):
    if before["tests"] != after["tests"]:
        raise Incomplete("Test collection changed between environments.")
    return after["status"] == "passed"
