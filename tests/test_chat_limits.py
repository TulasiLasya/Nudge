"""Credential-free assertions for the Gemini request budget and offline fallback."""
import tempfile
import unittest
from pathlib import Path

from nudge.__main__ import config
from nudge.agent import Agent, ChatLimits
from nudge.gemini import ProviderError
from nudge.store import Store


class Provider:
    def __init__(self, answer="Gemini mock"):
        self.answer = answer
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"candidates":[{"content":{"parts":[{"text":self.answer}]}}]}


def snippets(request):
    return [entry["parts"][0]["text"] for entry in request["contents"]]


class ContextLimitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = Store(self.home/"nudge.db")

    def test_default_three_turns_only_if_memory_sharing_enabled(self):
        for idx in range(1, 6):
            self.store.remember_turn(f"History turn {idx}",f"Model answer {idx}")
        self.store.memory_save("I like short Java examples")
        p = Provider()
        Agent(self.store, p).chat("Java")
        self.assertEqual(snippets(p.requests[-1]),["Java"])
        Agent(self.store, p, share_context=True).chat("Java")
        data = snippets(p.requests[-1])
        self.assertEqual(data[:-1],["History turn 3","Model answer 3","History turn 4",
                                    "Model answer 4","History turn 5","Model answer 5"])
        self.assertTrue(data[-1].endswith("Current user message: Java"))
        self.assertIn("I like short Java examples",data[-1])
        self.assertEqual(p.requests[-1]["generationConfig"]["maxOutputTokens"],1024)

    def test_shared_char_budget_prioritizes_recent_history_and_preserves_own_turn(self):
        self.store.memory_save("I prefer Telugu examples")
        self.store.remember_turn("Old request " + "A"*500,"Old response " + "B"*500)
        self.store.remember_turn("Newest request " + "C"*500,"Newest response " + "D"*500)
        p = Provider()
        value = "తెలుగు  " + ("Explain examples. "*110)
        Agent(self.store,p,share_context=True,context_limits=ChatLimits(6,97,128)).chat(value)
        data = snippets(p.requests[-1])
        self.assertEqual(data[-1],value)
        self.assertEqual(len(data),3)
        self.assertTrue(data[0].startswith("Newest request"))
        self.assertTrue(data[1].startswith("Newest response"))
        self.assertLessEqual(sum(map(len,data[:-1])),97)
        self.assertEqual(p.requests[-1]["generationConfig"]["maxOutputTokens"],128)

    def test_memory_wrapping_counts_towards_supplemental_budget(self):
        literal = 'Java with a literal quote " and slash \\'
        self.store.memory_save(literal)
        p = Provider()
        current = "Java please"
        for budget in (30,80,135):
            with self.subTest(chars=budget):
                Agent(self.store,p,share_context=True,context_limits=ChatLimits(0,budget,256)).chat(current)
                (combined,) = snippets(p.requests[-1])
                self.assertTrue(combined.endswith(current))
                self.assertLessEqual(len(combined)-len(current),budget)
        self.assertIn("and slash",combined)

    def test_zero_saved_context_never_even_reads_history_or_memories(self):
        class Gap:
            def __getattr__(self,name):
                if name in ("history","memories"):
                    raise AssertionError("no saved context lookup was requested")
                raise AttributeError(name)
        p = Provider()
        agent = Agent(Gap(),p,share_context=True,context_limits=ChatLimits(6,0,64))
        self.assertEqual(agent.chat_contents("Full question")[0]["parts"][0]["text"],"Full question")
        self.assertEqual(p.requests,[])

    def test_model_output_character_cap_applies_even_if_provider_ignores_limit(self):
        p = Provider("a"*10000)
        answer = Agent(self.store,p,context_limits=ChatLimits(0,0,64)).chat("Explain why")
        self.assertEqual(len(answer),2400)
        self.assertEqual(p.requests[0]["generationConfig"]["maxOutputTokens"],64)

    def test_environment_overrides_config_and_values_fail_closed(self):
        dotenv = self.home/".env"
        dotenv.write_text("NUDGE_GEMINI_HISTORY_TURNS=4\nNUDGE_GEMINI_MAX_OUTPUT_TOKENS=128\n")
        conf = config(dotenv,{"NUDGE_GEMINI_HISTORY_TURNS":"2","NUDGE_GEMINI_CONTEXT_CHARS":"0"})
        self.assertEqual(ChatLimits.from_config(conf),ChatLimits(2,0,128))
        for key,val in (("NUDGE_GEMINI_HISTORY_TURNS","7"),("NUDGE_GEMINI_CONTEXT_CHARS","8001"),
                        ("NUDGE_GEMINI_MAX_OUTPUT_TOKENS","63"),("NUDGE_GEMINI_HISTORY_TURNS","x")):
            with self.subTest(key=key,val=val), self.assertRaisesRegex(ValueError,key):
                ChatLimits.from_config({key:val})

    def test_quota_failure_is_explicit_no_retry_and_local_actions_keep_working(self):
        p = Provider(ProviderError("Gemini rate limit reached."))
        bot = Agent(self.store,p)
        text = bot.handle(self.store.owner,"Add a task to revise graphs")
        self.assertIn("Gemini rate limit reached.",text)
        self.assertIn("Local commands still work",text)
        self.assertEqual(len(p.requests),1)
        self.assertEqual(self.store.actions("task"),[])
        self.assertEqual(self.store.history(),[])
        self.assertIn("saved.",bot.handle(self.store.owner,"/task Revise graphs"))
        self.assertEqual(len(p.requests),1)
