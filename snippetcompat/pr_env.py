"""Materialize two immutable Git snapshots without executing repo build hooks."""

import hashlib
import io
import re
import subprocess
import sys
import uuid
import zipfile
from pathlib import PureWindowsPath

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .trial import snapshot

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


UV = "0.8.22"


def run(cmd, *, cwd=None, timeout=180, data=None):
    p = subprocess.run(
        cmd,
        check=False,
        cwd=cwd,
        input=data,
        capture_output=True,
        timeout=timeout,
    )
    if p.returncode:
        stderr = p.stderr.decode(errors="replace")
        if cmd[:2] == ["docker", "build"]:
            detail = [
                re.sub(r"^#\d+\s+[\d.]+\s+", "", s).strip()
                for s in stderr.splitlines()
                if re.search(
                    r"error:|because |no solution|requires python|not found|incompatible|no compatible|failed to download",
                    s,
                    re.I,
                )
                and "failed to solve" not in s.lower()
            ]
            raise ValueError(
                "Environment build failed. "
                + (
                    " ".join(detail)[:650]
                    or "Check Python, wheel availability and lock consistency."
                )
            )
        raise ValueError(stderr[-1400:] or "Command failed: " + cmd[0])
    return p.stdout


def extract(raw, dest, limit):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if len(z.filelist) > 60000 or sum(e.file_size for e in z.filelist) > limit:
            raise ValueError("Snapshot exceeds the review limit")
        for e in z.filelist:
            if e.is_dir():
                continue
            parts = e.filename.split("/")
            if (
                e.external_attr >> 28 == 10
                or "\\" in e.filename
                or ":" in e.filename
                or any(
                    part in ("", ".", "..")
                    or part.endswith((" ", "."))
                    or PureWindowsPath(part).is_reserved()
                    for part in parts
                )
            ):
                raise ValueError("Unsupported path or symlink: " + e.filename)
            path = dest.joinpath(*parts)
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as out:
                out.write(z.read(e))


def checkout(repo, ref, path):
    sha = (
        run(
            ["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
            cwd=repo,
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{40,64}", sha):
        raise ValueError("Invalid Git revision")
    archive = run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "archive",
            "--format=zip",
            sha,
        ],
        cwd=repo,
    )
    extract(archive, path, 150_000_000)
    for name in ("uv.lock", "pyproject.toml", ".reknit.toml"):
        if run(["git", "ls-tree", sha, "--", name], cwd=repo) and (
            not (path / name).is_file()
            or (path / name).read_bytes()
            != run(["git", "show", sha + ":" + name], cwd=repo)
        ):
            raise ValueError("Git archive changed or omitted " + name)
    return sha


def toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def project_python(root):
    """Prefer the base project's interpreter. Never change Python between trials."""
    pin = root / ".python-version"
    if pin.exists():
        value = pin.read_text().strip()
        if not re.fullmatch(r"3\.1[1-4](?:\.\d{1,3})?", value):
            raise ValueError(
                "Expected a single Python 3.11–3.14 version in .python-version."
            )
        return value
    spec = SpecifierSet(
        toml(root / "pyproject.toml").get("project", {}).get("requires-python", "")
    )
    for minor in ["3.12", "3.13", "3.14", "3.11"]:
        if any(spec.contains(f"{minor}.{patch}") for patch in range(31)):
            return minor
    raise ValueError("No supported Python interpreter matches requires-python.")


def test_flags(root):
    manifest = toml(root / "pyproject.toml")
    extras = manifest.get("project", {}).get("optional-dependencies", {})
    groups = manifest.get("dependency-groups", {})
    for name in ("test", "tests", "dev"):
        for source, flag in ((groups, "--group"), (extras, "--extra")):
            if any(
                isinstance(x, str)
                and canonicalize_name(Requirement(x).name) == "pytest"
                for x in source.get(name, [])
            ):
                return f"{flag} {name}"
    return ""


def validate(root):
    manifest = toml(root / "pyproject.toml")
    project = manifest.get("project", {})
    if not project.get("name") or "dependencies" in project.get("dynamic", []):
        raise ValueError("Expected a static root pyproject.toml project")
    uv = manifest.get("tool", {}).get("uv", {})
    if uv.get("index") == [{"name": "pypi", "url": "https://pypi.org/simple"}]:
        uv.pop("index")
    if uv.keys() - {
        "dev-dependencies",
        "package",
        "default-groups",
        "managed",
        "required-version",
        "build-backend",
    }:
        raise ValueError("Unsupported uv settings. Use a single PyPI project.")
    roots = set()
    groups = [
        project.get("dependencies", []),
        uv.get("dev-dependencies", []),
        *project.get("optional-dependencies", {}).values(),
        *manifest.get("dependency-groups", {}).values(),
    ]
    for group in groups:
        for entry in group:
            if isinstance(entry, dict) and set(entry) == {"include-group"}:
                continue
            req = Requirement(entry)
            if req.url:
                raise ValueError("Direct URLs and path requirements are unsupported")
            roots.add(canonicalize_name(req.name))
    for item in toml(root / "uv.lock").get("package", []):
        source = item["source"]
        if source in ({"virtual": "."}, {"editable": "."}) and item[
            "name"
        ] == canonicalize_name(project["name"]):
            continue
        if source != {"registry": "https://pypi.org/simple"}:
            raise ValueError("Only public PyPI lock sources are supported")
        for artifact in [*item.get("wheels", []), item.get("sdist", {})]:
            if artifact and not artifact.get("url", "").startswith(
                "https://files.pythonhosted.org/"
            ):
                raise ValueError("Non-PyPI artifact")
    return roots


# Read only package source and metadata. Never import a wheel in the host interpreter.
EXPORT = """
import sys,zipfile,pathlib
root=next(pathlib.Path('/env/lib').glob('python*/site-packages'))
with zipfile.ZipFile(sys.stdout.buffer,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as z:
    for f in root.rglob('*'):
        if f.is_file() and (f.suffix=='.py' or f.name in {'METADATA','RECORD','direct_url.json'}):
            z.write(f,f.relative_to('/env'))
    z.writestr('pyvenv.cfg','include-system-site-packages = false')
    z.write('/meta/uv.lock','uv.lock')
    z.writestr('version',sys.version.split()[0])
"""


def runtime_candidate(image, meta, upgrade):
    """Resolve runtime wheels separately, preserving every unrelated locked record."""
    manifest = meta / "pyproject.toml"
    lock = meta / "uv.lock"
    original = manifest.read_bytes()
    stripped = re.sub(
        rb"(?ms)^\[dependency-groups\].*?(?=^\[[a-zA-Z]|\Z)", b"", original
    )
    expected = toml(manifest)
    expected.pop("dependency-groups", None)
    if tomllib.loads(stripped.decode()) != expected:
        raise ValueError("Cannot separate development groups safely")
    old = lock.read_bytes()
    manifest.write_bytes(stripped)
    run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{meta}:/meta",
            "-w",
            "/meta",
            "-e",
            "UV_NO_BUILD=1",
            "-e",
            "UV_PYTHON_DOWNLOADS=never",
            image,
            "uv",
            "lock",
            "--upgrade-package",
            upgrade,
        ]
    )
    manifest.write_bytes(original)
    name, version = upgrade.split("==")

    def record(raw):
        blocks = [
            part
            for part in raw.split(b"[[package]]")
            if part.strip().startswith(f'name = "{name}"'.encode())
        ]
        if len(blocks) != 1:
            raise ValueError("Expected one unambiguous locked version")
        return blocks[0].rstrip()

    before, after = record(old), record(lock.read_bytes())
    previous, new = tomllib.loads(before.decode()), tomllib.loads(after.decode())
    if new["version"] != version or any(
        previous.get(k) != new.get(k)
        for k in set(previous) | set(new)
        if k not in {"wheels", "sdist", "version"}
    ):
        raise ValueError("Candidate changes dependency edges or package source")
    lock.write_bytes(old.replace(before, after, 1))
    validate(meta)


# A lock supplied by a PR alone must never authorize arbitrary build code.
SOURCE_HASHES = {
    ("python-multipart", "0.0.5"): "f7bb5f611fc600d15fa47b3974c8aa16e93724513b49b5f95c81e6624c83fa43",
    ("mwcleric", "0.10.4"): "954f3129990775fd94003d86989420e9b5e222431d6bc1a2110cfc68ac20fb51",
    ("mwrogue", "0.1.5"): "ebe4d6c94315e40ea026be13cc5b6ebee2089f36f08e46c119455d836bd4a455",
    ("mysqlclient", "2.2.7"): "24ae22b59416d5fcce7e99c9d37548350b4565baac82f95e149cac6ce4163845",
}


def offline_wheels(meta, image):
    sources, pins = "", []
    for item in toml(meta / "uv.lock").get("package", []):
        name, version = item["name"], item.get("version")
        digest = SOURCE_HASHES.get((name, version))
        if not digest or item.get("wheels"):
            continue
        artifact = item.get("sdist", {})
        url = artifact.get("url","")
        if artifact.get("hash") != "sha256:"+digest or not re.fullmatch(
            r"https://files\.pythonhosted\.org/packages/[0-9a-f/]+/[\w.-]+\.tar\.gz", url
        ):
            raise ValueError("Source archive does not match approved hash and origin")
        sources += f"ADD --checksum=sha256:{digest} --chmod=0444 {url} /sources/\n"
        pins.append(f"{name}=={version}")
    if not pins:
        return "", "", "", ""
    native = any(p.startswith("mysqlclient==") for p in pins)
    apt = "RUN apt-get update && apt-get install -y --no-install-recommends "
    build = (f"FROM {image} AS builder\n"
             + (apt+"gcc pkg-config default-libmysqlclient-dev\n" if native else "")
             + "RUN pip install --only-binary=:all: setuptools==80.9.0 wheel==0.45.1\n"
             + sources + "RUN chmod 755 /sources && chmod 444 /sources/*\nUSER 65534:65534\nENV HOME=/tmp\nWORKDIR /tmp\n"
             "RUN --network=none python -m pip wheel --no-deps --no-cache-dir --no-index "
             "--no-build-isolation -w /tmp/wheels /sources/*\n")
    runtime = (apt+"libmariadb3\n" if native else "")+"COPY --from=builder /tmp/wheels /wheels\n"
    skip = "".join(" --no-install-package "+p.split("==")[0] for p in pins)
    install = ("uv pip install --no-deps --no-index --only-binary=:all: --find-links /wheels "
               "--python /env/bin/python "+" ".join(pins)+" && ")
    return build, runtime, skip, install


class Runner:
    def __init__(self, work, version, no_dev=False, *, graphics=False):
        self.no_dev = no_dev
        self.pytest = False
        if not re.fullmatch(r"3\.1[1-4](?:\.\d{1,3})?", version):
            raise ValueError("Use a Python version such as 3.12 or 3.11.11")
        self.work = work
        self.images = []
        self.base = f"reknit-pr:{version}-{UV}" + ("-graphics" if graphics else "")
        run(
            ["docker", "build", "-q", "-t", self.base, "-"],
            data=(
                f"FROM python:{version}-slim\n"
                f"RUN python -m pip install -q --no-cache-dir --only-binary=:all: uv=={UV}\n"
                + ("RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*\n" if graphics else "")
            ).encode(),
        )
        self.image = (
            run(["docker", "image", "inspect", self.base, "--format", "{{.Id}}"])
            .decode()
            .strip()
        )

    def close(self):
        for tag in self.images:
            subprocess.run(
                ["docker", "image", "rm", tag],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def prepare(self, root, *, upgrade=None, relock=False):
        roots = validate(root)
        key = uuid.uuid4().hex
        meta = self.work / key
        meta.mkdir()
        locked = (root / "uv.lock").exists()
        for name in ("pyproject.toml", "uv.lock"):
            if (root / name).exists():
                (meta / name).write_bytes((root / name).read_bytes())
        if upgrade:
            if not re.fullmatch(r"[a-z0-9-]+==[a-zA-Z0-9.+!_-]+", upgrade):
                raise ValueError("Invalid version constraint")
            mode = "uv lock --upgrade-package " + upgrade
            if (
                self.no_dev
                and locked
                and "dependency-groups" in toml(meta / "pyproject.toml")
            ):
                runtime_candidate(self.base, meta, upgrade)
                mode = "uv lock --check --offline"
        else:
            mode = "uv lock --check --offline" if locked and not relock else "uv lock"
        flags = "--no-dev" if self.no_dev else test_flags(root) if self.pytest else ""
        if self.no_dev and "cli" in toml(root/"pyproject.toml")["project"].get("optional-dependencies",{}):
            flags += " --extra cli"
        # The Dockerfile and build context contain no repository programs.
        tag = "reknit-trial:" + key
        build, runtime, skip, install = "", "", "", ""
        browser = ""
        packages = {p["name"]:p.get("version") for p in toml(meta/"uv.lock").get("package",[])}
        if self.pytest and "pytest-playwright" in packages and packages.get("playwright") == "1.57.0":
            # Run a trusted, pinned installer before copying any project inputs.
            browser = ("ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers\n"
                       "RUN uvx --from playwright==1.57.0 --no-build playwright install "
                       "--with-deps --only-shell chromium && chmod -R a+rX /opt/browsers\n")
            flags = flags.strip()
        refreshed = False
        while True:
            (meta / "Dockerfile").write_text(
                build + f"FROM {self.base}\n" + browser + runtime + "WORKDIR /meta\nCOPY . .\n"
                "ENV UV_PYTHON_DOWNLOADS=never UV_NO_BUILD=1 UV_NO_PROGRESS=1 UV_PROJECT_ENVIRONMENT=/env\n"
                f"RUN {mode} && uv sync --frozen --no-install-project --no-build {flags}{skip} && "
                + install + "uv pip check --python /env/bin/python && uv cache clean\n",
                encoding="ascii",
            )
            try:
                run(["docker", "build", "--progress=plain", "-t", tag, str(meta)], timeout=300)
                break
            except ValueError as exc:
                if locked and not (build or refreshed or upgrade or relock) and "has no binary distribution" in str(exc):
                    build, runtime, skip, install = offline_wheels(meta,self.base)
                    if build:
                        continue
                if (upgrade or relock or not locked or refreshed or build
                        or "not found in the cache" not in str(exc)):
                    raise
                mode = "uv lock && uv lock --check --offline"
                refreshed = True
        self.images.append(tag)
        env = self.work / ("env-" + key)
        raw = run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--read-only",
                "--user=65534:65534",
                tag,
                "python",
                "-I",
                "-S",
                "-c",
                EXPORT,
            ]
        )
        extract(raw, env, 300_000_000)
        lock = (env / "uv.lock").read_bytes()
        if locked and not upgrade and not relock and not refreshed and lock != (root / "uv.lock").read_bytes():
            raise ValueError("Lock changed during replay")
        return {
            "tag": tag,
            "profile": flags + (" · Chromium headless" if browser else ""),
            "env": env,
            "pins": snapshot(env),
            "direct": roots,
            "python": (env / "version").read_text(),
            "lock": lock,
            "mode": "candidate resolution"
            if upgrade or relock
            else "fresh resolution (lock failed offline validation)"
            if refreshed
            else "checked-in uv.lock + offline builds of " + ", ".join(skip.split()[1::2])
            if build
            else "checked-in uv.lock"
            if locked
            else "fresh resolution",
            "digest": hashlib.sha256(lock).hexdigest(),
        }

    def check(self, root, environment, command, timeout):
        name = "reknit-check-" + uuid.uuid4().hex
        cmd = [
            "docker",
            "run",
            "--name",
            name,
            "--rm",
            "--network=none",
            "--read-only",
            "--init",
            "--user=65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=2g",
            "--cpus=2",
            "--pids-limit=192",
            "--log-driver=none",
            "--tmpfs=/tmp:size=350m,mode=1777",
            "-e",
            "HOME=/tmp",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "PYTHONPATH=/tmp/app:/tmp/app/src",
            "-v",
            f"{root}:/checkout:ro",
            environment["tag"],
            "sh",
            "-ec",
            'cp -R /checkout /tmp/app; cd /tmp/app; export PATH=/env/bin:$PATH; exec "$@"',
            "check",
            *command,
        ]
        try:
            p = subprocess.run(
                cmd,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, check=False
            )
            raise ValueError("Check timed out")
        out = p.stdout.decode(errors="replace").replace("/tmp/app/", "")
        if p.returncode in (125, 126, 127, 137) or not out.strip() and p.returncode:
            raise ValueError("Check could not run: " + out[-450:])
        return {"exit": p.returncode, "log": out[-12000:]}
