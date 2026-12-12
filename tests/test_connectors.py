import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from nudge.connectors import Connectors, ConnectorError, render, draft_reply
from nudge.oauth import login, read_token, save_token, OAuthError, challenge

class Transport:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        obj = next(self.responses)
        if isinstance(obj, Exception):
            raise obj
        if isinstance(obj, bytes):
            return io.BytesIO(obj)
        return io.BytesIO(json.dumps(obj).encode())

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.box = {"GITHUB_REPOSITORIES":"frappe/frappe-ui", "DRIVE_FILE_IDS":"abc"}
        self.now = datetime(2026, 12, 12, 9, tzinfo=timezone.utc)

    def client(self, responses):
        transport = self.transport = Transport(responses)
        return Connectors(self.box, opener=transport, tokens=lambda name: "mock-" + name,
                          clock=lambda: self.now)

    def test_gmail_limited_read_no_payload_forwarding(self):
        c = self.client([{"messages":[{"id":"abc"}]}, {"snippet":"Exam deadline soon",
            "internalDate":"1797024000000","payload":{"headers":[{"name":"Subject","value":"Exam"}]}}])
        out = c.fetch("gmail")
        self.assertIn("Exam deadline", render(out))
        self.assertTrue(out[0]["highlight"])
        self.assertEqual(out[0]["id"], "gmail:abc")
        self.assertEqual(len(self.transport.requests), 2)
        self.assertTrue(all(r.method == "GET" and r.get_header("Authorization") == "Bearer mock-gmail"
                            for r in self.transport.requests))
        self.assertIn("labelIds=UNREAD", self.transport.requests[0].full_url)

    def test_outlook_sanitizes_links_and_html(self):
        c = self.client([{"value":[{"id":"1","subject":"<b>Exam date</b>",
            "bodyPreview":"Locked\x1b","webLink":"https://attacker.example/x","importance":"high"}]}])
        (entry,) = c.fetch("outlook")
        self.assertEqual(entry["title"], "Exam date")
        self.assertEqual(entry["detail"], "Locked")
        self.assertTrue(entry["highlight"])
        self.assertFalse(entry["url"])
        self.assertIn("graph.microsoft.com", self.transport.requests[0].full_url)
        self.assertEqual(self.transport.requests[0].get_header("Authorization"), "Bearer mock-outlook")

    def test_github_reviews_checks_and_issue(self):
        self.box["GITHUB_TOKEN"] = "fake-pat"
        c = self.client([[{"number":42,"title":"Feature","head":{"sha":"a"*40},
                           "updated_at":"2026-12-12","html_url":"https://github.com/frappe/frappe-ui/pull/42"}],
                         [{"id":123,"state":"CHANGES_REQUESTED"}],
                         {"check_runs":[{"name":"Verify","conclusion":"failure"}]},
                         [{"number":2,"title":"Issue"},{"number":42,"pull_request":{}}]])
        pr, issue = c.fetch("github")
        self.assertIn("failed checks: Verify", pr["detail"])
        self.assertIn("CHANGES_REQUESTED", pr["detail"])
        self.assertTrue(pr["highlight"])
        self.assertIn("issue #2", issue["title"])
        self.assertEqual(len(self.transport.requests), 4)
        self.assertTrue(all(r.get_header("Authorization") == "Bearer fake-pat" for r in self.transport.requests))

    def test_calendar_reports_only_timed_opaque_conflicts(self):
        def event(ident, title, start, end, extra=None):
            return {"id":ident,"summary":title,
                    "start":{"dateTime":f"2026-12-12T{start}:00+05:30"},
                    "end":{"dateTime":f"2026-12-12T{end}:00+05:30"}, **(extra or {})}
        c = self.client([{"items":[event("a","A","09:00","11:00"),event("b","B","10:00","12:00"),
                                   event("c","C","09:00","12:00",{"transparency":"transparent"})]}])
        a, b, t = c.fetch("calendar")
        self.assertIn("Possible conflict: B", a["detail"])
        self.assertIn("Possible conflict: A", b["detail"])
        self.assertNotIn("conflict", t["detail"])
        self.assertNotIn("C", a["detail"].partition(": ")[2])

    def test_drive_preview_explicit_files(self):
        c = self.client([{"name":"Selected Doc","mimeType":"application/vnd.google-apps.document"},
                         b"Example text for the owner"])
        (doc,) = c.fetch("drive")
        self.assertIn("Example text", doc["detail"])
        self.assertIn("/drive/v3/files/abc/export", self.transport.requests[1].full_url)
        self.assertEqual(self.transport.requests[1].get_header("Accept"), "text/plain")

    def test_unconfigured_or_bad_id_never_sends_request(self):
        self.box.update(GITHUB_REPOSITORIES="../../private", DRIVE_FILE_IDS="https://example.org/X")
        c = self.client([])
        for name in ("github", "drive"):
            with self.assertRaises(ConnectorError):
                c.fetch(name)
        self.assertEqual(self.transport.requests, [])

    def test_transport_error_does_not_expose_token_or_body(self):
        c = self.client([HTTPError("https://bad",403,"mock-secret",{},io.BytesIO(b"private"))])
        with self.assertRaisesRegex(ConnectorError, "^outlook returned 403"):
            c.fetch("outlook")

    def test_local_draft(self):
        s = draft_reply("Results", "Thanks for the announcement.")
        self.assertIn("not sent", s)
        self.assertIn("Subject: Re: Results", s)
        self.assertIn("Thanks for the announcement.", s)

class OAuthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.cfg = {"NUDGE_OAUTH_DIR": str(self.folder), "GOOGLE_CLIENT_ID":"mock.apps.googleusercontent.com",
                    "GOOGLE_CLIENT_SECRET":"mock-secret"}

    def test_missing_credentials_gives_local_setup_instructions(self):
        with self.assertRaisesRegex(OAuthError, "nudge.oauth login gmail"):
            read_token("gmail", self.cfg)

    def test_private_cache_reuse_and_scope_specific_refresh(self):
        p = self.folder/"calendar.json"
        save_token(p, {"access_token":"first","expires_at":time.time()+800})
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
        self.assertEqual(read_token("calendar", self.cfg), "first")
        save_token(p, {"access_token":"expired","refresh_token":"mock-refresh","expires_at":0})
        mock = Transport([{"access_token":"fresh","expires_in":300}])
        self.assertEqual(read_token("calendar", self.cfg, mock), "fresh")
        self.assertEqual(json.loads(p.read_text())["refresh_token"], "mock-refresh")
        self.assertEqual(parse_qs(mock.requests[0].data.decode())["grant_type"], ["refresh_token"])

    def test_nonprivate_cache_is_rejected(self):
        p = self.folder/"gmail.json"
        p.write_text("{}")
        p.chmod(0o644)
        with self.assertRaisesRegex(OAuthError, "not private"):
            read_token("gmail", self.cfg)

    def test_local_login_uses_pkce_state_and_mock_token_endpoint(self):
        import threading
        from urllib.parse import urlencode
        mock = Transport([{"access_token":"oauth-mock","refresh_token":"refresh-mock"}])
        messages, threads, observed = [], [], {}
        def show(message):
            messages.append(message)
            if "\n" not in message:
                return
            auth = parse_qs(urlsplit(message.splitlines()[1]).query)
            observed.update(auth)
            def callback():
                with urlopen(auth["redirect_uri"][0] + "?" + urlencode({
                        "state": auth["state"][0], "code":"mock-code"}), timeout=2) as response:
                    observed["callback_status"] = response.status
            thread = threading.Thread(target=callback)
            threads.append(thread)
            thread.start()
        login("gmail", self.cfg, wait=4, show=show, opener=mock)
        for thread in threads:
            thread.join()
        self.assertEqual(observed["callback_status"], 200)
        post = parse_qs(mock.requests[0].data.decode())
        self.assertEqual(challenge(post["code_verifier"][0]), observed["code_challenge"][0])
        self.assertEqual(post["code"], ["mock-code"])
        self.assertTrue(observed["scope"][0].endswith("gmail.readonly"))
        self.assertIn("connected locally", messages[-1])
        self.assertEqual(read_token("gmail", self.cfg), "oauth-mock")
