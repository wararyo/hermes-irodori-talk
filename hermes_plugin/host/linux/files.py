"""所有者・権限・ロックの確認。判定だけを返し、エラー文は呼び出し側が決める。"""
import ctypes
import os
import stat
from contextlib import ExitStack
from pathlib import Path

from .layout import VULKAN_LOADER

DEVICES_TITLE = "Vulkan renderD* (effective read/write; no device opened)"
DEVICES_UNUSABLE = "permission denied"
DEVICES_REQUIRED = "no renderD* device has effective read/write permission"


def access(path, mode):
    return os.access(path, mode, effective_ids=True)


def directory_is_trusted(path, info):
    """info は lstat の結果。実行ユーザーだけが書けるディレクトリか。"""
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022
            and access(path, os.R_OK | os.X_OK))


def file_is_trusted(path, info, mode=None):
    """info は lstat の結果。mode を渡すと、空でないことと所有者の権限の一致も確かめる。"""
    needed = os.R_OK | (os.X_OK if mode is not None and mode & 0o100 else 0)
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o7022
            and (mode is None or (info.st_size > 0 and info.st_mode & 0o700 == mode & 0o700))
            and access(path, needed))


def open_nofollow(path, flags):
    """リンクをたどらず、FIFO でも止まらずに開く。作る場合は所有者だけが読み書きできる。"""
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)


def open_private(path, flags):
    """実行ユーザーだけが読み書きできる、リンクのない通常ファイルだけを開く。"""
    fd = open_nofollow(path, flags)
    info = os.fstat(fd)
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077 and info.st_nlink == 1:
        return fd
    os.close(fd)
    raise PermissionError("unsafe private file")


def while_shared(action):
    """ほかのプロセスが読んでいるファイルの、置き換えや削除。Linux では待たずにできる。"""
    return action()


def set_mode(fd, mode):
    os.fchmod(fd, mode)


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def lock_file(file):
    """閉じるまで排他ロックを保つ。取得済みなら BlockingIOError。"""
    import fcntl
    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def lock_directory(path):
    """ディレクトリの排他ロックを、解放用のコンテキストとして返す。取得済みなら BlockingIOError。"""
    with ExitStack() as stack:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        lock_file(fd)
        return stack.pop_all()


def user_label():
    return f"euid={os.geteuid()}"


def render_devices():
    try:
        return [path for path in sorted(Path("/dev/dri").glob("renderD*")) if path.is_char_device() and not path.is_symlink()]
    except OSError:
        return []


def usable_render_devices(devices):
    return [path for path in devices if access(path, os.R_OK | os.W_OK)]


def vulkan_loader_available():
    try:
        ctypes.CDLL(VULKAN_LOADER)  # ローダーを解決するだけ。Vulkan API を呼ばずデバイスは開かない。
        return True
    except OSError:
        return False
