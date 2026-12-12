import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update


class EditTaskTests(unittest.TestCase):
    def setUp(self):
        box=tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.now=NOW
        self.s=Store(Path(box.name)/"fixture.sqlite",clock=lambda:self.now)
        self.s.add_action("task","Do 10 aptitude questions")
        self.s.add_action("task","Read lab notes")
        self.model=Mock()
        self.model.generate.return_value={"candidates":[{"content":{"parts":[
            {"text":"Task #1 was updated to 15 aptitude questions."}]}}]}
        self.api=API()
        self.restart()
        self.inbox=0

    def restart(self):
        self.bot=Telegram(self.s,Agent(self.s,self.model),self.api,OWNER)

    def owner_rows(self):
        return {r["id"]:r for r in self.s.actions("task")}

    def text(self,value):
        self.inbox+=1
        return self.feed(update(value,self.inbox))

    def feed(self,event):
        self.bot.state.receive([event],self.bot.authorized)
        self.bot.cycle(False)
        return [r for method,r in self.api.calls if method=="sendMessage"][-1]

    def tap(self,callback,owner=OWNER):
        self.inbox+=1
        return self.feed({"update_id":self.inbox,"callback_query":{"id":str(self.inbox),
            "from":{"id":owner,"is_bot":False},"message":{"chat":{"id":OWNER,"type":"private"}},
            "data":callback}})

    def button(self,response,label):
        return next(b["callback_data"] for row in response["reply_markup"]["inline_keyboard"]
                    for b in row if b["text"]==label)

    def test_reported_sequence_keeps_task_two_and_never_calls_model(self):
        self.assertIn("Send the new title",self.text("/edit task 2")["text"])
        ambiguous=self.text("1")["text"]
        self.assertIn("task #2",ambiguous)
        self.assertIn("Nothing changed",ambiguous)
        self.assertNotIn("was updated",ambiguous)
        self.assertIn("Do 10 aptitude questions",self.text("/tasks")["text"])
        self.assertEqual(self.owner_rows()[2]["title"],"Read lab notes")
        self.model.generate.assert_not_called()
        draft=self.text("Do 15 aptitude questions on arrangements")
        self.assertIn("Review edit to task #2",draft["text"])
        self.assertEqual(self.owner_rows()[2]["title"],"Read lab notes")
        self.assertEqual(len(self.owner_rows()),2)
        button=self.button(draft,"Confirm update")
        self.tap(button,owner=999)
        self.assertEqual(self.owner_rows()[2]["title"],"Read lab notes")
        self.restart()
        saved=self.tap(button)["text"]
        self.assertIn("Task #2 updated",saved)
        self.assertIn("Do 15 aptitude",saved)
        self.assertIn("already confirmed",self.tap(button)["text"])
        tasks=self.text("/tasks")["text"]
        self.assertIn("Do 10 aptitude questions",tasks)
        self.assertIn("Do 15 aptitude questions on arrangements",tasks)
        self.assertNotIn("Read lab notes",tasks)
        self.model.generate.assert_not_called()

    def test_cancel_and_stale_proposal_keep_saved_data(self):
        a=self.text("/edit task 2 Review old report")
        b=self.text("Review new report")
        self.assertIn("no longer current",self.tap(self.button(a,"Confirm update"))["text"])
        self.assertIn("Cancelled edit",self.tap(self.button(b,"Cancel edit"))["text"])
        self.assertNotIn("Task #2 updated",self.tap(self.button(b,"Confirm update"))["text"])
        self.assertEqual(self.owner_rows()[2]["title"],"Read lab notes")

    def test_stale_database_snapshot_is_not_overwritten(self):
        card=self.text("/edit task 2 Review new report")
        self.s.edit_action("task",2,title="Updated from the terminal")
        msg=self.tap(self.button(card,"Confirm update"))["text"]
        self.assertIn("changed since",msg)
        self.assertEqual(self.owner_rows()[2]["title"],"Updated from the terminal")
        self.assertNotIn("Task #2 updated",msg)

    def test_success_requires_database_readback_and_rolls_back_mismatch(self):
        with self.s.db() as db:
            db.execute("CREATE TRIGGER restore_title AFTER UPDATE OF title ON actions "
                       "BEGIN UPDATE actions SET title=old.title WHERE id=old.id; END")
        card=self.text("/edit task 2 New report | 2026-12-20T12:15")
        msg=self.tap(self.button(card,"Confirm update"))["text"]
        self.assertIn("couldn’t verify",msg)
        self.assertNotIn("Task #2 updated",msg)
        self.assertEqual(self.owner_rows()[2]["title"],"Read lab notes")
        self.assertIsNone(self.owner_rows()[2]["due"])

    def test_gemini_prose_claim_is_not_forwarded_as_a_confirmation(self):
        msg=self.text("1")["text"]
        self.assertIn("haven’t changed",msg)
        self.assertNotIn("Task #1 was updated",msg)
        self.assertEqual(self.owner_rows()[1]["title"],"Do 10 aptitude questions")
        self.model.generate.assert_called_once()

    def test_independent_title_edit_preserves_due_date(self):
        due=NOW+7200
        self.s.edit_action("task",2,due=due)
        reply=self.text("/edit task 2")
        self.assertIn("Editing task #2",reply["text"])
        reply=self.text("Review lab notes")
        self.tap(self.button(reply,"Confirm update"))
        self.assertEqual(self.owner_rows()[2]["due"],due)
