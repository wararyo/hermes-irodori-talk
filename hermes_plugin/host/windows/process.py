"""待受ソケットの照合と、子プロセスの起動・子孫の回収。"""
import ctypes
import errno
import os
import socket
import subprocess
import time
from contextlib import suppress
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path

_KILL_ON_JOB_CLOSE, _CREATE_SUSPENDED = 0x2000, 0x4
_LISTENERS, _NO_ERROR, _INSUFFICIENT_BUFFER = 3, 0, 122  # TCP_TABLE_OWNER_PID_LISTENER


class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("working_set", ctypes.c_size_t * 2),
                ("active", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD * 2),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


class _TcpRow(ctypes.Structure):  # MIB_TCPROW_OWNER_PID。ポートはネットワーク順
    _fields_ = [("state", w.DWORD), ("address", ctypes.c_ubyte * 4), ("port", ctypes.c_ubyte * 4),
                ("remote", w.DWORD * 2), ("pid", w.DWORD)]


@lru_cache(maxsize=None)
def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (
            ("CreateJobObjectW", w.HANDLE, [ctypes.c_void_p, w.LPCWSTR]),
            ("SetInformationJobObject", w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]),
            ("QueryInformationJobObject", w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]),
            ("AssignProcessToJobObject", w.BOOL, [w.HANDLE, w.HANDLE]),
            ("IsProcessInJob", w.BOOL, [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)]),
            ("GetCurrentProcess", w.HANDLE, []),
            ("OpenProcess", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
            ("WaitForSingleObject", w.DWORD, [w.HANDLE, w.DWORD]),
            ("TerminateProcess", w.BOOL, [w.HANDLE, w.UINT]),
            ("CloseHandle", w.BOOL, [w.HANDLE])):
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, args
    return kernel


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def bind(host, port):
    """待受前のソケットを返す。

    動いているプロセスが使っていれば EADDRINUSE の OSError。それを確認できなければ、前回の子の
    終了待ちなど一時的な失敗とみなして BlockingIOError。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Windows の SO_REUSEADDR は、使用中のポートを重ねて確保できてしまう。逆に、重ねられるのを防ぐ。
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((host, port))
        return sock
    except OSError as error:
        sock.close()
        if error.errno not in (errno.EADDRINUSE, errno.EACCES):  # EACCES は、相手の排他か OS の予約
            raise
        if _in_use(host, port):
            raise OSError(errno.EADDRINUSE, "port is in use") from None
        raise BlockingIOError(errno.EAGAIN, "port is temporarily unavailable") from None


def _listener_pids(host, port):
    """host:port で待ち受けるソケットを作ったプロセス。"""
    table_of = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = w.DWORD(16384)
    while True:
        table = ctypes.create_string_buffer(size.value)
        error = table_of(table, ctypes.byref(size), False, int(socket.AF_INET), _LISTENERS, 0)
        if error == _NO_ERROR:
            break
        if error != _INSUFFICIENT_BUFFER:
            raise ctypes.WinError(error)
    rows = (_TcpRow * w.DWORD.from_buffer(table).value).from_buffer(table, ctypes.sizeof(w.DWORD))
    address = socket.inet_aton(host)
    return {row.pid for row in rows if bytes(row.address) == address and int.from_bytes(row.port[:2], "big") == port}


def _in_use(host, port):
    """待受ソケットを作ったプロセスが、今も動いているか。

    引き継がれたソケットは、作った側が終了してもその PID で一覧に残る。前回のランチャーの分は数えない。
    """
    # 全アドレスでの待受 (IPv6 との兼用も含む) は 0.0.0.0 として現れる。
    return any(_running(pid) for address in (host, "0.0.0.0") for pid in _listener_pids(address, port))


def _running(pid):
    kernel = _kernel()
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: その PID はもうない
    try:
        return kernel.WaitForSingleObject(handle, 0) != 0  # 終了済みでも、ハンドルが残る間は開ける
    finally:
        kernel.CloseHandle(handle)


def is_listening(pid, host, port):
    """指定子か、待受ソケットを渡したこのプロセスだけが、そのポートで待っているか。

    渡したソケットの所有者は、作った側の PID で記録される。その場合もポートは排他で確保済みなので、
    応答できるのはこのプロセスから受け取った子だけになる。
    """
    try:
        owners = _listener_pids(host, port)
    except OSError:
        return False
    return bool(owners) and owners <= {pid, os.getpid()}


def is_taken(pid, host, port):
    """指定子が待ち受ける前に、別のプロセスがポートを使っているか。

    試しに確保すると、排他のため、指定子が待受を始める瞬間とぶつかって互いに失敗しうる。一覧を見るだけにする。
    """
    return bool(_listener_pids(host, port) - {pid, os.getpid()})


def _without_venv_launcher(argv, env):
    """venv の python.exe は本物を別プロセスとして起動し、それがジョブから外れる。本物を直接起動する。"""
    program = Path(argv[0])
    try:
        lines = (program.parents[1] / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except (OSError, IndexError):
        return argv, env
    home = {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in lines)}.get("home")
    if not home:
        raise OSError("invalid virtual environment")
    # multiprocessing と同じ方法で、venv の site-packages を使わせる。
    return (str(Path(home, program.name)), *argv[1:]), {**env, "__PYVENV_LAUNCHER__": str(program)}


class ProcessScope:
    """このランチャーが起動した子とその子孫だけを所有する。単一スレッドのプロセスで一つだけ作る。"""

    def __init__(self):
        # ハンドルはこのプロセスだけが持つ。どのように終わっても閉じられ、残った子孫はカーネルが終了させる。
        self._kernel = _kernel()
        self._job = self._kernel.CreateJobObjectW(None, None)
        _check(self._job)
        limits = _JobLimits(flags=_KILL_ON_JOB_CLOSE)
        _check(self._kernel.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        # 自分も入れておくと、多くの環境では子が生まれた時点で入り、直後に自分が落ちても残らない。
        # Store 版の Python などでは引き継がれないので、spawn() でも必ず入れる。
        _check(self._kernel.AssignProcessToJobObject(self._job, self._kernel.GetCurrentProcess()))

    def _contains(self, handle):
        inside = w.BOOL()
        _check(self._kernel.IsProcessInJob(handle, self._job, ctypes.byref(inside)))
        return bool(inside)

    def spawn(self, argv, *, env, cwd, log, listener=None):
        """ランチャーが死ぬと一緒に終わる子を起動する。listener は待受中のまま子へ渡す。"""
        argv, env = _without_venv_launcher(argv, dict(env))
        handles = []
        if listener is not None:
            handles.append(listener.fileno())
            listener.set_inheritable(True)
            env["IRODORI_TALK_LISTEN_FD"] = str(listener.fileno())
        try:
            child = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     creationflags=subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED,
                                     startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles}))
        finally:
            if listener is not None:
                listener.set_inheritable(False)
        try:  # 動き出す前に入れれば、子孫もすべて入る。
            handle = int(child._handle)
            if not self._contains(handle):
                _check(self._kernel.AssignProcessToJobObject(self._job, handle))
            if ctypes.WinDLL("ntdll").NtResumeProcess(w.HANDLE(handle)) != 0:
                raise OSError("could not resume the child process")
        except BaseException:
            child.kill()
            child.wait()
            raise
        return child

    def _others(self):
        capacity = 64
        while True:
            data = (ctypes.c_size_t * (capacity + 1))()  # DWORD 二つ (全体の数、格納した数) の後に PID が並ぶ
            ok = self._kernel.QueryInformationJobObject(self._job, 3, data, ctypes.sizeof(data), None)
            if not ok and ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                raise ctypes.WinError(ctypes.get_last_error())
            total, listed = (w.DWORD * 2).from_buffer(data)
            if ok and total <= listed:
                return [pid for pid in data[1:1 + listed] if pid != os.getpid()]
            capacity = max(total, capacity) * 2

    def stop(self, children):
        """子孫をすべて回収できたら True。期限内に終わらなければ False。"""
        # コンソールのない子に届く穏やかな終了要求はない。Linux でも短い猶予の後は強制終了になる。
        until = time.monotonic() + 1.05
        while True:
            for child in children:
                child.poll()
            pending = self._others()
            if not pending:
                return True
            if time.monotonic() >= until:
                return False
            for pid in pending:
                handle = self._kernel.OpenProcess(0x1001, False, pid)  # TERMINATE | QUERY_LIMITED_INFORMATION
                if not handle:
                    continue  # すでに終了した
                try:
                    # 開くまでの間に PID が再利用されていれば、ジョブの外の無関係なプロセスになる。
                    with suppress(OSError):
                        if self._contains(handle):
                            self._kernel.TerminateProcess(handle, 1)
                finally:
                    self._kernel.CloseHandle(handle)
            time.sleep(.01)
