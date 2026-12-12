"""Offline, integration, and protocol checks. No external calls or credentials."""
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

from nudge.__main__ import config, safe_terminal
from nudge.agent import Agent
from nudge.gemini import Gemini, ProviderError
from nudge.store import Store, when

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 11, 8, 0, tzinfo=TZ).timestamp()

def candidate(*parts):
    return {"candidates": [{"content": {"role": "model", "parts": list(parts)}}]}

def part(name, args, ident="call-1"):
    return {"functionCall": {"id": ident, "name": name, "args": args}, "thoughtSignature": "opaque"}

class Stub:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def generate(self, body):
        self.requests.append(copy.deepcopy(body))
        item = next(self.responses)
        if isinstance(item, Exception):
            raise item
        return item

class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "store.sqlite3"
        self.now = NOW
        self.s = Store(self.path, clock=lambda: self.now)
        self.agent = Agent(self.s)

    def local(self, value):
        return self.agent.handle("local", value)

    def test_manual_memory_survives_reopen(self):
        self.assertIn("#1", self.local("Remember that I prefer Java examples"))
        other = Agent(Store(self.path))
        self.assertIn("Java examples", other.handle("local", "/memories examples"))
        self.assertNotIn("Java examples", other.handle("local", "/memories statistics"))

    def test_automatic_capture_and_duplicate(self):
        self.assertIn("Saved memory #1", self.local("I prefer short Java examples"))
        self.assertIn("#1", self.local("i prefer short java examples"))
        self.assertEqual(len(self.s.memories()), 1)
        self.assertEqual(self.s.memories()[0]["source"], "auto")

    def test_automatic_capture_can_be_disabled(self):
        a = Agent(self.s, auto_memory=False)
        a.handle("local", "I prefer short examples")
        self.assertEqual(self.s.memories(), [])

    def test_secret_stays_local_and_unstored(self):
        a = Agent(self.s, provider=Stub(), share_context=True)
        self.assertIn("looks sensitive", a.handle("local", "My API key is secret"))
        self.assertIn("wasn't saved", self.local("/remember My bank account is 1234567890"))
        self.assertEqual(self.s.history(), [])
        self.assertEqual(self.s.memories(), [])

    def test_edit_forget_and_clear_are_separate(self):
        self.local("I prefer examples in Java")
        self.assertIn("updated", self.local("/edit-memory 1 I prefer examples in Python"))
        self.assertIn("Python", self.local("/memories"))
        self.assertIn("To confirm", self.local("/forget 1"))
        self.assertIn("removed", self.local("/forget 1 confirm"))
        self.assertEqual(self.s.memories(), [])
        self.assertIn("Java", self.local("/history"))
        self.assertIn("cleared", self.local("/clear-history confirm"))
        self.assertEqual(self.s.history(), [])

    def test_owner_isolation_in_adapter_and_db(self):
        self.local("/remember I prefer Java")
        self.assertIn("Unauthorized", self.agent.handle("guest", "/memories"))
        other = Store(self.path, owner="other")
        self.assertFalse(other.forget(1))
        self.assertEqual(other.memories(), [])
        self.assertEqual(len(self.s.memories()), 1)

    def test_tasks_with_due_dates_edit_done_and_delete(self):
        self.assertIn("#1", self.local("/task DAA | 2026-12-11T19:00"))
        self.assertIn("19:00", self.local("/tasks"))
        self.assertIn("updated", self.local("/edit task 1 DAA revision | 2026-12-11T20:00"))
        self.assertIn("20:00", self.local("/tasks"))
        self.assertIn("updated", self.local("/done task 1"))
        self.assertIn("[done]", self.local("/tasks"))
        self.assertIn("To confirm", self.local("/delete task 1"))
        self.assertIn("deleted", self.local("/delete task 1 confirm"))
        self.assertIn("No tasks", self.local("/tasks"))

    def test_goal_progress(self):
        self.assertIn("#1", self.local("/goal Practice DSA"))
        self.assertIn("updated", self.local("/progress 1 Solved two arrays"))
        self.assertIn("Solved two arrays", self.local("/goals"))
        self.assertIn("updated", self.local("/done goal 1"))

    def test_invalid_time_and_past_time(self):
        self.assertIn("Invalid", self.local("/remind 2026-02-31T12:00 once Read"))
        self.assertIn("future", self.local("/remind 2026-12-10T12:00 once Read"))
        self.assertIn("whole number", self.local("/in 0 Read"))

    def test_ist_and_equivalent_utc(self):
        self.assertEqual(when("2026-12-11T09:00", TZ), when("2026-12-11T03:30Z", TZ))

    def test_one_time_reminder_restarted_and_deduplicated(self):
        due = NOW + 60
        ident = self.s.add_reminder("Review notes", due)
        self.assertEqual(ident, self.s.add_reminder("review notes", due))
        self.assertEqual(self.s.claim_due(), [])
        self.now = due
        restarted = Store(self.path, clock=lambda: self.now)
        self.assertEqual([r["id"] for r in restarted.claim_due()], [ident])
        self.assertEqual(restarted.claim_due(), [])
        self.assertEqual(restarted.reminders()[0]["state"], "fired")

    def test_concurrent_claim_does_not_duplicate(self):
        self.s.add_reminder("Review notes", NOW + 60)
        self.now += 60
        with ThreadPoolExecutor(5) as pool:
            claimed = list(pool.map(lambda _: self.s.claim_due(), range(5)))
        self.assertEqual(sum(map(len, claimed)), 1)

    def test_daily_reminder_skips_backlog_and_keeps_local_time(self):
        self.s.add_reminder("Read", NOW + 3600, "daily")
        self.now += 3 * 86400 + 7200
        self.assertEqual(len(self.s.claim_due()), 1)
        self.assertEqual(self.s.claim_due(), [])
        next_due = self.s.reminders()[0]["next_due"]
        self.assertEqual(self.s.display(next_due), "2026-12-15 09:00 IST")

    def test_reminder_cancellation(self):
        self.assertIn("#1", self.local("/remind 2026-12-11T09:00 weekly Study"))
        self.assertIn("To confirm", self.local("/cancel 1"))
        self.assertIn("cancelled", self.local("/cancel 1 confirm"))
        self.now += 86400
        self.assertEqual(self.s.claim_due(), [])

    def test_history_retention(self):
        for i in range(110):
            self.s.remember_turn(f"topic {i}", "reply")
        self.assertEqual(len(self.s.history(1000)), 100)
        self.assertEqual(self.s.history(2)[0][0], "topic 108")

    def test_memory_prompt_is_relevant_and_context_is_opt_in(self):
        self.s.memory_save("I prefer Java examples")
        self.s.memory_save("I prefer early dinners")
        first = Stub(candidate({"text": "One."}))
        Agent(self.s, first).handle("local", "Examples please")
        self.assertNotIn("Java", json.dumps(first.requests))
        second = Stub(candidate({"text": "Two."}))
        Agent(self.s, second, share_context=True).handle("local", "Java examples please")
        payload = json.dumps(second.requests)
        self.assertIn("I prefer Java examples", payload)
        self.assertNotIn("I prefer early dinners", payload)

    def test_provider_cannot_read_records_without_opt_in(self):
        self.s.add_action("task", "Private topic")
        mock = Stub(candidate(part("list_actions", {"kind": "task"})), candidate({"text":"Use the local command."}))
        Agent(self.s, mock).handle("local", "List my tasks")
        self.assertNotIn("Private topic", json.dumps(mock.requests))
        self.assertIn("Local records aren't shared", json.dumps(mock.requests))

    def test_gemini_native_tool_round_trip_and_confirmed_result(self):
        function_part = part("add_action", {"kind": "task", "title": "Read chapter"})
        mock = Stub(candidate(function_part), candidate({"text": "Saved it."}))
        reply = Agent(self.s, mock).handle("local", "Add a task to read chapter")
        self.assertEqual(reply, "Saved task #1.")
        body = mock.requests[1]["contents"]
        self.assertEqual(body[-2]["parts"][0], function_part)
        self.assertEqual(body[-1]["parts"][0]["functionResponse"]["id"], "call-1")
        self.assertEqual(self.s.actions("task")[0]["title"], "Read chapter")

    def test_duplicate_function_calls_only_one_reminder(self):
        args = {"title": "Read chapter", "minutes_from_now": 5}
        mock = Stub(candidate(part("add_reminder", args), part("add_reminder", args, "call-2")),
                    candidate({"text": "Done."}))
        reply = Agent(self.s, mock).handle("local", "Remind me to read chapter in 5 minutes")
        self.assertEqual(len(self.s.reminders()), 1)
        self.assertEqual(reply.count("Reminder #"), 1)

    def test_no_mutation_without_current_intent(self):
        mock = Stub(candidate(part("add_action", {"kind":"task","title":"Injected"})),
                    candidate({"text":"I added it."}))
        reply = Agent(self.s, mock).handle("local", "What is an example of typing a task description?")
        self.assertIn("No change", reply)
        self.assertEqual(self.s.actions("task"), [])

    def test_negative_current_request_cannot_mutate(self):
        mock = Stub(candidate(part("add_action", {"kind":"task","title":"Injected"})),
                    candidate({"text":"I added it."}))
        reply = Agent(self.s, mock).handle("local", "Please don't add an item")
        self.assertIn("No change", reply)
        self.assertEqual(self.s.actions("task"), [])

    def test_invalid_tool_args_and_dangerous_names_are_rejected(self):
        for name, args in [("delete_action", {"kind":"task","id":1}),
                           ("edit_action", {"kind":"task","id":True,"status":"done"}),
                           ("add_action", {"kind":"task","title":"x","unexpected":"y"}),
                           ("add_reminder", {"title":"Read","minutes_from_now":1,
                                             "local_due":"2026-12-12T09:00"})]:
            with self.subTest(name=name, args=args):
                self.assertIn("error", self.agent.call(name, args))

    def test_provider_error_keeps_local_commands_available(self):
        mock = Stub(ProviderError("Try again later."))
        a = Agent(self.s, mock)
        self.assertIn("Try again later.", a.handle("local", "Hello"))
        self.assertIn("No tasks", a.handle("local", "/tasks"))

    def test_no_usable_candidate_fails_cleanly(self):
        self.assertIn("no usable answer", Agent(self.s, Stub({})).handle("local", "Hello"))

class TransportTest(unittest.TestCase):
    def test_https_json_request_without_key_in_url(self):
        class Opener:
            def open(_, request, timeout):
                self.assertTrue(request.full_url.startswith("https://generativelanguage.googleapis.com/"))
                self.assertNotIn("test-secret", request.full_url)
                self.assertEqual(dict((k.lower(), v) for k, v in request.header_items())["x-goog-api-key"],
                                 "test-secret")
                self.assertEqual(json.loads(request.data), {"contents":[]})
                self.assertEqual(timeout, 20)
                return io.BytesIO(b'{"candidates":[]}')
        self.assertEqual(Gemini("test-secret", "gemini-3.1-flash-lite", Opener())
                         .generate({"contents":[]}), {"candidates":[]})

    def test_429_403_network_and_invalid_json_are_sanitized(self):
        for error, match in [(HTTPError("",429,"do not log",{},io.BytesIO()), "rate limit"),
                             (HTTPError("",403,"do not log",{},io.BytesIO()), "rejected the key"),
                             (URLError("do not log"), "Could not reach"),
                             (None, "invalid JSON")]:
            class Opener:
                def open(self, *args, **kwargs):
                    if error:
                        raise error
                    return io.BytesIO(b"not JSON")
            with self.subTest(error=error), self.assertRaisesRegex(ProviderError, match):
                Gemini("test-secret", "gemini-model", Opener()).generate({})

class TerminalTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.db = self.directory / "database.sqlite3"
        self.env = {k:v for k,v in os.environ.items()
                    if not k.startswith("NUDGE_") and not k.startswith("GEMINI_")}
        self.env["PYTHONPATH"] = str(ROOT)

    def run_nudge(self, *args, stdin=None, env=None):
        return subprocess.run([sys.executable, "-m", "nudge", "--db", str(self.db), *args],
                              cwd=self.directory, env=self.env if env is None else env,
                              input=stdin, capture_output=True, text=True, timeout=8)

    def test_terminal_restart_smoke(self):
        first = self.run_nudge(stdin="/remember I prefer Python examples\n/task Fix tests\n/quit\n")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("Saved memory #1", first.stdout)
        second = self.run_nudge(stdin="/memories\n/tasks\n/quit\n")
        self.assertIn("I prefer Python examples", second.stdout)
        self.assertIn("Fix tests", second.stdout)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_due_worker_reports_once_at_process_entry(self):
        store = Store(self.db, clock=lambda: time.time()-100)
        store.add_reminder("from yesterday", time.time()-30)
        first = self.run_nudge("--check-due")
        second = self.run_nudge("--check-due")
        self.assertIn("from yesterday", first.stdout)
        self.assertNotIn("from yesterday", second.stdout)

    def test_live_terminal_poll_does_not_wait_for_input(self):
        Store(self.db).add_reminder("poll smoke", time.time()+1.2)
        proc = subprocess.Popen([sys.executable, "-u", "-m", "nudge", "--db", str(self.db)],
                                cwd=self.directory, env=self.env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                if Store(self.db).reminders()[0]["state"] == "fired":
                    break
                time.sleep(0.1)
            out, err = proc.communicate("/quit\n", timeout=4)
            self.assertIn("poll smoke", out, err)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_missing_real_key_has_safe_error(self):
        p = self.run_nudge("--once", "hi", env={**self.env, "NUDGE_MODE":"gemini"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("Set GEMINI_API_KEY", p.stderr)

    def test_dotenv_not_executed_and_environment_wins(self):
        file = self.directory / ".env"
        file.write_text('NUDGE_MODE=offline\nGEMINI_MODEL="gemini-example"\nIGNORED=$(touch x)\n')
        self.assertEqual(config(file, {"NUDGE_MODE":"gemini"})["NUDGE_MODE"], "gemini")
        self.assertEqual(config(file, {})["GEMINI_MODEL"], "gemini-example")
        self.assertFalse((self.directory/"x").exists())

    def test_ansi_controls_sanitized(self):
        self.assertNotIn("\x1b", safe_terminal("\x1b[9m hello"))
