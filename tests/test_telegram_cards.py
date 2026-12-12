import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.profile import Profile
from nudge.shortlist import MAX_AGE
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.telegram_cards import MESSAGE_LIMIT, opportunities, valid_callback
from test_opportunity_profile import A, B, Feed, record
from test_telegram import API, OWNER, update


class TelegramCardsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2027,1,5,tzinfo=timezone.utc).timestamp()
        self.path = Path(tmp.name)/"state.sqlite"
        self.data_feed = Feed([record(A,"Python opportunity"),record(B,"Another opportunity")])
        self.id = 0
        self.build()

    def build(self):
        self.store = Store(self.path,clock=lambda:self.now)
        self.api = API()
        self.bot = Telegram(self.store,Agent(self.store),self.api,OWNER)
        self.bot.alerts = Alerts(self.bot,None,self.data_feed)

    def _run(self, event):
        before = len(self.api.calls)
        self.bot.state.receive([event],self.bot.authorized,False)
        self.bot.cycle(False)
        return self.api.calls[before:]

    def send(self, text):
        self.id += 1
        return self._run(update(text,n=self.id))

    def tap(self, data, *, owner=OWNER, chat=OWNER, kind="private", message=True):
        self.id += 1
        msg = update(n=self.id,owner=owner,chat=chat,kind=kind)["message"]
        query = {"id":f"cb-{self.id}", "data":data,"from":msg["from"]}
        if message:
            query["message"] = msg
        return self._run({"update_id":self.id,"callback_query":query})

    @staticmethod
    def card(calls):
        return next(body for method,body in calls if method=="sendMessage")

    @staticmethod
    def lookup(payload, title):
        return next(button["callback_data"] for row in payload["reply_markup"]["inline_keyboard"]
                    for button in row if button["text"]==title)

    def test_task_list_pagination_and_read_only_edit_instructions(self):
        ident = self.store.add_action("task","Practice <Java> & [DSA]",self.now-60)
        for i in range(1,7):
            self.store.add_action("task","Practice exercise "+str(i))

        first = self.card(self.send("/tasks"))
        self.assertIn("Tasks · page 1/2",first["text"])
        self.assertIn("Practice <Java> & [DSA]",first["text"])
        self.assertIn("overdue",first["text"])
        self.assertNotIn("parse_mode",first)
        self.assertNotIn("Practice exercise 6",first["text"])
        second = self.card(self.tap(self.lookup(first,"Next")))
        self.assertIn("Tasks · page 2/2",second["text"])
        self.assertIn("Practice exercise 6",second["text"])
        details = self.card(self.tap(self.lookup(first,f"View #{ident}")))
        edit = self.card(self.tap(self.lookup(details,"Edit task")))
        self.assertIn(f"Editing task #{ident}",edit["text"])
        self.assertIn("Send the new title",edit["text"])
        self.assertIn("Nothing has changed yet",edit["text"])
        self.assertEqual(self.store.actions("task")[0]["title"],"Practice <Java> & [DSA]")
        self.store.delete_action("task",ident)
        self.assertIn("no longer available",self.card(self.tap(self.lookup(first,f"View #{ident}")))["text"])

    def test_reminder_notice_view_survives_restart(self):
        self.send("/start")
        ident = self.store.add_reminder("Send quotation",self.now+10,"daily")
        self.now += 10
        self.bot.schedule()
        self.build()
        self.bot.deliver()
        notice = self.card(self.api.calls)
        self.assertIn(f"Reminder #{ident}: Send quotation",notice["text"])
        self.assertIn("Repeat: daily",notice["text"])
        actions = self.tap(self.lookup(notice,"View reminder"))
        self.assertEqual(actions[0][0],"answerCallbackQuery")
        detail = self.card(actions)
        self.assertIn("Next due:",detail["text"])
        self.assertIn("Last triggered:",detail["text"])
        edit = self.card(self.tap(self.lookup(detail,"Edit help")))
        self.assertIn(f"/cancel {ident} confirm",edit["text"])
        self.assertEqual(self.store.reminders()[0]["state"],"active")

    def test_opportunity_buttons_only_use_recent_local_snapshot(self):
        card = self.card(self.send("/opportunities"))
        view, save, dismiss = (self.lookup(card,label+" 1") for label in ("View","Save","Dismiss"))
        self.assertIn("cached preview",self.card(self.tap(view))["text"])
        self.assertIn("saved locally",self.card(self.tap(save))["text"])
        self.assertEqual(Profile(self.bot.state).feedback_status(A),"saved")
        self.assertIn("Python opportunity",self.card(self.send("/opportunity_shortlist"))["text"])
        self.assertIn("dismissed locally",self.card(self.tap(dismiss))["text"])
        self.assertEqual(Profile(self.bot.state).feedback_status(A),"dismissed")
        self.assertEqual(self.data_feed.calls,1)
        self.assertEqual(self.store.actions("task"),[])
        self.now += MAX_AGE+1
        self.assertIn("no longer available",self.card(self.tap(save))["text"])
        self.assertEqual(Profile(self.bot.state).feedback_status(A),"dismissed")
        self.assertEqual(self.data_feed.calls,1)

    def test_callback_rejects_unverified_chat_actor_and_unknown_grammar(self):
        card = self.card(self.send("/opportunities"))
        good = self.lookup(card,"Save 1")
        self.assertEqual(self.tap(good,owner=OWNER+1),[])
        self.assertEqual(self.tap(good,chat=OWNER+1),[])
        self.assertEqual(self.tap(good,kind="group"),[])
        self.assertEqual(self.tap(good,message=False),[])
        for unexpected in ["v1:o:s:"+A+" ", "/draft anything", "v1:r:v:00", "v1:p:t:6", "v1:t:x:1"]:
            self.assertFalse(valid_callback(unexpected))
            self.assertEqual(self.tap(unexpected),[])
        self.assertEqual(Profile(self.bot.state).feedback(),{})
        unknown = "a1"*12
        self.assertTrue(valid_callback("v1:o:s:"+unknown))
        self.assertIn("no longer available",self.card(self.tap("v1:o:s:"+unknown))["text"])
        self.assertEqual(Profile(self.bot.state).feedback(),{})

    def test_long_cards_stay_bound_to_matching_buttons(self):
        _,first,_ = opportunities(self.bot,[(A,"A"*1900),(B,"B"*1900)],True)[0]
        _,second,_ = opportunities(self.bot,[(A,"A"*1900),(B,"B"*1900)],True)[1]
        self.assertLessEqual(len(first["text"]),MESSAGE_LIMIT)
        self.assertIn(A,first["text"])
        self.assertIn(B,second["text"])
        self.assertEqual(len(first["reply_markup"]["inline_keyboard"]),1)
        self.assertTrue(self.lookup(first,"Save 1").endswith(A))
        self.assertTrue(self.lookup(second,"Save 2").endswith(B))
        for payload in (first,second):
            for row in payload["reply_markup"]["inline_keyboard"]:
                for button in row:
                    self.assertLessEqual(len(button["callback_data"].encode()),64)
                    self.assertNotIn("url",button)

class ConversationalFormatting(unittest.TestCase):
    def test_plain_model_style_preserves_code_and_unformatted_conversation(self):
        from nudge.telegram_cards import conversational
        prose="## Summary\n**Due today**\n- Use `a**b` and __review__.\nGood morning. 2 * 3 = 6."
        self.assertEqual(conversational(prose),
                         "Summary\nDue today\n• Use `a**b` and review.\nGood morning. 2 * 3 = 6.")
        literal="````python\n**literal_code**\n```not a closing fence\n# Preserve this line\n````"
        self.assertEqual(conversational(literal),literal)

    def test_real_builder_formats_model_prose_but_keeps_natural_message_shape(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from nudge.__main__ import config
        from nudge.telegram import build
        with TemporaryDirectory() as directory:
            root=Path(directory)
            conf=config(dotenv=root/".env",environ={
                "TELEGRAM_BOT_TOKEN":"12345:synthetic-telegram-fixture",
                "TELEGRAM_OWNER_ID":str(OWNER)})
            bot=build(conf,db=root/"fixture.sqlite")
            mock=bot.agent.provider=Mock()
            mock.generate.return_value={"candidates":[{"content":{"parts":[{"text":"**Good morning.** Ready?"}]}}]}
            [(method,payload,_blob)]=bot.message({"text":"Good morning"})
            self.assertEqual(method,"sendMessage")
            self.assertEqual(payload["text"],"Good morning. Ready?")
            self.assertNotIn("reply_markup",payload)
            self.assertNotIn("parse_mode",payload)
