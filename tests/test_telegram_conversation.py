import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nudge.agent import Agent
from nudge.store import Store
from nudge.telegram import Telegram
from test_telegram import API, NOW, OWNER, update


class ConversationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=NOW
        self.s=Store(Path(tmp.name)/"fixture.sqlite",clock=lambda:self.now)
        self.transport=API()
        self.model=Mock()
        self.model.generate.return_value={"candidates":[{"content":{"parts":[{"text":"An ordinary answer."}]}}]}
        self.restart()
        self.ident=0

    def restart(self):
        self.bot=Telegram(self.s,Agent(self.s,self.model),self.transport,OWNER)

    def replies(self):
        return [data for method,data in self.transport.calls if method=="sendMessage"]

    def send(self,text,**extras):
        self.ident+=1
        self.bot.state.receive([update(text,self.ident,**extras)],self.bot.authorized)
        self.bot.cycle(False)
        return self.replies()[-1]

    def tap(self,button,owner=OWNER):
        self.ident+=1
        event={"update_id":self.ident,"callback_query":{"id":str(self.ident),"from":{"id":owner,"is_bot":False},
                "message":{"chat":{"id":OWNER,"type":"private"}},"data":button}}
        self.bot.state.receive([event],self.bot.authorized)
        self.bot.cycle(False)
        return self.replies()[-1]

    @staticmethod
    def select(reply,label):
        return next(b["callback_data"] for row in reply["reply_markup"]["inline_keyboard"]
                    for b in row if b["text"]==label)

    def test_natural_task_followup_confirmation_is_local_atomic_and_idempotent(self):
        prompt=self.send("I have to do 10 aptitude questions on arrangements.")
        self.assertIn("Do 10 aptitude questions on arrangements",prompt["text"])
        self.assertEqual(self.s.actions("task"),[])
        old=self.select(prompt,"Save task")
        corrected=self.send("Actually, make it 15")
        new=self.select(corrected,"Save task")
        self.assertIn("Do 15 aptitude",corrected["text"])
        self.assertIn("no longer current",self.tap(old)["text"])
        self.tap(new,owner=999)
        self.assertEqual(self.s.actions("task"),[])
        self.restart()
        confirmed=self.tap(new)
        self.assertIn("15 aptitude questions",confirmed["text"])
        self.assertEqual(len(self.s.actions("task")),1)
        self.assertIn("already saved",self.tap(new)["text"])
        self.assertEqual(len(self.s.actions("task")),1)
        self.model.generate.assert_not_called()

    def test_reference_uses_a_visible_recent_title_and_exact_relative_time(self):
        proposed=self.send("I need to revise arrangements")
        self.tap(self.select(proposed,"Save task"))
        proposed=self.send("Remind me about that in 30 minutes")
        self.assertIn("Revise arrangements",proposed["text"])
        self.assertIn("When:",proposed["text"])
        self.assertEqual(self.s.reminders(),[])
        self.send("set it")
        [row]=self.s.reminders()
        self.assertEqual(row["title"],"Revise arrangements")
        self.assertEqual(row["next_due"],self.now+1800)
        self.model.generate.assert_not_called()

    def test_ambiguous_times_expired_buttons_and_unrelated_yes_are_safe(self):
        self.assertIn("When should I remind you",self.send("Remind me tomorrow at 6")["text"])
        self.assertEqual(self.s.reminders(),[])
        proposed=self.send("I have to read the course notes")
        self.send("How are you?")
        self.assertIn("earlier proposal",self.send("yes")["text"])
        self.assertEqual(self.s.actions("task"),[])
        self.now+=31*60
        self.assertIn("no longer current",self.tap(self.select(proposed,"Save task"))["text"])
        self.assertEqual(self.s.actions("task"),[])

    def test_forwarded_command_and_unsolicited_provider_tool_cannot_save(self):
        message=self.send("/task Untrusted forwarded command",forward_origin={"type":"hidden_user"})
        self.assertIn("forwarded",message["text"])
        self.model.generate.return_value={"candidates":[{"content":{"parts":[{"functionCall":
            {"name":"add_action","args":{"kind":"task","title":"unrequested mutation"}}}]}}]}
        reply=self.send("Can you help me think this through?")
        self.assertIn("Nothing was saved",reply["text"])
        self.assertEqual(self.s.actions("task"),[])
        self.assertNotIn("add_action",str(self.model.generate.call_args.args[0].get("tools")))

    def test_practice_choice_does_not_save_or_reuse_the_model_on_a_replayed_tap(self):
        proposed=self.send("I need to practice aptitude")
        button=self.select(proposed,"Help me practice")
        self.assertIn("No task was saved",self.tap(button)["text"])
        self.tap(button)
        self.assertEqual(self.s.actions("task"),[])
        self.model.generate.assert_called_once()

    def test_prompt_requires_a_title_or_recent_reference_when_missing(self):
        self.assertIn("What should I remind you about",self.send("Remind me in 20 minutes")["text"])
        self.assertIn("don’t have a recent item",self.send("Remind me about that in 20 minutes")["text"])
        self.assertEqual(self.s.reminders(),[])
        self.model.generate.assert_not_called()

    def test_slash_commands_show_saved_records_not_ambiguous_proposals(self):
        card=self.send("/task Read practice notes")
        self.assertIn("Task #1 saved",card["text"])
        self.assertIn("No due date",card["text"])
        self.assertTrue(self.select(card,"View task"))
        prompt=self.send("I have to revise stacks")
        self.send("/tasks")
        self.assertIn("earlier proposal",self.send("yes")["text"])
        self.assertEqual(len(self.s.actions("task")),1)
        confirmation=self.send("/in 30 Review stacks")
        self.assertIn("Reminder #1 saved",confirmation["text"])
        self.assertIn("Scheduled:",confirmation["text"])
        self.assertTrue(self.select(confirmation,"View reminder"))
        self.tap(self.select(prompt,"Save task"))
        self.assertEqual(len(self.s.actions("task")),2)
