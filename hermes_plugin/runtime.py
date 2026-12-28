"""セットアップとランチャーが共有する資材・準備記録の契約。ダウンロードは行わない。"""
import csv
import ctypes
import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .settings import ROOT, ConfigError, Settings

# speech.cpp v0.20.0 の catalog。w384-48k デコーダはこの GGUF に内蔵される。
SPEECH_MODEL = "irodori-tts-v5-pdd2:f16"
SPEECH_FILE = Path("sakasegawa--Irodori-TTS-v5-Small-PDD-2step-GGUF") / (
    "56568efbfcd651d05cb5449ecc1e63df684b8d9e1b86f37ed097d4f1ae0f9475") / (
    "Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf")
GGUF = "gemma-4-E4B-it-Q4_0.gguf"
MMPROJ = "mmproj-gemma-4-E4B-it-BF16.gguf"
MODEL_KEYS = ("gemma", "mmproj", "irodori")
LIBRARIES = ("libduplex.so", "libllama.so", "libmtmd.so", "libggml.so", "libggml-base.so", "libggml-cpu.so")
SPEECH_FILES = {"speech": ("runtime/bin/speech", 0o755), "libspeech.so.4": ("runtime/bin/libspeech.so.4", 0o644)}
SENSEVOICE_DIR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
ASR_FILES = {f"{SENSEVOICE_DIR}/{name}": (f"models/sensevoice/{name}", 0o644)
             for name in ("model.int8.onnx", "tokens.txt")}
PYTHON = "runtime/venv/bin/python"
NATIVE_MARKER = "runtime/native.json"
SPEECH_MARKER = "runtime/speech.json"
ASR_MARKER = "models/sensevoice/install.json"
CORE = ROOT / "runtime/requirements-linux.txt"
ASR = ROOT / "runtime/requirements-sensevoice-linux.txt"


def manifest_data():
    with (ROOT / "runtime/artifacts.toml").open("rb") as file:
        return tomllib.load(file)


def native_identity(backend, pins):
    return {"recipe": 1, "backend": backend, **{name: pin["rev"] for name, pin in pins.items()}}


def native_files(backend):
    libs = LIBRARIES + (("libggml-vulkan.so",) if backend == "vulkan" else ())
    return {f"runtime/lib/{name}": 0o644 for name in libs}


def library_path(relative):
    return re.fullmatch(r"runtime/lib/(?:lib(?:llama|mtmd|ggml(?:-[a-z\d-]+)?))\.so(?:\.\d+)*", relative)


def access(path, mode):
    return os.access(path, mode, effective_ids=True)


def render_devices():
    try:
        return [path for path in sorted(Path("/dev/dri").glob("renderD*")) if path.is_char_device() and not path.is_symlink()]
    except OSError:
        return []


def usable_render_devices(devices):
    return [path for path in devices if access(path, os.R_OK | os.W_OK)]


def vulkan_loader_available():
    try:
        ctypes.CDLL("libvulkan.so.1")  # ローダーを解決するだけ。Vulkan API を呼ばずデバイスは開かない。
        return True
    except OSError:
        return False


def require_owned_directory(path, *, missing_ok=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022
            or not access(path, os.R_OK | os.X_OK)):
        raise ConfigError(f"directory must be owned by this user, accessible, not a symlink, and not writable by others: {path}")


def validate_state(path, *, missing_ok=False):
    if not path.is_absolute() or path == Path("/") or path.resolve() != path:
        raise ConfigError("state directory must be an absolute canonical path without symlinks other than /")
    require_owned_directory(path, missing_ok=missing_ok)


def safe_file(root, relative, mode=None):
    """Check managed components without following symlinks or trusting writable parents."""
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or ".." in parts:
        raise ConfigError("invalid relative runtime path")
    path = root
    require_owned_directory(path)
    for part in parts[:-1]:
        path /= part
        require_owned_directory(path)
    path /= parts[-1]
    info = path.lstat()
    needed = os.R_OK | (os.X_OK if mode is not None and mode & 0o100 else 0)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o7022
            or (mode is not None and (not info.st_size or info.st_mode & 0o700 != mode & 0o700))
            or not access(path, needed)):
        raise ConfigError(f"unsafe runtime file: {path}")
    return path, info


def metadata(root, relative):
    path, info = safe_file(root, relative)
    with path.open("rb") as file:
        # Bound metadata, not model files. A receipt can include the full wheel inventory.
        if info.st_size > 2 * 1024 * 1024:
            raise ConfigError("oversized runtime metadata")
        value = json.loads(file.read(2 * 1024 * 1024 + 1))
    if not isinstance(value, dict):
        raise ConfigError("invalid runtime metadata")
    return value


def requirements(with_asr, *, only_asr=False):
    paths = (ASR,) if only_asr else (CORE, ASR) if with_asr else (CORE,)
    names = {}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith('#'):
                name, version = line.split('==')
                names[name.replace('-', '_')] = version
    return names


def wheel_files(root, pins):
    cfg, info = safe_file(root, "runtime/venv/pyvenv.cfg")
    if info.st_size > 16384:
        raise ConfigError("invalid pyvenv.cfg")
    settings = dict(line.split(" = ", 1) for line in cfg.read_text(encoding="utf-8").splitlines() if " = " in line)
    version = re.fullmatch(r"(3\.(?:12|13|14))\.\d+.*", settings.get("version", ""))
    if not version or settings.get("include-system-site-packages") != "false":
        raise ConfigError("invalid isolated Python environment")
    files = {PYTHON: 0o755, "runtime/venv/pyvenv.cfg": None}
    site = Path(f"runtime/venv/lib/python{version[1]}/site-packages")
    for name, pinned in pins.items():
        dist = site / f"{name}-{pinned}.dist-info"
        record, info = safe_file(root, dist / "RECORD")
        if not info.st_size or info.st_size > 1024 * 1024:
            raise ConfigError("invalid Python wheel inventory")
        files[str(dist / "METADATA")] = None
        files[str(dist / "RECORD")] = None
        with record.open(encoding="utf-8", newline="") as reader:
            for row in csv.reader(reader):
                if len(row) != 3:
                    raise ConfigError("invalid Python wheel inventory entry")
                relative = Path(os.path.normpath(site / row[0]))
                if not relative.is_relative_to("runtime/venv"):
                    raise ConfigError("wheel file outside isolated Python environment")
                if relative.suffix != ".pyc":  # bytecode is not an installation prerequisite
                    files[str(relative)] = None
    return files


def model_location(root, model_dir, key, pin):
    if model_dir is not None and key != "irodori" and model_dir != root / "models/gemma-4-E4B-it":
        validate_state(model_dir)
        return model_dir, Path(pin["path"]).name
    return root, pin["path"]


def prepared_name(group):
    return f".irodori-prepared-{group}.json"


def snapshot(root, group, manifest, *, backend="vulkan", model_dir=None):
    """Compare only stat data at launch; setup creates this snapshot after the full checks."""
    assets = manifest["artifact"]
    def stamp(base, relative, mode=None, size=None):
        _, info = safe_file(base, relative, mode)
        if size is not None and info.st_size != size:
            raise ConfigError("model does not match pinned size")
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode]

    if group == "models":
        identity = {key: assets[key]["sha256"] for key in MODEL_KEYS}
        files = {key: stamp(*model_location(root, model_dir, key, assets[key]), size=assets[key]["size"])
                 for key in MODEL_KEYS}
    else:
        if group in ("python", "asr-wheels"):
            identity = requirements(False, only_asr=group == "asr-wheels")
            inventory = wheel_files(root, identity)
        else:
            if group == "native":
                marker = NATIVE_MARKER
                identity = native_identity(backend, manifest["source"])
                expected = native_files(backend)
            elif group == "speech":
                marker, identity, expected = SPEECH_MARKER, assets[f"speech_{backend}"]["sha256"], dict(SPEECH_FILES.values())
            elif group == "asr-model":
                marker, identity, expected = ASR_MARKER, assets["sensevoice"]["sha256"], dict(ASR_FILES.values())
            else:
                raise ValueError("unknown preparation group")
            record = metadata(root, marker)
            files_record = record.get("files")
            if (record.get("identity") != identity or not isinstance(files_record, dict)
                    or expected.keys() - files_record.keys()):
                raise ConfigError("missing or incompatible installation inventory")
            inventory = dict(expected)
            for relative in files_record.keys() - expected.keys():
                if group != "native" or not library_path(relative):
                    raise ConfigError("unexpected installation inventory entry")
                inventory[relative] = 0o644
            if group in ("native", "speech"):
                directory = "runtime/lib" if group == "native" else "runtime/bin"
                require_owned_directory(root / directory)
                if any(f"{directory}/{path.name}" not in inventory for path in (root / directory).iterdir()
                       if re.search(r"\.so(?:\.|$)", path.name)):
                    raise ConfigError("unverified shared library")
        files = {relative: stamp(root, relative, mode) for relative, mode in inventory.items()}
    return {"version": 1, "identity": identity, "files": files}


def prepared(root, group, manifest, **kwargs):
    try:
        record = metadata(root, prepared_name(group))
        return record == snapshot(root, group, manifest, **kwargs)
    except (OSError, ValueError, RecursionError, csv.Error):
        return False


@dataclass(frozen=True)
class RuntimeLayout:
    options: Settings

    @property
    def python(self):
        return self.options.state_dir / PYTHON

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
        """Validate mandatory Vulkan assets and return the optional verified ASR directory."""
        state = self.options.state_dir
        try:
            validate_state(state)
        except FileNotFoundError:
            raise ConfigError("runtime setup required: state_dir is missing") from None
        manifest = manifest_data()
        for group, label in (("native", "Vulkan native libraries"), ("speech", "Vulkan speech.cpp"),
                             ("python", "isolated Python"), ("models", "pinned models")):
            if not prepared(state, group, manifest, model_dir=self.options.model_dir):
                raise ConfigError(f"runtime setup required: missing, changed or unsafe {label}; rerun the corresponding setup operation")
        if not vulkan_loader_available():
            raise ConfigError("runtime setup required: Vulkan loader libvulkan.so.1 is unavailable")
        if not usable_render_devices(render_devices()):
            raise ConfigError("runtime setup required: no renderD* device has effective read/write permission")
        voice = self.options.voice_sample
        if voice is not None and not (voice.is_file() and voice.stat().st_size > 0 and access(voice, os.R_OK)):
            raise ConfigError("voice_sample must be a readable, nonempty file")
        if prepared(state, "asr-wheels", manifest) and prepared(state, "asr-model", manifest):
            return state / "models/sensevoice"
        return None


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
