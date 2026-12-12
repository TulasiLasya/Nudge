import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.connectors import ConnectorRateLimit
from nudge.mail_history import parse
from nudge.mail_watch import MailWatch
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update


class GmailHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=NOW
        self.s=Store(Path(tmp.name)/"db.sqlite",clock=lambda:self.now)
        self.model=Mock(side_effect=AssertionError("Historical search must not call Gemini"))
        self.bot=Telegram(self.s,Agent(self.s,self.model),API(),OWNER)
        self.transport=self.bot.connectors=Mock()
        self.bot.mail=MailWatch(self.bot,("gmail",),3600,None)
        self.last=0

    def email(self, index, title="Assignment due tomorrow", **fields):
        return {"id":f"gmail:{index}","title":title,"received_epoch":self.now-3600-index,
                "sender_email":"prof@example.org","sender_name":"Professor Smith","is_unread":True,
                "url":f"https://mail.google.com/mail/u/0/#all/mail{index}",**fields}

    def send(self,text):
        self.last+=1
        self.bot.state.receive([update(text,self.last)],self.bot.authorized)
        self.bot.cycle(False)
        return self.responses()[-1]

    def responses(self):
        return [r for method,r in self.bot.api.calls if method=="sendMessage"]

    def tap(self,data,owner=OWNER):
        self.last+=1
        event={"update_id":self.last,"callback_query":{"from":{"id":owner,"is_bot":False},
                      "message":{"chat":{"id":OWNER,"type":"private"}},"id":str(self.last),"data":data}}
        self.bot.state.receive([event],self.bot.authorized)
        self.bot.cycle(False)

    def test_native_queries_and_exact_local_day_boundaries(self):
        tz=ZoneInfo("Asia/Kolkata")
        q=parse("Summarize unread emails from prof@example.org about deadlines between 2026-12-01 and 2026-12-12",date(2026,12,12))
        self.assertEqual(q.start,date(2026,12,1))
        self.assertEqual(q.end,date(2026,12,13))
        self.assertIn('from:"prof@example.org"',q.query(tz))
        self.assertIn('is:unread',q.query(tz))
        start,end=q.bounds(tz)
        self.assertIn(f"after:{int(start)-1}",q.query(tz))
        self.assertIn(f"before:{int(end)}",q.query(tz))
        week=parse("Find research emails from last week",date(2026,12,12))
        self.assertEqual((week.start,week.end),(date(2026,11,30),date(2026,12,7)))
        self.assertIn('subject:"research"',week.query(tz))

    def test_cache_pages_direct_reply_and_never_seed_watcher(self):
        self.transport.search_gmail.return_value=([self.email(i) for i in range(7)],True)
        first=self.send("Find academic emails from prof@example.org")
        self.assertIn("Assignment due",first["text"])
        self.assertIn("limited sample",first["text"])
        keyboard=first["reply_markup"]["inline_keyboard"]
        self.assertTrue(any(x.get("url","").startswith("https://mail.google.com/mail/u/0/#all/") for row in keyboard for x in row))
        nxt=next(x["callback_data"] for row in keyboard for x in row if x["text"]=="Next")
        self.tap(nxt,owner=999)
        self.assertEqual(len(self.responses()),1)
        self.tap(nxt)
        self.assertIn("2/2",self.responses()[-1]["text"])
        self.send("Find academic emails from prof@example.org")
        self.transport.search_gmail.assert_called_once()
        self.model.generate.assert_not_called()
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tg_mail").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM tg_outbox WHERE key LIKE 'mail-%'").fetchone()[0],0)
        self.assertIsNone(self.bot.mail.cursor("gmail"))

    def test_sensitive_and_out_of_range_results_get_no_text_or_open_button(self):
        self.transport.search_gmail.return_value=([
            self.email(0,title="Your login code: 937562"),
            self.email(1,title="Assignment",),
            {**self.email(2,title="Old class"),"received_epoch":self.now-40*86400},
            {**self.email(3,title="Sender mis-match"),"sender_email":"other@else.example"},
            self.email(4,title="Already read",is_unread=False),
            self.email(5,title="Read status couldn't be confirmed",is_unread=None)],False)
        reply=self.send("Find unread emails from prof@example.org")
        self.assertIn("Assignment",reply["text"])
        for hidden in ("937562","mail0","mail2","mail3","mail4","mail5","Already read","couldn't be confirmed"):
            self.assertNotIn(hidden,str(reply))

    def test_refinement_is_explicit_and_cache_expires(self):
        self.transport.search_gmail.return_value=([self.email(0)],False)
        self.send("/mailsearch about assignments")
        self.send("only unread")
        self.assertIn("is:unread",self.transport.search_gmail.call_args.args[0])
        self.send("only unread")
        self.assertEqual(self.transport.search_gmail.call_count,2)
        self.now+=301
        self.send("/mailsearch about assignments")
        self.assertEqual(self.transport.search_gmail.call_count,3)

    def test_invalid_or_sensitive_queries_never_hit_transport(self):
        for phrase in ("Find Gmail with password reset code", "Find emails tomorrow",
                       "Find emails between 2026-12-12 and 2026-11-01", "Find emails about label:trash"):
            self.send(phrase)
        self.transport.search_gmail.assert_not_called()

    def test_date_only_refinement_keeps_sender_unread_and_topic(self):
        self.transport.search_gmail.return_value=([self.email(0)],False)
        self.send("Find unread academic emails from prof@example.org")
        latest=self.now-8*86400
        self.transport.search_gmail.return_value=([self.email(1,received_epoch=latest)],False)
        response=self.send("from last week")
        self.assertIn("2026-11-30 to 2026-12-06",response["text"])
        final=self.transport.search_gmail.call_args.args[0]
        self.assertIn('is:unread',final)
        self.assertIn('from:"prof@example.org"',final)
        self.assertIn('subject:"assignment"',final)
        self.assertEqual(self.transport.search_gmail.call_count,2)
        self.send("/tasks")
        self.send("this week")
        self.assertEqual(self.transport.search_gmail.call_count,2)

    def test_new_invalid_or_failed_search_clears_active_refinement(self):
        self.transport.search_gmail.return_value=([self.email(0)],False)
        self.send("Find Gmail about workshop")
        self.send("Find emails last Friday")
        self.send("today")
        self.assertEqual(self.transport.search_gmail.call_count,1)
        self.send("Find Gmail about workshop")
        self.transport.search_gmail.side_effect=ConnectorRateLimit("fixture")
        self.send("Find Gmail about exams")
        self.send("last week")
        self.assertEqual(self.transport.search_gmail.call_count,2)

    def test_mixed_invalid_or_unsupported_dates_never_call_gmail(self):
        errors=("Find emails on Friday","Find emails 12/07/2026","Find emails last week yesterday",
                "Find emails from last week since 2026-12-04","Find emails before December 7",
                "Find emails from last Friday","Find only read emails")
        for phrase in errors:
            with self.subTest(phrase=phrase):
                self.send(phrase)
        self.transport.search_gmail.assert_not_called()

    def test_quoted_keywords_do_not_change_date_or_unread_scope(self):
        today=date(2026,12,12)
        text='Find emails about "unread last week"'
        criteria=parse(text,today)
        self.assertEqual(criteria.start,today-timedelta(days=29))
        self.assertFalse(criteria.unread)
        self.assertEqual(criteria.keywords,("unread","last","week"))
        this_month=parse("Find emails this month",today)
        self.assertEqual((this_month.start,this_month.end),(date(2026,12,1),date(2026,12,13)))
        this_week=parse("Find emails this week",today)
        self.assertEqual((this_week.start,this_week.end),(date(2026,12,7),date(2026,12,13)))

    def test_throttle_does_not_use_watcher_or_stay_cached_as_empty(self):
        self.transport.search_gmail.side_effect=ConnectorRateLimit("fixture")
        self.assertIn("slow down",self.send("Find Gmail about college")["text"])
        self.send("Find Gmail about workshop")
        self.transport.search_gmail.assert_called_once()
        self.now+=61
        self.transport.search_gmail.side_effect=None
        self.transport.search_gmail.return_value=([self.email(0)],False)
        self.assertIn("Gmail history",self.send("Find Gmail about workshop")["text"])
        self.assertEqual(self.transport.search_gmail.call_count,2)

    def test_realistic_recent_mail_variations_route_locally_before_gemini(self):
        self.transport.search_gmail.return_value=([self.email(0,is_unread=True)],False)
        for phrase in ("find and tell me what are my recent mails","what are my latest messages",
                       "check my inbox","what's in my inbox","show me recent e-mails","recent mails"):
            with self.subTest(phrase=phrase):
                out=self.send(phrase)
                self.assertIn("Gmail history",out["text"])
                self.assertIn("Assignment",out["text"])
        query=self.transport.search_gmail.call_args.args[0]
        self.assertRegex(query,r"^after:[0-9]+ before:[0-9]+$")
        self.transport.search_gmail.assert_called_once()
        self.model.generate.assert_not_called()
        self.assertTrue(self.bot.mail_history.has_verified_access())
        follow=self.send("And which ones are unread?")
        self.assertIn("Gmail history",follow["text"])
        self.assertIn("is:unread",self.transport.search_gmail.call_args.args[0])

    def test_connection_status_uses_provider_and_distinguishes_failure(self):
        from nudge.connectors import ConnectorError
        self.transport.check_gmail.return_value=True
        out=self.send("Can you access my Gmail?")
        self.assertIn("verified read-only",out["text"])
        self.transport.search_gmail.assert_not_called()
        self.transport.check_gmail.assert_called_once()
        self.assertTrue(self.bot.mail_history.has_verified_access())
        self.transport.check_gmail.side_effect=ConnectorError("Consent expired. Reconnect Gmail locally.")
        out=self.send("/gmail_status")
        self.assertIn("couldn’t verify",out["text"])
        self.assertIn("Reconnect Gmail locally",out["text"])
        self.assertFalse(self.bot.mail_history.has_verified_access())
        self.model.generate.assert_not_called()

    def test_gemini_cannot_deny_verified_connector_or_claim_own_read(self):
        self.transport.check_gmail.return_value=True
        self.send("/gmail_status")
        for reply in ("I don't have email access.", "I checked your inbox already."):
            self.model.generate.return_value={"candidates":[{"content":{"parts":[{"text":reply}]}}]}
            out=self.send("Tell me more about what Nudge can do")
            self.assertIn("Nudge can check Gmail",out["text"])
            self.assertNotIn(reply,out["text"])
            system=self.model.generate.call_args.args[0]["systemInstruction"]["parts"][0]["text"]
            self.assertIn("recently responded successfully",system)
        self.transport.search_gmail.assert_not_called()

    def test_non_gmail_requests_are_not_silently_sent_to_gmail(self):
        self.model.generate.return_value={"candidates":[{"content":{"parts":[{"text":"I can help with tasks."}]}}]}
        self.assertIn("Outlook preview",self.send("Find recent Outlook emails")["text"])
        self.assertIn("tasks",self.send("Show my latest messages on Slack")["text"])
        self.transport.search_gmail.assert_not_called()
