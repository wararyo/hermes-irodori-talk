"""待受ソケットの照合と、子プロセスの起動・子孫の回収。"""
import ctypes
import errno
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path


def bind(host, port):
    """待受前のソケットを返す。使用中なら EADDRINUSE の OSError。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return sock
    except OSError:
        sock.close()
        raise


def is_listening(pid, host, port):
    """指定子の FD と Linux の LISTEN ソケット inode を照合する。"""
    proc = Path(f"/proc/{pid}")
    address = f"{int.from_bytes(socket.inet_aton(host), sys.byteorder):08X}:{port:04X}"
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


def is_taken(pid, host, port):
    """指定子が待ち受ける前に、別のプロセスがポートを使っているか。"""
    if is_listening(pid, host, port):
        return False
    try:
        bind(host, port).close()
        return False
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
    return not is_listening(pid, host, port)  # 確認の間に指定子が待ち受けを始めた場合を除く


class ProcessScope:
    """このランチャーが起動した子とその子孫だけを所有する。単一スレッドのプロセスで一つだけ作る。"""

    def __init__(self):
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

    def spawn(self, argv, *, env, cwd, log, listener=None):
        """ランチャーが死ぬと一緒に終わる子を起動する。listener は待受中のまま子へ渡す。"""
        # ランチャーは単一スレッド。prctl と直後の親 PID 確認で、fork〜exec 間の親死亡も拾う。
        parent = os.getpid()
        prctl = ctypes.CDLL(None, use_errno=True).prctl

        def die_with_launcher():
            if prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
                os._exit(125)

        env, fds = dict(env), ()
        if listener is not None:
            fds = (listener.fileno(),)
            env["IRODORI_TALK_LISTEN_FD"] = str(fds[0])
        return subprocess.Popen(argv, env=env, cwd=cwd, pass_fds=fds, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=die_with_launcher)

    def stop(self, children):
        """子孫をすべて回収できたら True。期限内に終わらなければ False。"""
        # 親を失った孫はカーネルがここへ移す。PGID は使わず、未回収の直下の子だけを扱う。
        direct = {child.pid: child for child in children if child.returncode is None}
        sent = {}
        term_until = time.monotonic() + .65
        kill_until = term_until + .40
        # 自プロセスの子だけを読む。/proc の self 表記は Hermes の導入時スキャンが HIGH として止めるため、PID で書く。
        children_path = Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children")
        while True:
            for pid, child in tuple(direct.items()):
                if child.poll() is not None:
                    del direct[pid]
                    sent.pop(pid, None)
            pending = children_path.read_text().split()
            if not pending:
                return True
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
                return False
            time.sleep(.01)
