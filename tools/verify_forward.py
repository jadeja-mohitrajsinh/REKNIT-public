"""Reproduce frozen upstream PRs. No repair versions are input to discovery."""
import json
import sys
import subprocess
from time import monotonic
from packaging.version import Version
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.local_reviews import unpack
from snippetcompat.forward import forward_review
from snippetcompat.pr import review

CASES=[
 ("dylanpdx/BetterTwitFix",158,"7c7d1c20c77fc259351b9c1df760fa7c52b9ef39","9c4d3f227e5d7cd83e2c1cb0a4b449cbf7c3077c",
  "Flask application routes", """import os
os.environ['RUNNING_SERVERLESS']='1'
import twitfix
assert len(list(twitfix.app.url_map.iter_rules()))>1
print('Flask routes registered')""",{}),
 ("Lxcasx/video-image-extractor",3,"33605347faaf312ce5b3e02d06e4facb69bd6bcb","0da2c5d191f54a66319780eed81c2d27e42e6636",
  "Extract one JPEG from a generated frame", """import main
import numpy as np
from pathlib import Path
class Capture:
    frames=iter([(True,np.full((30,40,3),128,dtype=np.uint8)),(False,None)])
    def read(self):return next(self.frames)
main.extract_images({'qualified_name':'example'},Capture())
image,=Path('.tmp/example').glob('*.jpg')
frame=main.cv2.imread(str(image))
assert frame.shape==(30,40,3) and abs(float(frame.mean())-128)<2
print('Decoded one 40 x 30 JPEG')""",{"graphics":True}),
 ("overthesun/simoc",280,"0c06ca4648499742b3fc693f090ce6a453027ca2","349d00049445f033aeccc314ddbd4cd797e4cedd",
  "Server database initialization", """import os
os.environ.update(DB_TYPE='mysql',DB_HOST='localhost',DB_NAME='offline',DB_PORT='3306',NO_FLASK='1')
from simoc_server import app,db
with app.app_context():
    assert db.engine.dialect.name=='mysql'
print('Initialized MySQL engine without a live connection')""",
  {"include":["flask","flask-sqlalchemy","redis","jinja2","mysql-connector-python","sqlalchemy","werkzeug"]}),
 ("mmuyakwa/groq-chatbot",139,"15768f6a3bd3ef3c45f95a57609e322742f58f9e","705b6b0375074ab83acb5b85840f3200cc5277be",
  "Chat application client initialization", """import os
os.environ['GROQ_API_KEY']='offline-placeholder'
import app
assert app.client.chat.completions
print('Constructed the chat client without contacting the service')""",{}),
 ("narumiruna/exchange-changelog",104,"fe353dc9e4f8690571e016ec64242ec12dd72f76","a04d2792cc1504e02d724bc1e092db99ce98eb22",
  "Project CLI help",None,{})
]


def run(case):
    repo,number,base,head,title,script,options=case
    key=repo.replace("/","_")+"-"+str(number)
    ref=dict(repo=repo,number=number,base=base,head=head,operation=title)
    start=monotonic()
    try:
        with TemporaryDirectory() as tmp:
            roots=[]
            for sha in (base,head):
                dest=Path(tmp)/sha
                dest.mkdir()
                cache=ROOT/"release/forward"/key/(sha+".zip")
                if cache.exists():
                    blob=cache.read_bytes()
                else:
                    with urlopen(f"https://codeload.github.com/{repo}/zip/{sha}", timeout=45) as response:
                        blob=response.read(20971521)
                unpack(blob,sha,dest)
                roots.append(dest)
            def progress(s):
                print(repo,s,flush=True)
            if script:
                result=forward_review(*roots,["python","-c",script],progress=progress,**options)
            else:
                from snippetcompat.pr_env import toml
                entry,=toml(roots[0]/"pyproject.toml")["project"]["scripts"].values()
                module,fn=entry.split(":")
                cmd=["python","-c",f"from {module} import {fn}; raise SystemExit({fn}())","--help"]
                args=SimpleNamespace(github_repo=repo,base=base,head=head,check=cmd,forward=True,
                    python=None,limit=6,keep=["click"],blocking=False,no_dev=True,timeout=80)
                result=review(args,snapshots=roots,progress=progress)
            if result.get("patch"):
                subprocess.run(["git","apply","--check","-"],cwd=roots[1],input=result["patch"].encode(),
                               check=True,timeout=20)
    except Exception as exc:
        result=dict(verdict="Setup failed",error=str(exc)[-500:])
    result.setdefault("seconds",round(monotonic()-start,2))
    result.update(ref)
    print(repo,result["verdict"],result.get("error",""),flush=True)
    (ROOT/"release/forward"/(str(number)+".json")).write_text(json.dumps(result,indent=2),encoding="utf8")
    return result


if __name__=="__main__":
    (ROOT/"release/forward").mkdir(exist_ok=True,parents=True)
    with ThreadPoolExecutor(2) as pool:
        rows=list(pool.map(run,[c for c in CASES if len(sys.argv)==1 or str(c[1]) in sys.argv[1:]]))
    if not rows or not all(r.get("patch") for r in rows):
        sys.exit(1)
    for r in rows:
        winner=r["trials"][-1]
        assert r["before"]["check"]["exit"]==0 and r["after"]["check"]["exit"]!=0
        assert winner["check"]["exit"]==0 and len(winner["changes"])==1
        delta=winner["changes"][0]
        assert delta["name"] not in r["protected"] and Version(delta["after"])>Version(delta["before"])
        assert r["location"]["file"] and r["location"]["line"]
    if len(rows)==len(CASES):
        (ROOT/"public/forward-results.json").write_text(json.dumps(rows,indent=2)+"\n",encoding="utf8")
