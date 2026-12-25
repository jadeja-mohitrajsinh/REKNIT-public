"""Regression gates for nearby-version operation checks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from snippetcompat import boundary as b


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.releases={v:[dict(packagetype="bdist_wheel")] for v in ("1","2","3","4","5")}
        self.releases["4"][0]["yanked"]=True

    def test_order_and_limits(self):
        self.assertEqual(list(b.neighbors(b.Requirement("dep>=2"),"3",self.releases)),
                         [(1,"5"),(1,"2")])

    def check(self, *, protect=False, extra=False, nearest=False, fail=False, healthy=False):
        def prepare(runner,work,deps,python):
            version=deps[0].split("==")[1]
            return dict(pins={"dep":version,"other":"2" if extra and version=="5" else "1"},
                        direct={"dep"},python="3.11")
        with patch.object(b,"Runner") as mock, patch.object(b,"prepare",prepare), \
             patch.object(b,"locate",return_value={"file":"app.py","line":3}), \
             patch.object(b,"pypi_releases",return_value=self.releases):
            mock.return_value.check.side_effect=lambda root,env,cmd,t:dict(
                exit=int(fail or (not healthy and env["pins"]["dep"]=="3")),log="TypeError: example")
            return b.check_upgrade(Path.cwd(),"dep>=1","1","3",[],["python","check.py"],
                                   keep=["DEP"] if protect else [],limit=2,nearest=nearest)

    def test_protect(self):
        self.assertEqual(len(self.check(protect=True)["runs"]),2)

    def test_collateral_change(self):
        result=self.check(extra=True,nearest=True)
        self.assertIn("unavailable",result["runs"][2])
        self.assertEqual(result["repair"]["after"],"2")

    def test_no_implicit_downgrade(self):
        self.assertIsNone(self.check(extra=True)["repair"])

    def test_forward_tie(self):
        self.assertEqual(self.check()["repair"]["after"],"5")

    def test_healthy(self):
        self.assertEqual(self.check(healthy=True)["verdict"],"No failure in this operation")

    def test_bad_base(self):
        self.assertEqual(self.check(fail=True)["reason"],"Baseline failed")


if __name__=="__main__":
    unittest.main()
