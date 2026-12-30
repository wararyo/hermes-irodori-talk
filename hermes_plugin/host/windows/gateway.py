"""Hermes Gateway v1 の制御チャネル (名前付きパイプ)。同じユーザーのプロセスとだけ話す。"""
import ctypes
import hashlib
import os
import time
from ctypes import wintypes as w

from . import files

TIMEOUT = 2
_READ_WRITE = 0xC0000000  # GENERIC_READ | GENERIC_WRITE
# SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: 相手はこちらが誰かを確かめられるが、なりすませない。
_IDENTIFY_ONLY = 0x00100000 | 0x00010000
_QUERY_LIMITED = 0x1000
_BROKEN_PIPE, _PIPE_BUSY = 109, 231


def pipe_name(home):
    """Hermes が HERMES_HOME ごとに決める名前。"""
    path = os.path.normcase(str(home.resolve(strict=False)))
    return "\\\\.\\pipe\\hermes-gateway-" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


def _left(deadline):
    left = int((deadline - time.monotonic()) * 1000)
    if left <= 0:
        raise TimeoutError("Gateway control deadline exceeded")
    return left


def _open(name, deadline):
    import _winapi
    while True:
        try:
            return _winapi.CreateFile(name, _READ_WRITE, 0, _winapi.NULL, _winapi.OPEN_EXISTING,
                                      _winapi.FILE_FLAG_OVERLAPPED | _IDENTIFY_ONLY, _winapi.NULL)
        except OSError as error:
            if error.winerror != _PIPE_BUSY:
                raise  # Gateway がいなければ FileNotFoundError になる
        _winapi.WaitNamedPipe(name, _left(deadline))


def _check_server(pipe):
    """名前は誰でも先に作れるので、要求を送る前に、相手のプロセスが同じユーザーか確かめる。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetNamedPipeServerProcessId.argtypes = [w.HANDLE, ctypes.POINTER(w.ULONG)]
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    pid = w.ULONG()
    process = (kernel.OpenProcess(_QUERY_LIMITED, False, pid.value)
               if kernel.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid)) else None)
    if not process:
        raise PermissionError("cannot verify the Gateway control peer")
    try:
        user, elevated = files.process_user(process)
    finally:
        kernel.CloseHandle(process)
    own_user, own_elevated = files.process_user()
    # Hermes 自身のクライアントと同じく、管理者として動く Gateway に、通常の権限から依頼しない。
    if user != own_user or (elevated and not own_elevated):
        raise PermissionError("wrong Gateway control peer")


def _finish(operation, deadline):
    """重複 I/O の完了を待ち、転送したバイト数を返す。相手が閉じていれば 0。"""
    import _winapi
    try:
        if _winapi.WaitForSingleObject(operation.event, _left(deadline)) != _winapi.WAIT_OBJECT_0:
            raise TimeoutError("Gateway control deadline exceeded")
        count, error = operation.GetOverlappedResult(False)
    except BaseException:
        # バッファーを手放す前に、カーネル側の処理を確実に終わらせる。
        operation.cancel()
        try:
            operation.GetOverlappedResult(True)
        except OSError:
            pass
        raise
    if error:
        raise OSError(None, "Gateway control pipe failed", None, error)
    return count


def exchange(home, request, limit):
    """1行を送り、limit + 1 バイトまでの1行を返す。

    Gateway がいなければ FileNotFoundError、相手を信用できなければ PermissionError。
    """
    import _winapi
    deadline = time.monotonic() + TIMEOUT
    pipe = _open(pipe_name(home), deadline)
    try:
        _check_server(pipe)
        while request:
            operation, _ = _winapi.WriteFile(pipe, request, overlapped=True)
            request = request[_finish(operation, deadline):]
        reply = b""
        while b"\n" not in reply and len(reply) <= limit:
            try:
                operation, _ = _winapi.ReadFile(pipe, min(65536, limit + 1 - len(reply)), overlapped=True)
                count = _finish(operation, deadline)
            except OSError as error:
                if error.winerror != _BROKEN_PIPE:
                    raise
                break
            reply += operation.getbuffer()[:count]
        line, newline, _ = reply.partition(b"\n")
        return line + newline
    finally:
        _winapi.CloseHandle(pipe)
