"""Bounded HTTP API used by the Lambda and the local demo server."""
import hashlib
import json
import logging
import os
import re
import time

from . import __version__
from .core import REVISION, baseline_for, hosted_plan
from .recipes import CASES

TTL = 30 * 24 * 60 * 60
MAX_REPORT_BYTES = 64 * 1024
LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


def catalog():
    return {"revision": REVISION, "cases": [
        {"id": name, "title": case["title"], "issue": case["issue"],
         "baselines": ["incident", *case.get("alternates", {}), "unknown"],
         "candidates": case["candidates"]}
        for name, case in CASES.items()]}


def dispatch(method, path, body, store):
    if method == "GET" and path == "/v1/health":
        return 200, {"status": "ok", "revision": REVISION}
    if method == "GET" and path == "/v1/catalog":
        return 200, catalog()
    if method == "GET" and path.startswith("/v1/reports/"):
        report_id = path.removeprefix("/v1/reports/")
        if not re.fullmatch("[a-f0-9]{32}", report_id):
            return 400, {"error": "Invalid report ID"}
        try:
            item = store.get(report_id)
        except Exception as exc:
            LOG.warning("report_read_failed code=%s", type(exc).__name__)
            return 503, {"error": "Report storage unavailable"}
        if not item or int(item["expires"]) <= time.time():
            retry = item.get("replay") if item else None
            return 404, {"error": "Report unavailable or expired", "replay": retry}
        return 200, json.loads(item["payload"])
    if method != "POST" or path != "/v1/plan":
        return 404, {"error": "Route not found"}
    if len(body) > 2048:
        return 413, {"error": "Request too large"}
    try:
        request = json.loads(body)
        keys = {"case_id", "baseline_id", "candidate_id", "strategy"}
        if not isinstance(request, dict) or request.keys() not in (keys, keys | {"revision"}):
            raise ValueError
        if any(not isinstance(value, str) for value in request.values()):
            raise ValueError
        if request.get("revision", REVISION) != REVISION:
            return 409, {"error": "Catalog revision is unavailable"}
        case_id, baseline_id, candidate_id, strategy = (request[key] for key in
            ("case_id", "baseline_id", "candidate_id", "strategy"))
        case = CASES[case_id]
        baseline_for(case, baseline_id)
        if strategy not in {"analyze", "keep", "compare"} or candidate_id not in case["candidates"]:
            raise ValueError
    except (KeyError, ValueError, UnicodeError):
        return 400, {"error": "Choose a supported case, scenario, candidate and strategy"}
    start = time.perf_counter()
    plan = hosted_plan(case_id, baseline_id, candidate_id, strategy)
    normalized = json.dumps({key: request[key] for key in sorted(keys)}, separators=(",", ":"))
    report_id = hashlib.sha256(f"{REVISION}:{__version__}:{normalized}".encode()).hexdigest()[:32]
    plan["report_id"] = report_id
    plan["replay"] = {**json.loads(normalized), "revision": REVISION}
    payload = json.dumps(plan, separators=(",", ":"))
    try:
        if len(payload.encode()) > MAX_REPORT_BYTES:
            raise ValueError("Report exceeds cap")
        store.put({"id": report_id, "expires": int(time.time()) + TTL, "payload": payload,
                   "replay": plan["replay"]})
    except Exception as exc:
        LOG.warning("report_write_failed case=%s code=%s", case_id, type(exc).__name__)
        plan["report_id"] = None
        plan["share_error"] = "Sharing temporarily unavailable"
    LOG.info("plan case=%s elapsed_ms=%.1f", case_id, (time.perf_counter() - start) * 1000)
    return 200, plan


class DynamoStore:
    def __init__(self):
        import boto3
        self.table = boto3.resource("dynamodb").Table(os.environ["REPORTS_TABLE"])

    def get(self, report_id):
        return self.table.get_item(Key={"id": report_id}, ConsistentRead=True).get("Item")

    def put(self, item):
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(id) OR expires <= :now",
                                ExpressionAttributeValues={":now": int(time.time())})
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            pass


def handler(event, context):
    method = event["requestContext"]["http"]["method"]
    if method == "POST" and event["rawPath"] == "/v1/github/exchange":
        from .github_auth import exchange
        status, payload = exchange(event)
    else:
        status, payload = dispatch(method, event["rawPath"], event.get("body") or "", DynamoStore())
    return {"statusCode": status, "headers": {"Content-Type": "application/json",
           "Cache-Control": "no-store"}, "body": json.dumps(payload)}
