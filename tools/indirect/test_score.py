"""Offline integrity and decision tests. Run with python tools/indirect/test_score.py."""
from collections import Counter
import unittest

from run import EXPECTED, LOCK, RULE, RULE_HASH, replay_pins, sha
from score import TOOLS, decision, load, parse, validate
from report_attempt import build_report


class LockedExperiment(unittest.TestCase):
    def test_cases_and_runtime(self):
        self.assertEqual((sha(LOCK), sha(RULE)), (EXPECTED, RULE_HASH))
        cases = load(LOCK)["cases"]
        self.assertEqual(Counter(c["expect"] for c in cases), {"break": 8, "safe": 8})
        self.assertEqual(len({c["source"] for c in cases}), 8)
        self.assertEqual(len({c["caller"] for c in cases}), 8)
        self.assertEqual(sum(map(len, replay_pins().values())), 24)
        folder = LOCK.parent / "indirect"
        for c in cases:
            with self.subTest(pair=c["id"]):
                proof = load(folder / ('verify-' + c['id'] + '.json'))
                self.assertTrue(validate(folder, c, proof))
                proof["runs"][0]["exit"] = 1
                self.assertFalse(validate(folder, c, proof))
                static = load(folder / ('static-' + c['id'] + '.json'))
                for k in TOOLS:
                    data = static.get(k) or load(folder / (k + '-' + c['id'] + '.json'))
                    self.assertIn(parse(k, data, c)[0], {"clear", "unknown", "alarm"})

    def test_deptime_json(self):
        case = {"dep":"demo", "old":"1", "next":"2"}
        item = {"change":{"package":"demo", "from_version":"1", "to_version":"2"},
                "uses":1, "exact":True}
        result = {"exit":1, "parsed":{"checked":[item], "breaks":1}}
        self.assertEqual(parse("deptime", result, case)[0], "alarm")
        result["parsed"]["breaks"] = 0
        result["exit"] = 0
        self.assertEqual(parse("deptime", result, case)[0], "clear")
        item["uses"] = 0
        self.assertEqual(parse("deptime", result, case)[0], "unknown")
        self.assertEqual(parse("deptime", {"exit":-1}, case)[0], "setup_failed")

    def test_threshold(self):
        rows = [{"id":str(i), "scores":dict.fromkeys(TOOLS,"missed")} for i in range(8)]
        rows += [{"id":str(i), "scores":dict.fromkeys(TOOLS,"correct_safe")} for i in range(8,16)]
        for r in rows[:3]:
            r["scores"]["reknit"] = "caught"
        rows[-1]["scores"]["reknit"] = "false_alarm"
        self.assertEqual(decision(rows, True)[0], "CONTINUE")
        self.assertEqual(decision(rows, False)[0], "STOP")
        for k in TOOLS[1:]:
            for state in ("unknown", "caught", "setup_failed"):
                rows[0]["scores"][k] = state
                self.assertEqual(decision(rows, True)[0], "STOP")
            rows[0]["scores"][k] = "missed"
        rows[-2]["scores"]["reknit"] = "false_alarm"
        self.assertEqual(decision(rows, True)[0], "STOP")

    def test_blocked_attempt_never_becomes_detection_metric(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            attempt = Path(directory)
            (attempt / "docker.json").write_text(json.dumps({"exit": 1}), encoding="utf-8")
            (attempt / "docker.log").write_text("permission denied", encoding="utf-8")
            report = build_report(LOCK, attempt)
            self.assertEqual(report["status"], "BLOCKED")
            self.assertIsNone(report["metrics"])
            self.assertEqual(len(report["cases"]), 16)
            self.assertTrue(all(item["status"] == "BLOCKED" for item in report["cases"]))


if __name__ == "__main__":
    unittest.main()
