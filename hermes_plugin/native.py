"""ネイティブ子プロセスの起動・所有権・終了を一試行内で管理する。"""
from __future__ import annotations

import errno
import hmac
import http.client
import json
import os
import secrets
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from .host import channel, files, layout as host_layout, process
from .runtime import GGUF, MMPROJ, SPEECH_MODEL, RuntimeLayout
from .settings import ROOT, ConfigError, load_settings
from .supervisor import CONFIG_EXIT, OWNER_FD, Health

HOST = "127.0.0.1"
owner_socket = channel.owner_socket
ROLES = ("speech", "bridge", "server")
DIAGNOSTICS = frozenset({"state directory is locked", "configured loopback port is occupied",
                         "configured loopback port is temporarily unavailable; retrying",
                         "invalid bridge token file", "required native runtime files are unavailable",
                         "native child could not start; see the role log", "could not initialize native runtime",
                         "native descendants did not exit within the shutdown budget",
                         *(f"{role} exited; see {role}.stderr.log" for role in ROLES)})


class Conflict(RuntimeError):
    """設定を直すまで解消しない。再試行しない。"""


class Unavailable(RuntimeError):
    """時間を置けば解消しうる。監督側が間隔を空けて再試行する。"""


@dataclass(frozen=True)
class Role:
    name: str
    argv: tuple
    port: int
    env: dict
    path: str = "/health"
    proof: bytes | None = None


def make_roles(env):
    """音声合成には Hermes のホームすら渡さず、speech.cpp の curl 解決も禁止する。"""
    state, models, profile = (Path(env[key]) for key in ("IRODORI_TALK_LAUNCH_STATE_DIR", "IRODORI_TALK_LAUNCH_MODEL_DIR", "HERMES_HOME"))
    voice = env["IRODORI_TALK_LAUNCH_VOICE_SAMPLE"]
    if not voice:
        bundled_voice = ROOT / "assets/mizuha/mizuha.voice.gguf"
        if bundled_voice.is_file():
            voice = str(bundled_voice)
    ports = {name: int(env[f"IRODORI_TALK_LAUNCH_{name.upper()}_PORT"]) for name in ("http", "bridge", "speech")}
    options = load_settings({"state_dir": str(state), "model_dir": str(models), "voice_sample": voice,
                             **{key + "_port": value for key, value in ports.items()}}.get, state)
    layout = RuntimeLayout(options)
    asr = layout.validate()
    token = str(state / "bridge-token")
    child_base = {**host_layout.system_env(), "LANG": "C.UTF-8", "HOME": str(state), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    # v0.20.0 は posix_spawnp で curl を探す。絶対パスで speech を実行し、PATH にはディレクトリを与えない。
    speech_env = {**child_base, "PATH": host_layout.NO_COMMANDS, "SPEECH_MODEL_DIR": str(layout.speech_models),
                  "SPEECH_NO_UPDATE_CHECK": "1", **host_layout.NO_DOWNLOADS, **host_layout.library_env(layout.speech.parent)}
    speech = (str(layout.speech), "serve", SPEECH_MODEL, "--host", HOST, "--port", str(ports["speech"]),
              "--codec-decoder", "w384-48k")
    if voice:
        speech += ("--add-voice", f"sample_voice={voice}")
    proof = secrets.token_bytes(32)
    server = {**child_base,
              **{k: v for k, v in env.items() if k.startswith("IRODORI_TALK_") and k not in {
                  OWNER_FD, "IRODORI_TALK_CONFIG", "IRODORI_TALK_MANAGED", "IRODORI_TALK_MANAGED_HEALTH_KEY",
                  "IRODORI_TALK_LISTEN_FD", "IRODORI_TALK_NATIVE_MANAGED",
                  "IRODORI_TALK_HERMES_BIN", "IRODORI_TALK_HERMES_HOME",
                  "IRODORI_TALK_ASR_MODEL_DIR",
              } and not k.startswith(("IRODORI_TALK_BRIDGE_", "IRODORI_TALK_LAUNCH_"))},
              "IRODORI_TALK_SERVER_HOST": HOST, "IRODORI_TALK_SERVER_PORT": str(ports["http"]),
              "IRODORI_TALK_SERVER_LOG": str(state / "session.jsonl"), "IRODORI_TALK_MANAGED_HEALTH_KEY": proof.hex(),
              "IRODORI_TALK_MODEL_GGUF": str(models / GGUF), "IRODORI_TALK_MODEL_MMPROJ": str(models / MMPROJ),
              "IRODORI_TALK_MODEL_SHIM": str(layout.lib / host_layout.SHIM), "IRODORI_TALK_MODEL_LLAMA_DIR": str(layout.lib),
              **host_layout.library_env(layout.lib), "IRODORI_TALK_TTS_SPAWN": "", "IRODORI_TALK_TTS_VOICE": "sample_voice" if voice else "none",
              "IRODORI_TALK_TTS_URL": f"http://{HOST}:{ports['speech']}",
              "IRODORI_TALK_HERMES_URL": f"http://{HOST}:{ports['bridge']}", "IRODORI_TALK_HERMES_TOKEN_FILE": token,
              "IRODORI_TALK_PHOTO_DIR": str(state / "photos")}
    if asr is not None:
        server["IRODORI_TALK_ASR_MODEL_DIR"] = str(asr)
    if (state / "faces").is_dir():
        server["IRODORI_TALK_PERSONA_FACES"] = str(state / "faces")
    elif (ROOT / "assets/mizuha/faces").is_dir():
        server["IRODORI_TALK_PERSONA_FACES"] = str(ROOT / "assets/mizuha/faces")
    bridge = {**child_base, "HERMES_HOME": str(profile), "IRODORI_TALK_MANAGED": "1", "IRODORI_TALK_NATIVE_MANAGED": "1",
              "IRODORI_TALK_BRIDGE_BASE": str(state), "IRODORI_TALK_BRIDGE_BIND": HOST,
              "IRODORI_TALK_BRIDGE_PORT": str(ports["bridge"]), "IRODORI_TALK_BRIDGE_TOKEN_FILE": token}
    for key in ("MODEL", "PROVIDER", "REASONING", "TIMEOUT", "BUDGET", "DEEP_BUDGET"):
        full = f"IRODORI_TALK_BRIDGE_{key}"
        if full in env:
            bridge[full] = env[full]
    return state, (
        Role("speech", speech, ports["speech"], speech_env),
        Role("bridge", (sys.executable, "-I", "-B", str(ROOT / "app/bridge.py")), ports["bridge"], bridge),
        Role("server", (str(layout.python), "-s", "-B", "-m", "server"), ports["http"], server, "/healthz", proof),
    )


def _listener(port, *, listen=False):
    with ExitStack() as stack:
        try:
            sock = stack.enter_context(process.bind(HOST, port))
            if listen:
                sock.listen(64)
        except BlockingIOError:
            raise Unavailable("configured loopback port is temporarily unavailable; retrying") from None
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                raise Conflict("configured loopback port is occupied") from None
            raise
        stack.pop_all()
        return sock


def _healthy(role, child):
    if child.poll() is not None or not process.is_listening(child.pid, HOST, role.port):
        return Health.DOWN
    health = Health.READY
    challenge = secrets.token_hex(16) if role.proof else ""
    connection = http.client.HTTPConnection(HOST, role.port, timeout=.3)
    try:
        connection.request("GET", role.path, headers={"X-Irodori-Talk-Health-Challenge": challenge} if challenge else {})
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                return Health.DOWN
            if role.proof:
                expected = hmac.digest(role.proof, challenge.encode("ascii"), "sha256").hex()
                got = response.getheader("X-Irodori-Talk-Health-Proof", "")
                if not hmac.compare_digest(expected.encode(), got.encode("latin-1")):
                    return Health.DOWN
            if role.name == "bridge":
                body = response.read(4097)
                if len(body) > 4096:
                    return Health.DOWN
                status = json.loads(body)
                connected = status.get("gateway_connected") if isinstance(status, dict) else None
                if connected is False:
                    health = Health.GATEWAY_DETACHED
                elif connected is not True:
                    return Health.DOWN
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return Health.DOWN
    finally:
        connection.close()
    return health if child.poll() is None and process.is_listening(child.pid, HOST, role.port) else Health.DOWN


def _token(state):
    path = state / "bridge-token"
    try:
        try:
            fd = files.open_private(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            with os.fdopen(files.open_private(path, os.O_RDONLY), "rb") as file:
                token = file.read(513).strip()
                if not 0 < len(token) <= 512 or not all(33 <= byte < 127 for byte in token):
                    raise ValueError("invalid token")
        else:
            with os.fdopen(fd, "wb") as file:
                file.write(secrets.token_hex(32).encode() + b"\n")
    except (OSError, ValueError):
        raise Conflict("invalid bridge token file") from None


def _spawn(scope, role, state, listener):
    path = state / f"{role.name}.stderr.log"
    try:
        with os.fdopen(files.open_private(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY), "ab") as log:
            if os.fstat(log.fileno()).st_size > 4 * 1024 * 1024:
                path.replace(path.with_suffix(".log.1"))
                return _spawn(scope, role, state, listener)
            return scope.spawn(role.argv, env=role.env, cwd=ROOT, log=log, listener=listener)
    except (OSError, subprocess.SubprocessError):
        raise Conflict("native child could not start; see the role log") from None


def _shutdown(scope, children):
    if not scope.stop(children.values()):
        raise Conflict("native descendants did not exit within the shutdown budget")


def run(state, roles, owner):
    """本番では make_roles() のみがコマンドを構成。テストはここへプロセス fixture を渡せる。"""
    children = {}
    if not owner.poll():
        return 0
    try:
        scope = process.ProcessScope()
        with ExitStack() as stack:
            lock = stack.enter_context(os.fdopen(files.open_private(state / "native.lock", os.O_CREAT | os.O_RDWR), "rb"))
            try:
                files.lock_file(lock)
            except BlockingIOError:
                raise Conflict("state directory is locked") from None
            if not owner.poll():
                return 0
            listeners = {role.name: stack.enter_context(_listener(role.port, listen=True))
                         for role in roles if role.name != "speech"}
            speech = roles[0]
            with _listener(speech.port):
                pass  # speech.cpp は継承 FD を受け取れないので、起動後も待受の持ち主を確認する。
            _token(state)
            stack.callback(_shutdown, scope, children)
            while owner.poll():
                for name, child in children.items():
                    if child.poll() is not None:
                        print(f"{name} exited; see {name}.stderr.log", file=sys.stderr, flush=True)
                        return 1
                if not children:
                    children["speech"] = _spawn(scope, speech, state, None)
                if len(children) == 1:
                    if _healthy(speech, children["speech"]):
                        for role in roles[1:]:
                            if not owner.poll():
                                return 0
                            children[role.name] = _spawn(scope, role, state, listeners[role.name])
                    elif process.is_taken(children["speech"].pid, HOST, speech.port):
                        raise Conflict("configured loopback port is occupied")
                if (challenge := owner.receive()) is not None:
                    health = Health.DOWN
                    if len(children) == len(roles):
                        health = Health.READY
                        for role in roles:
                            if not owner.poll():
                                return 0
                            result = _healthy(role, children[role.name])
                            if result is Health.DOWN:
                                health = result
                                break
                            if result is Health.GATEWAY_DETACHED:
                                health = result
                    if owner.poll():
                        owner.answer(challenge, health)
        return 0
    except Conflict as error:
        print(str(error), file=sys.stderr, flush=True)
        return CONFIG_EXIT
    except Unavailable as error:
        print(str(error), file=sys.stderr, flush=True)
        return 1
    except (OSError, ValueError):
        print("could not initialize native runtime", file=sys.stderr, flush=True)
        return CONFIG_EXIT


def main():
    os.umask(0o077)
    try:
        with owner_socket(int(os.environ[OWNER_FD])) as owner_channel:
            # poll() は届いた分を読み込むことがある。作り直すと失われるので、最後まで同じ Owner を使う。
            owner = channel.Owner(owner_channel)
            if not owner.poll():
                return 0
            state, roles = make_roles(os.environ)
            return run(state, roles, owner)
    except ConfigError:
        print("required native runtime files are unavailable", file=sys.stderr, flush=True)
    except (OSError, ValueError, KeyError):
        print("could not initialize native runtime", file=sys.stderr, flush=True)
    return CONFIG_EXIT
