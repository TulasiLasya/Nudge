import io
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from nudge.opportunities import MAX_RETRY_SECONDS, OpportunityFeed, _retry_after
from test_opportunities import Response
from test_program_discovery import ATCODER_CONTESTS, GSOC_TIMELINE, contest_html, gsoc_html

NOW = datetime(2031,1,1,tzinfo=timezone.utc)
MODIFIED = "Wed, 01 Jan 2031 00:00:00 GMT"


def reply(url, blob, **headers):
    response = Response(url, blob)
    response.headers = headers
    return response


def status(url, code, **headers):
    return HTTPError(url, code, "not for display", headers, io.BytesIO())


class DiscoveryCacheTest(unittest.TestCase):
    def test_304_reuses_validated_body_but_still_excludes_expired_records(self):
        opener = Mock()
        opener.open.side_effect = [
            reply(GSOC_TIMELINE,gsoc_html(),**{"ETag":'W/"v1"', "Last-Modified":MODIFIED}),
            status(GSOC_TIMELINE,304),
        ]
        feed = OpportunityFeed(sources=("gsoc",),opener=opener)
        with patch("nudge.opportunities.time.monotonic",return_value=100.0) as mono:
            self.assertEqual(len(feed.fetch(NOW)),1)
            mono.return_value = 401
            self.assertEqual(feed.fetch(datetime(2031,4,1,tzinfo=timezone.utc)),[])
            self.assertEqual(feed.errors,0)
            mono.return_value = 410
            self.assertEqual(len(feed.fetch(NOW)),1)
        first, second = [call.args[0] for call in opener.open.call_args_list]
        self.assertIsNone(first.get_header("If-none-match"))
        self.assertEqual(second.get_header("If-none-match"),'W/"v1"')
        self.assertEqual(second.get_header("If-modified-since"),MODIFIED)
        self.assertIsNone(second.get_header("Authorization"))

    def test_invalid_conditional_fields_are_never_forwarded(self):
        opener = Mock()
        opener.open.side_effect = [
            reply(GSOC_TIMELINE,gsoc_html(),**{"ETag":'"x"\r\nX-Test: injection',
                                              "Last-Modified":"no valid date"}),
            reply(GSOC_TIMELINE,gsoc_html()),
        ]
        feed = OpportunityFeed(sources=("gsoc",),opener=opener)
        with patch("nudge.opportunities.time.monotonic",return_value=0.0) as mono:
            feed.fetch(NOW)
            mono.return_value = 301
            feed.fetch(NOW)
        request = opener.open.call_args.args[0]
        self.assertIsNone(request.get_header("If-none-match"))
        self.assertIsNone(request.get_header("If-modified-since"))
        self.assertIsNone(request.get_header("X-test"))

    def test_unconditional_304_fails_instead_of_fabricating_empty_success(self):
        opener = Mock()
        opener.open.side_effect = [status(GSOC_TIMELINE,304)]
        feed = OpportunityFeed(sources=("gsoc",),opener=opener)
        self.assertEqual(feed.fetch(NOW),[])
        self.assertEqual(feed.source_status,(("gsoc",None),))

    def test_429_backoff_keeps_other_source_working_and_never_returns_stale_data(self):
        opener = Mock()
        opener.open.side_effect = [
            reply(GSOC_TIMELINE,gsoc_html(),**{"ETag":'"v1"'}),
            reply(ATCODER_CONTESTS,contest_html()),
            status(GSOC_TIMELINE,429,**{"Retry-After":"900"}),
            reply(ATCODER_CONTESTS,contest_html()),
            reply(ATCODER_CONTESTS,contest_html()),
            status(GSOC_TIMELINE,304),
            reply(ATCODER_CONTESTS,contest_html()),
        ]
        feed = OpportunityFeed(sources=("gsoc","atcoder"),opener=opener)
        with patch("nudge.opportunities.time.monotonic",return_value=100.0) as mono:
            self.assertEqual(len(feed.fetch(NOW)),2)
            mono.return_value = 401
            self.assertEqual([i["category"] for i in feed.fetch(NOW)],["contest"])
            self.assertEqual(feed.source_status,(("gsoc",None),("atcoder",1)))
            mono.return_value = 800
            self.assertEqual([i["category"] for i in feed.fetch(NOW)],["contest"])
            self.assertEqual(opener.open.call_count,5)
            mono.return_value = 1301
            self.assertEqual(len(feed.fetch(NOW)),2)
            self.assertEqual(feed.errors,0)
        gsoc_reqs = [call.args[0] for call in opener.open.call_args_list if call.args[0].full_url == GSOC_TIMELINE]
        self.assertEqual([req.get_header("If-none-match") for req in gsoc_reqs],[None,'"v1"','"v1"'])

    def test_retry_after_supports_http_date_and_clamps(self):
        with patch("nudge.opportunities.time.time",return_value=NOW.timestamp()):
            self.assertEqual(_retry_after({"Retry-After":"Wed, 01 Jan 2031 00:03:00 GMT"}),180)
            self.assertEqual(_retry_after({"Retry-After":"garbage"}),60)
            self.assertEqual(_retry_after({"Retry-After":"0"}),60)
            self.assertEqual(_retry_after({"Retry-After":"99999999"}),MAX_RETRY_SECONDS)
