import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nudge.agent import Agent
from nudge.mail_watch import MailWatch
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update

class Provider:
    def __init__(self):
        self.rows=[]
        self.calls=[]
        self.fail_width=None

    def fetch_mail_since(self,source,start,end):
        from nudge.connectors import MailWindowIncomplete
        self.calls.append((source,start,end))
        if self.fail_width and end-start>self.fail_width:
            raise MailWindowIncomplete("too many rows")
        return [r for r in self.rows if start<=r["received_epoch"]<end]

class MailWatcherTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.now=NOW
        self.s=Store(Path(d.name)/"fixture.sqlite",clock=lambda:self.now)
        self.mock=Provider()
        self.api=API()
        self.restart()

    def restart(self):
        self.bot=Telegram(self.s,Agent(self.s),self.api,OWNER)
        self.bot.connectors=self.mock
        self.bot.mail=MailWatch(self.bot,("gmail",),120,0)
        self.bot.state.put("activated",True)
        return self.bot.mail

    def messages(self):
        return [v for method,v in self.api.calls if method=="sendMessage"]

    def fixture(self, raw, now=None):
        return {"id":raw,"title":f"fixture {raw}","url":f"https://mail.google.com/mail/u/0/#inbox/{raw}",
                "received_epoch":self.now+30 if now is None else now}

    @staticmethod
    def classification(source,row,now,profile):
        ident=row["id"]
        if ident=="otp":
            return None
        return {"title":"Private synthetic subject","category":"academic","priority":"urgent" if ident.startswith("u") else "normal",
                "score":3,"action":"Reply requested","url":row["url"],"deadline":now+1800,
                "sender_key":"fingerprint1" if ident!="other" else "fingerprint2"}

    def test_only_new_receipts_profile_and_sent_cursor_survive_restart(self):
        mail=self.bot.mail
        self.mock.rows=[self.fixture("historic",self.now-5)]
        mail.scan("gmail")
        self.assertEqual(self.mock.calls,[])
        self.mock.rows.extend(self.fixture(ident) for ident in ("u1","u2","u3","otp","ordinary"))
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification) as classify:
            self.restart().scan("gmail")
            self.bot.deliver()
            self.assertEqual(len(self.messages()),2)
            self.assertTrue(all("Time-sensitive email" in msg["text"] for msg in self.messages()))
            self.assertTrue(all("Private synthetic subject" not in msg["text"] for msg in self.messages()))
            self.assertEqual(classify.call_count,5)
            # Overlap re-fetches the window but should not reclassify old IDs.
            self.now+=120
            self.restart().scan("gmail")
            self.bot.deliver()
            self.assertEqual(classify.call_count,5)
            self.bot.mail.digest()
            self.bot.deliver()
            self.assertEqual(len(self.messages()),3)
            self.assertIn("Email digest",self.messages()[-1]["text"])
            self.assertEqual(len(self.messages()[-1]["reply_markup"]["inline_keyboard"]),2)
            self.assertNotIn("otp",str(self.messages()))

    def test_quiet_delivery_feedback_and_local_cache(self):
        self.bot.mail.scan("gmail")
        self.mock.rows.extend(self.fixture(x) for x in ("u1","other"))
        self.bot.state.put("quiet",[0,12*60])
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification):
            self.bot.mail.scan("gmail")
        self.bot.schedule()
        self.bot.deliver()
        self.assertEqual(self.messages(),[])
        payload=self.bot.mail.view()
        match=__import__("re").search(r"\[([a-f0-9]{16})\]",payload["text"])
        ident=match[1]
        self.bot.state.receive([update(f"/email_priority {ident} mute",owner=999)],self.bot.authorized)
        self.bot.process()
        self.assertEqual(self.bot.state.get("mail-feedback"),None)
        self.bot.state.receive([update(f"/email_priority {ident} mute")],self.bot.authorized)
        self.bot.process()
        self.assertEqual(len(self.bot.state.get("mail-feedback")),1)
        self.assertEqual(len(self.bot.mail.view()["reply_markup"]["inline_keyboard"]),1)

    def test_split_incomplete_window_and_never_skip_failed_range(self):
        before=self.now
        self.bot.mail.scan("gmail")
        self.mock.fail_width=40
        self.now+=480
        self.bot.mail.scan("gmail")
        cursor=self.bot.mail.cursor("gmail")
        self.assertLess(cursor,self.now-60)
        self.assertGreater(cursor,before)
        self.mock.fail_width=0.01
        self.now+=480
        self.bot.mail.scan("gmail")
        self.assertEqual(self.bot.mail.cursor("gmail"),cursor)

    def test_email_preview_and_review_do_not_relay_authentication_message(self):
        report={"id":"otp","title":"Verification code: 316004","detail":"Do not share this code.",
                "url":"https://mail.google.com/mail/u/0/#inbox/code","when":"today","highlight":True}
        self.mock.fetch=lambda _: [report]
        for command in ("/source gmail","/review gmail"):
            replies=self.bot.message({"text":command})
            out=str(replies)
            self.assertNotIn("316004",out)
            self.assertNotIn("inbox/code",out)

    def test_read_only_metadata_can_classify_an_exact_academic_cutoff(self):
        self.bot.mail.scan("gmail")
        actual=self.fixture("assignment")
        actual.update(title="Assignment deadline: 2026-12-12T06:30:00Z",sender_email="professor@college.example")
        self.mock.rows=[actual]
        self.now+=180
        self.bot.mail.scan("gmail")
        self.bot.deliver()
        pushes=self.messages()
        self.assertEqual(len(pushes),1)
        self.assertIn("Academic email",pushes[0]["text"])
        self.assertNotIn("professor@",pushes[0]["text"])
        self.assertIn("Assignment deadline",self.bot.mail.view()["text"])

    def test_owner_email_reminder_button_is_idempotent_even_after_restart(self):
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture("ordinary")]
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification):
            self.bot.mail.scan("gmail")
        callback=self.bot.mail.view()["reply_markup"]["inline_keyboard"][0][-1]["callback_data"]
        def tap(owner, n):
            event={"update_id":n,"callback_query":{"id":f"cb{n}","from":{"id":owner,"is_bot":False},
                "message":{"chat":{"id":OWNER,"type":"private"}},"data":callback}}
            self.bot.state.receive([event],self.bot.authorized)
            self.bot.process()
        tap(999,1)
        self.assertEqual(self.s.reminders(),[])
        first=self.now
        tap(OWNER,2)
        self.now+=13
        self.restart()
        tap(OWNER,3)
        reminders=self.s.reminders()
        self.assertEqual(len(reminders),1)
        self.assertGreaterEqual(reminders[0]["next_due"], first+1800)
        self.assertNotIn("Private synthetic subject",reminders[0]["title"])
        self.bot.deliver()
        self.assertIn("No duplicate added",self.messages()[-1]["text"])

    def test_notification_mode_suppresses_pending_urgent_without_losing_digest(self):
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture("u1")]
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification):
            self.bot.mail.scan("gmail")
        self.bot.state.receive([update("/email_settings mode digest",owner=999)],self.bot.authorized)
        self.bot.process()
        self.assertEqual(self.bot.mail.preferences()["mode"],"smart")
        self.bot.state.receive([update("/email_settings mode digest",n=2)],self.bot.authorized)
        self.bot.process()
        self.bot.deliver()
        self.assertNotIn("Time-sensitive email",str(self.messages()))
        self.assertEqual(self.restart().preferences()["mode"],"digest")
        self.bot.mail.digest()
        self.bot.deliver()
        self.assertIn("Email digest",self.messages()[-1]["text"])

    def test_focus_changes_order_without_reprocessing_and_respects_digest_limit(self):
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture("ac"),self.fixture("career"),self.fixture("club")]
        self.now+=180
        def classed(source,row,now,profile):
            card=self.classification(source,row,now,profile)
            card.update(category={"ac":"academic","career":"career","club":"club"}[row["id"]],
                        title={"ac":"Course announcement","career":"Interview update","club":"Club announcement"}[row["id"]])
            return card
        with patch("nudge.mail_triage.classify",side_effect=classed) as classifier:
            self.bot.mail.scan("gmail")
            self.bot.mail.settings("focus career")
            self.bot.mail.settings("digest 1")
            view=self.bot.mail.view()
            self.assertLess(view["text"].index("Interview update"),view["text"].index("Course announcement"))
            self.bot.mail.digest()
            self.bot.deliver()
            self.assertIn("Career or research",self.messages()[-1]["text"])
            self.assertNotIn("Course announcement",self.messages()[-1]["text"])
            self.assertEqual(classifier.call_count,3)

    def test_status_does_not_expose_provider_errors_or_advance_after_failure(self):
        from nudge.connectors import ConnectorError
        self.assertIn("Waiting for first check",self.bot.mail.status())
        self.bot.mail.scan("gmail")
        self.assertIn("Started watching new messages",self.bot.mail.status())
        cursor=self.bot.mail.cursor("gmail")
        self.now+=180
        with patch.object(self.mock,"fetch_mail_since",side_effect=ConnectorError("fixture-secret")):
            self.bot.mail.scan("gmail")
        self.assertEqual(self.bot.mail.cursor("gmail"),cursor)
        status=self.bot.mail.status()
        self.assertIn("Could not check",status)
        self.assertNotIn("fixture-secret",status)

    def test_off_keeps_preview_and_does_not_push(self):
        self.bot.mail.settings("mode off")
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture("u1")]
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification):
            self.bot.mail.scan("gmail")
        self.bot.mail.digest()
        self.bot.deliver()
        self.assertEqual(self.messages(),[])
        self.assertIsNotNone(self.bot.mail.view())

    def test_more_email_uses_cached_page_only_and_rejects_non_owner_tap(self):
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture(f"normal{i}") for i in range(6)]
        self.now+=180
        with patch("nudge.mail_triage.classify",side_effect=self.classification):
            self.bot.mail.scan("gmail")
        original_calls=len(self.mock.calls)
        nav=[b for row in self.bot.mail.view()["reply_markup"]["inline_keyboard"] for b in row
             if b.get("callback_data")=="v1:m:v:2"]
        self.assertEqual(len(nav),1)
        for owner,n in ((999,1),(OWNER,2)):
            event={"update_id":n,"callback_query":{"id":f"pg{n}","from":{"id":owner,"is_bot":False},
                "message":{"chat":{"id":OWNER,"type":"private"}},"data":nav[0]["callback_data"]}}
            self.bot.state.receive([event],self.bot.authorized)
            self.bot.process()
        self.bot.deliver()
        self.assertEqual(len(self.messages()),1)
        self.assertIn("2/",self.messages()[0]["text"])
        self.assertEqual(len(self.mock.calls),original_calls)

    def test_passed_cutoff_does_not_keep_stale_urgency_at_top(self):
        self.bot.mail.settings("mode off")
        self.bot.mail.scan("gmail")
        self.mock.rows=[self.fixture("u1"),self.fixture("ordinary")]
        self.now+=180
        def classify(source,row,now,profile):
            card=self.classification(source,row,now,profile)
            if row["id"]=="u1":
                card.update(title="Old assignment",score=90,deadline=now+300)
            else:
                card.update(title="Current interview",category="career",score=65,deadline=now+3600)
            return card
        with patch("nudge.mail_triage.classify",side_effect=classify):
            self.bot.mail.scan("gmail")
        self.now+=600
        body=self.bot.mail.view()["text"]
        self.assertLess(body.index("Current interview"),body.index("Old assignment"))
        self.assertIn("Cutoff passed",body)
