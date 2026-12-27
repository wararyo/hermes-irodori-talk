import json
import re
import unittest

from server.brain import WATCH, Brain
from server.config import load, load_prompts
from server.text import ReplyParser
from tests.test_brain import FakeShim, NOISE


class PromptContractTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load(env={})
        self.cfg.persona.prompt = "テスト用の人格"
        self.prompts = load_prompts(self.cfg.persona)

    def test_turn_tags_and_non_speaking_outputs(self):
        turn = self.prompts["turn"]
        self.assertEqual(re.findall(r"^- \[([A-Z])\] ", turn.split("出力ルール:")[0], re.M), list("WBSI"))
        self.assertRegex(turn, r"\[W\] と \[I\] はタグだけ")
        self.assertNotIn("トーンタグ", turn)

    def test_turn_examples_use_quoted_backchannel_and_reply(self):
        turn = self.prompts["turn"]
        for tag in "BS":
            with self.subTest(tag=tag):
                body = re.search(rf"\[{tag}\]「([^」]+)」", turn)
                self.assertIsNotNone(body)
                self.assertNotRegex(body[1], r"^[\[<]")
        self.assertIn("「こんばんは」には「こんばんは！」", turn)
        self.assertIn("「おはよう」には「おはようございます！」", turn)
        self.assertIn("「こんにちは」には「こんにちは！」", turn)

    def test_brain_adds_persona_once_and_delegation_only_when_enabled(self):
        for delegate in (False, True):
            with self.subTest(delegate=delegate):
                shim = FakeShim()
                Brain(shim, self.cfg.model, self.prompts, delegate=delegate)
                parts = [self.cfg.persona.prompt, self.prompts["turn"]]
                if delegate:
                    parts.append(self.prompts["delegate"])
                system = "\n\n".join(parts)
                self.assertEqual(shim.text(), f"<|turn>system\n{system}<turn|>\n")
                self.assertEqual(shim.text().count(self.cfg.persona.prompt), 1)
                self.assertNotIn("{persona_prompt}", shim.text())
                self.assertEqual(shim.text(WATCH), f"<|turn>system\n{self.prompts['overlap']}<turn|>\n")

    def test_watch_prompt_requests_tags_without_generated_text(self):
        watch = self.prompts["overlap"]
        self.assertEqual(re.findall(r"^- \[([A-Z])\] ", watch, re.M), list("CHYT"))
        self.assertRegex(watch, r"タグだけを出力")
        self.assertNotRegex(watch, r"\[[CHYT]\]「|直後に「」で囲")

    def test_watch_scores_all_four_actions_without_sampling(self):
        shim = FakeShim("未使用")
        brain = Brain(shim, self.cfg.model, self.prompts)
        brain.watch_begin("済み", "予定")
        for tag, action in zip("CHYT", ("continue", "hold", "yield", "steer")):
            with self.subTest(tag=tag):
                shim.bias = {tag: 6.0}
                self.assertEqual(brain.watch_probe(NOISE).action, action)
                self.assertEqual(shim.script, list("未使用"))
                self.assertTrue(shim.text(WATCH).endswith("~~~~~~"))

    def test_bundled_delegation_examples_keep_spoken_filler_and_valid_call(self):
        examples = re.findall(
            r"\[S\]「([^\n<]+)<tool_call>([^\n]+?)</tool_call>」",
            self.prompts["delegate"],
        )
        self.assertTrue(examples)
        for spoken, raw in examples:
            with self.subTest(spoken=spoken, raw=raw):
                call = json.loads(raw)
                self.assertEqual(call["name"], "ask_hermes")
                self.assertEqual(set(call["arguments"]), {"request"})
                request = call["arguments"]["request"]
                self.assertIsInstance(request, str)
                self.assertTrue(request.strip())
                parser = ReplyParser()
                self.assertEqual(parser.feed(f"{spoken}<tool_call>"), spoken)
                self.assertEqual(parser.feed(f"{raw}</tool_call>」"), "")
                self.assertEqual(parser.calls, [{"name": "ask_hermes", "request": request}])
