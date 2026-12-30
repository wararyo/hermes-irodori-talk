"""Linux のネイティブ子プロセスの起動・所有権・終了を一試行内で管理する。"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import hmac
import http.client
import json
import os
import secrets
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from .runtime import GGUF, MMPROJ, SPEECH_MODEL, RuntimeLayout
from .settings import ROOT, ConfigError, load_settings
from .supervisor import CONFIG_EXIT, OWNER_FD, Health

HOST = "127.0.0.1"
ROLES = ("speech", "bridge", "server")
DIAGNOSTICS = frozenset({"state directory is locked", "configured loopback port is occupied",
                         "invalid bridge token file", "required native runtime files are unavailable",
                         "native child could not start; see the role log", "could not initialize native runtime",
                         "native descendants did not exit within the shutdown budget",
                         *(f"{role} exited; see {role}.stderr.log" for role in ROLES)})


class Conflict(RuntimeError):
    pass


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
        bundled_voice = ROOT / "assets/mizuha/sample_voice.voice.gguf"
        if bundled_voice.is_file():
            voice = str(bundled_voice)
    ports = {name: int(env[f"IRODORI_TALK_LAUNCH_{name.upper()}_PORT"]) for name in ("http", "bridge", "speech")}
    options = load_settings({"state_dir": str(state), "model_dir": str(models), "voice_sample": voice,
                             **{key + "_port": value for key, value in ports.items()}}.get, state)
    layout = RuntimeLayout(options)
    asr = layout.validate()
    token = str(state / "bridge-token")
    child_base = {"LANG": "C.UTF-8", "HOME": str(state), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    # v0.20.0 は posix_spawnp で curl を探す。絶対パスで speech を実行し、PATH にはディレクトリを与えない。
    speech_env = {**child_base, "PATH": "/dev/null", "SPEECH_MODEL_DIR": str(layout.speech_models),
                  "SPEECH_NO_UPDATE_CHECK": "1", "LD_LIBRARY_PATH": str(layout.speech.parent)}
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
              "IRODORI_TALK_MODEL_SHIM": str(layout.lib / "libduplex.so"), "IRODORI_TALK_MODEL_LLAMA_DIR": str(layout.lib),
              "LD_LIBRARY_PATH": str(layout.lib), "IRODORI_TALK_TTS_SPAWN": "", "IRODORI_TALK_TTS_VOICE": "sample_voice" if voice else "none",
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


def owner_socket(fd):
    owner = socket.socket(fileno=fd)
    owner.set_inheritable(False)
    if owner.family != socket.AF_UNIX or owner.type != socket.SOCK_SEQPACKET:
        owner.close()
        raise ValueError("invalid owner channel type")
    owner.setblocking(False)
    return owner


class Owner:
    def __init__(self, channel):
        self.channel = channel
        self.closed = False
        self.selector = select.poll()
        self.selector.register(channel, select.POLLIN | select.POLLHUP | select.POLLERR)

    def poll(self, timeout=0):
        if not self.closed:
            for _, flags in self.selector.poll(timeout):
                if flags & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                    self.closed = True
        return not self.closed

    def receive(self, timeout=70):
        if not self.poll(timeout):
            return None
        try:
            packet = self.channel.recv(17)
            if not packet:
                self.closed = True
            return packet if len(packet) == 16 else None
        except BlockingIOError:
            return None

    def answer(self, challenge, health):
        try:
            self.channel.send(challenge + bytes((health,)))
        except BlockingIOError:
            pass  # 古い確認要求は次の試行を妨げない
        except OSError:
            self.closed = True


def _listener(port, *, listen=False):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        if listen:
            sock.listen(64)
        return sock
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            raise Conflict("configured loopback port is occupied") from None
        raise


def _listening(pid, port):
    """指定子の FD と Linux の LISTEN ソケット inode を照合する。"""
    proc = Path(f"/proc/{pid}")
    address = f"{int.from_bytes(socket.inet_aton(HOST), sys.byteorder):08X}:{port:04X}"
    try:
        sockets = set()
        for file in (proc / "fd").iterdir():
            with suppress(FileNotFoundError):
                target = os.readlink(file)
                if target.startswith("socket:["):
                    sockets.add(target[8:-1])
        with (proc / "net/tcp").open() as table:
            next(table, None)
            for line in table:
                cols = line.split()
                if len(cols) > 9 and cols[1] == address and cols[3] == "0A" and cols[9] in sockets:
                    return True
    except OSError:
        pass
    return False


def _healthy(role, child):
    if child.poll() is not None or not _listening(child.pid, role.port):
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
    return health if child.poll() is None and _listening(child.pid, role.port) else Health.DOWN


def _private_fd(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077 and info.st_nlink == 1:
        return fd
    os.close(fd)
    raise PermissionError("unsafe private file")


def _token(state):
    path = state / "bridge-token"
    try:
        try:
            fd = _private_fd(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            with os.fdopen(_private_fd(path, os.O_RDONLY), "rb") as file:
                token = file.read(513).strip()
                if not 0 < len(token) <= 512 or not all(33 <= byte < 127 for byte in token):
                    raise ValueError("invalid token")
        else:
            with os.fdopen(fd, "wb") as file:
                file.write(secrets.token_hex(32).encode() + b"\n")
    except (OSError, ValueError):
        raise Conflict("invalid bridge token file") from None


def _spawn(role, state, listener):
    # ランチャーは単一スレッド。prctl と直後の親 PID 確認で、fork〜exec 間の親死亡も拾う。
    parent = os.getpid()
    prctl = ctypes.CDLL(None, use_errno=True).prctl

    def die_with_launcher():
        if prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            os._exit(125)

    path = state / f"{role.name}.stderr.log"
    try:
        env, fds = dict(role.env), ()
        if listener is not None:
            fds = (listener.fileno(),)
            env["IRODORI_TALK_LISTEN_FD"] = str(fds[0])
        with os.fdopen(_private_fd(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY), "ab") as log:
            if os.fstat(log.fileno()).st_size > 4 * 1024 * 1024:
                path.replace(path.with_suffix(".log.1"))
                return _spawn(role, state, listener)
            return subprocess.Popen(role.argv, env=env, cwd=ROOT, pass_fds=fds, start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=die_with_launcher)
    except (OSError, subprocess.SubprocessError):
        raise Conflict("native child could not start; see the role log") from None


def _own_descendants():
    # 専用の単一スレッドのランチャーだけを subreaper にする。Gateway の子は対象外。
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    if prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")
    # pidfd 非対応環境では起動前に失敗させる (signal 0 はシグナルを送らない)。
    fd = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(fd, 0)
    finally:
        os.close(fd)


def _shutdown(children):
    # 親を失った孫はカーネルがここへ移す。PGID は使わず、未回収の直下の子だけを扱う。
    direct = {child.pid: child for child in children.values() if child.returncode is None}
    sent = {}
    term_until = time.monotonic() + .65
    kill_until = term_until + .40
    children_path = Path(f"/proc/self/task/{os.getpid()}/children")
    while True:
        for pid, child in tuple(direct.items()):
            if child.poll() is not None:
                del direct[pid]
                sent.pop(pid, None)
        pending = children_path.read_text().split()
        if not pending:
            return
        now = time.monotonic()
        sig = signal.SIGTERM if now < term_until else signal.SIGKILL
        for pid in map(int, reversed(pending)):
            if pid not in direct and os.waitpid(pid, os.WNOHANG)[0]:
                sent.pop(pid, None)
                continue
            if sent.get(pid) != sig:
                # Our waitpid is the only reaper: even a concurrently exiting child cannot
                # have its PID recycled before pidfd_open. The signal itself uses the fd.
                with suppress(ProcessLookupError):
                    fd = os.pidfd_open(pid)
                    try:
                        signal.pidfd_send_signal(fd, sig)
                    finally:
                        os.close(fd)
                sent[pid] = sig
        if now >= kill_until:
            raise Conflict("native descendants did not exit within the shutdown budget")
        time.sleep(.01)


def run(state, roles, channel):
    """本番では make_roles() のみがコマンドを構成。テストはここへプロセス fixture を渡せる。"""
    owner = Owner(channel)
    children = {}
    if not owner.poll():
        return 0
    try:
        _own_descendants()
        with ExitStack() as stack:
            lock = stack.enter_context(os.fdopen(_private_fd(state / "native.lock", os.O_CREAT | os.O_RDWR), "rb"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Conflict("state directory is locked") from None
            if not owner.poll():
                return 0
            listeners = {role.name: stack.enter_context(_listener(role.port, listen=True))
                         for role in roles if role.name != "speech"}
            speech = roles[0]
            with _listener(speech.port):
                pass  # speech.cpp は継承 FD を受け取れないので、起動後も inode を確認する。
            _token(state)
            stack.callback(_shutdown, children)
            while owner.poll():
                for name, child in children.items():
                    if child.poll() is not None:
                        print(f"{name} exited; see {name}.stderr.log", file=sys.stderr, flush=True)
                        return 1
                if not children:
                    children["speech"] = _spawn(speech, state, None)
                if len(children) == 1:
                    if _healthy(speech, children["speech"]):
                        for role in roles[1:]:
                            if not owner.poll():
                                return 0
                            children[role.name] = _spawn(role, state, listeners[role.name])
                    elif not _listening(children["speech"].pid, speech.port):
                        try:
                            with _listener(speech.port):
                                pass
                        except Conflict:
                            if not _listening(children["speech"].pid, speech.port):
                                raise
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
    except (OSError, ValueError):
        print("could not initialize native runtime", file=sys.stderr, flush=True)
        return CONFIG_EXIT


def main():
    os.umask(0o077)
    try:
        with owner_socket(int(os.environ[OWNER_FD])) as channel:
            if not Owner(channel).poll():
                return 0
            state, roles = make_roles(os.environ)
            return run(state, roles, channel)
    except ConfigError:
        print("required native runtime files are unavailable", file=sys.stderr, flush=True)
    except (OSError, ValueError, KeyError):
        print("could not initialize native runtime", file=sys.stderr, flush=True)
    return CONFIG_EXIT
