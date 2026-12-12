import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from nudge.__main__ import config
from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.discovery import ATOM, FOSS_EVENTS, FOSS_TIMELINE, explicit_deadline
from nudge.opportunities import OpportunityFeed
from nudge.store import Store
from nudge.telegram import Telegram
from test_opportunities import Response
from test_telegram import API, OWNER, update

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
DEADLINE = "2027-01-02T12:00+05:30"
PAST = "2026-12-01T09:00:00+05:30"
FUTURE = "2027-01-07T09:00:00+05:30"


def atom_fixture(*entries):
    def add(parent, tag, text, **attrs):
        child = ET.SubElement(parent, ATOM + tag, **attrs)
        child.text = text
        return child
    root = ET.Element(ATOM + "feed")
    add(root, "id", FOSS_EVENTS)
    for title, path, begins, content in entries:
        entry = add(root, "entry", None)
        add(entry, "title", title)
        add(entry, "link", None, rel="alternate", href=path)
        add(entry, "published", begins)
        add(entry, "category", None, term="Hackathon")
        add(entry, "content", content, type="html")
    return ET.tostring(root, encoding="utf-8")


DEADLINED = ("Kerala Student Hack | Venue name", "https://fossunited.org/c/kochi/hack",
             FUTURE, f"<p>Location: Kochi, Kerala</p><p><b>Registration deadline:</b> {DEADLINE}</p>")
TENTATIVE = ("FOSS Meetup", "https://organizer.example.org/meetup",
             FUTURE, "<p>Location: Kerala</p><p>Starts 7 January 2027 at 09:00 IST</p>")


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        # The CLI imports its runtime loader at invocation. Give that entry
        # point a real, isolated config instead of reading the checkout.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        private_fixture = Path(temp.name) / ".env"
        loader = patch("nudge.__main__.config",
                       side_effect=lambda: config(dotenv=private_fixture, environ={}))
        loader.start()
        self.addCleanup(loader.stop)

    def make_feed(self, *entries, **options):
        opener = Mock()
        opener.open.return_value = Response(FOSS_EVENTS, atom_fixture(*entries))
        return OpportunityFeed(discovery=True, opener=opener, **options), opener

    def test_deadline_accepts_explicit_offsets_and_named_indian_timestamp(self):
        expected = "2027-01-02T06:30:00+00:00"
        self.assertEqual(explicit_deadline("Applications close by " + DEADLINE).isoformat(), expected)
        self.assertEqual(explicit_deadline("Registration deadline: 2 January 2027, 12:00 PM IST",
                                           indian_feed=True).isoformat(), expected)

    def test_deadline_does_not_guess_or_accept_conflicting_dates(self):
        for line in [
            "Event start: " + DEADLINE, "Registration deadline: 01/02/2027",
            "Applications close tomorrow", "Applications close by 2 January 2027, 12:00 PM IST",
            "Tentative registration deadline: " + DEADLINE,
            "Registration deadline: " + DEADLINE + " or 2027-01-03T12:00Z",
            "Registration deadline: " + DEADLINE + "\nApplications close by 2027-01-03T12:00Z",
            "Registration deadline: 31 February 2027 at 12:00 UTC",
        ]:
            with self.subTest(line=line):
                self.assertIsNone(explicit_deadline(line))

    def test_default_is_no_network_and_config_keys_are_loaded(self):
        opener = Mock()
        opener.open.side_effect = AssertionError("Default discovery must not attempt network access.")
        with tempfile.TemporaryDirectory() as directory:
            missing_dotenv = Path(directory) / ".env"
            inactive = OpportunityFeed.from_config(config(dotenv=missing_dotenv, environ={}), opener=opener)
            self.assertEqual(inactive.fetch(NOW), [])
            opener.open.assert_not_called()
            conf = config(dotenv=missing_dotenv,
                          environ={"NUDGE_DISCOVERY_FOSS":"1", "NUDGE_OPPORTUNITY_TOPICS":"Kerala"})
            self.assertEqual(OpportunityFeed.from_config(conf).feeds, (FOSS_EVENTS,))

    def test_dotenv_and_environment_inputs_are_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            dotenv = Path(directory) / ".env"
            dotenv.write_text("NUDGE_DISCOVERY_FOSS=1\nNUDGE_DISCOVERY_SOURCES=gsoc\n", encoding="utf-8")
            # An empty injected environment still allows the selected file to supply values.
            self.assertEqual(len(OpportunityFeed.from_config(config(dotenv=dotenv, environ={})).feeds), 2)
            # Explicit environment values take precedence over the selected file.
            override = {"NUDGE_DISCOVERY_FOSS":"0", "NUDGE_DISCOVERY_SOURCES":""}
            self.assertEqual(OpportunityFeed.from_config(config(dotenv=dotenv, environ=override)).feeds, ())

    def test_cache_filters_past_and_distinguishes_start_from_deadline(self):
        feed, opener = self.make_feed(DEADLINED, TENTATIVE, ("Expired", TENTATIVE[1], PAST, ""))
        items = feed.fetch(NOW)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["deadline"], "2027-01-02T06:30:00+00:00")
        self.assertIsNone(items[1]["deadline"])
        self.assertEqual(items[1]["url"], FOSS_TIMELINE)
        self.assertNotIn("organizer.example", items[1]["evidence_url"])
        self.assertEqual(feed.fetch(datetime.fromisoformat("2027-01-04T00:00:00+00:00"))[0]["deadline"], None)
        opener.open.assert_called_once()
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, FOSS_EVENTS)
        self.assertIsNone(req.get_header("Authorization"))

    def test_filters_on_whole_words_and_rejects_bad_xml(self):
        feed, _ = self.make_feed(DEADLINED, TENTATIVE, topics=("Kochi", "machine learning"))
        self.assertEqual([r["title"] for r in feed.fetch(NOW)], ["Kerala Student Hack"])
        feed, _ = self.make_feed(DEADLINED, TENTATIVE, topics=("ochi",))
        self.assertEqual(feed.fetch(NOW), [])
        opener = Mock()
        opener.open.return_value = Response(FOSS_EVENTS, b"<!DOCTYPE feed [<!ENTITY value 'x'>]><feed/>")
        feed = OpportunityFeed(discovery=True, opener=opener)
        self.assertEqual(feed.fetch(NOW), [])
        self.assertEqual(feed.errors, 1)

    def setup_bot(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.now = NOW.timestamp()
        store = Store(Path(temporary.name)/"test.db", clock=lambda: self.now)
        api = API()
        bot = Telegram(store, Agent(store), api, OWNER)
        return bot, api

    def test_private_telegram_command_and_push_filter_and_dedupe(self):
        feed, opener = self.make_feed(DEADLINED, TENTATIVE)
        bot, api = self.setup_bot()
        bot.alerts = Alerts(bot, None, feed, interval=900)
        bot.state.receive([update(n=1, text="/opportunities")], bot.authorized, False)
        bot.cycle(False)
        sent = [payload["text"] for method, payload in api.calls if method == "sendMessage"]
        self.assertEqual(len(sent), 1)
        self.assertIn("No explicit registration deadline found", sent[0])
        self.assertIn("Listed deadline:", sent[0])
        self.assertNotIn("organizer.example", sent[0])
        bot.alerts.scan("opportunities")
        bot.deliver()
        self.now += 901
        bot.alerts.scan("opportunities")
        bot.deliver()
        sent = [payload["text"] for method, payload in api.calls if method == "sendMessage"]
        self.assertEqual(len(sent), 2)
        self.assertIn("Kerala Student Hack", sent[-1])
        self.assertNotIn("FOSS Meetup", sent[-1])
        opener.open.assert_called_once()

    def test_email_hint_links_exact_local_task_without_exposing_snippet_or_extra_fetch(self):
        bot, api = self.setup_bot()
        connector = Mock()
        title = "Kerala Student Hack"
        bot.store.add_action("task", title)
        first = {"id":"1", "title":"Baseline", "when":"today", "url":"", "detail":"",
                 "highlight": True}
        second = {**first, "id":"2", "title":title,
                  "detail":f"Registration deadline: {DEADLINE}\nPrivate text stays local."}
        connector.fetch.side_effect = [[first], [first, second]]
        bot.alerts = Alerts(bot, connector, None, ("gmail",), 900, deadline_hints=True)
        bot.alerts.scan("gmail")
        self.now += 901
        bot.alerts.scan("gmail")
        bot.deliver()
        messages = [payload["text"] for method, payload in api.calls if method == "sendMessage"]
        self.assertEqual(len(messages), 1)
        self.assertIn("Possible email deadline:", messages[0])
        self.assertIn("An open Nudge task has the same title", messages[0])
        self.assertNotIn("Private text stays local", messages[0])
        self.assertEqual(connector.fetch.call_count, 2)

    def test_owner_topic_override_is_local_persistent_and_revertible(self):
        feed, opener = self.make_feed(DEADLINED, TENTATIVE, topics=("Kochi",))
        bot, api = self.setup_bot()
        bot.alerts=Alerts(bot,None,feed)
        bot.state.receive([update(n=1,text="/opportunity_topics unmatched",owner=OWNER+1)],bot.authorized)
        bot.cycle(False)
        self.assertIsNone(bot.state.get("opportunity-topics"))
        def command(worker, text):
            return "".join(data["text"] for _,data,_ in worker.message({"text":text}))
        self.assertIn("foss meetup",command(bot,"/opportunity_topics FOSS Meetup"))
        opener.open.assert_not_called()
        restarted=Telegram(bot.store, Agent(bot.store),api,OWNER)
        restarted.alerts=Alerts(restarted,None,feed)
        self.assertIn("FOSS Meetup",command(restarted,"/opportunities"))
        self.assertNotIn("Kerala Student Hack",command(restarted,"/opportunities"))
        command(restarted,"/opportunity_topics all")
        self.assertIn("Kerala Student Hack",command(restarted,"/opportunities"))
        command(restarted,"/opportunity_topics reset")
        self.assertNotIn("FOSS Meetup",command(restarted,"/opportunities"))
        opener.open.assert_called_once()

    def test_discovery_probe_distinguishes_empty_success_from_source_failure(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from nudge.opportunities import main
        feed, opener = self.make_feed()
        with patch.object(OpportunityFeed,"from_config",return_value=feed):
            result=StringIO()
            with redirect_stdout(result):
                self.assertEqual(main([]),0)
            self.assertIn("1/1; upcoming records: 0",result.getvalue())
        feed, opener = self.make_feed()
        opener.open.side_effect=TimeoutError()
        with patch.object(OpportunityFeed,"from_config",return_value=feed):
            result=StringIO()
            with redirect_stdout(result):
                self.assertEqual(main([]),1)
            self.assertIn("0/1",result.getvalue())

    def test_discovery_probe_per_source_omits_manifest_urls(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from nudge.opportunities import main
        opener=Mock()
        opener.open.side_effect=[TimeoutError(),Response(FOSS_EVENTS,atom_fixture())]
        feed=OpportunityFeed(feeds=("https://public-data.example.org/path-not-for-output",),
                             discovery=True,opener=opener)
        with patch.object(OpportunityFeed,"from_config",return_value=feed), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["--details"]),1)
        report=out.getvalue()
        self.assertIn("manifest 1: could not check",report)
        self.assertIn("foss: parsed; 0 upcoming records",report)
        self.assertNotIn("path-not-for-output",report)
