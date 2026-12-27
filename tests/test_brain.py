import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from server.brain import MAIN, WATCH, Brain

PROMPTS = {"persona": "人格", "turn": "規則", "delegate": "委譲", "overlap": "監視", "face": "表情", "photo": "写真の指示", "waiting": "（短く）"}
SYS = "<|turn>system\n人格\n\n規則\n\n委譲<turn|>\n"
NOISE = np.zeros(3840, np.float32)


class FakeShim:
    """KVの中身を文字のリストで持つ。音声1ステップは「~」6文字になる。"""

    def __init__(self, script="", limit=100000):
        self.kv, self.script, self.limit, self.bias, self.fresh = {0: [], 1: [], 2: []}, list(script), limit, {}, None

    def tokenize(self, text, special=True, bos=False):
        return [ord(c) for c in text]

    def piece(self, t):
        return chr(t).encode()

    def is_eog(self, t):
        return t == 0

    def clear(self):
        self.kv = {0: [], 1: [], 2: []}

    def rollback(self, seq, pos):
        assert pos <= len(self.kv[seq])
        del self.kv[seq][pos:]

    def decode(self, tokens, pos, seq, logits=False):
        assert pos == len(self.kv[seq]), "KVの末尾以外に書こうとした"
        self.kv[seq] += tokens
        self.fresh = seq if logits else None  # 候補は最後の計算の分しか残らない
        assert len(self.kv[seq]) <= self.limit
        return len(self.kv[seq])

    def logits(self, tokens):
        return [self.bias.get(chr(t), 0.0) for t in tokens]

    def sample(self, seq, *_):
        assert self.fresh == seq, "no logits available"
        return ord(self.script.pop(0)) if self.script else 0

    def sampler_reset(self, seq):
        pass

    def audio_begin(self, seq, pos, step, prefix):
        return self.decode(self.tokenize(prefix), pos, seq)

    def audio_push(self, seq, pcm, pos):
        return self.decode(self.tokenize("~~~~~~"), pos, seq), 6

    def audio_end(self, seq):
        pass

    def text(self, seq=MAIN):
        return "".join(map(chr, self.kv[seq]))


def make(script="", **kw):
    shim = FakeShim(script, **kw)
    return shim, Brain(shim, SimpleNamespace(temperature=0.35, top_k=24, max_tokens=320), PROMPTS)


HEARD = SYS + "<|turn>user\n<|audio>~~~~~~"
MODEL = "<audio|><turn|>\n<|turn>model\n<|channel>thought\n<channel|>[S]「"


class BrainTest(unittest.TestCase):
    def reply(self, b, *args):
        gen, out = b.begin_reply(*args), ""
        while (p := b.next_piece(gen)) is not None and p != "」":
            out += p
        return gen, out

    def test_probe_leaves_no_trace(self):
        k, b = make()
        k.bias = {"S": 5.0}
        p = b.probe(NOISE)
        self.assertGreater(p.s, 0.9)
        self.assertEqual(k.text(), HEARD)
        b.cancel_turn()
        self.assertEqual(k.text(), SYS)

    def test_reply_and_next_turn(self):
        k, b = make("こんにちは」")
        b.probe(NOISE)
        gen, out = self.reply(b)
        b.end_reply(gen, out)
        b.commit()
        self.assertEqual(k.text(), HEARD + MODEL + "こんにちは」<turn|>\n")
        self.assertEqual(b.history, [["（ユーザー発話）", "こんにちは"]])
        b.set_user_text(gen, "やあ")
        self.assertEqual(b.history[0][0], "やあ")
        b.probe(NOISE)
        self.assertTrue(k.text().endswith("こんにちは」<turn|>\n<|turn>user\n<|audio>~~~~~~"))

    def test_photo_reply_uses_words_and_leaves_no_instruction(self):
        k, b = make("写真、見てみますね！」")
        b.probe(NOISE)
        gen, out = b.begin_photo_reply("これ何？"), ""
        self.assertEqual(k.text(), SYS + "<|turn>user\n写真の指示\nこれ何？" + MODEL.removeprefix("<audio|>"))  # 音声は残らない
        while (p := b.next_piece(gen)) is not None and p != "」":
            out += p
        b.commit()
        b.end_reply(gen, out)
        kept = SYS + "<|turn>user\n（写真を1枚添付）これ何？" + MODEL.removeprefix("<audio|>") + "写真、見てみますね！」<turn|>\n"
        self.assertEqual((k.text(), b.pos), (kept, len(k.kv[MAIN])))
        self.assertEqual(b.history, [["（写真を1枚添付）これ何？", "写真、見てみますね！"]])
        k.script = list("はい」")
        b.probe(NOISE)  # 次の返答は、普段どおり
        gen, out = self.reply(b)
        b.end_reply(gen, out)
        self.assertEqual(k.text(), kept + "<|turn>user\n<|audio>~~~~~~" + MODEL + "はい」<turn|>\n")

    def test_waiting_note_is_not_kept(self):
        call = '<tool_call>{"name": "ask_hermes", "arguments": {"request": "日曜の天気"}}</tool_call>'
        for script, spoken in (("素敵ですね！」", "素敵ですね！"), (f"承知しました！{call}」", "承知しました！")):
            k, b = make(script)
            b.probe(NOISE)
            gen = b.begin_reply((), "", False, True)
            self.assertIn("（短く）", k.text())
            while b.next_piece(gen) is not None:
                pass
            b.commit()
            b.end_reply(gen, spoken)
            self.assertEqual((k.text(), b.pos), (HEARD + MODEL + script + "<turn|>\n", len(k.kv[MAIN])))
        k, b = make("素敵ですね！」")
        b.probe(NOISE)
        b.begin_reply((), "", False, True)
        b.reopen()
        self.assertEqual(k.text(), HEARD)

    def test_photo_reply_can_be_undone_or_interrupted(self):
        k, b = make("写真、見てみますね！」")
        b.probe(NOISE)
        b.begin_photo_reply("これ何？")
        b.reopen()
        self.assertEqual((k.text(), b.history, b.listening), (SYS, [], False))
        b.probe(NOISE)
        b.begin_photo_reply("これ何？")
        b.interrupt("写真")
        self.assertNotIn("写真の指示", k.text())
        self.assertIn("（写真を1枚添付）これ何？", k.text())

    def test_rewrite_removes_unspoken_text(self):
        k, b = make("寒いですね。何かご用？」")
        b.probe(NOISE)
        gen, out = self.reply(b)
        b.commit()
        b.end_reply(gen, "寒いですね。")
        b.rewrite(gen, "寒いですね。")
        self.assertEqual(k.text(), HEARD + MODEL + "寒いですね。」<turn|>\n")
        self.assertEqual(b.pos, len(k.kv[MAIN]))

    def test_nudge_continues_from_said(self):
        k, b = make("そうですか。何かご用？」")
        b.probe(NOISE)
        gen, _ = self.reply(b)
        k.script = list("つらいですね。」")
        self.assertTrue(b.nudge(gen, "そうですか。", "それは、"))
        out = ""
        while (p := b.next_piece(gen)) is not None and p != "」":
            out += p
        self.assertEqual(out, "つらいですね。")
        self.assertEqual(k.text(), HEARD + MODEL + "そうですか。それは、つらいですね。」")

    def test_unclosed_reply_gets_quote(self):
        k, b = make("はい")
        b.probe(NOISE)
        gen, out = self.reply(b)
        b.end_reply(gen, out)
        self.assertTrue(k.text().endswith("はい」<turn|>\n"))

    def test_draft_then_prefill(self):
        k, b = make("そうですね。続き")
        b.probe(NOISE)
        self.assertEqual(b.draft([]), ("そうですね。", False))
        self.assertEqual(k.text(), HEARD)
        k.script = list("いいですよ」")
        gen, out = self.reply(b, (), "そうですね。", False)
        self.assertEqual(out, "いいですよ")
        self.assertEqual(k.text(), HEARD + MODEL + "そうですね。いいですよ」")

    def test_reopen_even_after_generation_finished(self):
        k, b = make("はい」")
        b.probe(NOISE)
        gen, out = self.reply(b)
        b.end_reply(gen, out)
        b.reopen()
        self.assertEqual(k.text(), HEARD)
        self.assertEqual(b.history, [])
        b.probe(NOISE)
        self.assertEqual(k.text(), HEARD + "~~~~~~")

    def test_reopen_report(self):
        k, b = make("結果です」")
        b.begin_report("ask_hermes", "{}")
        b.reopen()
        self.assertEqual((k.text(), b.history), (SYS, []))

    def test_interrupt_keeps_only_spoken(self):
        k, b = make("今日は晴れで明日は雨です」")
        b.probe(NOISE)
        gen, _ = self.reply(b)
        b.commit()
        b.interrupt("今日は晴れ")
        self.assertIsNone(b.next_piece(gen))
        b.end_reply(gen, "x")  # 取り消し後に届いても何も起きない
        self.assertEqual(k.text(), HEARD + MODEL + "今日は晴れ…（相手が話し始めたため、ここで終了）」<turn|>\n")

    def test_interrupt_before_any_words_records_only_the_reason(self):
        k, b = make("今日は晴れで明日は雨です」")
        b.probe(NOISE)
        gen, _ = self.reply(b)
        b.interrupt("")
        self.assertIsNone(b.next_piece(gen))
        self.assertEqual(k.text(), HEARD + MODEL + "（相手が話し始めたため、ここで終了）」<turn|>\n")

    def test_watch_during_generation(self):
        k, b = make("はい、そうです」")
        b.probe(NOISE)
        gen = b.begin_reply()
        out = b.next_piece(gen)
        b.watch_begin("は", "い")
        b.watch_probe(NOISE)
        while (p := b.next_piece(gen)) is not None:
            out += p
        self.assertEqual(out, "はい、そうです」")

    def test_face_ignores_habits_and_keeps_conversation(self):
        k = FakeShim("はい」")
        b = Brain(k, SimpleNamespace(temperature=0.35, top_k=24, max_tokens=320), PROMPTS, faces=True)
        k.bias = {"平": 9.0, "喜": 6.0}  # いつも選びたがる癖
        b.warmup()
        self.assertEqual(b.face("x", "y", 0.5), "neutral")
        k.bias = {"平": 9.0, "喜": 6.0, "悲": 2.0}
        b.probe(NOISE)
        gen = b.begin_reply()
        self.assertEqual(b.face("x", "y", 0.5), "sad")
        self.assertEqual(b.face("x", "えへへ、照れます。"), "shy")
        self.assertEqual(b.next_piece(gen), "は")
        self.assertEqual(k.text(2), "<|turn>system\n表情<turn|>\n")

    def test_backchannel(self):
        k, b = make("うん」")
        b.probe(NOISE)
        with mock.patch.object(k, "decode", wraps=k.decode) as decode:
            self.assertEqual(b.backchannel(["へえ", "そう", "へえ"]), "うん")
        cue = "".join(map(chr, decode.call_args_list[0].args[0]))
        self.assertEqual(cue, '<audio|>（相槌は相手の話に合わせて一言だけ。「へえ」「そう」は今回は使わない。）<turn|>\n<|turn>model\n<|channel>thought\n<channel|>[B]「')
        self.assertEqual(k.text(), HEARD)

    def test_reply_after_backchannel_has_only_latest_ack_in_cue(self):
        k, b = make("いいですよ」")
        b.probe(NOISE)
        b.begin_reply(["うん", "なるほど"])
        self.assertIn("（直前の「なるほど」で聞いていることは伝わっています。次は用件への返事から始めてください。）", k.text())
        self.assertNotIn("うん", k.text())
        b.reopen()
        self.assertEqual(k.text(), HEARD)

    def test_tidy_rebuilds_from_text(self):
        k, b = make(limit=3000)
        for i in range(12):
            k.script = list("返" * 60 + "」")
            b.probe(NOISE)
            gen, out = self.reply(b)
            b.set_user_text(gen, f"質問{i}")
            b.end_reply(gen, out)
            b.commit()
            b.tidy()
            self.assertLessEqual(b.pos, 3000 - 1100)
            self.assertEqual(b.pos, len(k.kv[MAIN]))
        b.pos = b.k.decode(k.tokenize("x" * (1950 - b.pos)), b.pos, MAIN)
        self.assertTrue(b.tidy())
        self.assertIn("質問11<turn|>", k.text())
        self.assertNotIn("~", k.text())

    def test_memo_stays_after_tidy(self):
        k, b = make(limit=5000)
        rooms = []

        def memo(count, room):
            rooms.append((count("四文字だ"), room))
            return "前回のメモ"
        b.reset(memo)
        head = SYS + "<|turn>system\n前回のメモ<turn|>\n"
        self.assertEqual((k.text(), rooms), (head, [(4, 400)]))
        b.probe(NOISE)
        b.cancel_turn()
        self.assertEqual(k.text(), head)
        b.note("質問", "答え")
        b.pos = k.decode(k.tokenize("x" * (3950 - b.pos)), b.pos, MAIN)
        self.assertTrue(b.tidy())
        self.assertTrue(k.text().startswith(head + "<|turn>user\n質問<turn|>"))
        b.reset(lambda *_: "")
        self.assertEqual(k.text(), SYS)

    def test_watch(self):
        k, b = make()
        b.watch_begin("済み", "予定")
        k.bias = {"Y": 4.0}
        self.assertEqual(b.watch_probe(NOISE).action, "yield")
        k.bias = {"C": 4.0}
        self.assertEqual(b.watch_probe(NOISE).action, "continue")
        self.assertIn("[AI発声済み] 済み\n[AI残り予定] 予定", k.text(WATCH))
        b.watch_end()
        self.assertEqual(k.text(WATCH), "<|turn>system\n監視<turn|>\n")
        self.assertEqual(k.text(), SYS)
