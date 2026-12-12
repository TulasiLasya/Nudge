import tempfile
import unittest
from pathlib import Path

from nudge.agent import Agent
from nudge.mail_presentation import send_payload, summary_line
from nudge.mail_triage import classify
from nudge.mail_watch import MailWatch
from nudge.store import Store
from nudge.telegram import Telegram
from test_mail_triage import NOW, row
from test_telegram import API, OWNER


class MailPriorityReasonsTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"store.sqlite",clock=lambda:NOW)

    def test_header_only_topics_refine_existing_focus_categories(self):
        for title, category, topic in (
            ("Viva rescheduled","academic","coursework"),
            ("Department announcement: office hours","academic","faculty"),
            ("Hostel room allotment","academic","campus"),
            ("University undergraduate research fellowship","career","research"),
            ("University internship interview invitation","career","internship"),
        ):
            with self.subTest(title=title):
                result=classify("gmail",row(title),NOW)
                self.assertEqual((result["category"],result["topic"]),(category,topic))
        ambiguous=classify("gmail",row("Weekly update",detail="University internship"),NOW)
        self.assertIsNone(ambiguous["topic"])

    def test_real_action_reason_codes_and_literal_deadline_policy(self):
        cases=(
            ("Semester registration: register by 2027-01-22T14:00:00Z",{},
             "urgent","register","near_cutoff",True),
            ("Course assignment due tomorrow",{"priority":"important"},
             "urgent","submit","marked_relative",False),
            ("Department announcement: office hours",{"priority":"important"},
             "high","read","provider_marker",False),
            ("Viva rescheduled",{},
             "high","check schedule","explicit_action",False),
            ("Research internship application deadline: 2027-02-01T17:00:00Z",{},
             "high","apply","stated_cutoff",True),
            ("Fwd: Hostel registration deadline: 2027-01-22T14:00:00Z",{},
             "normal","read",None,False),
        )
        for title,options,priority,action,reason,precise in cases:
            with self.subTest(title=title):
                card=classify("gmail",row(title,**options),NOW)
                self.assertEqual((card["priority"],card["action"],card["reason"]),(priority,action,reason))
                self.assertEqual(card["deadline"] is not None,precise)

    def test_near_exact_cutoffs_and_actionable_requests_win_equal_priority(self):
        exact=classify("gmail",row("Assignment deadline: 2027-01-21T11:00:00Z"),NOW)
        relative=classify("gmail",row("Assignment due tomorrow",priority="important"),NOW)
        action=classify("gmail",row("Viva rescheduled"),NOW)
        marked=classify("gmail",row("Faculty office hours",priority="important"),NOW)
        self.assertGreater(exact["score"],relative["score"])
        self.assertGreater(action["score"],marked["score"])

    def test_promo_auth_and_private_subject_do_not_get_stronger_reasons(self):
        promo=classify("gmail",row("Flash sale: internship exam pack, register by tomorrow",
                                   priority="high"),NOW)
        self.assertEqual((promo["category"],promo["priority"],promo["action"]),("promotion","low","read"))
        self.assertIsNone(promo["reason"])
        self.assertIsNone(promo["topic"])
        sensitive=classify("gmail",row("Campus intern verification code: 123456",
                                        priority="high"),NOW)
        self.assertIsNone(sensitive)
        private=classify("gmail",row("Contact professor@school.edu about the exam",priority="high"),NOW)
        self.assertEqual(private["title"],"Subject withheld for privacy")
        self.assertIsNone(private["topic"])
        self.assertIsNone(private["reason"])

    def test_explains_ranking_only_on_direct_owner_preview(self):
        card=classify("gmail",row("University research internship application deadline: 2027-01-22T10:00:00Z"),NOW)
        direct=summary_line(self.store,"a"*16,"gmail",card,quote=True)
        push=summary_line(self.store,"a"*16,"gmail",card,quote=False)
        self.assertIn("Research or fellowship", direct)
        self.assertIn("Why: an action and a near-term exact cutoff",direct)
        self.assertIn("Review the application instructions.",direct)
        self.assertNotIn("Research or fellowship",push)
        self.assertNotIn("Why:",push)
        self.assertNotIn("University research internship",push)
        self.assertNotIn("owner-contact",str(card))
        elapsed=summary_line(self.store,"a"*16,"gmail",{**card,"deadline":NOW-1},quote=True)
        self.assertIn("Cutoff passed",elapsed)
        self.assertNotIn("near-term",elapsed)

    def test_watcher_persists_only_fixed_explanation_for_direct_preview(self):
        now=NOW
        self.store.clock=lambda:now
        bot=Telegram(self.store,Agent(self.store),API(),OWNER)
        bot.connectors=self
        self.incoming=[]
        mail=MailWatch(bot,("gmail",),120,None)
        mail.scan("gmail")
        self.incoming=[row("Hostel registration deadline: 2027-01-21T13:00:00Z",received_epoch=now+30)]
        now+=180
        mail.scan("gmail")
        preview=mail.view()["text"]
        self.assertIn("Campus or hostel",preview)
        self.assertIn("Why: an action and a near-term exact cutoff",preview)
        self.assertNotIn("owner-contact",preview)
        with self.store.db() as conn:
            payload=conn.execute("SELECT payload FROM tg_mail LIMIT 1").fetchone()[0]
        self.assertNotIn("owner-contact",payload)
        self.assertIn('"topic": "campus"',payload)
        self.assertIn('"reason": "near_cutoff"',payload)

    def fetch_mail_since(self, source, start, end):
        return [msg for msg in self.incoming if start<=msg["received_epoch"]<end]

    def test_bounded_preview_for_five_emoji_titles_and_reasons(self):
        card={"title":"🙂"*300,"category":"career","topic":"research","priority":"urgent",
              "action":"respond","reason":"near_cutoff","deadline":NOW+900}
        rows=[(f"{i:016x}","outlook",card) for i in range(5)]
        payload=send_payload(123,self.store,"Recent email summaries",rows,quote=True,page=1,pages=2)
        self.assertEqual(payload["text"].count("Why:"),5)
        self.assertLessEqual(len(payload["text"].encode("utf-16-le"))//2,1800)
