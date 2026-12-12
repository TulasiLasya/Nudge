import tempfile
import unittest
from pathlib import Path

from nudge.agent import Agent
from nudge.connectors import ConnectorError
from nudge.review import deadline_hint, provider_link
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update


class NoModel:
    def generate(self, _):
        raise AssertionError("Cross-app review must not use the model")


class Preview:
    def __init__(self, data=()):
        self.data = dict(data)
        self.calls = []

    def fetch(self, source):
        self.calls.append(source)
        value = self.data[source]
        if isinstance(value, Exception):
            raise value
        return value


def item(ident="1", title="", detail="", url="", when="", highlight=False):
    return dict(id=ident, title=title, detail=detail, url=url, when=when, highlight=highlight)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "db.sqlite3", clock=lambda: NOW)
        self.bot = Telegram(self.store, Agent(self.store, NoModel()), API(), OWNER)
        self.connector = Preview()
        self.bot.connectors = self.connector

    def result(self, text):
        return "".join(payload["text"] for _, payload, _ in self.bot.message({"text": text}))

    def test_local_only_and_ordinary_help_make_no_connector_calls(self):
        self.store.add_action("task","Review graph practice",NOW + 3600)
        self.assertIn("Review graph practice", self.result("/review"))
        self.assertIn("Local only", self.result("/deadlines"))
        self.assertIn("/review", self.result("/help"))
        self.assertIn("up to two", self.result("/review gmail calendar github"))
        self.assertIn("up to two", self.result("/review gmail gmail"))
        self.assertIn("up to two", self.result("/review https://example.org"))
        self.assertEqual(self.connector.calls, [])

    def test_requested_sources_and_only_open_tasks_are_related(self):
        self.store.add_action("task","Submit Operating Systems project", NOW + 3600)
        done_id = self.store.add_action("task","Submit Discrete Mathematics project", NOW + 1800)
        self.store.edit_action("task", done_id, status="done")
        self.connector.data.update(gmail=[
            item("match", "Operating Systems project", "Deadline: 17 December 2026",
                 "https://mail.google.com/mail/u/0/#inbox/abc", "2026-12-12"),
            item("done", "Discrete Mathematics hand-in", "Submit by 2026-12-18"),
        ], outlook=ConnectorError("private upstream error details"))
        prior = self.store.actions("task")
        response = self.result("/review Gmail outlook")
        self.assertEqual(self.connector.calls, ["gmail","outlook"])
        self.assertIn("2026-12-17 (verify)", response)
        self.assertIn("Possible match: local task #1", response)
        self.assertIn("https://mail.google.com/mail/u/0/#inbox/abc", response)
        self.assertIn("Could not check: Outlook", response)
        self.assertNotIn("private upstream error", response)
        self.assertNotIn(f"Possible match: local task #{done_id}", response)
        self.assertEqual(prior, self.store.actions("task"))
        self.assertEqual([], self.store.reminders())

    def test_does_not_treat_inbound_event_metadata_as_deadline(self):
        self.connector.data.update(gmail=[
            item("receipt", "Important update", "Bring details tomorrow.", when="2026-12-12", highlight=True),
        ], calendar=[
            item("session", "Academic seminar", when="2026-12-14T11:00+05:30", highlight=True),
        ])
        response = self.result("/review gmail calendar")
        self.assertNotIn("near deadline wording", response)
        self.assertNotIn("2026-12-14", response)
        self.assertIn("No clear deadline in this preview", response)

    def test_no_unauthorized_trigger_through_runtime(self):
        self.bot.state.receive([update("/review gmail", owner=999)], self.bot.authorized, True)
        self.bot.cycle(False)
        self.assertEqual(self.connector.calls, [])

    def test_limits_and_unverified_embedded_link(self):
        self.connector.data["drive"] = [
            item(str(i), "File " + str(i) + " https://example.org/login",
                 "Due date: December 17, 2026", "https://docs.google.com/url?to=https://example.org")
            for i in range(25)
        ]
        response = self.result("/review drive")
        self.assertEqual(response.count("Drive · File"), 4)
        self.assertNotIn("https://example.org", response)
        self.assertIn("Open the original in Drive", response)

    def test_equal_match_scores_return_no_arbitrary_task(self):
        self.store.add_action("task","Operating Systems homework")
        self.store.add_action("task","Operating Systems reading")
        self.connector.data["gmail"] = [item("c","Operating Systems", "Due 2026-12-17")]
        self.assertNotIn("Possible match", self.result("/review gmail"))


class Hints(unittest.TestCase):
    def test_explicit_iso_and_both_named_orderings(self):
        for phrase in ("Due by 2026-12-18", "Submit by 18th Dec, 2026",
                       "Deadline is December 18, 2026", "Application close by 18 December 2026"):
            with self.subTest(phrase=phrase):
                end, _ = deadline_hint("",phrase)
                self.assertIsNotNone(end)
                self.assertEqual(end.isoformat(), "2026-12-18")

    def test_no_hints_for_ambiguous_missing_year_or_disclaimed_dates(self):
        for phrase in ("Today", "Deadline next Monday", "Deadline: 12/07/2026", "Deadline: 2026-12-00",
                       "Deadline: December 18", "Deadline: 2026-12-18 or 2026-12-19",
                       "Previous deadline was 2026-12-18", "Deadline: 2026-12-18 (tentative)",
                       "Deadline: 2026-12-18. We extended it to 2026-12-21",
                       "Deadline: 2026-12-18. Instead check tomorrow"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(deadline_hint("",phrase)[0])

    def test_source_link_must_match_own_provider_resource(self):
        self.assertTrue(provider_link("github","https://github.com/frappe/frappe-ui/pull/5"))
        self.assertFalse(provider_link("gmail","https://github.com/frappe/frappe-ui/pull/5"))
        self.assertFalse(provider_link("github","https://github.com/login?next=elsewhere"))
        self.assertFalse(provider_link("calendar","https://calendar.google.com:9999/calendar/event"))

class ReviewMemoryTests(unittest.TestCase):
    setUp = ReviewTests.setUp
    result = ReviewTests.result

    def test_explicitly_requested_local_match_without_note_in_response(self):
        text="Graph Complexity Research Circle"
        self.store.memory_save(text)
        self.connector.data["gmail"]=[item("read","Graph Complexity Research Circle","Unread private series")]
        self.assertNotIn("local saved memory",self.result("/review gmail"))
        answer=self.result("/review gmail --memory")
        self.assertIn("matches a local saved memory",answer)
        self.assertNotIn("Unread private series",answer)
        self.assertEqual(self.connector.calls,["gmail","gmail"])

class ComparisonTests(unittest.TestCase):
    setUp = ReviewTests.setUp
    result = ReviewTests.result

    def test_sources_disagree_without_changing_the_task(self):
        ident=self.store.add_action("task","Operating Systems Implementation",NOW + 3600)
        self.connector.data["gmail"]=[item("g","Operating Systems Implementation","Due 2026-12-17")]
        self.connector.data["outlook"]=[item("o","Operating Systems Implementation","Due 2026-12-18")]
        before=self.store.actions("task")
        result=self.result("/review gmail outlook")
        self.assertIn(f"Task #{ident}: previews mention different dates",result)
        self.assertIn("Gmail 2026-12-17, Outlook 2026-12-18",result)
        self.assertEqual(self.connector.calls,["gmail","outlook"])
        self.assertEqual(before,self.store.actions("task"))

    def test_agreeing_sources_can_differ_from_local_due_date(self):
        ident=self.store.add_action("task","Discrete Mathematics Assignment",NOW + 3600)
        for provider in ("gmail","outlook"):
            self.connector.data[provider]=[item("m","Discrete Mathematics Assignment","Due 2026-12-17")]
        result=self.result("/review gmail outlook")
        self.assertIn(f"Task #{ident}: the local due date is",result)
        self.assertNotIn("previews mention different dates",result)
