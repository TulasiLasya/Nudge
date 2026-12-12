import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update


class ConversationFollowupsTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now=NOW
        self.store=Store(Path(temp.name)/"test.sqlite",clock=lambda:self.now)
        self.api=API()
        self.model=Mock()
        self.bot=Telegram(self.store,Agent(self.store,self.model),self.api,OWNER)
        self.bot.connectors=Mock()
        self.uid=0

    def run_event(self,event):
        start=len(self.api.calls)
        self.bot.state.receive([event],self.bot.authorized)
        self.bot.cycle(False)
        return next(payload for method,payload in self.api.calls[start:] if method=="sendMessage")

    def send(self,text):
        self.uid+=1
        return self.run_event(update(text,self.uid))

    def tap(self,data):
        self.uid+=1
        return self.run_event({"update_id":self.uid,"callback_query":{
            "id":str(self.uid),"data":data,"from":{"id":OWNER,"is_bot":False},
            "message":{"chat":{"id":OWNER,"type":"private"}}}})

    @staticmethod
    def select(payload,text):
        return next(btn["callback_data"] for row in payload["reply_markup"]["inline_keyboard"]
                    for btn in row if btn["text"]==text)

    def check_local(self):
        self.model.generate.assert_not_called()
        self.assertEqual(self.bot.connectors.mock_calls,[])
        self.assertEqual(self.store.history(),[])

    def test_remaining_tasks_and_next_task_read_existing_open_cards(self):
        first=self.store.add_action("task","Read the test notes",self.now+3600)
        done=self.store.add_action("task","Finished project")
        self.store.edit_action("task",done,status="done")
        for index in range(6):
            self.store.add_action("task",f"Exercise {index}")
        result=self.send("What do I still have to do?")
        self.assertIn("Open tasks",result["text"])
        self.assertIn("Read the test notes",result["text"])
        self.assertNotIn("Finished project",result["text"])
        self.assertNotIn("Exercise 5",result["text"])
        self.assertIn("All tasks for more",result["text"])
        self.assertEqual(self.select(result,f"View #{first}"),f"v1:t:v:{first}")
        next_task=self.send("What’s my next task?")
        self.assertIn("Read the test notes",next_task["text"])
        self.assertNotIn("Exercise 1",next_task["text"])
        history=self.tap(self.select(result,"All tasks"))["text"]
        self.assertIn("Tasks · page 1/2",history)
        self.check_local()

    def test_active_and_next_reminders_hide_cancelled_records(self):
        early=self.store.add_reminder("Revise the stack notes",self.now+60)
        later=self.store.add_reminder("Start report",self.now+180)
        cancelled=self.store.add_reminder("Don't show this as upcoming",self.now+600)
        self.store.cancel_reminder(cancelled)
        listed=self.send("Show my reminders")
        self.assertIn("Active reminders",listed["text"])
        self.assertIn("Revise the stack notes",listed["text"])
        self.assertIn("Start report",listed["text"])
        self.assertNotIn("Don't show this as upcoming",listed["text"])
        next_item=self.send("When’s my next reminder?")
        self.assertEqual(self.select(next_item,f"View #{early}"),f"v1:r:v:{early}")
        self.assertNotIn("Start report",next_item["text"])
        self.store.cancel_reminder(early)
        self.store.cancel_reminder(later)
        self.assertIn("No active reminders.",self.send("Do I have any reminders?")["text"])
        self.check_local()

    def test_list_turn_pauses_incidental_approval_and_abbreviated_revision(self):
        old=self.send("I have to solve 10 arrangement questions")
        self.send("Can you show me my tasks?")
        self.assertIn("earlier proposal",self.send("yes")["text"])
        explicit=self.send("Actually, make it 15")
        self.assertIn("change the task title to",explicit["text"])
        self.assertEqual(self.store.actions("task"),[])
        edited=self.send("Change the task title to solve 15 arrangement questions")
        self.assertIn("Nothing saved yet",edited["text"])
        self.assertIn("Solve 15",edited["text"])
        self.assertIn("no longer current",self.tap(self.select(old,"Save task"))["text"])
        self.tap(self.select(edited,"Save task"))
        self.assertEqual([r["title"] for r in self.store.actions("task")],
                         ["Solve 15 arrangement questions"])
        self.check_local()

    def test_title_change_keeps_time_and_time_change_requires_new_confirmation(self):
        original=self.send("Remind me in 30 minutes to skim chapter 2")
        self.now+=60
        new=self.send("Change the reminder title to review chapter 2")
        self.assertNotEqual(self.select(original,"Set reminder"),self.select(new,"Set reminder"))
        self.assertIn("Review chapter 2",new["text"])
        self.assertEqual(original["text"].split("When: ")[1],new["text"].split("When: ")[1])
        self.send("Show my reminders")
        self.assertIn("change the reminder time",self.send("Make it 10 minutes")["text"])
        timed=self.send("Change the reminder time to 20 minutes")
        self.assertIn("Nothing saved yet",timed["text"])
        self.assertEqual(self.store.reminders(),[])
        self.tap(self.select(timed,"Set reminder"))
        self.assertEqual(self.store.reminders()[0]["next_due"],self.now+20*60)
        self.check_local()

    def test_failed_correction_leaves_original_task_unconfirmed(self):
        self.send("Remind me in 30 minutes to check the notes")
        self.assertIn("between 1 minute and 7 days",self.send("Change the reminder time to 0 minutes")["text"])
        self.assertIn("earlier proposal",self.send("yes")["text"])
        self.assertEqual(self.store.reminders(),[])
        self.check_local()
