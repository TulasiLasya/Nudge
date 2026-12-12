import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from nudge.opportunities import OpportunityFeed, endpoint
from nudge.research_calls import CMI, CMI_FORM, ICTS, ICTS_FORM, parse_cmi, parse_icts
from test_opportunities import Response

NOW=datetime(2026,12,12,tzinfo=timezone.utc)
ICTS_PAGE=f"""<h1>S. N. Bhatt Memorial Excellence Fellowship Program 2027</h1>
<script>Application deadline: 16 December 2026, 4:00 PM IST</script>
<p>ICTS-TIFR Bengaluru</p>
<p>Third or fourth year. Exceptional undergraduates finishing second year by May 2027.</p>
<p><a href="{ICTS_FORM}">Apply online</a></p>
<p><strong>Application Deadline:</strong> 15 December 2026, 5:00 PM IST<br>
Referee Deadline: 31 December 2026, 5:00 PM IST</p>""".encode()
CMI_PAGE=f"""<h3>Mathematics</h3><p>Deadline is 30 November, 2026.</p>
<h3>Computer Science</h3><p>Students should have a background in programming. CMI typically does not offer internships
to students before the end of their second year.</p>
<a href="{CMI_FORM}">fill out your details in this online form</a>
<p>The deadline to apply for Computer Science internships for summer 2027 is 31 January, 2027.</p>""".encode()

class ResearchCallTest(unittest.TestCase):
    def test_distinct_application_and_referee_dates(self):
        (card,)=parse_icts(ICTS_PAGE,endpoint,NOW)
        self.assertEqual(card["deadline"],"2026-12-15T11:30:00+00:00")
        self.assertEqual(card["application_url"],ICTS_FORM)
        self.assertIn("exceptional",card["eligibility"])
        self.assertEqual(card["mode"],"Bengaluru, India")
        closing=datetime(2026,12,16,tzinfo=timezone.utc)
        self.assertEqual(parse_icts(ICTS_PAGE,endpoint,closing),[])

    def test_cmi_only_publishes_date_not_deadline_time(self):
        (card,)=parse_cmi(CMI_PAGE,endpoint,NOW)
        self.assertEqual(card["deadline_date"],"2027-01-31")
        self.assertIsNone(card["deadline"])
        self.assertEqual(card["application_url"],CMI_FORM)

    def test_rejects_unmatched_or_conflicting_page(self):
        with self.assertRaises(ValueError):
            parse_icts(ICTS_PAGE.replace(b"Application Deadline:",b"Interview Date:"),endpoint,NOW)
        with self.assertRaises(ValueError):
            parse_cmi(CMI_PAGE+b"<p>Deadline to apply for Computer Science internships for summer 2027 is 22 January, 2027.</p>",endpoint,NOW)

    def test_opt_in_sources_cache_and_rank_with_no_credentials(self):
        opener=Mock()
        opener.open.side_effect=lambda request,**kw: Response(
            request.full_url,{CMI:CMI_PAGE,ICTS:ICTS_PAGE}[request.full_url])
        feed=OpportunityFeed.from_config({"NUDGE_DISCOVERY_SOURCES":"cmi,icts"},opener=opener)
        self.assertEqual([r["category"] for r in feed.fetch(NOW)],["student research","internship"])
        self.assertEqual(len(feed.fetch(NOW)),2)
        self.assertEqual(opener.open.call_count,2)
        for call in opener.open.call_args_list:
            self.assertIsNone(call.args[0].get_header("Authorization"))
