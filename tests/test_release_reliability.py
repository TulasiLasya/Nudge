"""Defensive regressions for supervised operation; all secrets/providers are synthetic."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError

from nudge.agent import Agent
from nudge.connectors import Connectors, ConnectorError
from nudge.gemini import Gemini, ProviderError
from nudge.ops import restore, snapshot
from nudge.oauth import OAuthError, read_token
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.telegram_api import BotAPI, BotError
from nudge.usage import Usage
from test_telegram import API, NOW, OWNER

class Responses:
    def __init__(self, *values):
        self.values = iter(values)
        self.calls = []

    def open(self, req, timeout):
        self.calls.append(req)
        value = next(self.values)
        if isinstance(value, Exception):
            raise value
        return io.BytesIO(json.dumps(value).encode())

class Reliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = NOW
        self.store = Store(self.root / "db", clock=lambda: self.now)

    def test_gemini_cooldown_survives_new_client_and_does_not_spend_attempts(self):
        wire = Responses(HTTPError("https://example.invalid", 429, "", {"Retry-After":"17"}, io.BytesIO()),
                         {"usageMetadata":{"totalTokenCount":2}})
        def new():
            store = Store(self.store.path, clock=lambda: self.now)
            usage = Usage(store)
            return Gemini("fake.key", "model", wire, usage=usage), usage
        with self.assertRaisesRegex(ProviderError, "rate limit"):
            new()[0].generate({})
        client, usage = new()
        with self.assertRaisesRegex(ProviderError, "cooling down"):
            client.generate({})
        self.assertEqual(len(wire.calls), 1)
        self.assertIn("1/75", usage.summary())
        self.now += 17
        client.generate({})
        self.assertEqual(len(wire.calls), 2)

    def test_provider_truncation_is_sanitized(self):
        for factory, method, error in (
                (lambda op: Gemini("fake.key", "model", op), lambda c: c.generate({}), ProviderError),
                (lambda op: BotAPI("12345:fake_token_only_for_test", op), lambda c: c.request("getMe"), BotError),
                (lambda op: Connectors({"GITHUB_REPOSITORIES":"example/example"}, opener=op),
                 lambda c: c.fetch("github"), ConnectorError),
        ):
            with self.subTest(factory=factory), self.assertRaises(error):
                method(factory(Responses(IncompleteRead(b"partial", 1))))

    def test_github_public_mode_and_quota_stop_enrichment(self):
        wire = Responses([{"number":1}], HTTPError("https://example.invalid", 403, "",
                         {"X-RateLimit-Remaining":"0"}, io.BytesIO()))
        adapter = Connectors({"GITHUB_REPOSITORIES":"example/example"}, opener=wire)
        with self.assertRaisesRegex(ConnectorError, "rate limit"):
            adapter.fetch("github")
        self.assertEqual(len(wire.calls), 2)
        self.assertTrue(all(r.method == "GET" and not r.has_header("Authorization") for r in wire.calls))

    def test_briefing_generated_once_across_restart(self):
        bot = Telegram(self.store, Agent(self.store), API(), OWNER)
        bot.state.put("activated", True)
        bot.state.put("briefing", 0)
        bot.schedule()
        bot = Telegram(self.store, Agent(self.store), API(), OWNER)
        def unexpected():
            self.fail("re-rendered a briefing already queued today")
        bot.briefing = unexpected
        bot.schedule()

    def test_token_cache_rejects_nonregular_files(self):
        (self.root / "gmail.json").mkdir(mode=0o700)
        with self.assertRaisesRegex(OAuthError, "regular file"):
            read_token("gmail", {"NUDGE_OAUTH_DIR":str(self.root)})

    def test_killed_worker_recovers_queue_and_restore_keeps_queued_once(self):
        db = self.store.path
        self.store.add_reminder("survives restart", self.now + 60)
        self.now += 120
        code = """
import sys, time
from nudge.agent import Agent
from nudge.locking import single_worker
from nudge.store import Store
from nudge.telegram import Telegram
s = Store(sys.argv[1], clock=lambda: float(sys.argv[2]))
with single_worker(s.path):
    b = Telegram(s, Agent(s), None, 123)
    b.state.put("activated", True)
    b.state.enqueue("update:999:0","sendMessage",{"chat_id":123,"text":"unknown outcome"})
    b.state.next_delivery()
    b.schedule()
    print("ready", flush=True)
    time.sleep(60)
"""
        # Checkpoint file is written via stdout redirection, avoiding a blocked pipe read.
        ready = self.root / "ready"
        with ready.open("w") as sink:
            process = subprocess.Popen([sys.executable, "-c", code, str(db), str(self.now)], stdout=sink)
        try:
            import time
            deadline = time.monotonic() + 5
            while ready.read_text() != "ready\n" and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.025)
            self.assertEqual(ready.read_text(), "ready\n")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        self.assertLess(process.returncode, 0)
        back = self.root / "backups"
        copied = snapshot(db, back)
        restore(copied, db, back, confirm_stopped=True)
        api = API()
        store = Store(db, clock=lambda: self.now)
        bot = Telegram(store, Agent(store), api, 123)
        bot.state.recover()
        bot.cycle(False)
        bot.cycle(False)
        self.assertEqual(bot.state.issues()["uncertain"], 1)
        self.assertEqual(store.reminders()[0]["state"], "fired")
        self.assertEqual(len(api.calls), 1)
        self.assertIn("survives restart", api.calls[0][1]["text"])
