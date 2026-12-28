"""config.toml を読み、環境変数 IRODORI_TALK_<節>_<項目> で上書きする。"""
import os
from pathlib import Path
from types import SimpleNamespace

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
# 人格の設定例に載せていた一文。委譲が有効なときだけ使う delegate に固定する。
DELEGATE_RULE = "質問や依頼は自分で説明せず、決まった形式で ask_hermes に渡してください。"
_PATHS = {("server", "tls_cert"), ("server", "tls_key"), ("server", "frontend"), ("server", "log"), ("record", "dir"), ("photo", "dir"), ("model", "gguf"),
          ("model", "mmproj"), ("model", "shim"), ("model", "llama_dir"), ("persona", "prompts"), ("persona", "faces"), ("tts", "ref_wav"),
          ("tts", "voice_file"), ("asr", "model_dir"), ("hermes", "token_file")}


def _convert(raw, default):
    if isinstance(default, bool):
        return raw.strip().lower() not in ("", "0", "false", "no", "off")
    if isinstance(default, list):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return type(default)(raw)


def load(path=None, env=os.environ):
    data = tomllib.loads(Path(__file__).with_name("config.toml").read_text(encoding="utf-8"))
    path = path or env.get("IRODORI_TALK_CONFIG")
    if path:
        for section, values in tomllib.loads(Path(path).read_text(encoding="utf-8")).items():
            unknown = set(values) - set(data.get(section, {}))
            if unknown:
                raise ValueError(f"{path}: [{section}] に未知の項目があります: {', '.join(sorted(unknown))}")
            data[section].update(values)
    cfg = SimpleNamespace()
    for section, values in data.items():
        for key, default in values.items():
            raw = env.get(f"IRODORI_TALK_{section}_{key}".upper())
            value = _convert(raw, default) if raw is not None else default
            if ((section, key) in _PATHS and value) or (key == "spawn" and "/" in value):  # spawn は PATH 上のコマンド名でもよい
                value = str((ROOT / value).resolve())
            values[key] = value
        setattr(cfg, section, SimpleNamespace(**values))
    return cfg


def load_prompts(persona):
    texts = {n: (Path(persona.prompts) / f"{n}.txt").read_text(encoding="utf-8") for n in ("persona", "turn", "delegate", "overlap", "face", "photo", "waiting")}
    texts["persona"] = (persona.prompt.strip() or texts["persona"]).replace(DELEGATE_RULE, "")
    texts["delegate"] = DELEGATE_RULE + "\n\n" + texts["delegate"].replace(DELEGATE_RULE, "").strip()
    return {n: t.strip().replace("{name}", persona.name) for n, t in texts.items()}
