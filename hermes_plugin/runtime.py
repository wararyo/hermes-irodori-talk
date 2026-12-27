"""セットアップとランチャーのファイル配置契約。ここからダウンロードは行わない。"""
import os
from dataclasses import dataclass
from pathlib import Path

from .settings import ConfigError, Settings

# speech.cpp v0.20.0 の catalog。w384-48k デコーダはこの GGUF に内蔵される。
SPEECH_MODEL = "irodori-tts-v5-pdd2:f16"
SPEECH_FILE = Path("sakasegawa--Irodori-TTS-v5-Small-PDD-2step-GGUF") / (
    "56568efbfcd651d05cb5449ecc1e63df684b8d9e1b86f37ed097d4f1ae0f9475") / (
    "Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf")
GGUF = "gemma-4-E4B-it-Q4_0.gguf"
MMPROJ = "mmproj-gemma-4-E4B-it-BF16.gguf"
LIBRARIES = ("libduplex.so", "libllama.so", "libmtmd.so", "libggml.so", "libggml-base.so", "libggml-cpu.so")


@dataclass(frozen=True)
class RuntimeLayout:
    options: Settings

    @property
    def python(self):
        return self.options.state_dir / "runtime/venv/bin/python"

    @property
    def speech(self):
        return self.options.state_dir / "runtime/bin/speech"

    @property
    def lib(self):
        return self.options.state_dir / "runtime/lib"

    @property
    def speech_models(self):
        return self.options.state_dir / "models/speech"

    def validate(self):
        state = self.options.state_dir
        if state.exists() and (not state.is_dir() or state.stat().st_uid != os.getuid()
                               or state.stat().st_mode & 0o022):
            raise ConfigError("state_dir must be owned by this user and not writable by others")
        for label, path, mode in (
            ("runtime/venv/bin/python", self.python, os.R_OK | os.X_OK),
            ("runtime/bin/speech", self.speech, os.R_OK | os.X_OK),
            ("runtime/bin/libspeech.so.4", self.speech.parent / "libspeech.so.4", os.R_OK),
            *((f"runtime/lib/{name}", self.lib / name, os.R_OK) for name in LIBRARIES),
            ("Gemma GGUF", self.options.model_dir / GGUF, os.R_OK),
            ("Gemma mmproj", self.options.model_dir / MMPROJ, os.R_OK),
            ("Irodori speech.cpp model", self.speech_models / SPEECH_FILE, os.R_OK),
        ):
            if not _available(path, mode):
                raise ConfigError(f"runtime setup required: missing or unreadable {label}")
        if self.options.voice_sample is not None and not _available(self.options.voice_sample, os.R_OK):
            raise ConfigError("voice_sample must be a readable, nonempty file")


def _available(path, mode):
    try:
        return path.is_file() and path.stat().st_size > 0 and os.access(path, mode)
    except OSError:
        return False


def launcher_env(options, profile_home):
    """Gateway のプロファイルだけをブリッジへの接続に使い、認証情報や .env は渡さない。"""
    return {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HERMES_HOME": str(profile_home),
        "IRODORI_TALK_LAUNCH_STATE_DIR": str(options.state_dir),
        "IRODORI_TALK_LAUNCH_MODEL_DIR": str(options.model_dir),
        "IRODORI_TALK_LAUNCH_VOICE_SAMPLE": str(options.voice_sample or ""),
        "IRODORI_TALK_LAUNCH_HTTP_PORT": str(options.http_port),
        "IRODORI_TALK_LAUNCH_BRIDGE_PORT": str(options.bridge_port),
        "IRODORI_TALK_LAUNCH_SPEECH_PORT": str(options.speech_port),
        **options.server_env,
        **options.bridge_env,
    }
