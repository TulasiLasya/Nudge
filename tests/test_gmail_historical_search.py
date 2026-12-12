"""Offline tests for one bounded Gmail-native metadata search."""
import io
import json
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from nudge.connectors import (
    GMAIL_SEARCH_LIMIT, MAIL_METADATA_HEADERS, ConnectorError, ConnectorRateLimit, Connectors
)
from nudge.oauth import OAuthError


def metadata(ident, ms, labels=None):
    return {"id":ident, "internalDate":str(ms), "labelIds":labels or [],
            "payload":{"headers":[{"name":"Subject","value":f"Class note {ident}"},
                                  {"name":"From","value":"Course staff <staff@example.edu>"}],
                       "body":{"data":"test-body-not-to-return"}}, "snippet":"test-snippet-not-to-return"}


class Stub:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []
    def open(self, request, timeout):
        self.calls.append((request,timeout))
        value = next(self.results)
        if isinstance(value, Exception):
            raise value
        return io.BytesIO(json.dumps(value).encode())


class GmailHistoryTests(unittest.TestCase):
    def searcher(self, *results, tokens=None):
        self.opener = Stub(results)
        return Connectors({},opener=self.opener,tokens=tokens or (lambda provider: "mock-gmail-access"))

    def query(self, index):
        return parse_qs(urlsplit(self.opener.calls[index][0].full_url).query)

    def test_uses_readonly_gmail_native_query_no_unread_or_inbox_and_metadata_only(self):
        client = self.searcher({"messages":[{"id":"older"},{"id":"newer"}]},
                               metadata("older",1797065200000),
                               metadata("newer",1797065210450,["IMPORTANT"]))
        term = 'from:staff@example.edu subject:తెలుగు after:2026/01/01'
        items, truncated = client.search_gmail(term)
        self.assertFalse(truncated)
        self.assertEqual([row["id"] for row in items],["gmail:newer","gmail:older"])
        self.assertEqual(items[0]["url"],"https://mail.google.com/mail/u/0/#all/newer")
        self.assertEqual(items[0]["sender_email"],"staff@example.edu")
        self.assertEqual(items[0]["received_epoch"],1797065210.45)
        self.assertTrue(items[0]["is_important"])
        self.assertEqual(items[0]["detail"],"")
        self.assertNotIn("test-body-not-to-return",json.dumps(items))
        self.assertNotIn("test-snippet-not-to-return",json.dumps(items))
        self.assertEqual(self.query(0)["q"],[term])
        self.assertEqual(self.query(0)["includeSpamTrash"],["false"])
        self.assertEqual(self.query(0)["maxResults"],[str(GMAIL_SEARCH_LIMIT)])
        self.assertNotIn("labelIds", self.query(0))
        for n, (req, timeout) in enumerate(self.opener.calls):
            self.assertEqual(req.method,"GET")
            self.assertEqual(req.get_header("Authorization"),"Bearer mock-gmail-access")
            self.assertLessEqual(timeout,8)
            self.assertEqual(urlsplit(req.full_url).hostname,"gmail.googleapis.com")
            if n:
                projection = self.query(n)
                self.assertEqual(projection["format"],["metadata"])
                self.assertEqual(projection["metadataHeaders"],list(MAIL_METADATA_HEADERS))
                self.assertNotRegex(projection["fields"][0],r"body|snippet|attachment")

    def test_caps_candidates_deduplicates_and_does_not_follow_server_pages(self):
        samples = [str(x) for x in range(GMAIL_SEARCH_LIMIT+2)]
        data = [{"messages":[{"id":name} for name in samples]+[{"id":samples[0]}],
                 "nextPageToken":"server-token"}]
        data.extend(metadata(m,1797065200000) for m in samples[:GMAIL_SEARCH_LIMIT])
        client = self.searcher(*data)
        matches, truncated = client.search_gmail("subject:exam")
        self.assertTrue(truncated)
        self.assertEqual(len(matches),GMAIL_SEARCH_LIMIT)
        self.assertEqual(len(self.opener.calls),GMAIL_SEARCH_LIMIT+1)
        self.assertFalse(any("pageToken" in self.query(i) for i in range(len(self.opener.calls))))
        client = self.searcher({"messages":[{"id":"same"},{"id":"same"}]},metadata("same",1797065200000))
        matches, truncated = client.search_gmail("subject:exam")
        self.assertEqual(len(matches),1)
        self.assertFalse(truncated)
        self.assertEqual(len(self.opener.calls),2)

    def test_invalid_scope_inputs_rejected_before_get_even_for_unicode_controls(self):
        invocations = []
        client = self.searcher(tokens=lambda provider:invocations.append(provider))
        for invalid in (None,"", "  ", "q"*241, "a\nb", "a\u202eb"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ConnectorError,"short printable"):
                client.search_gmail(invalid)
        self.assertEqual(invocations,[])
        self.assertEqual(self.opener.calls,[])

    def test_moved_disappeared_and_broken_metadata_mark_partial_without_link(self):
        vanished = HTTPError("https://invalid.example",404,"private upstream reason",{},io.BytesIO())
        client = self.searcher({"messages":[{"id":"archive"},{"id":"spam"},{"id":"moved"},{"id":"bad"},
                                           {"id":"../../bad"}]},
                               metadata("archive",1797065200000),
                               metadata("spam",1797065200000,["SPAM"]),vanished,
                               metadata("wrongId",1797065200000))
        items,truncated = client.search_gmail("subject:exam")
        self.assertTrue(truncated)
        self.assertEqual([row["id"] for row in items],["gmail:archive"])
        self.assertEqual(len(self.opener.calls),5)

    def test_empty_and_timeout_budget_signal_coverage_separately(self):
        self.assertEqual(self.searcher({}).search_gmail("subject:exam"),([],False))
        partial = self.searcher({"messages":[{"id":"first"},{"id":"second"}]},
                                 metadata("first",1797065200000))
        with patch("nudge.connectors.time.monotonic",side_effect=[0,5,26]):
            items,truncated = partial.search_gmail("subject:exam")
        self.assertEqual([x["id"] for x in items],["gmail:first"])
        self.assertTrue(truncated)

    def test_thread_id_link_is_validated_and_unknown_unread_is_not_assumed(self):
        normal=metadata("a",1797065200000,["UNREAD"])
        normal["threadId"]="original_thread"
        missing=metadata("b",1797065200000)
        missing.pop("labelIds")
        missing["threadId"]="https://attacker.example/"
        client=self.searcher({"messages":[{"id":"a"},{"id":"b"}]},normal,missing)
        (a,b),truncated=client.search_gmail("subject:mail")
        self.assertFalse(truncated)
        self.assertEqual(a["id"],"gmail:a")
        self.assertEqual(a["url"],"https://mail.google.com/mail/u/0/#all/original_thread")
        self.assertIs(a["is_unread"],True)
        self.assertIsNone(b["is_unread"])
        self.assertEqual(b["url"],"https://mail.google.com/mail/u/0/#all/b")
        self.assertIn("threadId",self.query(1)["fields"][0])

    def test_provider_failure_is_not_misreported_as_no_matches(self):
        def unauthorized(_):
            raise OAuthError("reconnect locally")
        with self.assertRaisesRegex(ConnectorError,"reconnect locally"):
            self.searcher(tokens=unauthorized).search_gmail("subject:exam")
        client = self.searcher(HTTPError("https://invalid.example",429,"private",{},io.BytesIO()))
        with self.assertRaisesRegex(ConnectorRateLimit,"rate limit"):
            client.search_gmail("subject:exam")
        malformed = self.searcher({"messages":{"id":"unexpected"}})
        with self.assertRaisesRegex(ConnectorError,"malformed search results"):
            malformed.search_gmail("subject:exam")
