"""Loopback-only GitHub reviews. Never imported by the hosted Lambda."""
import base64
import copy
import io
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import tokenize
import zipfile
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from snippetcompat.cli import explicit_requirements, resolve
from snippetcompat.discovery import discover
from snippetcompat.manifest import runtime_manifest
from snippetcompat.trial import Incomplete, materialize


class ReviewError(Exception):
    pass


class MissingManifest(ReviewError):
    pass


def github(gh, endpoint, *, binary=False, paginate=False):
    command = [gh, "api", "--hostname", "github.com", endpoint]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    try:
        result = subprocess.run(command, capture_output=True, timeout=65,
                                env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReviewError("GitHub CLI is unavailable or timed out. Check gh auth status.") from exc
    if result.returncode:
        if b"HTTP 404" in result.stderr and "/contents/" in endpoint:
            raise MissingManifest("No root requirements.txt or pyproject.toml at this commit.")
        raise ReviewError("GitHub could not read this resource. Check gh auth status and repository access.")
    return result.stdout if binary else json.loads(result.stdout)


def unpack(data, sha, destination):
    """Only accept normal files inside the exact GitHub commit directory."""
    if len(data) > 40 * 1024 * 1024:
        raise ReviewError("The repository archive exceeds the local 40 MiB limit.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 6000 or sum(i.file_size for i in entries) > 100 * 1024 * 1024:
            raise ReviewError("The checkout exceeds 6,000 entries or 100 MiB.")
        # GitHub zipballs may abbreviate the folder suffix. In that format
        # require the complete git archive comment as well as a matching prefix.
        prefix = entries[0].filename.partition("/")[0] if entries else ""
        suffix = prefix.rsplit("-", 1)[-1]
        exact = archive.comment == sha.encode("ascii")
        if (not re.fullmatch("[a-f0-9]{40}", sha) or "-" not in prefix
                or (archive.comment and not exact)
                or (suffix != sha and not (exact and len(suffix) >= 7 and sha.startswith(suffix)))):
            raise ReviewError("The archive does not match the selected commit.")
        for entry in entries:
            root, sep, name = entry.filename.partition("/")
            if not sep or root != prefix:
                raise ReviewError("The archive does not match the selected commit.")
            if entry.is_dir():
                continue
            parts = name.split("/")
            if ("\\" in name or ":" in name
                    or any(p in ("", ".", "..") or p.endswith((" ", ".")) or
                           PureWindowsPath(p).is_reserved() for p in parts)):
                raise ReviewError("Unsupported link or unsafe path in the checkout.")
            if stat.S_ISLNK(entry.external_attr >> 16):
                link_target = archive.read(entry).decode("utf-8", errors="strict").strip()
                if (not link_target or link_target.startswith("/") or "\\" in link_target or ":" in link_target
                        or any(c in link_target for c in ("\n", "\r", "\x00"))):
                    raise ReviewError("Unsupported link or unsafe path in the checkout.")
                resolved = (destination / name).parent.joinpath(link_target).resolve()
                if not resolved.is_relative_to(destination.resolve()):
                    raise ReviewError("Unsupported link or unsafe path in the checkout.")
                continue
            path = destination.joinpath(*parts)
            if not path.resolve().is_relative_to(destination.resolve()):
                raise ReviewError("Invalid archive path.")
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)


def source_lines(project, report):
    for item in report["failures"] + report.get("unknowns", []):
        number = item["line"]
        if not number:
            continue
        try:
            with tokenize.open(project / item["file"]) as source:
                item["source"] = next((line.rstrip()[:400] for i, line in enumerate(source, 1)
                                       if i == number), "")
        except (OSError, SyntaxError, UnicodeError):
            item["source"] = ""


class LocalReviews:
    def __init__(self, gh):
        self.gh = gh
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.login = None
        self.repos = {}
        self.revisions = {}
        self.job = None

    def list_repos(self):
        login = github(self.gh, "user")["login"]
        pages = github(self.gh, "user/repos?per_page=100&sort=pushed", paginate=True)
        allowed = {r["id"]: {key: r[key] for key in ("id", "full_name", "default_branch", "private", "size")}
                   for page in pages for r in page if re.fullmatch(r"[\w.-]+/[\w.-]+", r["full_name"])}
        with self.lock:
            if self.login != login:
                self.revisions.clear()
                self.job = None
            self.login, self.repos = login, allowed
            job = self.job if self.job and self.job["revision"]["id"] in allowed else None
        return {"login": login, "repos": list(allowed.values()), "python": platform.python_version(),
                "last": job and job["id"]}

    def revision(self, repo_id):
        repo = self.repos.get(repo_id)
        if not repo:
            raise ReviewError("Refresh the repository list.")
        if repo["size"] > 100 * 1024:
            raise ReviewError("Select a smaller repository. The local checkout limit is 100 MiB.")
        path = "repos/" + repo["full_name"]
        sha = github(self.gh, path + "/commits/HEAD")["sha"]
        if not re.fullmatch("[a-f0-9]{40}", sha):
            raise ReviewError("No readable commit on the default branch.")
        filename = "requirements.txt"
        try:
            manifest = github(self.gh, path + "/contents/requirements.txt?ref=" + sha)
        except MissingManifest:
            filename = "pyproject.toml"
            manifest = github(self.gh, path + "/contents/pyproject.toml?ref=" + sha)
        if manifest.get("type") != "file" or manifest.get("size", 0) > 64000:
            raise ReviewError("Choose a root dependency manifest smaller than 64 KB.")
        with TemporaryDirectory() as directory:
            file = Path(directory) / filename
            file.write_bytes(base64.b64decode(manifest["content"]))
            try:
                _, roots = runtime_manifest(Path(directory), explicit_requirements)
            except ValueError as exc:
                raise ReviewError(f"Cannot read {filename}. {exc}") from exc
        if not roots:
            raise ReviewError("The root manifest does not declare any packages.")
        info = {**repo, "sha": sha, "manifest": filename, "requirements": roots,
                "packages": sorted({canonicalize_name(Requirement(r).name) for r in roots})}
        with self.lock:
            if self.repos.get(repo_id) != repo:
                raise ReviewError("Repository selection changed. Refresh and try again.")
            self.revisions[repo_id] = info
        return info

    def start(self, body):
        with self.lock:
            revision = self.revisions.get(body.get("id"))
            if not revision or revision["id"] not in self.repos or body.get("sha") != revision["sha"]:
                raise ReviewError("Select a repository and review the commit first.")
            if body.get("keep") not in ["", *revision["packages"]] or type(body.get("test")) is not bool:
                raise ReviewError("Invalid test or package settings.")
            if self.job and self.job["state"] == "running":
                raise ReviewError("A local review is already running. Refresh to follow it.")
            job = {"id": secrets.token_hex(16), "state": "running", "revision": revision,
                   "keep": body["keep"], "test": body["test"], "stage": "Downloading the pinned commit"}
            self.job = job
        threading.Thread(target=self._review, args=(job,), daemon=True).start()
        return {"id": job["id"]}

    def _review(self, job):
        def update(**fields):
            with self.lock:
                if self.job and self.job["id"] == job["id"]:
                    self.job = {**self.job, **fields}

        try:
            revision = job["revision"]
            uv = shutil.which("uv")
            if not uv:
                raise ReviewError("Install uv and restart the local server.")
            with TemporaryDirectory(prefix="reknit-review-") as temp:
                work = Path(temp)
                project, venv = work / "checkout", work / "baseline"
                project.mkdir()
                archive = github(self.gh, f'repos/{revision["full_name"]}/zipball/{revision["sha"]}',
                                 binary=True)
                unpack(archive, revision["sha"], project)
                filename, roots = runtime_manifest(project, explicit_requirements)
                if filename != revision["manifest"] or roots != revision["requirements"]:
                    raise ReviewError("Manifest and checkout differ. Refresh the repository.")
                constraints = project / "constraints.txt"
                hard = explicit_requirements(constraints) if constraints.exists() else []
                update(stage=f"Resolving {filename} with uv")
                resolution = resolve(uv, roots, None, {}, False, python=Path(sys.executable),
                                     cache=work / "cache", constraints=hard)
                if "candidate" not in resolution:
                    raise ReviewError("Baseline resolution failed. " + resolution["dependency"]["detail"][:900])
                update(stage="Preparing temporary wheels and scanning Python files")
                materialize(uv, work, venv, Path(sys.executable), resolution["candidate"], sandbox=True)
                args = SimpleNamespace(path=project, venv=venv, constraints=None, max_changes=2,
                                       limit=None, keep=[job["keep"]] if job["keep"] else [],
                                       allow_detected_pin=True, sandbox=True,
                                       test="unittest" if job["test"] else None)

                def progress(stage, report):
                    if "source" not in next(iter(report["failures"]), {}):
                        source_lines(project, report)
                    update(stage=stage, report=copy.deepcopy(report))

                report = discover(args, resolve, explicit_requirements, progress=progress)
                update(stage="Review complete", state="done", report=report)
        except (ReviewError, Incomplete) as exc:
            update(state="error", error=str(exc)[:1200])
        except (ValueError, OSError, zipfile.BadZipFile):
            update(state="error", error="Could not load this checkout. Check Python files and PEP 508 requirements.")
        except Exception:
            update(state="error", error="The local review stopped unexpectedly. Retry with a fresh checkout.")

    def handle(self, method, path, body):
        try:
            if method == "GET" and path == "/v1/local/repos":
                return 200, self.list_repos()
            if method == "GET" and (match := re.fullmatch(r"/v1/local/repos/(\d+)", path)):
                return 200, self.revision(int(match[1]))
            if method == "POST" and path == "/v1/local/reviews":
                return 202, self.start(json.loads(body))
            with self.lock:
                job = self.job
                if method == "GET" and job and path == "/v1/local/reviews/" + job["id"]:
                    return 200, job
            return 404, {"error": "Review not found. Select a repository to start a new one."}
        except ReviewError as exc:
            return 400, {"error": str(exc)}
        except (ValueError, KeyError, TypeError, AttributeError):
            return 400, {"error": "Invalid request or unsupported requirements.txt. Use PEP 508 package lines."}
