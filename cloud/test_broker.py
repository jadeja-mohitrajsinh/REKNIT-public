"""Offline checks for the review API and credential boundary."""
import os
import unittest
from unittest.mock import Mock, patch

with patch.dict(os.environ, AWS_DEFAULT_REGION="us-east-1",AWS_EC2_METADATA_DISABLED="true",
                  AWS_ACCESS_KEY_ID="test",AWS_SECRET_ACCESS_KEY="test",
                  PROJECT="test",BUCKET="test"):
    import broker


class ReviewTests(unittest.TestCase):
    def test_public_mapping(self):
        body = dict(repo="owner/project", sha="a"*40, test=False, public=True, mapOnly=True)
        with patch.object(broker,"public_archive",return_value=b"zip"), patch.object(broker,"put"), patch.object(broker,"builds") as builds:
            builds.start_build.return_value = {"build":{"id":"test"}}
            result = broker.start(body, address="192.0.2.1")
            self.assertTrue(result["revision"]["mapOnly"])
            for option in [dict(test=True),dict(public=False),dict(probe=True),dict(folder="src"),
                           dict(keep="httpx"),dict(mapOnly="yes"),dict(token="secret")]:
                with self.assertRaises(ValueError):
                    broker.start({**body,**option}, address="192.0.2.1")

    def test_arm_requires_both_cuda_and_cpu_wheel(self):
        import io
        import zipfile
        cuda='name = "nvidia-cuda-runtime-cu12"\n'
        cpu='url = "https://files.pythonhosted.org/torch-2.9.1-cp311-manylinux_2_28_aarch64.whl"'
        for lock,expected in [(cuda,False),(cpu,False),(cuda+cpu,True)]:
            data=io.BytesIO()
            with zipfile.ZipFile(data,"w") as z:
                z.writestr("source/pyproject.toml",'[project]\nname="project"')
                z.writestr("source/uv.lock",lock)
            self.assertEqual(broker.preflight(data.getvalue(),"pytest"),expected)

    def test_forward_manifest(self):
        import io
        import zipfile
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("repo/requirements.txt","a==1")
        self.assertFalse(broker.preflight(data.getvalue(),"forward"))
        with self.assertRaises(ValueError):
            broker.pull_request(dict(check="forward",pull="https://github.com/a/b/pull/1",nearest=True))

    def test_preflight(self):
        import io
        import zipfile
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("source/pyproject.toml",'[project]\nname="project"')
        broker.preflight(data.getvalue(),"pytest")
        with self.assertRaisesRegex(ValueError,"Try pytest"):
            broker.preflight(data.getvalue(),"help")
        with self.assertRaisesRegex(ValueError,"Cannot read"):
            broker.preflight(b"not a zip","help")

    def test_pull_rejects_untrusted_input(self):
        body = {"pull":"https://github.com/owner/repo/pull/5", "check":"help"}
        for extra in [{"nearest":"yes"},{"nearest":True,"check":"api"},{"pr":{}},{"sha":"b"*40},{"check":"sh"},{"token":"x"},
                      {"pull":"https://example.com/x/y/pull/1"}]:
            with self.assertRaises(ValueError):
                broker.start({**body,**extra},address="192.0.2.1")

    @patch.object(broker,"build_opener")
    def test_revisions_come_from_github(self, opener):
        import json
        response=opener.return_value.open.return_value.__enter__.return_value
        response.read.side_effect=[json.dumps({"base":{"sha":"a"*40},"head":{"sha":"b"*40}}).encode(),
                                   json.dumps({"merge_base_commit":{"sha":"c"*40}}).encode()]
        result=broker.pull_request({"pull":"https://github.com/demo/api/pull/45","check":"pytest"})
        self.assertEqual(result["pr"],{"number":45,"base":"c"*40,"target":"a"*40,"check":"pytest"})
        self.assertEqual(result["sha"],"b"*40)
        self.assertTrue(result["public"])

    @patch.dict(os.environ, ORIGIN="https://example.invalid")
    @patch.object(broker,"public_archive",return_value=b"test")
    def test_experiment_is_fixed(self, download):
        event={"headers":{"origin":"https://example.invalid"},
               "requestContext":{"http":{"sourceIp":"192.0.2.1"}},
               "body":'{"experiment":"speaches-678","repo":"other/repo"}'}
        self.assertEqual(broker.handler(event,None)["statusCode"],400)
        download.assert_not_called()
        event["body"]='{"experiment":"speaches-678"}'
        self.assertEqual(broker.handler(event,None)["statusCode"],202)
        download.assert_called_once_with("speaches-ai/speaches","24f209c90218187747a9205f0b84bc06b42ce775","192.0.2.1")

    def setUp(self):
        self.body = dict(repo="example/project",sha="a"*40,token="private-session",test=True)
        for name in ("s3","builds"):
            p = patch.object(broker,name)
            setattr(self,name,p.start())
            self.addCleanup(p.stop)
        self.builds.start_build.return_value = {"build":{"id":"test:1"}}

    def test_boundary(self):
        result = broker.start(self.body,download=lambda *_: b"test archive")
        self.assertEqual(len(result["id"]),64)
        self.assertNotIn(self.body["token"],str(self.s3.mock_calls)+str(self.builds.mock_calls)+str(result))
        self.assertEqual(self.builds.start_build.call_args.kwargs["environmentVariablesOverride"],
                         [{"name":"REVIEW_ID","value":result["id"],"type":"PLAINTEXT"}])

    @patch.object(broker,"build_opener")
    def test_public(self, opener):
        body=dict(self.body,public=True)
        del body["token"]
        response=opener.return_value.open.return_value.__enter__.return_value
        response.read.return_value=b"PK\x03\x04"+b"a"*40
        result=broker.start(body,address="192.0.2.1")
        self.assertTrue(result["revision"]["public"])
        request=opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,"https://codeload.github.com/example/project/zip/"+"a"*40)
        self.assertFalse(request.has_header("Authorization"))
        self.assertNotIn("192.0.2.1",str(self.s3.mock_calls))
        response.read.return_value=b"PK\x03\x04"+b"b"*40
        with self.assertRaises(ValueError):
            broker.start(body,address="192.0.2.1")
        self.builds.start_build.assert_called_once()

    def test_reject_mixed_modes(self):
        with patch.object(broker,"public_archive") as fetch:
            for extra in (dict(public=True),dict(public="yes"),dict(probe=True)):
                with self.assertRaises(ValueError):
                    broker.start(self.body|extra,address="192.0.2.1")
            fetch.assert_not_called()
            self.builds.start_build.assert_not_called()

    def test_quota(self):
        self.s3.put_object.side_effect=broker.ClientError(
            {"Error":{"Code":"PreconditionFailed"},"ResponseMetadata":{"HTTPStatusCode":412}},"PutObject")
        with self.assertRaisesRegex(ValueError,"limit"):
            broker.public_archive("example/project","a"*40,"192.0.2.1")
        self.s3.put_object.assert_called_once()
        self.builds.start_build.assert_not_called()

    def test_invalid(self):
        for extra in (dict(repo="../unsafe"),dict(sha="HEAD"),dict(test="yes"),
                      dict(folder="../escape"),dict(folder="/etc"),dict(keep="-- no")):
            fetch = Mock()
            with self.assertRaises(ValueError):
                broker.start(self.body|extra,download=fetch)
            fetch.assert_not_called()

    def test_no_job_on_access_failure(self):
        with self.assertRaises(PermissionError):
            broker.start(self.body,download=Mock(side_effect=PermissionError))
        self.s3.put_object.assert_not_called()
        self.builds.start_build.assert_not_called()

    def test_failed_start_removes_source(self):
        self.builds.start_build.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            broker.start(self.body,download=lambda *_: b"archive")
        self.assertTrue(self.s3.delete_object.call_args.kwargs["Key"].endswith("/source.zip"))

    @patch.dict(os.environ, ORIGIN="https://example.invalid")
    def test_wrong_origin(self):
        self.assertEqual(broker.handler({"headers":{"origin":"https://unrelated.invalid"}},None)["statusCode"],400)

    def test_expired(self):
        with patch.object(broker,"read",return_value={"time":0}):
            with self.assertRaises(ValueError):
                broker.poll("a"*64)


if __name__ == "__main__":
    unittest.main()
