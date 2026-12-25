"""Run controlled upstream upgrades without providing any candidate or expected location."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from snippetcompat.boundary import check_upgrade
from tools.check_public_apps import CASES, snapshot

EXPERIMENTS = [
    ("encode/starlette", "7533b61a34f8b0dcb5fc35c717d458439f0baf18",
     "httpx>=0.22", "0.27.0","0.28.0",["anyio==4.6.2.post1"],CASES[0]["check"]),
    ("pallets/flask","a1c478bc93d3dc018a6e7a1ba3cf5409553c9df3",
     "werkzeug>=2.2.2","2.3.6","3.0.0",CASES[1]["deps"],CASES[1]["check"]),
    ("requests/toolbelt","9e5ef799346379a6d77f0bc6626bd54d5cdc03a7",
     "urllib3>=1.21.1,<3","1.26.16","2.0.2",["requests==2.31.0"],
     """import requests_toolbelt
from pathlib import Path
assert Path(requests_toolbelt.__file__).resolve().is_relative_to(Path.cwd())
from requests_toolbelt.multipart.encoder import MultipartEncoder
body = MultipartEncoder(fields={'name':'reknit'},boundary='fixed').to_string()
assert b'name="name"' in body and b'reknit' in body
print('multipart field encoded')"""),
    ("pallets-eco/flask-sqlalchemy","da0e0df80cc368d95dc5a118ce857cead172aded",
     "sqlalchemy>=0.8.0","1.4.46","2.0.0",
     ["flask==2.2.5","werkzeug==2.3.8","typing-extensions==4.12.2"],
     """from flask import Flask
import flask_sqlalchemy
from pathlib import Path
assert Path(flask_sqlalchemy.__file__).resolve().is_relative_to(Path.cwd())
app=Flask('example')
app.config['SQLALCHEMY_DATABASE_URI']='sqlite://'
db=flask_sqlalchemy.SQLAlchemy(app)
with app.app_context():
    assert db.session.execute(db.text('SELECT 21*2')).scalar()==42
    print('SQLite returned 42')"""),
    ("fastapi/typer","38d1873c80571fb07b5597a7a443086085bdbc27",
     "click>=8.0.0","8.1.7","8.2.0",
     ["rich==13.9.4","shellingham==1.5.4","typing-extensions==4.12.2"],
     """import typer
from pathlib import Path
assert Path(typer.__file__).resolve().is_relative_to(Path.cwd())
from typer.testing import CliRunner
app=typer.Typer()
@app.command()
def greet(name:str='world'):
    print('Hello',name)
response=CliRunner().invoke(app,['--help'],catch_exceptions=False)
assert response.exit_code==0 and 'Usage' in response.stdout
assert 'Hello world' in CliRunner().invoke(app,[]).stdout
print('Help and invocation passed')""")
]


def run(case):
    repo,sha,req,base,head,deps,script=case
    with TemporaryDirectory() as tmp:
        source=snapshot({"repo":repo},sha,Path(tmp))
        report=check_upgrade(source,req,base,head,deps,["python","-c",script],nearest=True)
    report.update(repo=repo,commit=sha)
    path=ROOT/"release"/("family-"+report["package"]+".json")
    path.write_text(json.dumps(report,indent=2),encoding="utf8")
    print(repo,report.get("repair"),report.get("reason"),report["seconds"],flush=True)
    return report


if __name__=="__main__":
    (ROOT/"release").mkdir(exist_ok=True)
    selected=[c for c in EXPERIMENTS if len(sys.argv)==1 or c[0] in sys.argv[1:]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(run,selected))
    if len(results)==len(EXPERIMENTS):
        (ROOT/"public/family-results.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf8")
    if not results or not all(r["repair"] for r in results):
        sys.exit(1)
