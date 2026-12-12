import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.opportunities import BUILT_IN_LARGE, MAX_BYTES, OpportunityFeed, endpoint
from nudge.store import Store
from nudge.student_discovery import MLH, NSP, parse_mlh, parse_nsp
from nudge.telegram import Telegram
from test_opportunities import Response
from test_telegram import API, OWNER, update

NOW = datetime(2026,12,12,13,tzinfo=timezone.utc)
SCHEMA = "https://schema.org/"
PRAGATI = "AICTE - Pragati Scholarship Scheme For Girl Students ( Technical Degree) (Merit Based Scheme)"
CSSS = "PM-USP – Central Sector Scheme Of Scholarship For College And University Students (CSSS) (Merit Based Scheme)"
PRAGATI_SPECS = "https://scholarships.gov.in/public/schemeGuidelines/AICTE/AICTE_2010_G.pdf"


def mlh_card(title, country="IN", *, mode="Offline", when="2027-02-05T19:00:00Z", extra=""):
    return (f'<a itemScope="" itemType="{SCHEMA}Event" href="https://attacker.invalid/apply?tracking=9">'
            f'<meta itemProp="startDate" content="{when}"/>'
            '<meta itemProp="endDate" content="2027-02-07T18:00:00Z"/>'
            f'<meta itemProp="eventAttendanceMode" content="{SCHEMA}{mode}EventAttendanceMode"/>'
            '<meta itemProp="addressLocality" content="Thrissur"/>'
            '<meta itemProp="addressRegion" content="Kerala"/>'
            '<meta itemProp="isAccessibleForFree" content="true"/>'
            f'<meta itemProp="addressCountry" content="{country}"/>'
            f'{extra}<h4>{title}</h4></a>')


def mlh_page(*cards):
    return ('<main><div data-testid="event-listing-results">'+"".join(cards)+
            '</div>'+mlh_card("Not a calendar result")+'</main>').encode()


def nsp_row(title, *dates, spec=PRAGATI_SPECS):
    dates = "".join(f"<span>{date}</span>" for date in dates)
    return (f'<div class="row mb-4 border-1 border-bottom"><div><h6>{title}</h6>{dates}'
            '<span>Institute Verification Open till: 15-01-2027</span>'
            f'<a href="{spec}">Specifications</a></div></div>')


def nsp_page(*rows):
    # Official page wraps individual matching rows in a broader matching div.
    return ('<h6><strong class="announcementText"><i></i> Academic Year 2026-27 </strong></h6>'
            '<div class="row mb-4 border-1 border-bottom">'+"".join(rows)+'</div>').encode()


class StudentDiscoveryTest(unittest.TestCase):
    def test_mlh_only_scheduled_india_in_person_or_online_cards(self):
        raw = mlh_page(
            mlh_card("BeachHack Season 8"), mlh_card("BeachHack Season 8"),
            mlh_card("Canada physical", "CA"), mlh_card("Virtual Hack", "CA", mode="Online"),
            mlh_card("Cancelled Hack",extra=f'<meta itemProp="eventStatus" content="{SCHEMA}EventCancelled"/>'),
            mlh_card("Stale Hack", when="2026-10-01T21:00:00Z"),
            mlh_card("Timezone omitted", when="2027-02-05T19:00:00"),
        )
        india, online = parse_mlh(raw,endpoint,NOW)
        self.assertEqual(india["title"],"BeachHack Season 8")
        self.assertEqual(india["mode"],"In person · Thrissur, Kerala, India")
        self.assertEqual(india["starts"],"2027-02-05T19:00:00+00:00")
        self.assertIsNone(india["deadline"])
        self.assertEqual(india["evidence_url"],MLH)
        self.assertNotIn("application_url",india)
        self.assertIn("MLH lists free",india["participation_cost"])
        self.assertEqual(online["mode"],"Online")
        self.assertNotIn("attacker",str(india))

    def test_nsp_binds_applicant_date_to_own_degree_scheme(self):
        raw = nsp_page(
            nsp_row(CSSS, "Student Application Open till : 19-12-2026", spec="https://evil.invalid/a.pdf"),
            nsp_row(PRAGATI,"Student Application Open till : 31-12-2026"),
            nsp_row(PRAGATI.replace("Degree","Diploma"),"Student Application Open till : 12-01-2027"),
        )
        csss, pragati = parse_nsp(raw,endpoint,NOW)
        self.assertEqual(csss["title"],"PM-USP CSSS Scholarship")
        self.assertEqual(csss["deadline_date"],"2026-12-19")
        self.assertIsNone(csss["eligibility_url"])
        self.assertEqual(pragati["deadline_date"],"2026-12-31")
        self.assertEqual(pragati["eligibility_url"],PRAGATI_SPECS)
        self.assertEqual(pragati["evidence_url"],NSP)
        self.assertIsNone(pragati["deadline"])

    def test_nsp_date_expiry_in_india_and_conflicting_status(self):
        row = nsp_row(PRAGATI,"Student Application Open till : 31-12-2026")
        self.assertEqual(len(parse_nsp(nsp_page(row),endpoint,
                                      datetime(2026,12,31,18,29,tzinfo=timezone.utc))),1)
        self.assertEqual(parse_nsp(nsp_page(row),endpoint,
                                   datetime(2026,12,31,18,30,tzinfo=timezone.utc)),[])
        self.assertEqual(parse_nsp(nsp_page(row,row),endpoint,NOW),[])
        conflicted = nsp_row(PRAGATI,"Student Application Open till : 31-12-2026",
                             "Student Application Closed on : 11-12-2026")
        self.assertEqual(parse_nsp(nsp_page(conflicted),endpoint,NOW),[])
        only_verification = nsp_page(nsp_row(PRAGATI,"DNO Verification Open till: 31-12-2026"))
        with self.assertRaises(ValueError):
            parse_nsp(only_verification,endpoint,NOW)

    def test_two_exact_source_cap_exceptions_do_not_affect_other_feeds(self):
        opener = Mock()
        manifest = "https://organizer.example.org/post.json"
        nsp = nsp_page(nsp_row(PRAGATI,"Student Application Open till : 31-12-2026"))
        mlh = mlh_page(mlh_card("BeachHack Season 8"))
        opener.open.side_effect = [
            Response(manifest,b" "*(MAX_BYTES+1)+b'{"items":[]}'),
            Response(MLH,b" "*(MAX_BYTES+1)+mlh),
            Response(NSP,b" "*BUILT_IN_LARGE[NSP]+nsp),
        ]
        feed = OpportunityFeed(feeds=[manifest],sources=("mlh","nsp"),opener=opener)
        rows = feed.fetch(NOW)
        self.assertEqual([r["title"] for r in rows],["BeachHack Season 8"])
        self.assertEqual(feed.errors,2)
        self.assertEqual([call.args[0].full_url for call in opener.open.call_args_list],[manifest,MLH,NSP])

    def test_telegram_preview_only_no_new_opportunity_pushes(self):
        nsp = nsp_page(nsp_row(PRAGATI,"Student Application Open till : 31-12-2026"))
        mlh = mlh_page(mlh_card("BeachHack Season 8"))
        opener = Mock()
        opener.open.side_effect = [Response(MLH,mlh),Response(NSP,nsp)]
        feed = OpportunityFeed(sources=("mlh","nsp"),opener=opener)
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/"db",clock=lambda:NOW.timestamp())
            api = API()
            bot = Telegram(store,Agent(store),api,OWNER)
            bot.alerts = Alerts(bot,None,feed)
            bot.alerts.scan("opportunities")
            bot.deliver()
            self.assertFalse(any(m=="sendMessage" for m,_ in api.calls))
            bot.state.receive([update("/opportunities")],bot.authorized,False)
            bot.cycle(False)
            text = "\n".join(v["text"] for m,v in api.calls if m=="sendMessage")
            self.assertIn("BeachHack Season 8",text)
            self.assertIn("AICTE Pragati Scholarship",text)
            self.assertIn("No cutoff time published",text)
            self.assertIn("No explicit registration deadline found",text)
