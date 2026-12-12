import io
import json
import signal
import subprocess
import sys
import time
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError

from nudge.agent import Agent
from nudge.gemini import Gemini, ProviderError
from nudge.health import Heartbeat
from nudge.locking import single_worker
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.telegram_api import BotError
from nudge.usage import Usage, BudgetExceeded
from test_telegram import API, OWNER, NOW, update

class Opener:
    def __init__(self):
        self.calls=0
        self.keys=[]
        self.status=None
    def open(self,req,timeout):
        self.calls+=1
        self.keys.append(dict((k.lower(),v) for k,v in req.header_items())["x-goog-api-key"])
        if self.status:
            raise HTTPError(req.full_url,self.status,"hidden",{},io.BytesIO())
        return io.BytesIO(b'{"candidates":[],"usageMetadata":{"totalTokenCount":7}}')

class ProductionTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.now=NOW
        self.s=Store(self.root/"db.sqlite",clock=lambda:self.now)

    def test_gemini_key_accepts_period_and_keeps_validation(self):
        opener=Opener()
        Gemini("dummy.key-for-test","model",opener).generate({})
        self.assertEqual(opener.keys,["dummy.key-for-test"])
        for secret in ("a b","a\nb","a/b","a?x", "a\tb"):
            with self.subTest(secret=secret), self.assertRaises(ValueError):
                Gemini(secret,"model",opener)

    def test_budget_caps_http_and_survives_restart(self):
        usage=Usage(self.s,requests=2,tokens=100)
        opener=Opener()
        gemini=Gemini("example.key","model",opener,usage=usage)
        gemini.generate({})
        opener.status=429
        with self.assertRaisesRegex(ProviderError,"rate limit"):
            gemini.generate({})
        replacement=Usage(Store(self.s.path,clock=lambda:self.now),requests=2,tokens=100)
        with self.assertRaisesRegex(ProviderError,"local Gemini budget"):
            Gemini("example.key","model",opener,usage=replacement).generate({})
        self.assertEqual(opener.calls,2)
        self.assertIn("7/100",replacement.summary())
        self.now+=86400
        opener.status=None
        Gemini("example.key","model",opener,usage=replacement).generate({})
        self.assertEqual(opener.calls,3)

    def test_reported_token_guard_blocks_next_call(self):
        usage=Usage(self.s,requests=10,tokens=7)
        opener=Opener()
        client=Gemini("example.key","model",opener,usage=usage)
        client.generate({})
        with self.assertRaises(ProviderError):
            client.generate({})
        self.assertEqual(opener.calls,1)

    def test_request_limit_is_atomic_and_zero_means_disabled(self):
        usage=Usage(self.s,requests=1,tokens=500)
        def attempt(_):
            try:
                usage.reserve()
                return True
            except BudgetExceeded:
                return False
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(attempt,range(8))),1)
        with self.assertRaises(BudgetExceeded):
            Usage(self.s,requests=0).reserve()

    def test_additive_migration_retains_prior_preferences_and_tasks(self):
        self.s.memory_save("use diagrams")
        id=self.s.add_action("task","finish assignment")
        api=API()
        bot=Telegram(Store(self.s.path),Agent(self.s),api,OWNER)
        Usage(self.s)
        self.assertEqual(bot.store.actions("task")[0]["id"],id)
        self.assertEqual(bot.store.memories()[0]["text"],"use diagrams")

    def test_heartbeat_is_private_and_distinguishes_stopped(self):
        path=self.root/"health.json"
        beat=Heartbeat(path,lambda:self.now)
        beat.mark("polling")
        self.assertIsNone(json.loads(path.read_text())["last_telegram_ok_epoch"])
        beat.mark("polling",telegram_ok=True)
        self.now+=30
        beat.mark("stopped")
        self.assertEqual(json.loads(path.read_text()),{"mode":"stopped","heartbeat_epoch":self.now,
                                                       "last_telegram_ok_epoch":self.now-30})
        self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_stop_preserves_queue_for_restart(self):
        api=API()
        bot=Telegram(self.s,Agent(self.s),api,OWNER)
        bot.state.receive([update("/task pending")],bot.authorized)
        bot.stop.set()
        bot.cycle(False)
        self.assertEqual(self.s.actions("task"),[])
        restarted=Telegram(self.s,Agent(self.s),api,OWNER)
        restarted.cycle(False)
        self.assertEqual(self.s.actions("task")[0]["title"],"pending")

    def test_rate_limit_is_a_durable_dispatch_pause(self):
        api=API()
        bot=Telegram(self.s,Agent(self.s),api,OWNER)
        for i in (1,2):
            bot.state.enqueue(str(i),"sendMessage",{"text":str(i),"chat_id":OWNER})
        api.error=BotError(429,12)
        bot.deliver()
        api.error=None
        Telegram(self.s,Agent(self.s),api,OWNER).deliver()
        self.assertEqual(len(api.calls),1)
        self.now+=13
        bot.deliver()
        self.assertEqual(len(api.calls),3)

    def test_scheduler_lock_uses_canonical_path(self):
        p=self.root/"alias.sqlite"
        p.symlink_to(self.s.path)
        with single_worker(self.s.path):
            with self.assertRaisesRegex(ValueError,"Another"):
                with single_worker(p):
                    self.fail()

    def test_restore_refuses_running_scheduler_even_with_confirmation(self):
        from nudge.ops import restore, snapshot, OpsError
        backup=snapshot(self.s.path,self.root/"backups")
        with single_worker(self.s.path):
            with self.assertRaisesRegex(OpsError,"scheduler"):
                restore(backup,self.s.path,self.root/"backups",confirm_stopped=True)

    def test_agenda_flags_overdue_tasks_and_combines_fetched_calendar(self):
        class Calendar:
            def fetch(self,name):
                self.name=name
                return [{"title":"Office hours","when":"13:00 IST","detail":"","url":""}]
        self.s.add_action("task","Revise sorting",self.now-10)
        api=API()
        bot=Telegram(self.s,Agent(self.s),api,OWNER)
        bot.connectors=Calendar()
        bot.state.receive([update("/agenda")],bot.authorized)
        bot.cycle(False)
        answer=api.calls[-1][1]["text"]
        self.assertIn("OVERDUE · #1 Revise sorting",answer)
        self.assertIn("Office hours",answer)
        self.assertEqual(bot.connectors.name,"calendar")

    def test_actual_sigterm_marks_stopped_in_a_fake_bot_process(self):
        hb=self.root/"process-health.json"
        script="""
import sys,time
from nudge.agent import Agent
from nudge.health import Heartbeat
from nudge.store import Store
from nudge.telegram import Telegram
import nudge.telegram as entry
class Fake:
    def request(self, method, data=None, **kw):
        if method=='getUpdates':
            time.sleep(0.04)
            return []
        return True
s=Store(sys.argv[1])
bot=Telegram(s,Agent(s),Fake(),1)
bot.health=Heartbeat(sys.argv[2],s.clock)
entry.build=lambda *args: bot
entry.config=lambda: {}
raise SystemExit(entry.main([]))
"""
        proc=subprocess.Popen([sys.executable,"-c",script,str(self.s.path),str(hb)],
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            end=time.monotonic()+5
            while time.monotonic()<end:
                if hb.exists() and json.loads(hb.read_text()).get("last_telegram_ok_epoch"):
                    break
                time.sleep(0.04)
            else:
                self.fail("test worker did not reach poll loop")
            proc.send_signal(signal.SIGTERM)
            _,stderr=proc.communicate(timeout=6)
            self.assertEqual(proc.returncode,0,stderr)
            self.assertEqual(json.loads(hb.read_text())["mode"],"stopped")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
