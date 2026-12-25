"""Offline regression tests for project scanning. No fixture code may run."""
import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.scan import merge_runtime_trace, scan_project
from snippetcompat.installed_api import Uncertain, guarded_proxy
from snippetcompat.trial import run_suite


def environment(root, version, signature):
    root.mkdir()
    (root / "pyvenv.cfg").write_text("version = 3.12.10\n")
    site = root / "Lib/site-packages"
    info = site / f"demo_sdk-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Name: demo-sdk\nVersion: {version}\n")
    files = {
        "demo_sdk/__init__.py": "from .impl import Client, submit, variadic, decorated\n",
        "demo_sdk/impl.py": f"""
raise RuntimeError("must not import this module")
class Client:
    def __init__(self, *, {signature}): pass
def submit(data, /, *, retries=1): pass
def variadic(**kwargs): pass
@modify_signature
def decorated(data): pass
""",
        "demo_sdk/lazy.py": "def __getattr__(name): return 42\n",
        "demo_sdk/conditional.py": "if flag:\n    from .impl import Client\n",
        "demo_sdk/views.py": "from dep.api import removed\nclass View: pass\n",
        "dep/api.py": "current = 42\n",
    }
    for name, contents in files.items():
        file = site / name
        file.parent.mkdir(exist_ok=True)
        file.write_text(contents, encoding="utf-8")
    (info / "RECORD").write_text("".join(f"{n},,\n" for n in files))
    return root


class ScanTests(unittest.TestCase):
    def test_receiver_and_category_accounting(self):
        code = ("from demo_sdk import Client\nimport os\n"
                "c = Client()\nc.send(bad=True)\nprint(os.getcwd())\n"
                "def local(): pass\nlocal()\nunknown()\n")
        module = self.old / "Lib/site-packages/demo_sdk/impl.py"
        module.write_text(module.read_text().replace("class Client:", "class Client:\n    def send(self, *, ok=None): pass"))
        report = self.scan(code)
        self.assertEqual(report["checks"][-1]["baseline"]["status"], "Signature rejects")
        self.assertEqual(report["coverage"]["baseline"]["origins"],
                         {"dependency": 2, "local": 1, "stdlib": 1, "builtin": 1, "unresolved": 1})
        self.assertEqual(report["coverage"]["baseline"]["dependency_calls"]["checked"], 2)
        self.assertEqual(self.scan(code.replace("bad=True", "ok=True"))["exit_code"], 0)
        for replacement in ("c.send = alternate\nc.send", "c = alternate\nc.send"):
            changed = self.scan(code.replace("c.send", replacement))
            self.assertEqual(changed["summary"]["baseline"]["issues"], 0)

    def test_indirect_relative_import(self):
        folder = self.old / "Lib/site-packages/demo_sdk"
        (folder / "views.py").write_text("from .impl import Client\nclass View: pass")
        (folder / "impl.py").write_text("from dep.api import removed\nclass Client: pass")
        check = self.scan("from demo_sdk.views import View")["checks"][0]["baseline"]
        self.assertEqual(check["status"], "Import missing")
        self.assertEqual([ref["path"] for ref in check["evidence"]],
                         ["demo_sdk/views.py", "demo_sdk/impl.py", "dep/api.py"])

    def test_partial_keyword_default_and_ambiguous_call(self):
        (self.old / "Lib/site-packages/demo_sdk/views.py").write_text(
            "from functools import partial\ndef _route(name, view, pattern=None): pass\n"
            "route = partial(_route, pattern=1)")
        code = "from demo_sdk.views import route\nroute('home', view"
        self.assertEqual(self.scan(code + ")")["exit_code"], 0)
        self.assertEqual(self.scan(code + ", bad=2)")["exit_code"], 1)
        self.assertEqual(self.scan(code + ", 1)")["exit_code"], 3)

    def test_coverage_counts_unscoped_calls_and_named_imports(self):
        result = self.scan("from demo_sdk import Client, submit\nimport os\n"
                           "Client(proxy=1)\nsubmit(**kwargs)\nprint(os.getcwd())", True)
        for key in ("baseline", "candidate"):
            coverage = result["coverage"][key]
            self.assertEqual(coverage["calls"], {"checked": 1, "found": 4, "unknown": 1, "outside_scope": 2})
            self.assertEqual(coverage["imports"], {"checked": 2, "found": 3, "unknown": 0, "outside_scope": 1})
        self.assertEqual(self.scan("bad =")["coverage"]["baseline"]["unparsed_files"], 1)

    def test_indirect_targets_are_not_reported_as_clean(self):
        for src in ["getattr(sdk, key)()", "fn = getattr(sdk, key)\nfn()", "fn = sdk.Client\nfn()"]:
            with self.subTest(src=src):
                report = self.scan("import demo_sdk as sdk\n" + src)
                self.assertEqual(report["exit_code"], 3)
                self.assertEqual(report["coverage"]["baseline"]["calls"]["unknown"], 1)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.old = environment(root / "old", "1.0", "proxy=None")
        self.new = environment(root / "new", "2.0", "transport=None")
        self.project = root / "project"
        self.project.mkdir()

    def scan(self, code, compare=False):
        path = self.project / "worker.py"
        path.write_text(code, encoding="utf-8")
        return scan_project(self.project, self.old, self.new if compare else None)

    def test_compare_alias_multiline_no_secrets(self):
        result = self.scan("import demo_sdk as sdk\nsdk.Client(\n    proxy='private-value')", True)
        row, = result["checks"]
        self.assertEqual(row["baseline"]["status"], "Signature accepts")
        self.assertEqual(row["change"], "introduced")
        self.assertEqual(row["candidate"]["keyword_lines"], {"proxy": 3})
        self.assertEqual(row["candidate"]["evidence"][0]["version"], "2.0")
        self.assertEqual(result["exit_code"], 1)
        self.assertNotIn("private-value", json.dumps(result))

    def test_reexport_and_function_alias(self):
        result = self.scan("from demo_sdk import submit as send\nsend(data=1, retries=4)")
        self.assertEqual(result["checks"][-1]["baseline"]["keywords"], ["data"])

    def test_argument_binding(self):
        for code in ["sdk.submit()", "sdk.submit(1, 2)", "sdk.Client(1)"]:
            result = self.scan("import demo_sdk as sdk\n" + code)
            self.assertEqual(result["checks"][0]["baseline"]["reason"], "binding_failed")
        self.assertEqual(self.scan("import demo_sdk as sdk\nsdk.submit(1)")["exit_code"], 0)

    def test_repair_comparison(self):
        result = self.scan("import demo_sdk as sdk\nsdk.Client(transport=1)", True)
        self.assertEqual(result["changes"], {"introduced": 0, "cleared": 1,
                                              "persistent": 0, "inconclusive": 0})

    def test_unknown_is_not_a_pass(self):
        for code in ["sdk.Client(**conf)", "sdk.variadic(a=1)", "sdk.decorated(b=1)",
                     "def f(sdk): return sdk.Client(bad=1)",
                     "sdk = custom\nsdk.Client(bad=1)",
                     "[sdk.Client(bad=1) for sdk in clients]"]:
            with self.subTest(code=code):
                result = self.scan("import demo_sdk as sdk\n" + code)
                self.assertEqual(result["exit_code"], 3)
                self.assertEqual(result["checks"][0]["baseline"]["status"], "Unknown")

    def test_unknown_imports(self):
        for module in ["demo_sdk.lazy", "demo_sdk.conditional", "absent"]:
            self.assertEqual(self.scan(f"from {module} import Client")["exit_code"], 3)

    def test_default_and_explicit_proxy_paths(self):
        public, init = ast.parse("""
class SDK:
    def __init__(self, *, proxies=None):
        super().__init__(proxies=proxies)

def __init__(self, *, proxies=None):
    kwargs = {}
    if proxies is not None:
        kwargs["proxies"] = proxies
    Wrapper(**kwargs)
""").body
        wrapper = init.body[-1].value
        def forwarded(code):
            return guarded_proxy(public, ast.parse(code, mode="eval").body, init, wrapper)
        self.assertIsNone(forwarded("SDK()"))
        self.assertIsNone(forwarded("SDK(proxies=None)"))
        self.assertIsNotNone(forwarded("SDK(proxies={})"))
        with self.assertRaises(Uncertain):
            forwarded("SDK(proxies=maybe)")
        init.body[1].test = ast.Constant(True)
        with self.assertRaises(Uncertain):
            forwarded("SDK()")

    def test_missing_import(self):
        result = self.scan("from dep.api import removed as old")
        self.assertEqual(result["checks"][0]["baseline"]["status"], "Import missing")

    def test_dependency_import_inside_definition_file(self):
        result = self.scan("from demo_sdk.views import View")
        check = result["checks"][0]["baseline"]
        self.assertEqual(check["reason"], "downstream_import")
        self.assertEqual(check["evidence"][0]["line"], 1)

    def test_supported_call_and_isolated_scope(self):
        code = """from demo_sdk import Client as C
def elsewhere(C):
    return C
def main():
    return C(proxy='local')
"""
        self.assertEqual(self.scan(code)["exit_code"], 0)

    def test_no_coverage_and_skipped_files(self):
        for folder in ["node_modules", ".git", "build", "dist", ".venv"]:
            (self.project / folder).mkdir()
            (self.project / folder / "ignored.py").write_text("!invalid")
        (self.project / "demo_sdk.py").write_text("class Client: pass")
        result = self.scan("import demo_sdk\ndemo_sdk.Client(bad=1)")
        self.assertEqual(result["files"], 2)
        self.assertEqual(result["exit_code"], 3)

    def test_nested_sources_and_parse_error(self):
        nested = self.project / "src"
        nested.mkdir()
        (nested / "invalid.py").write_text("x =")
        result = self.scan("import os")
        self.assertEqual(result["checks"][0]["file"], "src/invalid.py")
        self.assertEqual(result["checks"][0]["baseline"]["status"], "Syntax error")

    def test_bad_target(self):
        with self.assertRaises(ValueError):
            scan_project(self.project, self.old)
        with self.assertRaises(ValueError):
            scan_project(Path(__file__), self.project)

    def test_inheritance_decorators_and_type_hints(self):
        pkg = self.old / "Lib/site-packages/demo_sdk"
        record = self.old / "Lib/site-packages/demo_sdk-1.0.dist-info/RECORD"
        record.write_text(record.read_text(encoding="utf-8") + "demo_sdk/base.py,,\n", encoding="utf-8")
        (pkg / "base.py").write_text(
            "import functools\n"
            "class BaseClient:\n"
            "    def __init__(self, *, timeout=5): pass\n"
            "    def send(self, *, ok=None): pass\n"
            "    @staticmethod\n"
            "    def ping(host): pass\n"
            "    @classmethod\n"
            "    def from_env(cls, *, prefix=''): pass\n"
            "    @functools.lru_cache(maxsize=8)\n"
            "    def cached(self, key): pass\n",
            encoding="utf-8",
        )
        (pkg / "impl.py").write_text(
            "from .base import BaseClient\n"
            "class Client(BaseClient):\n"
            "    pass\n",
            encoding="utf-8",
        )
        code = (
            "from demo_sdk import Client\n"
            "def use_hint(c: Client):\n"
            "    c.send(ok=True)\n"
            "    c.ping('localhost')\n"
            "    c.from_env(prefix='A')\n"
            "    c.cached('k')\n"
            "    c.send(bad=True)\n"
            "x: Client = get_client()\n"
            "x.send(ok=True)\n"
            "Client(timeout=10)\n"
        )
        result = self.scan(code)
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["summary"]["baseline"], {"issues": 1, "unknown": 0, "matched": 7})

    def test_runtime_trace_resolves_unknown_and_labels_source(self):
        pkg = self.old / "Lib/site-packages/demo_sdk"
        (pkg / "impl.py").write_text(
            "class Client:\n"
            "    def __init__(self, *, ok=None): pass\n"
            "def submit(*a, **kw): pass\n"
            "def decorated(x): pass\n"
            "def variadic(**kwargs): return kwargs\n",
            encoding="utf-8",
        )
        (self.project / "app.py").write_text(
            "from demo_sdk import variadic\n"
            "def run(opts):\n"
            "    return variadic(**opts)\n",
            encoding="utf-8",
        )
        (self.project / "test_app.py").write_text(
            f"import sys, unittest\nsys.path.insert(0, {str(self.old / 'Lib/site-packages')!r})\n"
            "from app import run\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(run({'a': 1}), {'a': 1})\n",
            encoding="utf-8",
        )
        report = scan_project(self.project, self.old)
        self.assertEqual(report["exit_code"], 3)
        self.assertEqual(report["checks"][1]["baseline"]["source"], "static")
        self.assertEqual(report["checks"][1]["baseline"]["status"], "Unknown")
        with tempfile.TemporaryDirectory() as work:
            py = Path(sys.executable)
            rt = run_suite(self.project, py, Path(work), trace=True)
        merged = merge_runtime_trace(report, rt)
        self.assertEqual(merged["checks"][0]["baseline"]["source"], "static")
        self.assertEqual(merged["checks"][1]["baseline"]["source"], "runtime")
        self.assertEqual(merged["checks"][1]["baseline"]["status"], "Signature accepts")
        self.assertEqual(merged["summary"]["baseline"]["unknown"], 0)
        self.assertEqual(merged["exit_code"], 0)

    def test_typing_overload_resolves_implementation(self):
        pkg = self.old / "Lib/site-packages/demo_sdk"
        (pkg / "impl.py").write_text(
            "from typing import overload\n"
            "class Client:\n"
            "    def __init__(self, *, ok=None): pass\n"
            "    @overload\n"
            "    def send(self, x: int) -> int: ...\n"
            "    @overload\n"
            "    def send(self, x: str) -> str: ...\n"
            "    def send(self, x): return x\n"
            "@overload\n"
            "def submit(x: int) -> int: ...\n"
            "@overload\n"
            "def submit(x: str) -> str: ...\n"
            "def submit(x): return x\n"
            "def variadic(**kwargs): pass\n"
            "@modify_signature\n"
            "def decorated(x): pass\n",
            encoding="utf-8",
        )
        code = (
            "from demo_sdk import Client, submit\n"
            "c = Client()\n"
            "c.send(1)\n"
            "submit('hi')\n"
            "submit(bad=1)\n"
        )
        result = self.scan(code)
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["summary"]["baseline"], {"issues": 1, "unknown": 0, "matched": 5})

    def test_typing_overload_with_variadic_impl_stays_unknown(self):
        pkg = self.old / "Lib/site-packages/demo_sdk"
        (pkg / "impl.py").write_text(
            "from typing import overload\n"
            "class Client:\n"
            "    def __init__(self, *, ok=None): pass\n"
            "    @overload\n"
            "    def send(self, x: int) -> int: ...\n"
            "    def send(self, *args, **kwargs): return args\n"
            "@overload\n"
            "def submit(x: int) -> int: ...\n"
            "def submit(*args, **kwargs): return args\n"
            "def variadic(**kwargs): pass\n"
            "@modify_signature\n"
            "def decorated(x): pass\n",
            encoding="utf-8",
        )
        for code in ("from demo_sdk import submit\nsubmit(bad=1)\n",
                     "from demo_sdk import Client\nc = Client()\nc.send(bad=1)\n"):
            with self.subTest(code=code):
                result = self.scan(code)
                self.assertEqual(result["exit_code"], 3)
                self.assertEqual(result["checks"][-1]["baseline"]["status"], "Unknown")

    def test_try_except_fallback_reported_not_as_break(self):
        code = (
            "from demo_sdk import Client\n"
            "try:\n"
            "    c = Client(removed_kw=True)\n"
            "except (DeprecationWarning, TypeError):\n"
            "    c = Client()\n"
        )
        result = self.scan(code)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["summary"]["baseline"]["issues"], 0)
        self.assertEqual(result["checks"][1]["baseline"]["status"], "Handled by fallback")
        self.assertEqual(result["checks"][1]["baseline"]["reason"], "handled_by_fallback")

    def test_compare_narrows_to_changed_and_indirect_dependencies(self):
        # Add an unchanged package with an unknown call, and an indirect wrapper depending on demo_sdk.
        for env in (self.old, self.new):
            site = env / "Lib/site-packages"
            unchanged_info = site / "unchanged_pkg-1.0.dist-info"
            unchanged_info.mkdir(parents=True)
            (unchanged_info / "METADATA").write_text("Name: unchanged-pkg\nVersion: 1.0\n")
            (site / "unchanged_pkg.py").write_text("def opaque(**kwargs): pass\n")
            (unchanged_info / "RECORD").write_text("unchanged_pkg.py,,\n")

            wrap_info = site / "wrapper_pkg-1.0.dist-info"
            wrap_info.mkdir(parents=True)
            (wrap_info / "METADATA").write_text("Name: wrapper-pkg\nVersion: 1.0\nRequires-Dist: demo-sdk\n")
            (site / "wrapper_pkg.py").write_text("from demo_sdk import Client\ndef make(ok=None): return Client(ok=ok)\n")
            (wrap_info / "RECORD").write_text("wrapper_pkg.py,,\n")

        code = (
            "import unchanged_pkg\n"
            "import wrapper_pkg\n"
            "import demo_sdk as sdk\n"
            "unchanged_pkg.opaque(**conf)\n"
            "wrapper_pkg.make(ok=True)\n"
            "sdk.Client(transport=1)\n"
        )
        result = self.scan(code, compare=True)
        self.assertEqual(result["changed_packages"], {"demo-sdk": {"before": "1.0", "after": "2.0"}})
        self.assertEqual(result["summary"]["baseline"]["unknown"], 0)
        self.assertEqual(result["coverage"]["baseline"]["changed_dependency_calls"],
                         {"found": 2, "checked": 2, "unknown": 0, "outside_scope": 0})
        self.assertEqual(result["changes"]["cleared"], 1)


if __name__ == "__main__":
    unittest.main()
