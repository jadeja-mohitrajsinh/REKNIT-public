"""Argument-array script shared with isolated interpreters that lack REKNIT."""
SCRIPT = """import contextlib,json,sys,tempfile
import pytest
states={}
class Capture:
    def pytest_runtest_logreport(self,report):
        if report.failed or report.skipped or report.when=='call':
            if states.get(report.nodeid)!='failed':
                states[report.nodeid]=report.outcome
with tempfile.TemporaryFile(mode='w+', encoding='utf8') as log:
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        code=int(pytest.main(['-q','--tb=line',*sys.argv[1:]],plugins=[Capture()]))
    print('REKNIT_TESTS='+json.dumps(states,sort_keys=True),flush=True)
    log.seek(0)
    print(log.read(8000))
sys.exit(code)
"""
