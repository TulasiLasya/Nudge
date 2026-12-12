import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nudge.agent import Agent
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.telegram_cards import saved
from test_telegram import API, OWNER, update


class TaskReminderPresentationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/"records.sqlite"
        self.now = datetime(2027,1,4,5,tzinfo=timezone.utc).timestamp()
        self.store = Store(self.db,clock=lambda:self.now)
        self.api = API()
        self.bot = Telegram(self.store,Agent(self.store),self.api,OWNER)

    def command(self, text, uid=1):
        before = len(self.api.calls)
        self.bot.state.receive([update(text,n=uid)],self.bot.authorized)
        self.bot.cycle(False)
        return next(p for m,p in self.api.calls[before:] if m=="sendMessage")

    def test_reminder_page_separates_active_from_recent_history(self):
        fired = self.store.add_reminder("Already triggered",self.now+60)
        self.now += 61
        self.store.claim_due()
        cancelled = self.store.add_reminder("Cancelled plan",self.now+120)
        self.store.cancel_reminder(cancelled)
        active = self.store.add_reminder("Read course notes",self.now+2*3600,"weekly")
        other = Store(self.db,owner="different owner",clock=lambda:self.now)
        hidden = other.add_reminder("Different owner secret",self.now+60)

        card = self.command("/reminders")
        text = card["text"]
        self.assertLess(text.index("Active reminders"),text.index("Read course notes"))
        self.assertLess(text.index("Read course notes"),text.index("Past or cancelled"))
        self.assertLess(text.index("Cancelled plan"),text.index("Already triggered"))
        self.assertIn(f"#{active} · Active · weekly",text)
        self.assertIn(f"#{fired} · Triggered · once",text)
        self.assertIn(f"#{cancelled} · Cancelled · once",text)
        self.assertNotIn("Different owner secret",text)
        keys = card["reply_markup"]["inline_keyboard"]
        self.assertEqual(keys[0][0]["callback_data"],f"v1:r:v:{active}")
        self.assertNotIn(f"v1:r:v:{hidden}",str(keys))

    def test_terminal_only_history_never_looks_active(self):
        ident = self.store.add_reminder("Don't send this again",self.now+3600)
        self.store.cancel_reminder(ident)
        text = self.command("/reminders")["text"]
        self.assertIn("No active reminders.",text)
        self.assertIn("Past or cancelled",text)
        self.assertNotIn("Next due:",text)
        self.assertIn("Last scheduled:",text)

    def test_task_list_shows_completed_separately_and_stays_plain_text(self):
        title = "Use <stdin> & [args] literally"
        self.store.add_action("task",title,self.now-90)
        done = self.store.add_action("task","Finished exercise")
        self.store.edit_action("task",done,status="done")
        card = self.command("/tasks")
        text = card["text"]
        self.assertIn("📋 Tasks · page 1/1",text)
        self.assertLess(text.index("To do"),text.index(title))
        self.assertLess(text.index("Done or archived"),text.index("Finished exercise"))
        self.assertIn("(overdue)",text)
        self.assertNotIn("parse_mode",card)

    def test_saved_card_formats_persisted_fields_and_never_creates_a_record(self):
        due = self.now+1800
        _, task, _ = saved(self.bot,"task",9,"Read DAA",due)[0]
        _, reminder, _ = saved(self.bot,"reminder",10,"Back up files",due,repeat="daily")[0]
        self.assertIn("Task #9 saved\n\nRead DAA",task["text"])
        self.assertIn("Due: Mon, 04 Jan 2027 at 11:00 IST",task["text"])
        self.assertIn("Reminder #10 saved\n\nBack up files",reminder["text"])
        self.assertIn("Repeat: daily",reminder["text"])
        self.assertEqual(reminder["reply_markup"]["inline_keyboard"][0][0]["callback_data"],"v1:r:v:10")
        self.assertEqual(self.store.actions("task"),[])
        self.assertEqual(self.store.reminders(),[])
