import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import tempfile
from pathlib import Path

from nudge.__main__ import config
from nudge.discovery import FOSS_EVENTS
from nudge.opportunities import MAX_BYTES, OpportunityFeed, endpoint
from nudge.program_discovery import ATCODER_CONTESTS, GSOC_ELIGIBILITY, GSOC_TIMELINE, parse_atcoder, parse_gsoc
from test_opportunities import Response

NOW = datetime(2031, 1, 1, tzinfo=timezone.utc)


def gsoc_html(extra=""):
    return f"""<html><h2>2030 Timeline</h2>
      <div class="devsite-article-body clearfix">
        <aside>From generated summary: contributors apply April 2.</aside>
        <h2 id="2031_timeline">2031 Timeline</h2>
        <h3>January 13 - 18:00 UTC</h3><ul><li>Mentoring organization application deadline</li></ul>
        <h3>March 16 - 18:00 UTC</h3><ul><li>GSoC contributor application period begins</li></ul>
        <h3>March 31 - 17:00 UTC</h3><ul><li>GSoC contributor application deadline</li></ul>
        {extra}
        <h2>General Timing for Google Summer of Code</h2>
        <h3>April</h3><ul><li>GSoC contributor application deadline</li></ul>
      </div></html>""".encode()


def contest_html():
    def row(path, date, title):
        return f"""<tr><td><a href="https://other.example.net/tracking">
           <time class="fixtime"> {date} </time></a></td><td><span>◉</span>
           <a href="{path}">{title}</a></td><td>01:40</td></tr>"""
    rows = row("/contests/abc900", "2031-01-02 21:00:00+0900", "AtCoder Beginner Contest 900")
    rows += row("/contests/abc900", "2031-01-02 21:00:00+0900", "Duplicated event")
    rows += row("//attacker.example.net/contests/abc901", "2031-01-03 21:00:00+0900", "Unsafe URL")
    rows += row("/contests/abc902", "2030-12-31 20:00:00+0900", "Past event")
    rows += row("/contests/abc903", "2031-01-03 21:00:00", "No time zone")
    rows += row("/contests/abc904", "2031-01-03 21:00:00+0900", "Unsafe &#8238; title")
    rows += row("/contests/abc905?secret=query", "2031-01-03 21:00:00+0900", "URL query")
    later = row("/contests/ignored", "2031-01-04 21:00:00+0900", "Not in upcoming schedule")
    return f"""<html><div id="contest-table-upcoming"><div class="table-responsive">
       <table><tbody>{rows}</tbody></table></div></div>
       <div id="contest-table-recent"><table>{later}</table></div></html>""".encode()


class OfficialProgramDiscoveryTest(unittest.TestCase):
    def test_gsoc_uses_only_dated_contributor_window(self):
        [listing] = parse_gsoc(gsoc_html(), endpoint, NOW)
        self.assertEqual(listing["starts"], "2031-03-16T18:00:00+00:00")
        self.assertEqual(listing["deadline"], "2031-03-31T17:00:00+00:00")
        self.assertEqual(listing["evidence_url"], GSOC_TIMELINE)
        self.assertEqual(listing["eligibility_url"], GSOC_ELIGIBILITY)
        self.assertEqual(listing["start_label"], "Applications open")
        self.assertNotIn("internship", listing["search"])

    def test_gsoc_missing_conflicting_and_stale_deadlines(self):
        with self.assertRaises(ValueError):
            parse_gsoc(gsoc_html().replace(b"17:00 UTC", b"17:00"), endpoint, NOW)
        with self.assertRaises(ValueError):
            parse_gsoc(gsoc_html("<h3>March 30 - 18:00 UTC</h3>"
                                "<ul><li>GSoC contributor application deadline</li></ul>"), endpoint, NOW)
        self.assertEqual(parse_gsoc(gsoc_html(), endpoint,
                                   datetime(2031, 3, 31, 17, tzinfo=timezone.utc)), [])

    def test_atcoder_uses_official_future_rows_without_inventing_deadlines(self):
        [listing] = parse_atcoder(contest_html(), endpoint, NOW)
        self.assertEqual(listing["starts"], "2031-01-02T12:00:00+00:00")
        self.assertEqual(listing["evidence_url"], ATCODER_CONTESTS + "abc900")
        self.assertIsNone(listing["deadline"])
        self.assertEqual(listing["category"], "contest")
        self.assertEqual(listing["publisher"], "AtCoder")
        self.assertNotIn("eligibility", listing)

    def test_atcoder_wrong_page_fails_closed(self):
        with self.assertRaises(ValueError):
            parse_atcoder(b"<html>maintenance</html>", endpoint, NOW)

    def test_whitelist_and_backward_compatibility(self):
        with tempfile.TemporaryDirectory() as directory:
            conf = config(dotenv=Path(directory) / ".env",
                          environ={"NUDGE_DISCOVERY_FOSS":"1",
                                   "NUDGE_DISCOVERY_SOURCES":"gsoc,atcoder,foss,gsoc"})
        self.assertEqual(OpportunityFeed.from_config(conf).feeds, (FOSS_EVENTS, GSOC_TIMELINE, ATCODER_CONTESTS))
        with self.assertRaisesRegex(ValueError, "accepts"):
            OpportunityFeed(sources=("https://arbitrary.example.net",))

    def test_real_feed_pipeline_is_credentialless_filtered_and_cached_independently(self):
        opener = Mock()
        opener.open.side_effect = [Response(GSOC_TIMELINE, gsoc_html()),
                                   Response(ATCODER_CONTESTS, contest_html())]
        feed = OpportunityFeed(sources=("gsoc", "atcoder"), opener=opener)
        self.assertEqual([x["category"] for x in feed.fetch(NOW)], ["open-source","contest"])
        self.assertEqual([x["category"] for x in feed.fetch(NOW, topics=("DSA",))], ["contest"])
        self.assertEqual([x["category"] for x in feed.fetch(NOW, topics=("GSOC",))], ["open-source"])
        self.assertEqual(opener.open.call_count, 2)
        for call, url in zip(opener.open.call_args_list, (GSOC_TIMELINE, ATCODER_CONTESTS), strict=True):
            req = call.args[0]
            self.assertEqual(req.full_url, url)
            self.assertIsNone(req.get_header("Authorization"))
            self.assertIsNone(req.get_header("Cookie"))

    def test_source_failure_is_isolated_and_cached_briefly(self):
        opener = Mock()
        opener.open.side_effect = [
            Response(GSOC_TIMELINE, b"x"*(MAX_BYTES+1)),
            Response(ATCODER_CONTESTS, contest_html()),
            Response(GSOC_TIMELINE, gsoc_html()),
        ]
        feed = OpportunityFeed(sources=("gsoc", "atcoder"), opener=opener)
        with patch("nudge.opportunities.time.monotonic", return_value=100.0) as mono:
            self.assertEqual([x["category"] for x in feed.fetch(NOW)], ["contest"])
            self.assertEqual(feed.errors, 1)
            self.assertEqual([x["category"] for x in feed.fetch(NOW)], ["contest"])
            self.assertEqual(opener.open.call_count, 2)
            mono.return_value = 161.0
            self.assertEqual([x["category"] for x in feed.fetch(NOW)], ["open-source", "contest"])
            self.assertEqual(opener.open.call_count, 3)
            self.assertEqual(feed.errors, 0)
