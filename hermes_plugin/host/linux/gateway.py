"""Hermes Gateway v1 の制御ソケット。同じ UID の相手とだけ話す。"""
import hashlib
import os
import socket
import stat
import struct
from pathlib import Path

from .files import open_nofollow


def _control_path(home):
    """Linux の Gateway v1 は長いパスで gateway.sock.path を発行する。"""
    path = home / "gateway.sock"
    if not os.path.lexists(path):
        with os.fdopen(open_nofollow(home / "gateway.sock.path", os.O_RDONLY), "rb") as pointer:
            node = os.fstat(pointer.fileno())
            if not stat.S_ISREG(node.st_mode) or node.st_uid != os.getuid() or node.st_mode & 0o077:
                raise PermissionError("unsafe Gateway socket pointer")
            raw = pointer.read(4097)
        path = Path(raw.decode("utf-8").strip())
        home_hash = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]
        if len(raw) > 4096 or not path.is_absolute() or path.name != "control.sock" \
                or path.parent.name != f"hermes-gw-{home_hash}":
            raise PermissionError("invalid Gateway socket pointer")
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise PermissionError("unsafe Gateway socket directory")
    node = path.lstat()
    if not stat.S_ISSOCK(node.st_mode) or node.st_uid != os.getuid() or node.st_mode & 0o077:
        raise PermissionError("unsafe Gateway control socket")
    return path


def exchange(home, request, limit):
    """1行を送り、limit + 1 バイトまでの1行を返す。

    Gateway がいなければ FileNotFoundError か ConnectionRefusedError、相手を信用できなければ PermissionError。
    """
    path = _control_path(home)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(str(path))
        _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid():
            raise PermissionError("wrong Gateway control peer")
        peer.sendall(request)
        with peer.makefile("rb") as stream:
            return stream.readline(limit + 1)
