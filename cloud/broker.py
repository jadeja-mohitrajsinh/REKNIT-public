"""Preview HTTP API. GitHub credentials never enter a build or persistent storage."""
import hashlib
import ipaddress
import json
import os
import re
import secrets
import time
import io
import zipfile
import tomllib
from urllib.request import Request, build_opener, HTTPRedirectHandler, urlopen
from urllib.parse import urlsplit
from urllib.error import HTTPError

import boto3
from botocore.exceptions import ClientError

s3 = boto3.client("s3")
builds = boto3.client("codebuild")
bucket = os.environ["BUCKET"]
project = os.environ["PROJECT"]
MAX = 20 * 1024 * 1024


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(repo, sha, token):
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,512}", token):
        raise ValueError("Sign in with GitHub again.")
    def request(path):
        return build_opener(Direct()).open(Request("https://api.github.com/" + path,
            headers={"Authorization":"Bearer " + token, "User-Agent":"reknit-preview"}), timeout=5)
    with request("user") as r:
        owner = int(json.load(r)["id"])
    with request(f"repos/{repo}/commits/HEAD") as r:
        if json.load(r)["sha"] != sha:
            raise ValueError("The default branch changed. Analyze the repository again.")
    reserve(owner)
    try:
        request(f"repos/{repo}/zipball/{sha}").close()
    except HTTPError as err:
        url = err.headers.get("Location", "")
        parsed = urlsplit(url)
        if err.code != 302 or parsed.scheme != "https" or parsed.netloc != "codeload.github.com":
            raise
        with build_opener(Direct()).open(Request(url,headers={"User-Agent":"reknit-preview"}),timeout=10) as r:
            return r.read(MAX+1)
    raise ValueError("GitHub did not provide a commit archive.")


def put(key, data, **extra):
    s3.put_object(Bucket=bucket, Key=key, Body=data, **extra)


def read(key):
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read(2000000))
    except ClientError as err:
        if err.response["Error"]["Code"] in ("NoSuchKey","AccessDenied"):
            return None
        raise


def quota(key, limit):
    for i in range(limit):
        try:
            put(f"rate/{key}/{i}", b"1", IfNoneMatch="*")
            return
        except ClientError as err:
            if err.response["ResponseMetadata"]["HTTPStatusCode"] not in (409,412):
                raise
    raise ValueError("Review limit reached. Wait a minute or try again later.")


def reserve(owner):
    now = int(time.time())
    quota(f"user/{owner}/{now//60}", 1)
    quota(f"hour/{now//3600}", 24)


def public_archive(repo, sha, address):
    # Only API Gateway supplies the source address. No forwarded header or client URL.
    ip = ipaddress.ip_address(address)
    network = ipaddress.ip_network((ip, 64 if ip.version == 6 else 32), strict=False)
    now = int(time.time())
    marker = hashlib.sha256(f"{now//86400}/{network}".encode()).hexdigest()
    quota(f"guest/{marker}/{now//60}", 1)
    quota(f"public-hour/{now//3600}", 8)
    quota(f"public-day/{now//86400}", 24)
    url = f"https://codeload.github.com/{repo}/zip/{sha}"
    try:
        with build_opener(Direct()).open(Request(url,headers={"User-Agent":"REKNIT"}), timeout=12) as r:
            archive = r.read(MAX+1)
    except OSError as exc:
        raise ValueError("Public commit unavailable. Check access or try again later.") from exc
    if len(archive)>MAX:
        raise ValueError("Public archive exceeds the 20 MiB compressed limit.")
    if not archive.startswith(b"PK\x03\x04") or not archive.endswith(sha.encode()):
        raise ValueError("Expected a public GitHub archive for this exact commit.")
    quota(f"hour/{now//3600}", 24)
    return archive


def pull_request(body):
    if type(body.get("nearest",False)) is not bool or (body.get("nearest") and body.get("check") in ("api","forward")):
        raise ValueError("Nearby versions require CLI help or pytest.")
    if set(body) - {"pull", "check", "keep", "nearest"} or body.get("check") not in ("help","pytest","api","forward"):
        raise ValueError("Choose CLI help, forward repair, API changes or pytest.")
    match = re.fullmatch(r"https://github\.com/([a-zA-Z0-9-]+/[\w.-]+)/pull/([1-9]\d{0,8})/?",body["pull"],re.ASCII)
    if not match or match[1].split("/")[1] in (".",".."):
        raise ValueError("Paste a public GitHub pull request URL.")
    repo, number = match.groups()
    try:
        with build_opener(Direct()).open(Request(f"https://api.github.com/repos/{repo}/pulls/{number}",
                headers={"User-Agent":"REKNIT"}),timeout=6) as response:
            pr=json.loads(response.read(2000000))
    except OSError as exc:
        raise ValueError("GitHub could not return that public PR. Check the URL or retry later.") from exc
    base,head=pr["base"]["sha"],pr["head"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}",base) or not re.fullmatch("[0-9a-f]{40}",head):
        raise ValueError("Missing PR revisions.")
    try:
        comparison=f"https://api.github.com/repos/{repo}/compare/{base}...{head}?per_page=1"
        with build_opener(Direct()).open(Request(comparison,headers={"User-Agent":"REKNIT"}),timeout=5) as response:
            common=json.loads(response.read(4000000))["merge_base_commit"]["sha"]
        if not re.fullmatch("[0-9a-f]{40}",common):
            raise ValueError("Invalid merge base.")
    except (OSError,KeyError,TypeError,ValueError) as exc:
        raise ValueError("GitHub could not verify the common ancestor. Retry later or use the CLI with explicit commits.") from exc
    return dict(repo=repo,sha=head,public=True,test=False,keep=body.get("keep",""),
                pr={"number":int(number),"base":common,"target":base,"check":body["check"],**({"nearest":True} if body.get("nearest") else {})})


def preflight(archive,check):
    """Reject unsupported public PR heads before provisioning CodeBuild."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            if check=="forward":
                if not any(f.filename.partition("/")[2]=="requirements.txt" and f.file_size<=64000 for f in z.infolist()):
                    raise ValueError("Forward repair requires a root requirements.txt under 64 KB.")
                return False
            if check=="api":
                if not any(f.filename.partition("/")[2] in ("setup.py","requirements.txt","requirements/testing.txt","requirements-dev.txt","pyproject.toml","uv.lock") and f.file_size<=2000000 for f in z.infolist()):
                    raise ValueError("API changes requires a supported manifest with exact pins.")
                return False
            names=[f for f in z.infolist() if f.filename.partition("/")[2]=="pyproject.toml"]
            if len(names)!=1 or names[0].file_size>512000:
                raise ValueError("PR reviews require one root pyproject.toml under 500 KiB. For nested projects use Repository.")
            with z.open(names[0]) as stream:
                project=tomllib.loads(stream.read(512001).decode()).get("project",{})
            arm=False
            for entry in z.infolist():
                if entry.filename.partition("/")[2]=="uv.lock" and entry.file_size<=2000000:
                    lock=z.read(entry)
                    arm=(b'name = "nvidia-cuda-runtime-' in lock and
                         re.search(rb'torch-[^/"]+manylinux[^/"]+aarch64\.whl',lock) is not None)
    except (zipfile.BadZipFile,tomllib.TOMLDecodeError,UnicodeError) as exc:
        raise ValueError("Cannot read the PR's root pyproject.toml.") from exc
    if not project.get("name") or "dependencies" in project.get("dynamic",[]):
        raise ValueError("PR reviews need static [project] dependencies in pyproject.toml.")
    if check=="help" and len(project.get("scripts",{}))!=1:
        raise ValueError("CLI help requires a single [project.scripts] entry. Try pytest instead.")
    return arm


def start(body, download=fetch, *, address=None):
    if "pr" in body:
        raise ValueError("Use a public PR URL.")
    if "pull" in body:
        body=pull_request(body)
    repo, sha = body["repo"], body["sha"]
    folder, keep = body.get("folder",""), body.get("keep","").strip()
    if (not re.fullmatch(r"[\w-]+/[\w.-]+",repo,re.ASCII) or repo.split("/")[1] in (".","..")
        or not re.fullmatch("[0-9a-f]{40}",sha) or type(body["test"]) is not bool
        or not re.fullmatch(r"[\w.-]{0,100}", keep, re.ASCII) or len(folder)>300
        or (folder and any(p in ("",".","..") or "\\" in p for p in folder.split("/")))):
        raise ValueError("Invalid repository, directory or commit.")
    public = body.get("public",False)
    probe = body.get("probe",False)
    if type(public) is not bool or type(probe) is not bool or (probe and body["test"]):
        raise ValueError("Choose a single verification method.")
    mapping = body.get("mapOnly", False)
    if type(mapping) is not bool or (mapping and (not public or body["test"] or probe or
            folder or keep or "experiment" in body or "pr" in body)):
        raise ValueError("Mapping requires a public repository without test options.")
    if public:
        if "token" in body or not address:
            raise ValueError("Invalid public request.")
        archive = public_archive(repo,sha,address)
    else:
        archive = download(repo, sha, body["token"])

    if len(archive)>MAX:
        raise ValueError("This repository exceeds the 20 MiB compressed preview limit.")
    options={}
    if "pr" in body and preflight(archive,body["pr"]["check"]):
        # Use the CPU wheels already pinned for ARM instead of downloading CUDA.
        options=dict(environmentTypeOverride="ARM_CONTAINER",
                     imageOverride="aws/codebuild/amazonlinux-aarch64-standard:3.0")
    job = secrets.token_hex(32)
    key = "jobs/"+job+"/"
    rev = {"full_name":repo,"sha":sha,"folder":folder,"keep":keep,"test":body["test"]}
    if mapping:
        rev["mapOnly"] = True
    if "pr" in body:
        rev["pr"]=body["pr"]
    if public:
        rev["public"] = True
    if probe:
        rev["probe"] = True
    if body.get("experiment")=="speaches-678":
        rev["experiment"]="speaches-678"
    put(key+"source.zip",archive)
    put(key+"request.json",json.dumps(rev).encode())
    try:
        response = builds.start_build(projectName=project,**options,environmentVariablesOverride=[
            {"name":"REVIEW_ID","value":job,"type":"PLAINTEXT"}],idempotencyToken=job)
        put(key+"meta.json",json.dumps({"build":response["build"]["id"],"time":time.time()}).encode())
    except Exception:
        s3.delete_object(Bucket=bucket,Key=key+"source.zip")
        raise
    return {"id":job,"state":"running","stage":"Preparing an isolated worker","revision":rev}


def poll(job):
    if not re.fullmatch("[a-f0-9]{64}",job):
        raise ValueError("Invalid review ID.")
    key = "jobs/"+job+"/"
    meta = read(key+"meta.json")
    if not meta or time.time()-meta["time"]>3600:
        raise ValueError("Review expired or unavailable.")
    result = read(key+"result.json")
    if result and (result.get("state") in ("done","error") or time.time()-meta["time"]<720):
        return result
    try:
        state = builds.batch_get_builds(ids=[meta["build"]])["builds"][0]
    except ClientError:
        if time.time()-meta["time"] < 720:
            return {"state":"running","stage":"Preparing the isolated build"}
        return {"state":"error","error":"Worker timed out. No repair verified."}
    if state["buildStatus"] != "IN_PROGRESS":
        return {"state":"error","error":"The isolated build stopped before completing. No repair verified."}
    return result or {"state":"running","stage":"Worker · "+state["currentPhase"].lower()}


def handler(event, context):
    code = 200
    try:
        if event.get("headers",{}).get("origin") != os.environ["ORIGIN"]:
            raise ValueError("Use the preview workspace.")
        if len(event.get("body",""))>4096:
            raise ValueError("Invalid request.")
        body = json.loads(event["body"])
        if "id" in body:
            result = poll(body["id"])
        else:
            if "experiment" in body:
                if body != {"experiment":"speaches-678"}:
                    raise ValueError("Invalid pinned experiment.")
                body.update(repo="speaches-ai/speaches", public=True, test=False,
                            sha="24f209c90218187747a9205f0b84bc06b42ce775")
            result = start(body, address=event.get("requestContext",{}).get("http",{}).get("sourceIp"))
            code = 202
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        code = 400
        result = {"error":str(exc) if type(exc) is ValueError else "Invalid review request."}
    except OSError:
        code, result = 403, {"error":"Cannot fetch the selected commit. Check GitHub access and sign in again."}
    except Exception:
        code, result = 503, {"error":"Review worker unavailable. Retry in a minute."}
    return {"statusCode":code, "headers":{"content-type":"application/json","cache-control":"no-store"},
            "body":json.dumps(result)}
