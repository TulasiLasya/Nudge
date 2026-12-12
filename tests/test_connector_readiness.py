"""Optional readiness checks, all provider requests substituted with fixtures."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock

from nudge.connector_readiness import check
from nudge.connectors import Connectors
from nudge.oauth import save_token


ROOT = Path(__file__).resolve().parents[1]


class MockEndpoint:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
    def open(self, request, timeout):
        self.calls.append((request,timeout))
        if isinstance(self.reply,Exception):
            raise self.reply
        return io.BytesIO(json.dumps(self.reply).encode())


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.conf={"NUDGE_OAUTH_DIR":str(self.root/"oauth")}

    def consent(self, source, expires=3600):
        path=self.root/"oauth"/(source+".json")
        save_token(path,{"access_token":"MOCK_PRIVATE_ACCESS","refresh_token":"MOCK_PRIVATE_REFRESH",
                         "expires_at":time.time()+expires})
        return path

    def api(self, reply):
        self.endpoint=MockEndpoint(reply)
        self.refresh=Mock(side_effect=AssertionError("This diagnostic must never refresh OAuth"))
        return Connectors(self.conf,opener=self.endpoint,tokens=self.refresh)

    def test_offline_assessment_does_not_read_any_provider(self):
        api=self.api({})
        self.assertEqual(check("outlook",self.conf,connectors=api)["status"],"missing_consent")
        path=self.consent("outlook")
        prior=path.read_bytes()
        contents={p.name for p in path.parent.iterdir()}
        checked=check("outlook",self.conf,connectors=api)
        self.assertEqual(checked["status"],"ready_to_probe")
        self.assertFalse(checked["probed"])
        self.assertFalse(self.endpoint.calls)
        self.refresh.assert_not_called()
        self.assertNotIn("MOCK_PRIVATE_ACCESS",json.dumps(checked))
        self.assertEqual(path.read_bytes(),prior)
        self.assertEqual({p.name for p in path.parent.iterdir()},contents)

    def test_expired_insecure_or_nonregular_cache_never_contacts_provider(self):
        api=self.api({})
        path=self.consent("calendar",expires=-60)
        outcome=check("calendar",self.conf,probe=True,connectors=api)
        self.assertEqual(outcome["status"],"cached_access_expired")
        self.assertFalse(outcome["probed"])
        path.chmod(0o644)
        self.assertEqual(check("calendar",self.conf,probe=True,connectors=api)["status"],"invalid_cache")
        path.unlink()
        path.symlink_to(self.root/"user-secret")
        self.assertEqual(check("calendar",self.conf,probe=True,connectors=api)["status"],"invalid_cache")
        self.assertFalse(self.endpoint.calls)
        self.refresh.assert_not_called()

    def test_outlook_one_get_only_and_private_ids_are_not_printed(self):
        self.consent("outlook")
        api=self.api({"value":[{"id":"private-mail-id","subject":"Never show me"}],
                      "@odata.nextLink":"https://untrusted.example/ignored"})
        report=check("outlook",self.conf,probe=True,connectors=api)
        self.assertEqual(report["status"],"ready")
        self.assertTrue(report["probed"])
        (req,timeout),=self.endpoint.calls
        self.assertEqual(req.method,"GET")
        self.assertEqual(urlsplit(req.full_url).hostname,"graph.microsoft.com")
        self.assertEqual(urlsplit(req.full_url).path,"/v1.0/me/mailFolders/inbox/messages")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query),{"$top":["1"],"$select":["id"]})
        self.assertEqual(req.get_header("Authorization"),"Bearer MOCK_PRIVATE_ACCESS")
        self.assertEqual(timeout,8)
        for value in ("private-mail-id","Never show me","untrusted.example","MOCK_PRIVATE_ACCESS"):
            self.assertNotIn(value,json.dumps(report))
        self.refresh.assert_not_called()

    def test_calendar_probes_primary_only_with_id_field_projection(self):
        self.consent("calendar")
        api=self.api({"kind":"calendar#events","items":[{"id":"event-id-from-private-data"}]})
        report=check("calendar",self.conf,probe=True,connectors=api)
        self.assertEqual(report["status"],"ready")
        (req, _),=self.endpoint.calls
        self.assertEqual(req.method,"GET")
        self.assertEqual(urlsplit(req.full_url).path,"/calendar/v3/calendars/primary/events")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query),{"maxResults":["1"],"fields":["kind,items(id)"]})
        self.assertNotIn("event-id-from-private-data",json.dumps(report))
        api=self.api({"items":[{"id":"private"}]})
        self.assertEqual(check("calendar",self.conf,probe=True,connectors=api)["status"],
                         "unexpected_response")

    def test_github_refuses_unrelated_multiple_or_unscoped_paths_without_fetch(self):
        api=self.api({})
        for repo in ("", "another/project", "user/Nudge someone/Other", "../Nudge", "https://github.com/a/Nudge"):
            with self.subTest(repo=repo):
                outcome=check("github",{**self.conf,"GITHUB_REPOSITORIES":repo,
                         "GITHUB_TOKEN":"github_pat_FAKE_not_a_real_secret"},probe=True,connectors=api)
                self.assertEqual(outcome["status"],"scope_not_nudge")
        outcome=check("github",{**self.conf,"GITHUB_REPOSITORIES":"local-owner/Nudge",
                      "GITHUB_TOKEN":"ghp_classic_test"},probe=True,connectors=api)
        self.assertEqual(outcome["status"],"missing_fine_grained_pat")
        self.assertFalse(self.endpoint.calls)

    def test_github_probes_one_nudge_only_and_verifies_repository_identity(self):
        cfg={**self.conf,"GITHUB_REPOSITORIES":"local-owner/nudge",
             "GITHUB_TOKEN":"github_pat_FAKE_not_a_real_secret"}
        api=self.api({"full_name":"Local-Owner/Nudge","description":"repo private details"})
        report=check("github",cfg,probe=True,connectors=api)
        self.assertEqual(report["status"],"ready")
        (req,_),=self.endpoint.calls
        self.assertEqual(req.method,"GET")
        self.assertEqual(urlsplit(req.full_url).hostname,"api.github.com")
        self.assertEqual(urlsplit(req.full_url).path,"/repos/local-owner/nudge")
        self.assertNotIn("repo private details",json.dumps(report))
        self.assertNotIn("local-owner/nudge",json.dumps(report).casefold())
        api=self.api({"full_name":"other/Repo"})
        self.assertEqual(check("github",cfg,probe=True,connectors=api)["status"],
                         "unexpected_response")

    def test_probe_failures_are_sanitized_and_not_retried(self):
        self.consent("outlook")
        for code,label in ((401,"provider_denied"),(403,"provider_denied"),
                           (404,"provider_not_found"),(429,"provider_limited"),(503,"provider_unavailable")):
            with self.subTest(code=code):
                api=self.api(HTTPError("https://independent.invalid",code,"private-provider-fragment",
                                       {},io.BytesIO(b"private-provider-fragment")))
                report=check("outlook",self.conf,probe=True,connectors=api)
                self.assertEqual(report["status"],label)
                self.assertEqual(len(self.endpoint.calls),1)
                self.assertNotIn("private-provider-fragment",json.dumps(report))

    def test_cli_local_mode_credential_free_safe_exit(self):
        env={**os.environ,"PYTHONPATH":str(ROOT),"NUDGE_OAUTH_DIR":str(self.root/"empty")}
        finished=subprocess.run([sys.executable,"-m","nudge.connector_readiness","calendar"],
                                cwd=self.root,env=env,capture_output=True,text=True,timeout=8)
        self.assertEqual(finished.returncode,1)
        self.assertEqual(json.loads(finished.stdout)["status"],"missing_consent")
        self.assertFalse((self.root/"empty").exists())
        self.assertEqual(finished.stderr,"")
