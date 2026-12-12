import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.mail_presentation import MAX_TITLE, send_payload, summary_line
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.telegram_cards import valid_callback
from test_telegram import API, NOW, OWNER

MAIL = "0123456789abcdef"
OTHER = "0123456789fedcba"
URL = "https://mail.google.com/mail/u/0/#inbox/opaque-id"
SECOND_URL = "https://outlook.office.com/mail/id/ABCDEF"
SAMPLE = {
    "title":"Algorithms assignment",
    "category":"academic",
    "priority":"urgent",
    "action":"submit",
    "deadline":NOW+1800,
    "url":URL,
}
NEXT = {
    "title":"Workshop schedule",
    "category":"club",
    "priority":"normal",
    "action":"check schedule",
    "deadline":None,
    "url":SECOND_URL,
}


class MailPresentationTest(unittest.TestCase):
    def setUp(self):
        path=tempfile.TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.store=Store(Path(path.name)/"nudge.sqlite",clock=lambda:NOW)

    def test_background_has_priority_action_and_cutoff_without_subject_url_or_visible_id(self):
        private = {**SAMPLE,"title":"A sensitive title", "action":"Open https://example.com/link"}
        data = send_payload(OWNER,self.store,"Email digest",[("a"*16,"gmail",private),
                            (OTHER,"outlook",NEXT)],quote=False)
        text = data["text"]
        self.assertIn("Email digest",text)
        self.assertIn("🔴 Time-sensitive · Academic email · Gmail",text)
        self.assertIn("Listed cutoff:",text)
        self.assertIn("Next: Check the original message.",text)
        self.assertIn("Next: Check the updated time or venue.",text)
        self.assertLess(text.index("Academic email"),text.index("Club or community email"))
        for hidden in ("A sensitive title","Workshop schedule","example.com","a"*16,OTHER):
            self.assertNotIn(hidden,text)
        self.assertNotIn(URL,str(data))
        self.assertNotIn(SECOND_URL,str(data))
        self.assertNotIn("parse_mode",data)
        buttons=data["reply_markup"]["inline_keyboard"]
        self.assertEqual(buttons[0][0]["callback_data"],"v1:m:v:1")
        self.assertTrue(all("url" not in btn for row in buttons for btn in row))
        self.assertLess(len(text),1800)

    def test_requested_summary_has_clean_title_reference_and_safe_open_link(self):
        data = send_payload(OWNER,self.store,"Email summaries",[(MAIL,"gmail",SAMPLE),(OTHER,"outlook",NEXT)],
                            quote=True,page=2,pages=3)
        self.assertIn("Email summaries · page 2/3",data["text"])
        self.assertIn("Algorithms assignment",data["text"])
        self.assertIn(f"[{MAIL}]",data["text"])
        self.assertIn("Next: Check what needs submitting.",data["text"])
        buttons=data["reply_markup"]["inline_keyboard"]
        self.assertEqual(buttons[0][0]["url"],URL)
        self.assertEqual(buttons[1][0]["url"],SECOND_URL)
        self.assertEqual([b["callback_data"] for b in buttons[-1]],["v1:m:v:1","v1:m:v:3"])
        self.assertTrue(all(valid_callback(b["callback_data"]) for row in buttons for b in row if "callback_data" in b))

    def test_malformed_subject_and_link_are_withheld_from_direct_preview(self):
        auth = {**SAMPLE,"title":"Verification code: 316004", "url":"https://example.com/verify"}
        trimmed = {**SAMPLE,"title":"Coursework Z"*150, "url":"https://outlook.office.com/mail/id/ABCDEF"}
        data = send_payload(OWNER,self.store,"Email summaries",[(MAIL,"gmail",auth),
                            (OTHER,"gmail",trimmed)],quote=True)
        self.assertIn("Subject withheld for privacy",data["text"])
        self.assertNotIn("316004",str(data))
        self.assertNotIn("https://",str(data))
        bad_title = summary_line(self.store,MAIL,"gmail",{**SAMPLE,"title":"Please use fake-site.net"},
                                 quote=True)
        self.assertIn("Subject withheld for privacy",bad_title)
        self.assertNotIn("fake-site.net",bad_title)
        self.assertLessEqual(len(summary_line(self.store,OTHER,"gmail",trimmed,
                                              quote=True).splitlines()[1]),MAX_TITLE)
        self.assertTrue(any("…" in line for line in data["text"].splitlines()))

    def test_bounded_layout_stays_under_telegram_cap(self):
        rows = [(f"{i:016x}","gmail",{**SAMPLE,"title":"🙂"*400,"deadline":NOW-60}) for i in range(20)]
        data=send_payload(OWNER,self.store,"Email summaries",rows,quote=True,page=1,pages=5)
        self.assertEqual(data["text"].count("Listed cutoff:"),5)
        self.assertIn("(passed)",data["text"])
        self.assertLess(len(data["text"].encode("utf-16-le"))//2,1800)
        self.assertEqual(len(data["reply_markup"]["inline_keyboard"]),6)

    def test_pager_accepts_only_owner_private_chat_and_known_pages(self):
        api=API()
        bot=Telegram(self.store,Agent(self.store),api,OWNER)
        bot.mail=Mock()
        bot.mail.view.return_value={"chat_id":OWNER,"text":"Another page"}
        def tap(n, owner=OWNER, chat=OWNER, kind="private", data="v1:m:v:3"):
            event={"update_id":n,"callback_query":{"id":str(n),"data":data,
                   "message":{"chat":{"id":chat,"type":kind}},
                   "from":{"id":owner,"is_bot":False}}}
            bot.state.receive([event],bot.authorized)
            bot.cycle(False)
        tap(1,owner=OWNER+1); tap(2,chat=OWNER+1); tap(3,kind="group")
        tap(4,data="v1:m:v:6"); tap(5,data="v1:m:v:3 /email_priority")
        bot.mail.view.assert_not_called()
        tap(6)
        bot.mail.view.assert_called_once_with("3")
        self.assertIn(("answerCallbackQuery",{"callback_query_id":"6"}),api.calls)
