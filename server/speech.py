"""speech.cpp (Irodori-TTS) での音声合成と、SenseVoice での文字起こし。"""
import asyncio
import io
import math
import re
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp
import numpy as np

RATE = 24000
_SHORTEST = 0.55  # 合成できる下限は0.5秒。少し余裕を持たせる


def slower_for_short(error, speed):
    """「予測した長さが短すぎる」エラーなら、収まる速度を返す。それ以外は None。"""
    m = re.search(r"predicted length of ([\d.]+) s.*? is ([\d.]+) s, outside", error)
    if not m or float(m[2]) > 1.0:  # 長すぎる側は、速度を落としても直らない
        return None
    # predicted length は速度を掛ける前の長さ (実測で確認)。今の速度を掛けると元より速くなり、再試行できない
    slower = max(0.5, math.floor(float(m[1]) / _SHORTEST * 1000) / 1000)
    return slower if slower < speed else None


def _half_band():
    n = np.arange(-31, 32)
    h = np.sinc(n / 2 * 0.94) * np.hanning(65)[1:-1]
    return h / h.sum()


_FIR = _half_band()


def decode_wav(raw):
    with wave.open(io.BytesIO(raw)) as w:
        rate, channels = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, channels)[:, 0].astype(np.float32) / 32768
    if rate == RATE * 2:
        return np.convolve(x, _FIR, "same")[::2].astype(np.float32)
    if rate != RATE:
        x = np.interp(np.arange(0, len(x), rate / RATE), np.arange(len(x)), x).astype(np.float32)
    return x


def tail_level(x):
    """終わりぎわの音量。声全体を1とする。語尾まで言い終えていれば、ほぼ0になる。"""
    voiced = x[np.abs(x) > 0.01]
    if len(voiced) < RATE // 10:
        return 0.0
    return float(np.sqrt(np.mean(x[-RATE // 20:] ** 2)) / np.sqrt(np.mean(voiced ** 2)))


def cut_off(x):
    """声が鳴っている途中で終わっているか。速く読ませると、見積もった長さに語尾が収まらないことがある。"""
    return tail_level(x) > 0.18


def tidy_wav(x, limit=None):
    """前後の無音と、語尾の後に離れて鳴る短い雑音を落とし、端をなだらかにする。"""
    step = RATE // 100
    n = len(x) // step
    if n < 5:
        return x
    rms = np.sqrt(np.mean(x[:n * step].reshape(n, step) ** 2, axis=1))
    active = np.flatnonzero(rms >= max(0.006, rms.max() * 0.08))
    if not len(active):
        return x[:0]
    runs = np.split(active, np.flatnonzero(np.diff(active) > 14) + 1)  # 140ms以上の無音で区切った塊
    while len(runs) > 1 and len(runs[-1]) < 24 and rms[runs[-1]].max() < 0.45 * rms.max():
        runs.pop()
    y = x[max(0, runs[0][0] - 2) * step:(runs[-1][-1] + 5) * step].copy()
    if limit:
        y = y[:int(limit * RATE)]
    a, b = min(96, len(y) // 4), min(480, len(y) // 4)
    if b:
        y[:a] *= np.linspace(0, 1, a)
        y[-b:] *= np.cos(np.linspace(0, np.pi / 2, b))
    return y


class Tts:
    def __init__(self, cfg, styles=None):
        self.styles = styles or {}
        self.cfg, self._http, self._count, self._short = cfg, None, 0, {}

    async def start(self):
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))

    async def close(self):
        await self._http.close()

    async def say(self, text, face="neutral"):
        """1つの節を合成して24kHzの波形を返す。節ごとにシードを変えて、抑揚の単調さを避ける。"""
        t = re.sub(r"。{2,}", "。", re.sub(r"[！!]+", "。", text))
        t += "。" if t[-1:] in "。？?" else ""  # 文末を2つにすると、語尾が途切れにくい
        speed, takes, how = self.cfg.speed, [], self.styles.get(face)
        for _ in range(4):
            self._count += 1
            body = {"input": t if how else self.cfg.style + t, "voice": self.cfg.voice, "response_format": "wav",
                    "seed": self.cfg.seed + self._count % 997, "speed": speed}
            if how:
                body["instructions"] = how
            async with self._http.post(f"{self.cfg.url}/v1/audio/speech", json=body) as r:
                raw = await r.read()
                if r.status == 200:
                    wav = decode_wav(raw)
                    takes.append(wav)
                    if cut_off(wav) and len(takes) < 3:  # 少しゆっくりにして、二度まで作り直す
                        speed *= 0.87
                        continue
                    break
            error = raw.decode("utf-8", "replace")
            slower = slower_for_short(error, speed) if r.status == 400 else None
            if slower is None:
                break
            speed = slower
        if takes:
            return tidy_wav(min(takes, key=tail_level))
        raise RuntimeError(f"TTS HTTP {r.status}: {error[:300]}")

    async def say_short(self, text, gain):
        """相槌。同じ言葉は使い回す。"""
        if text not in self._short:
            self._short[text] = tidy_wav(await self.say(text), 1.25)
        return self._short[text] * gain


class Asr:
    def __init__(self, cfg):
        import sherpa_onnx
        folder = Path(cfg.model_dir)
        model = sorted(folder.glob("model*.onnx"), key=lambda p: "int8" not in p.name)[0]
        self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            str(model), str(folder / "tokens.txt"), num_threads=cfg.threads, language="ja", use_itn=True)
        self._pool = ThreadPoolExecutor(1, "asr")
        self._run(np.zeros(8000, np.float32))

    def _run(self, pcm):
        s = self._rec.create_stream()
        s.accept_waveform(16000, pcm)
        self._rec.decode_stream(s)
        text = re.sub(r"<\|[^|]*\|>", "", s.result.text).strip()
        jp = r"[\u3040-\u30ff\u3400-\u9fff、。！？ー]"
        return re.sub(rf"(?<={jp})\s+|\s+(?={jp})", "", text)

    async def text(self, pcm):
        pcm = pcm[-18 * 16000:]
        if len(pcm) < 2000 or float(np.sqrt(np.mean(pcm * pcm))) < 0.004:
            return ""
        return await asyncio.get_running_loop().run_in_executor(self._pool, self._run, pcm)
