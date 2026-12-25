"""Pinned Speaches startup experiment. The same command runs locally and in CodeBuild."""
from datetime import datetime, timezone
import hashlib
import difflib
import json
import os
from pathlib import Path
import subprocess
import time

HERE=Path(__file__).resolve().parent/"speaches"
SHA="24f209c90218187747a9205f0b84bc06b42ce775"
SOURCE="src/speaches/ui/tabs/audio_chat.py"


def run(checkout, progress, image=None):
    started=time.monotonic()
    if not image:
        image="reknit-speaches:"+SHA[:12]
        progress("Building the pinned Python 3.12 environment")
        subprocess.run(["docker","build","-t",image,str(HERE)],timeout=440,check=True)
    lines=(checkout/SOURCE).read_text(encoding="utf8").splitlines()
    diff=difflib.unified_diff(lines,lines[:273]+lines[274:],fromfile="a/"+SOURCE,tofile="b/"+SOURCE,n=1,lineterm="")
    result={"case":"speaches-678","sha":SHA,"gradio":"6.34.0","file":SOURCE,"line":274,
            "origin":"AWS CodeBuild" if os.environ.get("CODEBUILD_BUILD_ID") else "Local Docker",
            "started":datetime.now(timezone.utc).isoformat(),
            "pins_sha256":hashlib.sha256((HERE/"requirements.txt").read_bytes()).hexdigest(),
            "diff":"\n".join(diff),
            "scope":"UI-enabled startup and GET /health only. Playground API-key handling, chat and inference were not tested."}
    for side in ("before","after"):
        progress("Starting the "+("original" if side=="before" else "edited")+" UI and checking /health")
        command=["docker","run","--rm","--init","--network=none","--read-only","--cap-drop=ALL",
                 "--security-opt=no-new-privileges","--user=65534:65534","--memory=3g","--cpus=2",
                 "--pids-limit=256","--tmpfs=/tmp:size=512m,mode=1777","--log-driver=none",
                 "-v",f"{checkout.resolve()}:/work:ro","-v",f"{HERE/'startup.py'}:/startup.py:ro",
                 image,"python","-I","/startup.py",side]
        output=subprocess.run(command,timeout=105,capture_output=True,text=True,encoding="utf8",check=True)
        result[side]=json.loads(output.stdout)
    result["seconds"]=round(time.monotonic()-started,2)
    result["verified"]=result["before"]["status"]=="reproduced" and result["after"]["status"]=="healthy"
    return result


if __name__=="__main__":
    import argparse
    import tempfile
    from urllib.request import urlopen
    import sys
    sys.path.insert(0,str(HERE.parents[1]))
    from tools.local_reviews import unpack
    parser=argparse.ArgumentParser()
    parser.add_argument("--image")
    parser.add_argument("--archive",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        if args.archive:
            data=args.archive.read_bytes()
        else:
            with urlopen("https://codeload.github.com/speaches-ai/speaches/zip/"+SHA,timeout=30) as response:
                data=response.read(20000000)
        unpack(data,SHA,Path(temp))
        report=run(Path(temp),lambda msg:print(msg,flush=True),args.image)
        Path("evidence/speaches-startup.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
        for side in ("before","after"):
            print(side,report[side]["status"],report[side]["log"][-500:])
        sys.exit(0 if report["verified"] else 1)
