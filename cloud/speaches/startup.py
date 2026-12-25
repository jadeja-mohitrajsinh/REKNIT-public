"""Run in an offline, unprivileged container with the pinned checkout at /work."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen


def run(edited):
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)/"checkout"
        shutil.copytree("/work", project)
        target = project/"src/speaches/ui/tabs/audio_chat.py"
        source = target.read_bytes()
        assert hashlib.sha256(source).hexdigest()=="30ca540569a3c70ee7cef1e208dd7c01cf1176d6d0d0953cb5c4f504611084be"
        lines = source.splitlines(keepends=True)
        assert lines[273].strip()==b'type="messages",'
        if edited:
            del lines[273]
            target.write_bytes(b"".join(lines))
        assert importlib.metadata.version("gradio")=="6.34.0"
        env = dict(os.environ, PYTHONPATH=str(project/"src"), ENABLE_UI="true", HOME=tmp)
        # Calling the real factory directly preserves TypeError tracebacks that
        # uvicorn's --factory CLI otherwise reduces to a one-line error.
        command = [sys.executable,"-c",
                   "import uvicorn; from speaches.main import create_app; "
                   "uvicorn.run(create_app(),host='127.0.0.1',port=8123,use_colors=False)"]
        status = "timeout"
        with tempfile.TemporaryFile() as log:
            server = subprocess.Popen(command, cwd=project, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                while time.monotonic()-started<80:
                    if server.poll() is not None:
                        status = "exited"
                        break
                    try:
                        with urlopen("http://127.0.0.1:8123/health",timeout=2) as response:
                            if response.status==200 and json.load(response)=={"message":"OK"}:
                                status = "healthy"
                                break
                    except (OSError, ValueError):
                        pass
                    time.sleep(.4)
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
            log.seek(0)
            output=log.read().decode(errors="replace").replace(tmp,"<run>")
        if status=="exited" and "audio_chat.py\", line 273" in output and "TypeError: ChatInterface.__init__() got an unexpected keyword argument 'type'" in output:
            status="reproduced"
        return {"status":status,"seconds":round(time.monotonic()-started,2),
                "health":200 if status=="healthy" else None,"log":output[-9000:]}


if __name__=="__main__":
    print(json.dumps(run(sys.argv[1]=="after")))
