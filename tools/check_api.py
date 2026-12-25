import json
import sys
import time
from pathlib import Path
from unittest.mock import patch
from subprocess import TimeoutExpired

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.api import dispatch
from snippetcompat.cli import resolve


class Store(dict):
    def put(self, item):
        self.setdefault(item["id"], item)


class Unavailable:
    def put(self, item):
        raise RuntimeError("offline")


request = {"case_id": "pdf2zh-gradio", "baseline_id": "incident",
           "candidate_id": "gradio==5.35.0", "strategy": "compare"}
store = Store()
status, result = dispatch("POST", "/v1/plan", json.dumps(request), store)
assert status == 200 and result["report_id"]
report_path = f'/v1/reports/{result["report_id"]}'
assert dispatch("GET", report_path, "", store) == (200, result)
duplicate = dispatch("POST", "/v1/plan", json.dumps(dict(reversed(list(request.items())))), store)
assert duplicate[1]["report_id"] == result["report_id"] and len(store) == 1
store[result["report_id"]]["expires"] = int(time.time()) - 1
assert dispatch("GET", report_path, "", store) == (
    404, {"error": "Report unavailable or expired", "replay": result["replay"]})
status, result = dispatch("POST", "/v1/plan", json.dumps(request), Unavailable())
assert status == 200 and result["report_id"] is None and len(result["plans"]) == 2
assert dispatch("POST", "/v1/plan", "[]", store)[0] == 400
assert dispatch("POST", "/v1/plan", json.dumps({**request, "revision": "old"}), store)[0] == 409
with patch("snippetcompat.cli.subprocess.run", side_effect=TimeoutExpired("uv", 180)):
    result = resolve("uv", [], ["3.13.12", "aarch64-apple-darwin"], {}, False)
assert result["dependency"]["reason"] == "resolver_timeout"
assert result["dependency"]["status"] == "Not checked"
print("Passed: share determinism, exact replay, expiry, storage failure, invalid inputs and resolver timeout.")
