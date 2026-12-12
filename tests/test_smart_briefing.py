"""Local-only tests for bounded proactive notifications."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.briefing import DAY, MODE
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, OWNER

class SmartBriefingTest(unittest.TestCase):
    def setUp(self):
        box=tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.now=datetime(2027,1,2,4,tzinfo=timezone.utc).timestamp()
        self.s=Store(Path(box.name)/"nudge.sqlite",clock=lambda:self.now)
        self.api=API()
        self.tg=self.restart()
        self.tg.state.put("activated",True)
        self.tg.state.put(MODE,"smart")

    def restart(self):
        bot=Telegram(self.s,Agent(self.s),self.api,OWNER)
        bot.watch_opportunities=True
        bot.alerts=Alerts(bot,None,None,interval=1)
        bot.alerts.opportunity_candidates=lambda **kw:self.rows
        return bot

    def candidate(self, ident, title, days):
        due=datetime.fromtimestamp(self.now+days*DAY,timezone.utc).isoformat()
        return ({"id":ident*24,"title":title,"deadline":due,
                 "evidence_url":"https://fossunited.org/events/timeline"},title)

    def texts(self):
        return [payload["text"] for method,payload in self.api.calls if method=="sendMessage"]

    def test_urgent_cap_and_quiet_hours_across_restart(self):
        self.rows=[self.candidate("a","Sooner",0.4),self.candidate("b","Later",0.7)]
        self.tg.state.put("quiet",[0,720])
        self.tg.alerts.scan("opportunities")
        self.tg.deliver()
        self.assertEqual(self.texts(),[])
        self.tg.state.put("quiet",None)
        self.now+=2
        self.tg.alerts.scan("opportunities")
        self.tg.deliver()
        self.tg=self.restart()
        self.now+=2
        self.tg.alerts.scan("opportunities")
        self.tg.deliver()
        self.assertEqual(len(self.texts()),1)
        self.assertIn("Deadline within 48 hours\nSooner",self.texts()[0])

    def test_digest_only_once_and_only_from_cached_rows(self):
        self.rows=[self.candidate("b","Research programme",4)]
        self.tg.alerts.scan("opportunities")
        self.assertEqual(self.texts(),[])
        self.tg.state.put("briefing",0)
        self.s.add_action("task","Upcoming work",self.now+3600)
        self.tg.schedule()
        self.tg.deliver()
        self.assertIn("Research programme",self.texts()[-1])
        self.assertIn("Due in the next 48 hours",self.texts()[-1])
        self.now+=DAY
        self.tg=self.restart()
        # No feed fetch needed while presenting the stored local briefing.
        self.tg.alerts.opportunity_candidates=lambda **kw: self.fail("unexpected fetch")
        self.tg.schedule()
        self.tg.deliver()
        self.assertEqual(sum("Research programme" in text for text in self.texts()),1)

    def test_off_does_not_fetch_or_queue(self):
        self.tg.state.put(MODE,"off")
        self.tg.alerts.opportunity_candidates=lambda **kw: self.fail("unexpected fetch")
        self.tg.alerts.scan("opportunities")
        self.tg.deliver()
        self.assertEqual(self.texts(),[])

    def test_smart_urgent_delivery_drops_after_deadline(self):
        self.rows=[self.candidate("d","No stale alert",0.1)]
        self.tg.alerts.scan("opportunities")
        self.now+=DAY
        self.tg=self.restart()
        self.tg.deliver()
        self.assertEqual(self.texts(),[])
