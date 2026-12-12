import io
import json
import socket
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from nudge.opportunities import FeedError, MAX_BYTES, OpportunityFeed, endpoint, resolve_public

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
FEED = "https://org.example.org/opportunities.json"
LINK = "https://org.example.org/internship"
EVIDENCE = "https://org.example.org/program"
ITEM = {"title": "Summer internship", "category": "internship",
        "deadline": "2027-01-02T12:00+05:30", "url": LINK, "evidence_url": EVIDENCE}

class Response(io.BytesIO):
    def __init__(self, url, blob):
        super().__init__(blob)
        self.url = url

    def geturl(self):
        return self.url

class OpportunityTests(unittest.TestCase):
    def test_disabled_means_no_network(self):
        opener = Mock()
        self.assertEqual(OpportunityFeed.from_config({}, opener=opener).fetch(NOW), [])
        opener.open.assert_not_called()

    def test_normalizes_sorts_filters_and_deduplicates(self):
        opener = Mock()
        items = [ITEM, {**ITEM, "title": "New title"}, {**ITEM, "deadline": "2025-01-02T12:00Z"},
                 {**ITEM, "deadline": "2027-01-02T12:00"}, {**ITEM, "category": "spam"},
                 {**ITEM, "url": "https://untrusted.org/entry"},
                 {**ITEM, "evidence_url": "https://untrusted.org/evidence"},
                 {**ITEM, "title": "Unsafe\nprefix"}, {**ITEM, "deadline": "2027-02-30T00:00Z"}]
        opener.open.return_value = Response(FEED, json.dumps({"items": items}).encode())
        result = OpportunityFeed.from_config({"NUDGE_OPPORTUNITY_FEEDS": FEED}, opener=opener).fetch(NOW)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["deadline"], "2027-01-02T06:30:00+00:00")
        self.assertEqual(result[0]["source"], FEED)
        self.assertEqual(result[0]["evidence_url"], EVIDENCE)
        self.assertEqual(opener.open.call_args.args[0].full_url, FEED)
        self.assertEqual(opener.open.call_count, 1)  # Application/evidence links are never fetched.

    def test_explicit_secondary_application_host(self):
        opener = Mock()
        opener.open.return_value = Response(FEED, json.dumps(
            {"items":[{**ITEM, "url":"https://apply.organizer.org/entry"}]}).encode())
        feed = OpportunityFeed([FEED], app_hosts=["apply.organizer.org"], opener=opener)
        self.assertEqual(len(feed.fetch(NOW)), 1)

    def test_bad_feed_does_not_block_other_sources(self):
        opener = Mock()
        second = "https://org.example.org/backup.json"
        opener.open.side_effect = [
            Response("https://org.evil.org/redirect", b"{}"),
            Response(second, json.dumps({"items":[ITEM]}).encode()),
        ]
        feed = OpportunityFeed([FEED, second], opener=opener)
        self.assertEqual(len(feed.fetch(NOW)), 1)
        self.assertEqual(feed.errors, 1)

    def test_oversized_payload_and_error_sanitization(self):
        opener = Mock()
        opener.open.return_value = Response(FEED, b"x" * (MAX_BYTES + 1))
        feed = OpportunityFeed([FEED], opener=opener)
        self.assertEqual(feed.fetch(NOW), [])
        self.assertEqual(feed.errors, 1)

    def test_rejects_untrusted_endpoint_shapes(self):
        for url in ["http://safe.org/", "https://127.0.0.1/", "https://internal.local/x",
                    "https://foo:password@example.org/", "https://safe.org:443/x",
                    "https://safe.org/x?q=token", "https://safe.org/#fragment",
                    "https://safe.org/a/../x"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                endpoint(url)

    def test_public_resolution_fails_closed_on_mixed_answers(self):
        def answer(address):
            return socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)
        with patch("nudge.opportunities.socket.getaddrinfo", return_value=[
            answer("8.8.8.8"), answer("127.0.0.1")
        ]), self.assertRaises(FeedError):
            resolve_public("example.org", 443)
