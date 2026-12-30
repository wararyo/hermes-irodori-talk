import asyncio
import contextlib
import json
import time
import unittest
from unittest import mock

import numpy as np

from server.brain import Probe, Watch
from server.config import load
from server.hermes import FAILED, HermesError
from server.session import HEADER, SPEECH, Session, Turn

_t = np.arange(1280) / 16000
VOICE = (sum(np.sin(2 * np.pi * 150 * k * _t) / k for k in range(1, 8)) * 0.08 * 32767).astype(np.int16)
QUIET = np.zeros(1280, np.int16)
WAIT, SPEAK, NOTHING = Probe(.95, .02, .02, .01, -4, 1), Probe(.02, .02, .95, .01, 0, 1), Probe(.02, .02, .02, .94, 0, 1)


class FakeBrain:
    def __init__(self):
        self.calls, self.probe_result, self.script, self.watch, self.gen, self.slow = [], WAIT, ["こんにちは。", "元気ですか？"], "continue", 0, 0
        self.draft_result = ("", False)

    def abort_draft(self):
        self.calls.append(("abort_draft",))

    def names(self):
        return [c[0] for c in self.calls]

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *args))

            async def run():
                if name == "next_piece":
                    await asyncio.sleep(self.slow)
                    piece = self.pieces.pop(0) if self.pieces and args[0] == self.gen else None
                    if isinstance(piece, Exception):
                        raise piece
                    return piece
                await asyncio.sleep(0)
                if name in ("begin_reply", "begin_photo_reply", "begin_report"):
                    self.gen += 1
                    self.pieces = list(self.script)
                    return self.gen
                if name == "nudge":
                    self.pieces = ["つらいですね。", "」"]
                    return True
                return {"probe": self.probe_result, "watch_probe": Watch(self.watch, 0.0 if self.watch == "continue" else 0.9, 1),
                        "draft": self.draft_result, "backchannel": "うん", "face": "happy"}.get(name)
            return asyncio.ensure_future(run())
        return call


class FakeTts:
    slow = 0

    def __init__(self):
        self.said = []

    async def say(self, text, face="neutral"):
        self.said.append((text, face))
        await asyncio.sleep(self.slow)
        return np.full(len(text) * 2400, 0.1, np.float32)  # 1文字100ms

    async def say_short(self, text, gain):
        return np.full(2400, 0.1, np.float32)


class FakeAsr:
    result = "やあ"
    calls = 0

    async def text(self, pcm):
        self.seconds = len(pcm) / 16000
        self.calls += 1
        return self.result


class FakeHermes:
    def __init__(self, events=(), wait=None):
        self.events, self.wait, self.asked, self.deep, self.photos = events, wait, [], [], []

    async def ask(self, request, deep=False, photo=None):
        self.asked.append(request)
        self.photos.append(photo)
        self.deep.append(deep)
        for e in self.events:
            if self.wait:
                await self.wait.wait()
            if isinstance(e, Exception):
                raise e
            yield e


class SessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cfg = load(env={"IRODORI_TALK_TTS_PAUSE_SENTENCE": "0", "IRODORI_TALK_TTS_PAUSE_COMMA": "0", "IRODORI_TALK_TURN_DRAFT": "0", "IRODORI_TALK_TTS_EMOTION": "0"})
        self.brain, self.tts, self.asr, self.hermes = FakeBrain(), FakeTts(), FakeAsr(), FakeHermes()
        self.s = Session(self.cfg, self.brain, self.tts, self.asr, self.hermes)
        self.msgs, self.audio = [], {}
        self.s.attach(self.out)

    async def asyncTearDown(self):
        await self.s.close()

    def out(self, item):
        if isinstance(item, str):
            self.msgs.append(json.loads(item))
        else:
            kind, _, _, epoch = HEADER.unpack_from(item)
            if kind == SPEECH:
                self.audio[epoch] = self.audio.get(epoch, 0) + (len(item) - 8) // 48

    def got(self, kind):
        return [m for m in self.msgs if m["type"] == kind]

    async def hear(self, frame, n):
        for _ in range(n):
            self.s.on_audio(frame)
            for _ in range(6):
                await asyncio.sleep(0)

    async def until(self, cond, limit=2.0):
        # 回数では数えない。Windows の Python 3.12 は時計が約16ms刻みで、短い sleep が待たずに戻ることがある
        end = time.perf_counter() + limit
        while True:
            if cond():
                return
            if time.perf_counter() >= end:
                break
            await asyncio.sleep(0.01)
        self.fail(f"時間切れ: {self.msgs[-6:]}")

    async def play_all(self):
        """相手側が全部再生した。"""
        await self.until(lambda: not self.s.reply or (self.s.reply.voice_done and self.s.reply.sealed))
        if self.s.reply:
            self.s.on_position(self.s.reply.epoch, self.s.reply.total)

    async def talk(self):
        """話しかけて、返答の最初の音が届くまで。"""
        self.brain.probe_result = WAIT
        await self.hear(VOICE, 12)
        self.brain.probe_result = SPEAK
        await self.hear(QUIET, 6)
        self.brain.probe_result = WAIT
        await self.until(lambda: self.s.reply is None or self.s.reply.committed)

    async def talk_a_while(self):
        self.brain.script = ["これはすこし長めの返事です。", "まだ続きますよ。"]
        await self.talk()
        self.s.on_position(self.s.reply.epoch, 1000)

    async def test_plain_turn(self):
        await self.talk()
        await self.play_all()
        self.assertIsNone(self.s.reply)
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "こんにちは。元気ですか？")
        self.assertEqual(self.audio, {1: 1200})
        await self.until(lambda: self.got("heard"))
        self.assertEqual(self.got("heard")[0]["text"], "やあ")
        self.assertEqual([m["state"] for m in self.got("state")], ["listening", "hearing", "composing", "speaking", "listening"])
        n = self.brain.names()
        self.assertLess(n.index("commit"), n.index("tidy"))
        self.assertLess(n.index("end_reply"), n.index("tidy"))
        self.assertGreater(self.asr.seconds, 1.2)  # 話し始めの直前も含む

    def test_turn_threshold_routes(self):
        for age, silence, probe, reason in (
            (20, 2, SPEAK, "clear"),
            (10, 2, SPEAK, None),
            (10, 4, SPEAK, "clear"),
            (20, 3, Probe(.30, .10, .55, .05, -1, 1), "paused"),
            (20, 7, Probe(.50, .35, .12, .03, -1, 1), None),
            (20, 8, Probe(.50, .35, .12, .03, -1, 1), "long"),
            (20, 8, Probe(.50, .45, .02, .03, -1, 1, full=True), "full"),
        ):
            with self.subTest(age=age, silence=silence, reason=reason):
                self.s.frame = age
                t = Turn(start=0, voiced=8, silence=silence)
                with mock.patch.object(self.s, "_begin_reply") as reply:
                    self.s._judge(t, probe)
                self.assertEqual(t.probe, probe)
                if reason:
                    reply.assert_called_once_with(t, reason)
                else:
                    reply.assert_not_called()

    def test_backchannel_threshold_routes(self):
        turn = Turn(start=0, voiced=8, silence=2, ema=-5.5)
        for age, p, why in (
            (11, Probe(.33, .55, .10, .02, -3.8, 1), None),
            (12, Probe(.33, .55, .10, .02, -3.8, 1), "model"),
            (55, Probe(.70, .18, .10, .02, -3.8, 1), None),
            (56, Probe(.70, .18, .10, .02, -3.8, 1), "clause"),
        ):
            with self.subTest(age=age, why=why):
                self.s.frame, turn.ema = age, -5.5
                with mock.patch.object(self.s, "_spawn_bc") as bc:
                    self.s._judge(turn, p)
                self.assertAlmostEqual(turn.ema, -5.075)
                if why:
                    bc.assert_called_once_with(turn, why)
                else:
                    bc.assert_not_called()

    def test_pause_backchannel_is_checked_at_one_frame(self):
        self.s.asr = None
        for silence, expected in ((3, True), (4, False)):
            with self.subTest(silence=silence):
                t = self.s.turn = Turn(start=0, voiced=18, silence=silence, probe=WAIT)
                with mock.patch.object(self.s, "_spawn_bc") as bc:
                    self.s._while_listening(QUIET, voiced=False)
                if expected:
                    bc.assert_called_once_with(t, "pause")
                else:
                    bc.assert_not_called()
        self.s.turn = None

    async def test_photo_goes_with_the_next_words(self):
        self.asr.result = "これなんて意味？"
        self.hermes.events = [("delta", "駐車禁止です。"), ("result", "駐車禁止です。")]
        self.brain.script = ["写真、見てみますね！"]  # ツールを呼ばなくても渡す
        self.s.set_photo(b"jpeg")
        await self.talk()
        self.assertNotIn("begin_reply", self.brain.names())
        self.assertIn(("begin_photo_reply", "これなんて意味？"), self.brain.calls)
        await self.until(lambda: self.hermes.asked)
        self.assertEqual((self.hermes.asked, self.hermes.photos), (["これなんて意味？"], [b"jpeg"]))
        self.assertEqual([m["status"] for m in self.got("photo")], ["waiting", "sent"])
        self.assertEqual((self.s.lines[0]["photo"], self.got("heard")[0]["photo"]), (True, True))
        self.assertTrue(any(c[0] == "set_user_text" and c[2] == "（写真を1枚添付）これなんて意味？" for c in self.brain.calls))
        await self.play_all()
        await self.until(lambda: self.s.reply and self.s.reply.kind == "answer" and self.s.reply.committed)
        await self.play_all()
        await self.talk()  # 次の発話には付かない
        self.assertIn("begin_reply", self.brain.names())

    async def test_photo_is_sent_even_when_words_are_not_heard(self):
        self.asr.result = ""
        self.s.set_photo(b"jpeg")
        await self.talk()
        await self.until(lambda: self.hermes.asked)
        self.assertEqual((self.hermes.asked[0].splitlines()[0], self.hermes.photos), ("写真を見て。", [b"jpeg"]))

    async def test_photo_turn_is_heard_again_from_the_start(self):
        for slow_asr in (False, True):  # 音声を文字に置き換えた後と、その前
            with self.subTest(slow_asr=slow_asr):
                self.brain.calls.clear()
                self.tts.slow, gate = 0.2, asyncio.Event()

                async def stuck(_):
                    await gate.wait()
                    return "x"
                with mock.patch.object(self.asr, "text", stuck) if slow_asr else contextlib.nullcontext():
                    self.s.set_photo(b"jpeg")
                    self.brain.probe_result = WAIT
                    await self.hear(VOICE, 12)
                    self.brain.probe_result = SPEAK
                    await self.hear(QUIET, 6)
                    self.brain.probe_result = WAIT
                    self.assertIsNotNone(self.s.reply)
                    before = len(self.brain.calls)
                    await self.hear(VOICE, 3)
                    self.assertIsNone(self.s.reply)
                    await self.until(lambda: not self.s.turn.busy)
                    again = [c for c in self.brain.calls[before:] if c[0] in ("reopen", "cancel_turn", "probe")]
                    self.assertEqual([c[0] for c in again[:3]], ["reopen", "cancel_turn", "probe"])
                    self.assertGreaterEqual(len(again[2][1]), 19 * 1280)
                    self.assertEqual((self.hermes.asked, self.s.photo.data), ([], b"jpeg"))  # 写真はまだ手元にある
                    self.s._drop_turn()
                    gate.set()

    async def test_photo_does_not_expire_while_nobody_talks(self):
        self.cfg.photo.wait_sec = 0
        self.s.set_photo(b"jpeg")
        await self.hear(QUIET, 1)
        self.assertEqual((self.s.photo.data if self.s.photo else None, self.got("photo")[-1]["status"]), (b"jpeg", "waiting"))

    async def test_cancel_photo_during_reply_preparation_does_not_send_it(self):
        self.brain.script, self.brain.slow = ["写真、見てみますね！", "もう少しお待ちください。"], 0.05
        self.s.set_photo(b"jpeg")
        await self.talk()
        await self.until(lambda: self.s.reply and self.s.reply.photo)
        self.s.drop_photo()
        await self.play_all()
        await self.until(lambda: self.s.talks)
        self.assertEqual(self.hermes.photos, [])

    async def test_photo_interrupted_before_it_was_sent_stays(self):
        self.brain.script, self.brain.slow = ["写真、見てみますね！", "すぐにお伝えします。", "お待ちください。"], 0.05
        self.s.set_photo(b"jpeg")
        await self.talk()
        self.s._yield()
        self.assertEqual((self.hermes.asked, self.s.photo.data), ([], b"jpeg"))

    async def test_talks_are_kept_for_memo(self):
        self.asr.result = "明日の東京の天気を調べて。"
        self.hermes.events = [("delta", "晴れです。"), ("result", "晴れです。")]
        self.brain.script = ["調べますね！", '<tool_call>{"name": "ask_hermes", "arguments": {"request": "明日の東京の天気を調べて"}}</tool_call>']
        await self.talk()
        await self.until(lambda: self.s.talks and self.s.talks[0].asked)
        asked = self.s.talks[0].asked[0]
        self.assertEqual((self.s.talks[0].user, self.s.talks[0].said, asked.request), (self.asr.result, "調べますね！", "明日の東京の天気を調べて"))
        await self.until(lambda: asked.answer)
        self.assertFalse(asked.told)  # まだ声に出していない
        await self.play_all()
        await self.until(lambda: self.s.reply and self.s.reply.kind == "answer" and self.s.reply.committed)
        await self.play_all()
        self.assertEqual((asked.status, asked.told), ("done", True))

    def lines(self):
        return [(x["kind"], x["text"]) for x in self.s.lines]

    async def test_lines_keep_talk_task_and_card(self):
        self.asr.result = "明日の天気は？"
        self.hermes.events = [("delta", "晴れです。"), ("spoken", ""), ("card", "- 降水確率 **0%**"), ("result", "晴れです。")]
        self.brain.script = ["調べますね！", '<tool_call>{"name": "ask_hermes", "arguments": {"request": "明日の天気"}}</tool_call>']
        await self.talk()
        await self.play_all()
        await self.until(lambda: self.s.reply and self.s.reply.kind == "answer" and self.s.reply.committed and self.got("card"))
        await self.play_all()
        got = self.lines()
        self.assertEqual(got[:3], [("me", "明日の天気は？"), ("ai", "調べますね！"), ("task", "明日の天気")])
        self.assertCountEqual(got[3:], [("card", "- 降水確率 **0%**"), ("ai", "晴れです。")])

    async def test_lines_keep_only_spoken_part(self):
        await self.talk_a_while()
        self.brain.watch = "yield"
        await self.hear(VOICE, 6)
        await self.until(lambda: self.got("flush") and len(self.s.lines) > 1)
        self.assertEqual(self.lines()[:2], [("me", "やあ"), ("ai", "これはすこし長めの返")])

    async def test_faces_follow_clauses_after_audio(self):
        await self.talk()
        await self.play_all()
        self.assertEqual(self.got("face"), [])  # 絵が無ければ選ばない
        self.cfg.persona.faces = "x"
        self.brain.script = ["こんにちは。", "元気ですか？"]
        await self.talk()
        await self.until(lambda: len(self.got("face")) == len([c for c in self.got("caption") if c["epoch"] == 2]))
        self.assertEqual([f["start"] for f in self.got("face")], [c["start"] for c in self.got("caption") if c["epoch"] == 2])
        self.assertEqual(self.got("face")[0]["face"], "happy")

    async def test_voice_emotion_depends_on_time_left(self):
        self.cfg.tts.emotion = True
        await self.talk()
        await self.play_all()
        self.assertEqual({f for _, f in self.tts.said}, {"happy"})
        self.tts.said.clear()
        self.cfg.tts.emotion_within = 0  # 待たせすぎたとき: 最初の一文は急ぎ、続きには付ける
        self.brain.script = ["そうですか。", "それは良かったです。"]
        await self.talk()
        await self.play_all()
        self.assertEqual(self.tts.said, [("そうですか。", "neutral"), ("それは良かったです。", "happy")])
        self.tts.said.clear()
        self.brain.script = ["えっ、本当ですか？"]  # 言葉で分かるものは、急ぐときも付ける
        await self.talk()
        self.assertEqual(self.tts.said, [("えっ、本当ですか？", "surprised")])

    async def test_closer_is_dropped_except_at_first(self):
        self.brain.script = ["こんにちは！", "何かお困りのことはありますか？"]
        await self.talk()
        await self.play_all()
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "こんにちは！何かお困りのことはありますか？")
        self.assertNotIn("rewrite", self.brain.names())
        await self.until(lambda: any(self.s.last_exchange))  # 文字起こしが済むと「前のやり取り」になる
        self.msgs.clear()
        self.brain.script = ["今日は冷えますね。", "何か", "お困りのことはありますか？"]
        await self.talk()
        await self.play_all()
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "今日は冷えますね。")
        self.assertEqual(self.brain.calls[self.brain.names().index("rewrite")][2], "今日は冷えますね。")

    async def test_bare_nod_is_continued(self):
        self.s.last_exchange = ("やあ", "こんにちは。")
        self.brain.script = ["そうなんですね。", "何かお困りのことはありますか？", "」"]
        await self.talk()
        await self.play_all()
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "そうなんですね。それは、つらいですね。")
        self.assertEqual(self.brain.calls[self.brain.names().index("rewrite")][2], "そうなんですね。それは、つらいですね。")

    async def test_does_not_answer_while_talking(self):
        self.brain.probe_result = SPEAK
        await self.hear(VOICE, 20)
        self.assertNotIn("begin_reply", self.brain.names())

    async def test_noise_is_dropped(self):
        self.brain.probe_result = NOTHING
        await self.hear(VOICE, 2)
        await self.hear(QUIET, 3)
        self.assertIsNone(self.s.turn)
        self.assertIn("cancel_turn", self.brain.names())

    async def test_question_is_answered_even_if_the_model_keeps_waiting(self):
        self.asr.result = "カメラは搭載してるの？"
        await self.hear(VOICE, 12)
        await self.hear(QUIET, 7)
        self.assertEqual(self.s.reply.timing["why"], "text")
        await self.play_all()
        await self.until(lambda: self.got("heard"))
        self.assertEqual((self.got("heard")[0]["text"], self.asr.calls), ("カメラは搭載してるの？", 1))

    async def test_unfinished_words_keep_waiting(self):
        self.asr.result = "カメラなんだけど。"
        await self.hear(VOICE, 12)
        await self.hear(QUIET, 15)
        self.assertIsNone(self.s.reply)
        self.brain.probe_result = NOTHING
        await self.hear(QUIET, 6)

    async def test_ending_is_forgotten_when_voice_returns(self):
        self.asr.result = "作りました。"
        await self.hear(VOICE, 12)
        await self.hear(QUIET, 6)
        self.assertEqual(self.s.turn.ending, 1)
        await self.hear(VOICE, 1)
        self.assertEqual((self.s.turn.ending, self.s.turn.text), (0, None))

    async def test_silence_commits(self):
        await self.hear(VOICE, 12)
        await self.hear(QUIET, 22)
        self.assertIn("begin_reply", self.brain.names())

    async def test_noise_without_words_is_not_answered(self):
        self.asr.result, unsure = "。", Probe(.18, .07, .04, .71, -1, 1)
        self.brain.probe_result = unsure
        self.s.set_photo(b"jpeg")
        for voiced in (12, 5):  # 黙った時点で文字起こし済みのものと、短くてまだのもの
            with self.subTest(voiced=voiced):
                await self.hear(VOICE, voiced)
                await self.hear(QUIET, 24)
                await self.until(lambda: not self.s.reply)
        self.assertEqual((self.got("reply"), self.got("heard"), self.hermes.asked, self.s.photo.data), ([], [], [], b"jpeg"))
        self.assertNotIn("begin_photo_reply", self.brain.names())
        self.assertEqual(self.brain.names()[-1], "cancel_turn")
        self.assertEqual(self.got("state")[-1]["state"], "listening")
        self.asr.result = "これ何？"
        await self.talk()
        self.assertTrue(self.got("reply"))

    async def test_clear_speech_does_not_wait_for_words(self):
        gate = asyncio.Event()

        async def slow(_):
            self.asr.calls += 1
            await gate.wait()
            return "。"
        self.asr.text = slow
        await self.talk()  # 発話だとはっきりしていれば、文字起こしを待たず、言葉が取れなくても返答する
        self.assertTrue(self.got("reply"))
        gate.set()

    async def test_slow_transcription_is_not_repeated(self):
        gate = asyncio.Event()

        async def slow(_):
            self.asr.calls += 1
            await gate.wait()
            return "これ何？"
        self.asr.text, self.brain.probe_result = slow, Probe(.18, .07, .04, .71, -1, 1)
        await self.hear(VOICE, 12)
        await self.hear(QUIET, 21)
        self.assertIsNotNone(self.s.reply)
        gate.set()
        await self.play_all()
        await self.until(lambda: self.got("heard"))
        self.assertEqual((self.asr.calls, self.got("heard")[0]["text"]), (1, "これ何？"))

    async def test_words_during_the_noise_check_are_kept(self):
        gate = asyncio.Event()

        async def slow(_):
            await gate.wait()
            return "。"
        self.asr.text, self.brain.probe_result = slow, Probe(.18, .07, .04, .71, -1, 1)
        await self.hear(VOICE, 5)
        await self.hear(QUIET, 23)
        await self.hear(VOICE, 2)
        self.assertIsNotNone(self.s.reply)
        gate.set()
        await self.until(lambda: not self.s.reply)
        self.assertEqual(sum((f != 0).any() for f in self.s.turn.pcm), 2)

    async def test_resume_before_voice(self):
        self.tts.slow = 0.2
        await self.hear(VOICE, 12)
        self.brain.probe_result = SPEAK
        await self.hear(QUIET, 6)
        self.brain.probe_result = WAIT
        await self.hear(VOICE, 6)
        self.assertIn("reopen", self.brain.names())
        self.assertIsNone(self.s.reply)
        self.assertEqual((self.s.turn.start, self.s.turn.silence), (1, 0))
        await asyncio.sleep(0.25)
        self.assertEqual((self.audio, self.got("heard")), ({}, []))  # 捨てた返答は、音も文字起こしも出ない
        probed = sum(len(c[1]) for c in self.brain.calls if c[0] == "probe") + sum(map(len, self.s.turn.pending))
        self.assertGreaterEqual(probed, 23 * 1280)  # 準備中に届いた声も渡っている

    async def test_continued_speech_right_after_start(self):
        await self.talk()
        await self.hear(VOICE, 6)
        self.assertTrue(self.got("flush"))
        self.assertIsNotNone(self.s.turn)

    async def test_voice_at_the_moment_of_start_is_kept(self):
        self.tts.slow = 0.1
        await self.hear(VOICE, 12)
        self.brain.probe_result = SPEAK
        await self.hear(QUIET, 6)
        self.brain.probe_result = WAIT
        await self.hear(VOICE, 2)
        await self.until(lambda: self.s.reply.committed)
        await self.hear(VOICE, 3)
        self.assertTrue(self.got("flush"))
        self.assertEqual(sum((f != 0).any() for f in self.s.turn.pcm), 5)

    async def test_backchannel_words_do_not_stop(self):
        await self.talk_a_while()
        await self.hear(VOICE, 5)
        await self.hear(QUIET, 9)
        self.assertEqual(self.got("flush"), [])
        self.assertEqual([m["mode"] for m in self.got("mode")], ["duck", "play"])
        self.assertIn("watch_end", self.brain.names())

    async def test_barge_in(self):
        await self.talk_a_while()
        self.brain.watch = "yield"
        await self.hear(VOICE, 6)
        await self.until(lambda: self.got("flush"))
        self.assertEqual(self.got("flush")[0]["epoch"], 2)
        n = self.brain.names()
        self.assertEqual(self.brain.calls[n.index("interrupt")][1], "これはすこし長めの返")
        self.assertEqual(self.s.last_exchange, ("やあ", "これはすこし長めの返"))
        self.assertIsNotNone(self.s.turn)
        self.assertGreaterEqual(len(self.s.turn.pcm), 6)  # 割り込みの言葉ごと聞き直す
        self.assertLess(n.index("interrupt"), len(n) - n[::-1].index("probe") - 1)

    async def test_overlap_survives_consonants_but_not_clicks(self):
        await self.talk()
        for frame, n in ((VOICE, 2), (QUIET, 3), (VOICE, 1), (QUIET, 4)):
            await self.hear(frame, n)
        self.assertEqual(self.got("mode"), [])
        for frame, n in ((VOICE, 2), (QUIET, 2), (VOICE, 1)):
            await self.hear(frame, n)
        self.assertEqual(self.got("mode")[0]["mode"], "duck")

    async def test_long_talk_over_reply_is_heard(self):
        for verdict, frames in (("continue", 17), ("hold", 12)):
            await self.talk_a_while()
            self.brain.watch, before = verdict, len(self.got("flush"))
            await self.hear(VOICE, frames)
            self.assertEqual(len(self.got("flush")), before + 1, verdict)
            self.assertGreaterEqual(len(self.s.turn.pcm), 10)
            self.brain.watch = "continue"
            self.s._drop_turn()

    async def test_reassures_once_when_answer_is_slow(self):
        self.cfg.hermes.reassure_sec = 0.02
        gate = asyncio.Event()
        self.s.hermes = FakeHermes([("delta", "結果です。"), ("result", "結果です。")], gate)
        self.s.delegate("調べて")
        await self.until(lambda: self.got("caption"))
        gate.set()
        await self.play_all()
        await self.until(lambda: len(self.got("caption")) == 2)
        self.assertEqual([m["text"] for m in self.got("caption")], ["もう少しかかりそうです。", "結果です。"])
        self.assertEqual([c[1:] for c in self.brain.calls if c[0] == "note"], [])

    async def test_barge_in_before_transcript(self):
        done, original = asyncio.Event(), self.asr.text

        async def late(pcm):
            await done.wait()
            return await original(pcm)
        self.asr.text = late
        self.s.last_exchange = ("前の話", "前の返事")
        await self.talk_a_while()
        self.brain.watch = "yield"
        await self.hear(VOICE, 6)
        await self.until(lambda: self.got("flush"))
        self.assertEqual(self.s.last_exchange[0], "")  # 前の発話を、今回の相手の言葉として残さない
        done.set()
        await self.until(lambda: self.s.last_exchange[0] == "やあ")

    async def test_hold_then_resume(self):
        await self.talk_a_while()
        self.brain.watch = "hold"
        await self.hear(VOICE, 4)
        self.brain.watch = "hold"
        await self.hear(QUIET, 10)
        self.assertEqual([m["mode"] for m in self.got("mode")], ["duck", "hold", "play"])
        self.assertTrue(self.s.reply)

    async def test_tool_call_and_streamed_answer(self):
        self.brain.script = ["調べてみますね！", '<tool_call>{"name": "ask_hermes", ', '"arguments": {"request": "明日の天気"}}', "</tool_call>"]
        self.hermes.events = [("delta", "明日は晴れです。"), ("delta", "暖かくなります。"), ("result", "明日は晴れです。暖かくなります。")]
        await self.talk()
        await self.play_all()
        await self.until(lambda: self.s.reply and self.s.reply.committed)
        self.assertEqual(self.hermes.asked, ["明日の天気"])
        await self.play_all()
        await self.until(lambda: "note" in self.brain.names())
        note = self.brain.calls[self.brain.names().index("note")]
        self.assertEqual(note[2], "明日は晴れです。暖かくなります。")
        self.assertEqual([m["status"] for m in self.got("task")], ["started", "done"])
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "調べてみますね！明日は晴れです。暖かくなります。")

    async def test_tool_call_without_words(self):
        self.brain.script = ['<tool_call>{"name": "ask_hermes", "arguments": {"request": "天気"}}</tool_call>']
        self.hermes.events = [("result", "")]
        await self.talk()
        await self.until(lambda: self.hermes.asked == ["天気"])
        n = self.brain.names()
        self.assertLess(n.index("end_reply"), n.index("tidy"))

    async def test_answer_waits_for_speaker(self):
        gate = asyncio.Event()
        self.hermes = self.s.hermes = FakeHermes([("delta", "結果です。"), ("result", "結果です。")], gate)
        self.s.delegate("調べて")
        await self.hear(VOICE, 5)
        gate.set()
        await asyncio.sleep(0.15)
        self.assertEqual(self.audio, {})
        self.brain.probe_result = NOTHING
        self.brain.script = []
        self.s._drop_turn()
        await self.until(lambda: self.audio)

    async def test_card_does_not_delay_the_answer(self):
        gate = asyncio.Event()

        class Slow(FakeHermes):
            async def ask(self, request, deep=False, photo=None):
                yield "delta", "明日は晴れです"
                yield "spoken", ""
                await gate.wait()
                yield "card", "- 晴れ"
                yield "result", "明日は晴れです"
        self.s.hermes = Slow()
        self.s.delegate("天気")
        await self.until(lambda: self.s.reply and self.s.reply.voice_done)
        await self.play_all()
        self.assertIsNone(self.s.reply)  # カードを書いている間も、話し終えたことになる
        self.assertEqual((self.got("caption")[0]["text"], self.got("card")), ("明日は晴れです", []))
        gate.set()
        await self.until(lambda: self.got("card"))
        self.assertEqual(self.got("card"), [{"type": "card", "id": 1, "title": "天気", "markdown": "- 晴れ"}])
        await self.until(lambda: self.got("task")[-1]["status"] == "done")
        self.assertEqual(len(self.got("caption")), 1)

    async def test_card_is_remembered(self):
        self.s.hermes = FakeHermes([("delta", "明日は晴れです。"), ("spoken", ""), ("card", "☔ 降水確率 **30%**"), ("result", "明日は晴れです。")])
        self.s.delegate("天気")
        await self.until(lambda: self.s.reply and self.s.reply.voice_done and self.got("card"))
        await self.play_all()
        await self.until(lambda: "note" in self.brain.names())
        note = self.brain.calls[self.brain.names().index("note")]
        self.assertIn("降水確率 **30%**", note[1])
        self.assertEqual(note[2], "明日は晴れです。")

    async def test_card_waits_for_reconnect(self):
        gate = asyncio.Event()
        self.s.hermes = FakeHermes([("delta", "結果です。"), ("spoken", ""), ("card", "- 結果"), ("result", "結果です。")], gate)
        self.s.delegate("調べて")
        self.s.detach()
        gate.set()
        await asyncio.sleep(0.1)
        self.assertEqual(self.got("card"), [])
        self.s.attach(self.out)
        self.assertEqual(len(self.got("card")), 1)
        self.s.detach()
        self.s.attach(self.out)
        self.assertEqual(len(self.got("card")), 1)

    async def test_answer_interrupted_keeps_order(self):
        self.hermes.events = [("delta", "これは長い回答です。まだ続きます。"), ("result", "x")]
        self.s.delegate("教えて")
        await self.until(lambda: self.s.reply and self.s.reply.committed)
        self.s.on_position(self.s.reply.epoch, 500)
        self.brain.watch, before = "yield", len(self.brain.calls)
        await self.hear(VOICE, 8)
        await self.until(lambda: self.got("flush"))
        n = self.brain.names()[before:]
        self.assertLess(n.index("note"), n.index("probe"))  # 記録が、続く発話の音声を消さない
        note = self.brain.calls[before + n.index("note")]
        self.assertEqual(note[2], "これは長い…（相手が話し始めたため、ここで終了）")
        self.assertNotIn("interrupt", n)

    async def test_result_without_stream_is_rephrased(self):
        self.hermes.events = [("result", "承認が必要な操作だったため、実行は止めました。")]
        self.brain.script = ["承認が必要だそうです。"]
        self.s.delegate("消して")
        await self.until(lambda: self.s.reply and self.s.reply.committed)
        self.assertIn("実行は止めました", self.brain.calls[self.brain.names().index("begin_report")][2])

    async def test_failure_is_spoken(self):
        self.hermes.events = [HermesError(FAILED)]
        self.s.delegate("x")
        await self.until(lambda: self.got("caption"))
        await self.until(lambda: "接続に失敗" in "".join(m["text"] for m in self.got("caption")))
        self.assertEqual(self.got("task")[-1]["status"], "failed")

    async def test_rescue(self):
        self.brain.script, self.asr.result = ["ちょっと調べてみますね！"], "社員数って公開されてるのかな"
        self.s.last_exchange = ("M5Stackって何", "会社です")
        await self.talk()
        await self.until(lambda: self.hermes.asked)
        self.assertEqual(self.hermes.asked, ["社員数って公開されてるのかな\n（直前のやり取り: ユーザー「M5Stackって何」Hermes Irodori Talk「会社です」）"])

    async def offered(self):
        """調べ切れず、続きを調べるかを聞いたところまで進める。"""
        text = "ジェットスターだけです。続けて詳しく調べましょうか？"
        self.hermes.events = [("delta", text), ("result", text)]
        self.s.delegate("LCCの価格を調べて")
        await self.until(lambda: self.s.reply and self.s.reply.voice_done)
        await self.play_all()

    async def test_continues_when_accepted(self):
        for said in (["承知しました！"], ['じっくり調べますね！<tool_call>{"name": "ask_hermes", "arguments": {"request": "お願い"}}</tool_call>']):
            with self.subTest(said):
                self.hermes.asked, self.hermes.deep = [], []
                await self.offered()
                self.hermes.events = [("result", "")]
                self.brain.script, self.asr.result = said, "うん、お願い。"
                await self.talk()
                await self.until(lambda: len(self.hermes.asked) == 2)
                self.assertTrue(self.hermes.asked[1].startswith("LCCの価格を調べて（続き）\n"))
                self.assertEqual((self.hermes.deep, self.s.offer), ([False, True], ""))
                await self.until(lambda: not self.s.jobs)
                await self.play_all()

    async def test_offer_is_forgotten_after_another_topic(self):
        await self.offered()
        self.brain.script, self.asr.result = ["わかりました。"], "ううん、大丈夫"
        await self.talk()
        await self.until(lambda: not self.s.offer)
        self.assertEqual(self.hermes.asked, ["LCCの価格を調べて"])

    async def test_replies_briefly_until_the_answer_is_told(self):
        def waiting():
            return [c[-1] for c in self.brain.calls if c[0] == "begin_reply"][-1]
        gate = asyncio.Event()
        self.s.hermes = FakeHermes([("delta", "結果です。"), ("result", "結果です。")], gate)
        self.s.delegate("天気を調べて")
        self.brain.script, self.asr.result = ["承知しました！"], "お願いします。"
        await self.talk()
        self.assertTrue(waiting())
        await self.until(lambda: self.s.last_exchange[0])
        self.assertEqual(self.s.hermes.asked, ["天気を調べて"])  # 念押しで、もう1件調べ始めない
        gate.set()
        await self.until(lambda: not self.s.jobs)  # 届いたが、まだ伝えていない
        self.assertTrue(self.s.untold)
        await self.play_all()
        await self.until(lambda: self.s.reply and self.s.reply.kind == "answer")
        await self.play_all()
        await self.until(lambda: not self.s.untold)
        await self.talk()
        self.assertFalse(waiting())

    async def test_sentences_are_spoken_one_by_one(self):
        self.cfg.tts.pause_sentence, self.cfg.tts.pause_comma = 0.35, 0.04
        text = "明日は晴れです。空気が冷たく乾いているので、暖かくしてくださいね。"
        self.hermes.events = [("delta", text), ("result", text)]
        self.s.delegate("天気")
        await self.until(lambda: self.s.reply and self.s.reply.voice_done)
        self.assertEqual([t for t, _ in self.tts.said], ["明日は晴れです。", "空気が冷たく乾いているので、暖かくしてくださいね。"])
        first, second = self.got("caption")
        self.assertEqual(second["start"] - first["dur"], 350)
        self.assertEqual(self.s.reply.total, second["start"] + second["dur"] + 120)

    async def test_cancel(self):
        self.hermes = self.s.hermes = FakeHermes([("delta", "x")], asyncio.Event())
        self.s.delegate("調べて")
        self.s.cancel_job(1)
        await asyncio.sleep(0.02)
        self.assertEqual((self.got("task")[-1]["status"], self.s.jobs), ("cancelled", {}))

    async def test_reconnect_keeps_job(self):
        gate = asyncio.Event()
        self.s.hermes = FakeHermes([("delta", "結果です。"), ("result", "結果です。")], gate)
        self.s.delegate("調べて")
        self.s.detach()
        gate.set()
        await asyncio.sleep(0.1)
        self.assertEqual(self.audio, {})
        self.s.attach(self.out)
        await self.until(lambda: self.audio)

    async def test_draft_is_used(self):
        self.cfg.turn.draft = True
        self.brain.draft_result, self.brain.script = ("そうですね。", False), ["いいと思います。"]
        await self.hear(VOICE, 12)
        self.brain.probe_result = Probe(.6, .05, .3, .05, -2, 1)
        await self.hear(QUIET, 5)
        self.assertTrue(self.s.turn.draft)
        self.brain.probe_result = SPEAK
        await self.hear(QUIET, 4)
        await self.until(lambda: self.s.reply and self.s.reply.voice_done)
        self.assertEqual(self.brain.calls[self.brain.names().index("begin_reply")][2:], ("そうですね。", False, False))
        self.assertEqual("".join(m["text"] for m in self.got("caption")), "そうですね。いいと思います。")

    async def test_failed_reply_returns_to_listening(self):
        self.brain.script = ["はい。", RuntimeError("x")]
        await self.talk()
        await self.play_all()
        self.assertIsNone(self.s.reply)
        self.assertIn("end_reply", self.brain.names())

    async def test_listening_backchannel(self):
        self.brain.probe_result = Probe(.3, .6, .05, .05, 1, 1)
        await self.hear(VOICE, 18)
        await self.until(lambda: self.got("backchannel"))
        self.assertEqual(len(self.got("backchannel")), 1)

    async def test_client_that_never_reports_position(self):
        await self.talk()
        await self.until(lambda: self.s.reply.voice_done and self.s.reply.sealed)
        self.s.reply.moved -= 10
        await self.hear(QUIET, 1)
        self.assertIsNone(self.s.reply)
