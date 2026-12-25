"""Offline regression tests for pinned companion repairs."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from snippetcompat import forward as f


class ForwardTests(unittest.TestCase):
    def setUp(self):
        box=TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root=Path(box.name)
        self.before,self.head=self.root/"base",self.root/"head"
        for i,path in enumerate([self.before,self.head],1):
            path.mkdir()
            (path/"requirements.txt").write_bytes(f"engine=={i}\r\nClient==1 # keep comment".encode())
            (path/"app.py").write_text("import client")

    def test_delta_guards(self):
        head=dict(python="3.11",direct={"client","engine"},pins={"client":"1","engine":"2"})
        for python,version,engine in [("3.11","0","2"),("3.12","2","2"),("3.11","2","1")]:
            candidate=dict(head,python=python,pins={"client":version,"engine":engine})
            with self.assertRaises(ValueError):
                f.verify_delta(head,candidate,"client",version)

    def test_mixed_commit(self):
        (self.head/"app.py").write_text("different")
        with self.assertRaisesRegex(ValueError,"Python edits"):
            f.forward_review(self.before,self.head,["python","app.py"])

    def test_untrusted_requirement(self):
        (self.head/"requirements.txt").write_text("client @ https://example.invalid/x.whl")
        with self.assertRaises(ValueError):
            f.manifest(self.head)

    def replay(self,protected=(),healthy=False):
        def prepare(runner,work,deps,py):
            pins=dict(d.split("==") for d in deps)
            return dict(python=py,pins=pins,mode="fresh",digest="test",direct=set(pins))
        def run(runner,path,env,command,timeout):
            fail=not healthy and env["pins"]=={"engine":"2","client":"1"}
            return dict(exit=int(fail),log='File "app.py", line 1\nTypeError: changed' if fail else "ok")
        with patch.object(f,"prepare",prepare),patch.object(f,"project_test",run),patch.object(f,"Runner"), \
                patch.object(f,"owner_chain",return_value=["client","engine"]), \
                patch.object(f,"pypi_releases",return_value={v:[{"packagetype":"bdist_wheel"}] for v in ["0","1","2"]}):
            return f.forward_review(self.before,self.head,["python","app.py"],keep=protected)

    def test_forward(self):
        report=self.replay()
        self.assertIn("+Client==2 # keep comment",report["patch"])
        self.assertIn("No newline at end of file",report["patch"])
        self.assertEqual(report["protected"],["engine"])
        self.assertEqual(report["trials"][0]["changes"][0]["name"],"client")

    def test_protected(self):
        report=self.replay(["CLIENT"])
        self.assertEqual(report["trials"],[])
        self.assertNotIn("patch",report)

    def test_healthy(self):
        report=self.replay(healthy=True)
        self.assertNotIn("patch",report)
        self.assertEqual(report["verdict"],"Check passed on both revisions")


if __name__=="__main__":
    unittest.main()
