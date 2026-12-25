"""Controlled dependency upgrades against pinned upstream checkouts. No host imports."""
import difflib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from snippetcompat.pr_env import Runner
from tools.local_reviews import unpack

CASES = [
    dict(repo="encode/starlette", base="7533b61a34f8b0dcb5fc35c717d458439f0baf18",
         fixed="3031ee08c4e4793c7d3adb1abbf737d9c9dc399c",
         file="starlette/testclient.py", line=456, package="httpx",
         versions=["0.27.2","0.28.0","0.28.0"], deps=["anyio==4.6.2.post1"],
         error="unexpected keyword argument 'app'", repair="Upstream PR #2526",
         check="""import starlette
from pathlib import Path
assert Path(starlette.__file__).resolve().is_relative_to(Path.cwd())
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
async def health(request):
    return JSONResponse({'ready': True})
with TestClient(Starlette(routes=[Route('/health',health)])) as client:
    response=client.get('/health')
    assert response.status_code==200 and response.json()=={'ready':True}
    print('GET /health 200, JSON matched')"""),
    dict(repo="pallets/flask",base="a1c478bc93d3dc018a6e7a1ba3cf5409553c9df3",
         file="src/flask/app.py",line=30,package="werkzeug",
         versions=["2.3.8","3.0.0","2.3.8"],
         deps=["jinja2==3.1.6","itsdangerous==2.2.0","click==8.1.8","markupsafe==2.1.5"],
         error="cannot import name 'url_quote'",repair="Restore the previous Werkzeug pin",
         check="""import flask
from pathlib import Path
assert Path(flask.__file__).resolve().is_relative_to(Path.cwd())
app=flask.Flask('health')
@app.route('/health')
def health():
    return {'ready':True}
response=app.test_client().get('/health')
assert response.status_code==200 and response.json=={'ready':True}
print('GET /health 200, JSON matched')""")
]


def snapshot(case,sha,work):
    dest=work/sha
    dest.mkdir()
    cached=ROOT/"release"/(sha+".zip")
    if cached.exists():
        blob=cached.read_bytes()
    else:
        with urlopen("https://codeload.github.com/"+case["repo"]+"/zip/"+sha,timeout=25) as res:
            blob=res.read(20971521)
    unpack(blob,sha,dest)
    return dest


def replay(c,work):
    before=snapshot(c,c["base"],work)
    after=snapshot(c,c["fixed"],work) if "fixed" in c else before
    result={**c,"runs":[]}
    if after!=before:
        f=c["file"]
        result["patch"]="".join(difflib.unified_diff((before/f).read_text("utf8").splitlines(True),
            (after/f).read_text("utf8").splitlines(True),"a/"+f,"b/"+f))
        assert [l for l in result["patch"].splitlines() if l.startswith(("+","-"))][2:]==["-            app=self.app,"]
    runner=Runner(work,"3.11",True)
    envs={}
    try:
        for i,(checkout,version) in enumerate(zip((before,before,after),c["versions"])):
            if version not in envs:
                meta=work/version
                meta.mkdir()
                deps=[c["package"]+"=="+version,*c["deps"]]
                (meta/"pyproject.toml").write_text('[project]\nname="check"\nversion="1"\nrequires-python="==3.11.*"\ndependencies='+json.dumps(deps))
                envs[version]=runner.prepare(meta)
            env=envs[version]
            run=runner.check(checkout,env,["python","-c",c["check"]],60)
            print(c["repo"],version,run["exit"],run["log"][-240:],flush=True)
            assert run["exit"]==int(i==1) and (c["error"] if i==1 else "GET /health 200") in run["log"]
            result["runs"].append(dict(exit=run["exit"],output=run["log"].strip()[-1000:],python=env["python"],pins=env["pins"]))
    finally:
        runner.close()
    return result


if __name__=="__main__":
    results=[]
    for case in CASES:
        with TemporaryDirectory() as tmp:
            results.append(replay(case,Path(tmp)))
    (ROOT/"public/application-replays.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf8")
