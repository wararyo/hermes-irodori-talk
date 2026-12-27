"""80msごとの発話検出。音量に加えて、声の帯域の割合と声帯の周期性を見て、打鍵音などを除く。"""
import numpy as np

RATE, FRAME, _FFT = 16000, 1280, 2048
_freqs = np.fft.rfftfreq(_FFT, 1 / RATE)
_VOICE = (_freqs >= 100) & (_freqs <= 3800)
_LAGS = slice(RATE // 420, RATE // 80 + 1)


class Vad:
    def __init__(self, vad_rms=0.010, barge_in_rms=0.018):
        self.vad_rms, self.barge_in_rms = vad_rms, barge_in_rms
        self.floor, self.speaker, self._heard, self._recent = 0.003, 0.0, False, False

    def step(self, frame, ai_speaking):
        """(声か, 音量) を返す。"""
        x = frame - frame.mean()
        rms = float(np.sqrt(np.mean(x * x)))
        ratio, periodic = 0.0, False
        if rms >= 0.004:
            power = np.abs(np.fft.rfft(x, _FFT)) ** 2
            ratio = float(power[_VOICE].sum() / (power.sum() + 1e-12))
            if ratio >= 0.45:
                ac = np.fft.irfft(power, _FFT)
                periodic = ratio >= 0.5 and float(ac[_LAGS].max() / (ac[0] + 1e-12)) >= 0.28
        if ai_speaking:
            level = max(self.barge_in_rms, self.floor * 2.8)
            voiced = rms >= level and (periodic or (ratio >= 0.55 and rms >= level * 1.6))
        else:
            level = max(self.vad_rms, self.floor * 2.6)
            voiced = rms >= level and (periodic or (self._recent and ratio >= 0.5 and rms >= level * 1.15))
        self._recent = voiced
        if not voiced and rms < 0.025:
            self.floor = min(0.015, max(0.0018, 0.95 * self.floor + 0.05 * rms))
        elif voiced and periodic and not ai_speaking and rms >= max(0.015, self.floor * 3.5):
            level = rms if not self._heard else 0.92 * self.speaker + 0.08 * rms
            self.speaker, self._heard = min(0.35, max(0.018, level)), True
        return voiced, rms

    def gain(self, chunk, target, limit):
        """小さい声を持ち上げる倍率。無音は持ち上げない。"""
        ref = max(float(np.sqrt(np.mean(chunk * chunk))), self.speaker)
        return 1.0 if ref < 0.005 else min(limit, max(1.0, target / ref))


def leveled(chunk, gain):
    x = (chunk - chunk.mean()) * gain
    peak = float(np.abs(x).max()) if x.size else 0.0
    return (x * (0.95 / peak) if peak > 0.95 else x).astype(np.float32)
