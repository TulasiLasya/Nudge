import tempfile
import unittest
from pathlib import Path

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.profile import MAX_FEEDBACK, Profile
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, OWNER, update


A, B, C = "1" * 24, "2" * 24, "3" * 24


def record(ident, title, deadline="2027-01-21T23:59:00+05:30", **more):
    return {"id": ident, "title": title, "category": "hackathon", "deadline": deadline,
            "url": "https://example.org/apply", "evidence_url": "https://example.org/event", **more}


class Feed:
    feeds = ("https://example.org/feed",)
    errors = 0
    def __init__(self, records):
        self.records = records
        self.calls = 0
    def fetch(self, **kwargs):
        self.calls += 1
        return self.records


class OpportunityProfileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "nudge.sqlite3"
        self.feed = Feed([record(A, "Hardware design"), record(B, "Open source Python sprint"),
                          record(C, "Open hardware sprint")])
        self.make_bot()
        self.ident = 0

    def make_bot(self):
        self.store = Store(self.path)
        self.api = API()
        self.bot = Telegram(self.store, Agent(self.store), self.api, OWNER)
        self.bot.alerts = Alerts(self.bot, None, self.feed)
        self.profile = Profile(self.bot.state)

    def send(self, text, *, owner=OWNER):
        self.ident += 1
        self.bot.state.receive([update(text, n=self.ident, owner=owner)], self.bot.authorized)
        before = len(self.api.calls)
        self.bot.cycle(False)
        return "\n".join(data["text"] for method, data in self.api.calls[before:] if method == "sendMessage")

    def test_profile_owner_only_local_persistence_and_clear(self):
        self.assertEqual(self.send("/profile skills Java", owner=OWNER+1), "")
        self.assertIn("Skills: not set", self.send("/profile"))
        for command in (
            "/profile interests open source, hardware",
            "/profile skills Java, Python",
            "/profile goals open source",
            "/profile preferences remote",
            "/profile availability weekends",
        ):
            self.assertIn("updated", self.send(command))
        self.assertEqual(self.feed.calls, 0)
        self.assertEqual(self.store.history(), [])
        self.make_bot()
        self.assertIn("Skills: java, python", self.send("/profile"))
        self.assertIn("Availability: weekends", self.send("/profile"))
        self.assertIn("updated", self.send("/profile skills clear"))
        self.assertIn("Skills: not set", self.send("/profile"))
        self.assertIn("profile cleared", self.send("/profile reset confirm"))
        self.assertEqual(self.profile.values(), {})

    def test_feed_order_reasons_and_feedback(self):
        fallback = self.send("/opportunities")
        self.assertLess(fallback.index("Hardware design"), fallback.index("Python sprint"))
        self.assertNotIn("Why shown:", fallback)
        self.send("/profile skills Python")
        self.send("/profile goals open source")
        reply = self.send("/opportunities")
        self.assertLess(reply.index("Python sprint"), reply.index("Hardware design"))
        self.assertIn("Why shown: skills: python; goals: open source.", reply)
        self.assertIn(f"ID: {B}", reply)
        self.assertEqual(self.profile.feedback(), {})  # No inference from views or ignores.
        self.assertIn("saved", self.send(f"/opportunity_save {A}"))
        self.assertIn("dismissed", self.send(f"/opportunity_dismiss {B}"))
        reply = self.send("/opportunities")
        self.assertNotIn("Python sprint", reply)
        self.assertIn("Why shown: you saved this.", reply)
        self.assertLess(reply.index("Hardware design"), reply.index("Open hardware"))
        self.assertIn(f"Dismissed · {B}", self.send("/opportunity_feedback"))
        self.send(f"/opportunity_feedback clear {B}")
        self.assertIn("Python sprint", self.send("/opportunities"))

    def test_availability_uses_local_event_start_and_not_deadline(self):
        self.feed.records = [
            record(A, "Friday event", starts="2027-01-22T10:00:00+05:30"),
            record(B, "Saturday in India", starts="2027-01-22T20:00:00Z"),
            record(C, "No event time"),
        ]
        self.send("/profile availability weekends")
        rows = self.bot.alerts.opportunity_candidates(require_deadline=True)
        self.assertEqual([row["id"] for row, _ in rows], [B, C, A])
        self.assertIn("fits your weekends availability", rows[0][1])
        self.assertNotIn("availability", rows[1][1])
        self.assertIn("outside your weekends availability", rows[2][1])

    def test_invalid_input_is_clear_and_feedback_is_bounded(self):
        self.assertIn("Availability must", self.send("/profile availability 10pm"))
        self.assertIn("out of the opportunity profile", self.send("/profile interests password"))
        self.assertIn("24-character", self.send("/opportunity_save wrong"))
        for n in range(MAX_FEEDBACK+2):
            self.profile.set_feedback(f"{n:024x}", "saved")
        self.assertEqual(len(self.profile.feedback()), MAX_FEEDBACK)
        self.assertIsNone(self.profile.feedback_status("0"*24))
        self.assertEqual(self.profile.feedback_status(f"{MAX_FEEDBACK+1:024x}"), "saved")
        self.assertIn("feedback cleared", self.send("/opportunity_feedback reset confirm"))
        self.assertEqual(self.profile.feedback(), {})
