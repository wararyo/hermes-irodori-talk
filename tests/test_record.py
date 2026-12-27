import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from server.record import Recorder
from server.session import Session
from tests import test_session as base

VOICE, QUIET = base.VOICE, base.QUIET


def read(path):
    with wave.open(str(path)) as w:
        return w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), np.int16)


class RecordTest(base.SessionTest):
    """通常の会話のテストを、記録ありでも一通り流す。"""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        await self.s.close()
        self.rec = Recorder(self.root, "0123456789ab", {"x": 1}, 10)
        self.s = Session(self.cfg, self.brain, self.tts, self.asr, self.hermes, rec=self.rec)
        self.msgs.clear()
        self.brain.calls.clear()
        self.s.attach(self.out)

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.tmp.cleanup()

    def folder(self):
        return next(self.root.iterdir())

    async def test_files_share_one_clock(self):
        self.brain.script = ["調べますね。", '<tool_call>{"name": "ask_hermes", "arguments": {"request": "天気"}}</tool_call>']
        self.hermes.events = [("delta", "晴れです。"), ("result", "晴れです。")]
        await self.talk()
        epoch, total = self.s.reply.epoch, self.s.reply.total
        for ms in range(80, total + 80, 80):
            self.s.on_position(epoch, ms)
            await self.hear(QUIET, 1)
        await self.until(lambda: self.s.reply and self.s.reply.committed)
        await self.play_all()
        await self.hear(QUIET, 10)
        await self.s.close()
        (_, mic), (rate, voice) = read(self.folder() / "mic.wav"), read(self.folder() / "voice.wav")
        self.assertEqual((rate, len(mic) / 16000), (24000, len(voice) / 24000))
        np.testing.assert_array_equal(mic[:1280], VOICE)
        self.assertAlmostEqual(np.count_nonzero(voice) / 24000, 1.1, delta=0.02)  # 6文字 + 5文字
        events = [json.loads(line) for line in (self.folder() / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        kinds = [e["event"] for e in events]
        for kind in ("connected", "probe", "latency", "send.heard", "generated", "tool.call", "tool.delta", "tool.result", "job"):
            self.assertIn(kind, kinds)
        self.assertEqual(events[kinds.index("tool.call")]["request"], "天気")
        labels = (self.folder() / "labels.txt").read_text(encoding="utf-8")
        for text in ("相手: やあ", "Hermes Irodori Talk: 調べますね。", "Hermes[done]: 天気", "Hermes Irodori Talk: 晴れです。"):
            self.assertIn(text, labels)

    async def test_interrupted_voice_is_cut_in_recording(self):
        await self.talk_a_while()
        self.brain.watch = "yield"
        await self.hear(VOICE, 6)
        await self.until(lambda: self.got("flush"))
        await self.hear(QUIET, 14)
        await self.s.close()
        self.assertAlmostEqual(np.count_nonzero(read(self.folder() / "voice.wav")[1]) / 24000, 0.4, delta=0.17)
        self.assertIn("（中断）", (self.folder() / "labels.txt").read_text(encoding="utf-8"))

    async def test_uneven_position_reports_leave_no_gaps(self):
        await self.talk_a_while()
        epoch, total, ms, steps = self.s.reply.epoch, self.s.reply.total, 1000, (60, 60, 120, 60, 0, 120, 140, 60)
        for i in range(60):
            ms = min(total, ms + steps[i % len(steps)])
            self.s.on_position(epoch, ms)
            await self.hear(QUIET, 1)
        await self.s.close()
        voice = np.flatnonzero(read(self.folder() / "voice.wav")[1])
        self.assertEqual(voice[-1] - voice[0] + 1, len(voice))
        self.assertGreaterEqual(len(voice) / 24000, total / 1000 - 1.0)

    async def test_readable_without_close(self):
        await self.hear(QUIET, 70)
        self.assertGreater(len(read(self.folder() / "mic.wav")[1]) / 16000, 4.9)

    async def test_disk_error_does_not_stop_talk(self):
        def fail(*_):
            raise OSError("disk full")
        await self.hear(QUIET, 1)
        self.rec._mic.write = fail
        await self.talk()
        self.assertTrue(self.s.reply.committed)

    async def test_oldest_is_removed_but_not_others_files(self):
        for name in ("20200101-000000-aaaaaaaa", "20200102-000000-bbbbbbbb", "memo"):
            (self.root / name).mkdir()
            (self.root / name / "mic.wav").write_bytes(bytes(1000))
        self.rec.max_gb = 1500 / 1e9
        await self.hear(QUIET, 1)
        names = {p.name for p in self.root.iterdir()}
        self.assertNotIn("20200101-000000-aaaaaaaa", names)
        self.assertLessEqual({"20200102-000000-bbbbbbbb", "memo"}, names)
