import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.profile import FEEDBACK_KEY, IDENT
from nudge.shortlist import MAX_AGE, MAX_RECENT, RECENT, remember
from nudge.store import Store
from nudge.telegram import Telegram
from test_opportunity_profile import A, B, C, Feed, record
from test_telegram import API, OWNER, update


class ShortlistTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "nudge.sqlite3"
        self.now = datetime(2027, 1, 5, tzinfo=timezone.utc).timestamp()
        self.feed = Feed([
            record(A, "Application A"),
            record(B, "Application B", deadline=None, deadline_date="2027-01-22"),
            record(C, "Application C", deadline="2027-01-02T18:00:00Z"),
        ])
        self.make_bot()
        self.ident = 0

    def make_bot(self):
        self.store = Store(self.path, clock=lambda: self.now)
        self.api = API()
        self.bot = Telegram(self.store, Agent(self.store), self.api, OWNER)
        self.bot.alerts = Alerts(self.bot, None, self.feed)

    def send(self, text, *, owner=OWNER):
        self.ident += 1
        self.bot.state.receive([update(text, n=self.ident, owner=owner)], self.bot.authorized)
        before = len(self.api.calls)
        self.bot.cycle(False)
        return "\n".join(data["text"] for method, data in self.api.calls[before:] if method == "sendMessage")

    def test_saved_offline_shortlist_and_explicit_idempotent_tracking(self):
        self.assertIn("empty", self.send("/opportunity_shortlist"))
        self.send("/opportunities")
        self.assertIn("Save that card first", self.send(f"/opportunity_track {A}"))
        self.assertIn("saved", self.send(f"/opportunity_save {A}"))
        self.feed.records = []
        self.make_bot()
        preview = self.send("/opportunity_shortlist")
        self.assertIn("Application A", preview)
        self.assertIn("Listed deadline:", preview)
        self.assertIn("https://example.org/event", preview)
        self.assertEqual(self.feed.calls, 1)
        self.assertEqual(self.send(f"/opportunity_track {A}", owner=OWNER+1), "")
        self.assertEqual(self.store.actions("task"), [])
        self.assertIn("Local task #1 saved", self.send(f"/opportunity_track {A}"))
        self.assertIn("Already tracked as local task #1", self.send(f"/opportunity_track {A}"))
        tasks = self.store.actions("task")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["due"], datetime.fromisoformat("2027-01-21T23:59:00+05:30").timestamp())
        self.assertIn("Application A", tasks[0]["title"])
        self.assertEqual(self.store.reminders(), [])
        self.assertEqual(self.store.history(), [])
        self.assertIn("Linked local task #1", self.send("/opportunity_shortlist"))
        self.send(f"/opportunity_dismiss {A}")
        self.assertIn("empty", self.send("/opportunity_shortlist"))
        self.store.edit_action("task", 1, status="done")
        self.send(f"/opportunity_save {A}")
        self.assertIn("Already tracked as local task #1", self.send(f"/opportunity_track {A}"))
        self.assertEqual(len(self.store.actions("task")), 1)

    def test_expired_date_only_and_stale_rows_do_not_make_tasks(self):
        self.send("/opportunities")
        for ident in (A, B, C):
            self.send(f"/opportunity_save {ident}")
        self.assertIn("no cutoff time published", self.send("/opportunity_shortlist"))
        self.assertIn("No future exact cutoff", self.send(f"/opportunity_track {B}"))
        self.assertIn("No future exact cutoff", self.send(f"/opportunity_track {C}"))
        self.now += MAX_AGE + 1
        self.assertIn("No recent source snapshot", self.send(f"/opportunity_track {A}"))
        self.assertEqual(self.store.actions("task"), [])

    def test_metadata_cache_bounded_and_older_feedback_can_gain_details(self):
        self.send(f"/opportunity_save {A}")
        self.assertIn("Card details unavailable", self.send("/opportunity_shortlist"))
        self.send("/opportunities")
        self.assertIn("Application A", self.send("/opportunity_shortlist"))
        for n in range(MAX_RECENT):
            self.now += 1
            remember(self.bot.state, [record(f"{n:024x}", "Apply")], IDENT.fullmatch, FEEDBACK_KEY)
        self.assertEqual(len(self.bot.state.get(RECENT)), MAX_RECENT)
        self.assertIn("Application A", self.send("/opportunity_shortlist"))
        self.assertIn("Choose a shortlist page", self.send("/opportunity_shortlist 2"))
