"""Hermes の既知の設定だけを、型を検査してランタイムに渡す。"""
import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORTS = {"http_port": 18765, "bridge_port": 18790, "speech_port": 17860}
SERVER_FIELDS = {
    "name": ("persona", "name"), "persona": ("persona", "prompt"),
    "recall_hours": ("persona", "recall_hours"), "speed": ("tts", "speed"),
    "voice_style": ("tts", "style"), "emotion": ("tts", "emotion"),
    "speak_prob": ("turn", "speak_prob"), "speak_silence": ("turn", "speak_silence"),
    "commit_silence": ("turn", "commit_silence"), "interrupt_prob": ("overlap", "interrupt_prob"),
    "barge_in_rms": ("audio", "barge_in_rms"), "backchannel": ("backchannel", "enabled"),
    "backchannel_cooldown": ("backchannel", "cooldown"),
}
# 通信先・ファイルの読書き・録音などは専用の設定かランチャーだけが変更する。
RESERVED = {
    "record": None,
    "server": {"host", "port", "tls_cert", "tls_key", "frontend", "log", "allowed_origins", "log_text"},
    "model": {"gguf", "mmproj", "shim", "llama_dir"},
    "persona": {"prompts", "faces"},
    "tts": {"url", "voice", "spawn", "model", "codec_decoder", "ref_wav", "voice_file"},
    "asr": {"model_dir"},
    "hermes": {"mode", "url", "token_file"},
    "photo": {"dir"},
}
SIGNED = {("backchannel", "delta_min"), ("turn", "speak_margin"), ("turn", "speak_margin_paused")}
AT_LEAST_ONE = {("turn", "probe_frames"), ("model", "n_ctx"), ("model", "top_k"),
                ("model", "max_tokens"), ("asr", "threads"), ("photo", "max_mb"), ("photo", "max_gb")}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    runtime_enabled: bool
    state_dir: Path
    model_dir: Path
    voice_sample: Path | None
    http_port: int
    bridge_port: int
    speech_port: int
    startup_timeout: float
    server_env: dict[str, str]
    bridge_env: dict[str, str]


def _path(value, default, key):
    if value is None or value == "":
        return default
    if not isinstance(value, (str, Path)) or "\0" in str(value) or not Path(value).is_absolute():
        raise ConfigError(f"{key} must be an absolute path")
    return Path(value)


def _bool(value, key):
    if type(value) is not bool:
        raise ConfigError(f"{key} must be true or false")
    return value


def _number(value, key, low, high=math.inf, *, integer=False):
    try:
        if type(value) in ((int,) if integer else (int, float)) and math.isfinite(value) and low <= value <= high:
            return value
    except OverflowError:
        pass
    raise ConfigError(f"{key} must be a finite {'integer' if integer else 'number'} in range [{low}, {high}]")


def _server_value(value, default, target, label):
    if type(default) is bool:
        return str(int(_bool(value, label)))
    if type(default) in (int, float):
        if target == ("tts", "speed"):
            limits = (0.5, 2.0)
        elif "prob" in target[1].split("_"):
            limits = (0, 1)
        else:
            limits = ((-math.inf if target in SIGNED else 1 if target in AT_LEAST_ONE else 0), math.inf)
        return str(_number(value, label, *limits, integer=type(default) is int))
    if not isinstance(value, str) or "\0" in value:
        raise ConfigError(f"{label} must be a string")
    return value


def _server_env(get_config):
    defaults = tomllib.loads((ROOT / "server/config.toml").read_text(encoding="utf-8"))
    fields = {target: field for field, target in SERVER_FIELDS.items()}
    chosen = {target: (field, value) for target, field in fields.items()
              if (value := get_config(field, None)) is not None}
    advanced = get_config("advanced", {})
    if not isinstance(advanced, dict) or set(advanced) - set(defaults):
        raise ConfigError("advanced must be a mapping of known sections")
    for section, values in advanced.items():
        if not isinstance(values, dict) or set(values) - set(defaults[section]):
            raise ConfigError(f"advanced.{section} must be a mapping of known fields")
        for key, value in values.items():
            target = (section, key)
            label = f"advanced.{section}.{key}"
            if target in fields:
                raise ConfigError(f"{label} has its own setting: {fields[target]}")
            reserved = RESERVED.get(section, ())
            if reserved is None or key in reserved:
                raise ConfigError(f"{label} is controlled by the launcher")
            chosen[target] = (label, value)
    return {f"IRODORI_TALK_{section}_{key}".upper(): _server_value(value, defaults[section][key], (section, key), label)
            for (section, key), (label, value) in chosen.items()}


def state_directory(get_config, data_dir):
    return _path(get_config("state_dir", None), Path(data_dir), "state_dir")


def load_settings(get_config, data_dir):
    """platforms の extra や環境変数を設定として扱わない。"""
    state = state_directory(get_config, data_dir)
    ports = {key: _number(get_config(key, default), key, 1024, 65535, integer=True)
             for key, default in PORTS.items()}
    if len(set(ports.values())) != len(ports):
        raise ConfigError("http_port, bridge_port and speech_port must be distinct")
    bridge = {}
    for key, default, minimum in (("bridge_timeout", 240.0, .01), ("bridge_budget", 30.0, 0),
                                  ("bridge_deep_budget", 200.0, 0)):
        bridge[f"IRODORI_TALK_{key.upper()}"] = str(_number(get_config(key, default), key, minimum))
    for key, pattern in (("bridge_model", r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*"),
                         ("bridge_provider", r"[A-Za-z0-9][A-Za-z0-9._-]*"),
                         ("bridge_reasoning", r"none|minimal|low|medium|high|xhigh")):
        if (value := get_config(key, "")) != "":
            if not isinstance(value, str) or not re.fullmatch(pattern, value):
                raise ConfigError(f"{key} has an invalid value")
            bridge[f"IRODORI_TALK_{key.upper()}"] = value
    server = _server_env(get_config)
    server["IRODORI_TALK_RECORD_DIR"] = str(state / "recordings") if _bool(get_config("record", False), "record") else ""
    server["IRODORI_TALK_RECORD_MAX_GB"] = str(_number(get_config("record_max_gb", 10.0), "record_max_gb", .01))
    return Settings(_bool(get_config("runtime_enabled", False), "runtime_enabled"), state,
                    _path(get_config("model_dir", None), state / "models/gemma-4-E4B-it", "model_dir"),
                    _path(get_config("voice_sample", None), None, "voice_sample"),
                    **ports, startup_timeout=_number(get_config("startup_timeout", 900.0), "startup_timeout", .01),
                    server_env=server, bridge_env=bridge)
