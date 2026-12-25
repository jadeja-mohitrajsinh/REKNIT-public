"""No network or Docker needed."""
from subprocess import CompletedProcess
import unittest
from snippetcompat.runtime import compare, arguments

PASS = CompletedProcess([], 0, "", "")
ERROR = CompletedProcess([], 1, "", '  File "/work/app.py", line 4, in <module>\n'
                         '  File "/venv/lib/python3.11/site-packages/vendor/api.py", line 7\n'
                         'RuntimeError: unexpected signature\n')


class RuntimeTests(unittest.TestCase):
    def test_indirect_failure(self):
        data = compare("example()", lambda i, _: [PASS, ERROR][i])
        self.assertEqual(data["status"], "regression")
        self.assertEqual(data["after"]["stack"][-1], {"file":"vendor/api.py", "line":7})

    def test_bad_baseline_is_not_a_regression(self):
        for after in [PASS, ERROR]:
            self.assertEqual(compare("x()", lambda i, _: [ERROR, after][i])["status"], "unknown")

    def test_missing_evidence(self):
        for code in [1, 2, 5, 137]:
            bad = CompletedProcess([], code, "", "internal failure")
            self.assertEqual(compare("x()", lambda i, _: [PASS, bad][i])["status"], "unknown")

    def test_healthy(self):
        self.assertEqual(compare("print(1)", lambda i, _: PASS)["status"], "passed")
        self.assertIn("pytest", arguments("def test_feature(): pass"))
        self.assertNotIn("pytest", arguments("def feature(): pass"))


if __name__ == "__main__":
    unittest.main()
