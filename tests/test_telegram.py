import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from nudge.agent import Agent
from nudge.store import Store
from nudge.telegram import Telegram, in_quiet, single_worker
from nudge.telegram_api import BotAPI, BotError

OWNER=280101
NOW=datetime(2026,12,12,8,0,tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()

def update(text=None, n=1, owner=OWNER, chat=None, kind="private", **other):
    msg={"from":{"id":owner,"is_bot":False},"chat":{"id":owner if chat is None else chat,"type":kind}}
    if text is not None:
        msg["text"]=text
    return {"update_id":n,"message":{**msg,**other}}

class API:
    def __init__(self):
        self.calls=[]
        self.updates=[]
        self.error=None
    def request(self,method,data=None,**other):
        self.calls.append((method,data))
        if method=="getUpdates":
            out=self.updates
            self.updates=[]
            return out
        if self.error:
            raise self.error
        return True

class TelegramTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"bot.sqlite"
        self.now=NOW
        self.store=Store(self.path,clock=lambda:self.now)
        self.api=API()
        self.tg=Telegram(self.store,Agent(self.store),self.api,OWNER)

    def feed(self,*updates):
        self.tg.state.receive(updates,self.tg.authorized,True)
        self.tg.cycle(False)

    def texts(self):
        return [args["text"] for method,args in self.api.calls if method=="sendMessage"]

    def test_private_owner_required(self):
        self.feed(update("/task private",owner=54321),update("/task group",n=2,kind="group"),
                  update("/task fake",n=3,chat=1234))
        self.assertEqual(self.texts(),[])
        self.assertEqual(self.store.actions("task"),[])
        self.assertEqual(self.tg.state.offset(),4)

    def test_poll_text_then_restart_preserves_terminal_memory(self):
        self.store.memory_save("I prefer a short briefing")
        self.api.updates=[update("/start",1),update("/remember Java practice",2)]
        self.tg.cycle()
        self.assertEqual(self.tg.state.offset(),3)
        self.tg=Telegram(Store(self.path,clock=lambda:self.now),Agent(self.store),self.api,OWNER)
        self.feed(update("/memories",3))
        self.assertTrue(any("short briefing" in t and "Java practice" in t for t in self.texts()))
        self.assertTrue(any(args.get("reply_markup") for method,args in self.api.calls if method=="sendMessage"))

    def test_duplicate_update_never_replays(self):
        u=update("/task practice",1)
        self.feed(u,u)
        self.feed(u)
        self.assertEqual(len(self.store.actions("task")),1)
        self.assertEqual(len(self.texts()),1)

    def test_authorized_callback(self):
        msg=update("/start")["message"]
        self.feed({"update_id":2,"callback_query":{"from":msg["from"],"message":msg,
                                                 "id":"test-cb","data":"tasks"}})
        self.assertIn(("answerCallbackQuery",{"callback_query_id":"test-cb"}),self.api.calls)
        self.assertIn("No tasks",self.texts()[-1])

    def test_reminder_transaction_rolls_back_if_enqueue_errors(self):
        self.store.add_reminder("exam",self.now+10)
        self.now+=10
        def fail(db,row): raise RuntimeError()
        with self.assertRaises(RuntimeError):
            self.store.claim_due(fail)
        self.assertEqual(self.store.reminders()[0]["state"],"active")

    def test_reminder_survives_restart_in_outbox(self):
        self.feed(update("/start"))
        self.store.add_reminder("exam",self.now+10)
        self.now+=10
        self.tg.schedule()
        self.assertEqual(self.store.reminders()[0]["state"],"fired")
        self.tg=Telegram(self.store,Agent(self.store),self.api,OWNER)
        self.tg.cycle(False)
        self.tg.cycle(False)
        self.assertEqual(sum("exam" in x for x in self.texts()),1)

    def test_quiet_delays_reminder_not_reply(self):
        self.feed(update("/quiet 22:00 09:00"))
        self.store.add_reminder("exam",self.now+10)
        self.now+=10
        self.feed(update("/tasks",2))
        self.assertFalse(any("exam" in x for x in self.texts()))
        self.assertIn("No tasks",self.texts()[-1])
        self.now+=3600
        self.tg.cycle(False)
        self.assertIn("exam",self.texts()[-1])
        self.assertTrue(in_quiet(0,[1320,540]))
        self.assertFalse(in_quiet(540,[1320,540]))

    def test_429_is_retried_and_uncertain_is_not(self):
        self.tg.state.enqueue("test","sendMessage",{"text":"one","chat_id":OWNER})
        self.api.error=BotError(429,12)
        self.tg.deliver()
        self.api.error=None
        self.tg.deliver()
        self.assertEqual(len(self.texts()),1)
        self.now+=13
        self.tg.deliver()
        self.assertEqual(len(self.texts()),2)
        self.tg.state.enqueue("test2","sendMessage",{"text":"two","chat_id":OWNER})
        self.api.error=BotError()
        self.tg.deliver()
        self.api.error=None
        self.tg.deliver()
        self.assertEqual(self.texts().count("two"),1)
        self.assertEqual(self.tg.state.issues()["uncertain"],1)

    def test_briefing_one_per_day(self):
        self.feed(update("/briefing_time 08:00"))
        self.tg.cycle(False)
        self.assertEqual(sum("Briefing ·" in x for x in self.texts()),1)
        self.now+=86400
        self.tg.cycle(False)
        self.assertEqual(sum("Briefing ·" in x for x in self.texts()),2)

    def test_recall_phrase_never_calls_model(self):
        self.tg.agent.provider=object()
        self.store.memory_save("Study Python")
        self.feed(update("Do you remember anything?"))
        self.assertIn("1 saved memories",self.texts()[-1])
        self.assertIn("off",self.texts()[-1])

    def test_db_lock(self):
        with single_worker(self.path):
            with self.assertRaisesRegex(ValueError,"Another"):
                with single_worker(self.path):
                    self.fail("Unexpected second worker")

class TransportTest(unittest.TestCase):
    token="123456:example-token-only-for-test"
    def test_fixed_origin_and_json(self):
        class Opener:
            def open(_,req,timeout):
                assert req.host=="api.telegram.org"
                assert json.loads(req.data)=={"offset":1}
                return io.BytesIO(b'{"ok":true,"result":[]}')
        self.assertEqual(BotAPI(self.token,Opener()).request("getUpdates",{"offset":1}),[])

    def test_sanitized_rate_limit(self):
        class Opener:
            def open(_,req,timeout):
                raise HTTPError(req.full_url,429,"sensitive",{},
                                io.BytesIO(b'{"parameters":{"retry_after":5}}'))
        with self.assertRaises(BotError) as ctx:
            BotAPI(self.token,Opener()).request("getUpdates")
        self.assertEqual(ctx.exception.retry_after,5)
        self.assertNotIn(self.token,str(ctx.exception))
