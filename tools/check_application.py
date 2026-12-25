"""Regression checks for caller attribution and verification boundaries."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from snippetcompat.api_review import scan,edit
from snippetcompat.application import comparable,project_test,metadata


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.source=self.root/"app.py"

    def scan(self,code):
        self.source.write_text(code,encoding="utf8")
        return scan(self.root,{"PIL.Image"},{"old1","old2","old3"})

    def test_inner_import(self):
        self.assertFalse(self.scan("from PIL import Image\ndef f():\n from local import Image\n return Image.ANTIALIAS\n"))

    def test_parameter_in_other_scope(self):
        refs=self.scan("from PIL import Image\ndef f(Image): return Image.ANTIALIAS\nx=Image.ANTIALIAS\n")
        self.assertEqual([r["line"] for r in refs],[3])

    def test_keep_arguments(self):
        for args in ("old1, keep, old2, old3","old1, old2, keep, old3","keep, old1, old2, old3"):
            refs=self.scan(f"import pytest\n@pytest.fixture\ndef f({args}): return keep  # retained\n")
            edit(self.root,refs)
            self.assertIn("def f(keep): return keep  # retained",self.source.read_text())

    def test_passing_count_alone_is_insufficient(self):
        base={"tests":dict(collected="ids",passed="a",count=1,covered=True)}
        head={"tests":dict(collected="ids",failures=1)}
        self.assertTrue(comparable(base,head,base))
        for change in [dict(passed="b"),dict(covered=False),dict(collected="other")]:
            self.assertFalse(comparable(base,head,{"tests":{**base["tests"],**change}}))
        self.assertFalse(comparable(base,{},base))

    def test_no_evidence(self):
        class Runner:
            def check(self,*args):
                return dict(log="1 passed",exit=0)
        r=project_test(Runner(),None,None,["pytest"],10)
        self.assertFalse(comparable(r,r,r))

    def test_requirements_fail_closed(self):
        (self.root/"requirements.txt").write_text("pillow==10.0.0\n-r other.txt\n")
        with self.assertRaises(ValueError):
            metadata(self.root,self.root/"meta","3.11")


if __name__=="__main__":
    unittest.main()
