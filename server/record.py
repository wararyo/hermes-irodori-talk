"""会話の記録。会話ごとのフォルダーに、相手の声・自分の声・出来事を同じ時間軸で残す。

mic.wav (16kHz、受け取ったまま) と voice.wav (24kHz、相手側で実際に再生された分) は、どちらも先頭が会話の始まり。
events.jsonl の t と labels.txt の時刻は、この2つの音声の中の秒数。通信が切れている間は時間が進まない。
"""
import json
import os
import re
import shutil
import struct
import time
from pathlib import Path

import numpy as np

_NAME = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")
_VOICE_FRAME = 1920  # 24kHz の 80ms


class _Wav:
    def __init__(self, path, rate):
        self.file, self.rate, self.size, self.saved = open(path, "wb"), rate, 0, 0
        self._header()

    def _header(self):
        """途中で落ちても読めるよう、長さはときどき書き直す。"""
        self.file.seek(0)
        self.file.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + self.size, b"WAVE", b"fmt ", 16, 1, 1,
                                    self.rate, self.rate * 2, 2, 16, b"data", self.size))
        self.file.seek(0, os.SEEK_END)
        self.file.flush()
        self.saved = self.size

    def write(self, pcm):
        self.file.write(pcm.astype("<i2").tobytes())
        self.size += len(pcm) * 2
        if self.size - self.saved > self.rate * 2:
            self._header()

    def close(self):
        self._header()
        self.file.close()


def _add(a, b):
    n = max(len(a), len(b))
    both = np.pad(a, (0, n - len(a))).astype(np.int32) + np.pad(b, (0, n - len(b)))
    return both.clip(-32768, 32767).astype(np.int16)


class Recorder:
    """失敗しても会話は続ける。最初の音声が届くまでは何も作らない。"""

    def __init__(self, folder, sid, meta, max_gb):
        self.root, self.sid, self.meta, self.max_gb = Path(folder), sid, meta, max_gb
        self.path, self.t, self.failed = None, 0.0, False
        self._early, self._mix = [], np.zeros(0, np.int16)
        self._epoch, self._reply, self._written, self._played = None, self._mix, 0, 0  # 再生中の返答。位置は標本数

    def _safe(self, work):
        if self.failed:
            return
        try:
            work()
        except OSError as e:
            self.failed = True
            print(f"[record] 記録を止めました: {e}", flush=True)

    def _open(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self._make_room()
        path = self.root / f"{time.strftime('%Y%m%d-%H%M%S')}-{self.sid[:8]}"
        path.mkdir(mode=0o700)
        (path / "meta.json").write_text(json.dumps(self.meta, ensure_ascii=False, indent=1), encoding="utf-8")
        self._mic, self._voice = _Wav(path / "mic.wav", 16000), _Wav(path / "voice.wav", 24000)
        self._events = open(path / "events.jsonl", "a", encoding="utf-8", buffering=1)
        self._labels = open(path / "labels.txt", "a", encoding="utf-8", buffering=1)
        self.path = path
        for line in self._early:
            self._events.write(line)

    def _make_room(self):
        """上限を超えていたら、古い会話の記録から消す。自分が付けた形の名前のフォルダーだけが対象。"""
        folders = sorted(p for p in self.root.iterdir() if p.is_dir() and _NAME.fullmatch(p.name))
        sizes = {p: sum(f.stat().st_size for f in p.iterdir() if f.is_file()) for p in folders}
        total = sum(sizes.values())
        for p in folders:
            if total <= self.max_gb * 1e9:
                break
            shutil.rmtree(p, ignore_errors=True)
            total -= sizes[p]
            print(f"[record] 上限を超えたため古い記録を消しました: {p.name}", flush=True)

    def tick(self, pcm):
        """相手の声の80ms。これが時計になる。"""
        def work():
            if not self.path:
                self._open()
            self._mic.write(pcm)
            out, self._mix = self._mix[:_VOICE_FRAME], self._mix[_VOICE_FRAME:]
            self._voice.write(_add(self._next_voice(), np.pad(out, (0, _VOICE_FRAME - len(out)))))
        self._safe(work)
        self.t += len(pcm) / 16000

    def _next_voice(self):
        """返答の次の80ms。再生位置は飛び飛びに届くので、1コマ先までは続きを埋めて音を途切れさせない。"""
        if self._played - self._written > 18 * _VOICE_FRAME:  # 1.5秒以上遅れたら追いつく
            self._written = self._played - _VOICE_FRAME
        if not self._played or self._written >= self._played + _VOICE_FRAME:
            return np.zeros(_VOICE_FRAME, np.int16)
        out = self._reply[self._written:self._written + _VOICE_FRAME]
        self._written += len(out)
        return np.pad(out, (0, _VOICE_FRAME - len(out)))

    def sent(self, epoch, pcm):
        """返答の音声を送った。再生されるまでは書かない。"""
        if epoch != self._epoch:
            self._mix = _add(self._mix, self._reply[self._written:self._played])  # 前の返答の末尾
            self._epoch, self._reply, self._written, self._played = epoch, pcm[:0], 0, 0
        self._reply = np.concatenate([self._reply, pcm])

    def played(self, epoch, ms):
        if epoch == self._epoch:
            self._played = min(int(ms * 24), len(self._reply))

    def stopped(self):
        """返答をやめた。残りは再生されない。"""
        self._epoch, self._reply, self._written, self._played = None, self._reply[:0], 0, 0

    def backchannel(self, pcm):
        self._mix = _add(self._mix, pcm)

    def event(self, kind, data):
        line = json.dumps({"t": round(self.t, 2), "at": round(time.time(), 3), "event": kind, **data}, ensure_ascii=False) + "\n"
        if self.path:
            self._safe(lambda: self._events.write(line))
        else:
            self._early.append(line)

    def label(self, start, end, text):
        """Audacity の「ラベルを読み込む」で開ける形。"""
        if self.path:
            line = "%.2f\t%.2f\t%s\n" % (max(0, start), max(start, end), re.sub(r"\s+", " ", text))
            self._safe(lambda: self._labels.write(line))

    def close(self):
        if self.path:
            for f in (self._mic, self._voice, self._events, self._labels):
                try:
                    f.close()
                except OSError as e:
                    print(f"[record] {e}", flush=True)
            self.path = None
        self.failed = True
