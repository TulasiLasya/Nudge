import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nudge.agent import Agent
from nudge.connectors import Connectors
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, OWNER

class AgendaConflicts(unittest.TestCase):
    def test_telegram_agenda_uses_existing_calendar_read_only_and_no_model(self):
        class Transport:
            calls = 0
            def open(self, request, timeout):
                self.calls += 1
                self.method = request.method
                def event(id, name, start, end, **fields):
                    return {"id":id, "summary":name, "start":{"dateTime":start},
                            "end":{"dateTime":end}, **fields}
                payload = {"items": [
                    event("busy", "Algorithms lecture", "2027-01-10T13:00:00+05:30", "2027-01-10T14:00:00+05:30"),
                    event("plain", "Free slot", "2027-01-10T14:00:00+05:30", "2027-01-10T16:00:00+05:30",
                          transparency="transparent"),
                    event("cancelled", "Cancelled class", "2027-01-10T14:00:00+05:30", "2027-01-10T16:00:00+05:30",
                          status="cancelled")]}
                return io.BytesIO(json.dumps(payload).encode())
        class UnexpectedModel:
            def generate(self, _):
                raise AssertionError("Agenda must not use a model")
        def ts(value):
            return datetime.fromisoformat("2027-01-10T"+value+":00+05:30").timestamp()
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/"db", clock=lambda:ts("12:00"))
            store.add_action("task", "Submit homework", ts("13:00"))
            store.add_action("task", "Read chapter", ts("14:00"))
            store.add_reminder("Revisit draft", ts("13:30"))
            api = API()
            bot = Telegram(store, Agent(store, UnexpectedModel()), api, OWNER)
            transport = Transport()
            bot.connectors = Connectors({}, opener=transport, tokens=lambda _: "fake",
                                        clock=lambda:datetime.fromtimestamp(store.clock(), timezone.utc))
            output = "".join(data["text"] for _,data,_ in bot.message({"text":"/agenda"}))
            self.assertIn("Local deadlines or reminders during busy calendar events", output)
            self.assertEqual(output.count("overlaps Algorithms lecture"), 2)
            self.assertNotIn("Cancelled class", output)
            self.assertNotIn("overlaps Free slot", output)
            self.assertEqual(transport.calls, 1)
            self.assertEqual(transport.method, "GET")
