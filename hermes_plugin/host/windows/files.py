"""所有者・ACL・ロックの確認。判定だけを返し、エラー文は呼び出し側が決める。

モードビットは Windows では意味を持たないため、所有者と DACL で判断する。
"""
import ctypes
import os
import stat
import time
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

from .layout import VULKAN_LOADER

DEVICES_TITLE = "Vulkan display drivers (registry only; no device opened)"
DEVICES_UNUSABLE = "driver manifest missing"
DEVICES_REQUIRED = "no installed display driver provides Vulkan"

SYSTEM, ADMINISTRATORS, OWNER_RIGHTS = "S-1-5-18", "S-1-5-32-544", "S-1-3-4"
# データ・属性の書き込み、子の削除、DELETE、WRITE_DAC、WRITE_OWNER、GENERIC_ALL、GENERIC_WRITE
WRITE_MASK = 0x2 | 0x4 | 0x10 | 0x40 | 0x100 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000
READ_MASK = 0x1 | 0x80000000  # データの読み取り、GENERIC_READ
_ALLOWED, _DENY_TYPES, _INHERIT_ONLY = 0, {1, 6, 10, 12}, 0x8


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("descriptor", ctypes.c_void_p), ("inherit", ctypes.c_int)]


@lru_cache(maxsize=None)
def _api():
    from ctypes import wintypes as w
    security, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER(ctypes.c_void_p)
    for dll, name, result, args in (
            (security, "GetNamedSecurityInfoW", w.DWORD, [w.LPCWSTR, ctypes.c_int, w.DWORD, pointer, pointer, pointer, pointer, pointer]),
            (security, "ConvertSidToStringSidW", w.BOOL, [ctypes.c_void_p, pointer]),
            (security, "GetAce", w.BOOL, [ctypes.c_void_p, w.DWORD, pointer]),
            (security, "OpenProcessToken", w.BOOL, [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]),
            (security, "GetTokenInformation", w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]),
            (security, "GetSecurityInfo", w.DWORD, [w.HANDLE, ctypes.c_int, w.DWORD, pointer, pointer, pointer, pointer, pointer]),
            (security, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL, [w.LPCWSTR, w.DWORD, pointer, ctypes.c_void_p]),
            (kernel, "CreateFileW", w.HANDLE, [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]),
            (kernel, "GetCurrentProcess", w.HANDLE, []),
            (kernel, "CloseHandle", w.BOOL, [w.HANDLE]),
            (kernel, "LocalFree", ctypes.c_void_p, [ctypes.c_void_p])):
        function = getattr(dll, name)
        function.restype, function.argtypes = result, args
    return security, kernel


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _sid_text(sid):
    security, kernel = _api()
    text = ctypes.c_void_p()
    _check(security.ConvertSidToStringSidW(sid, ctypes.byref(text)))
    try:
        return ctypes.wstring_at(text)
    finally:
        kernel.LocalFree(text)


def process_user(process=None):
    """プロセス (省略時は自分) の (ユーザーの SID, 管理者に昇格しているか)。"""
    from ctypes import wintypes as w
    security, kernel = _api()
    token, size, elevated = w.HANDLE(), w.DWORD(), w.DWORD()
    _check(security.OpenProcessToken(process or kernel.GetCurrentProcess(), 0x8, ctypes.byref(token)))  # TOKEN_QUERY
    try:
        _check(security.GetTokenInformation(token, 20, ctypes.byref(elevated), 4, ctypes.byref(size)))  # TokenElevation
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        data = ctypes.create_string_buffer(size.value)
        _check(security.GetTokenInformation(token, 1, data, size, ctypes.byref(size)))
        return _sid_text(ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]), bool(elevated.value)
    finally:
        kernel.CloseHandle(token)


@lru_cache(maxsize=None)
def _user_sid():
    return process_user()[0]


def _security(target):
    """パスか、開いたハンドル (int) の (所有者の SID, [(ACE の種類, フラグ, マスク, SID)])。DACL が無ければ一覧は None。"""
    security, kernel = _api()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    query = security.GetSecurityInfo if isinstance(target, int) else security.GetNamedSecurityInfoW
    error = query(target if isinstance(target, int) else str(target), 1, 0x1 | 0x4, ctypes.byref(owner), None,  # 所有者 | DACL
                  ctypes.byref(dacl), None, ctypes.byref(descriptor))
    if error:
        raise ctypes.WinError(error)
    try:
        if not dacl:
            return _sid_text(owner), None
        aces = []
        for index in range(ctypes.c_ushort.from_address(dacl.value + 4).value):  # ACL.AceCount
            ace = ctypes.c_void_p()
            _check(security.GetAce(dacl, index, ctypes.byref(ace)))
            kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
            mask = ctypes.c_uint32.from_address(ace.value + 4).value
            # オブジェクト ACE などは SID の位置が違う。読まずに、信用できない許可として扱う。
            aces.append((kind, flags, mask, _sid_text(ace.value + 8) if kind == _ALLOWED else None))
        return _sid_text(owner), aces
    finally:
        kernel.LocalFree(descriptor)


def _only_user(target, rights):
    """rights の操作を、本人・SYSTEM・Administrators だけができるか。管理者は Linux の root と同じく区別しない。"""
    trusted = {_user_sid(), SYSTEM, ADMINISTRATORS}
    owner, aces = _security(target)
    if owner not in trusted or aces is None:
        return False
    for kind, flags, mask, sid in aces:
        if kind in _DENY_TYPES or flags & _INHERIT_ONLY or not mask & rights or sid in trusted | {OWNER_RIGHTS}:
            continue
        # アプリコンテナーの SID は、ユーザー自身の許可と両方を満たすときだけ効く。ほかのユーザーには何も許さない。
        if sid is None or not sid.startswith("S-1-15-"):
            return False
    return True


def _is_link(info):
    return bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)  # symlink と junction


def access(path, mode):
    return os.access(path, mode)


def directory_is_trusted(path, info):
    """info は lstat の結果。実行ユーザーだけが書けるディレクトリか。"""
    return (stat.S_ISDIR(info.st_mode) and not _is_link(info) and _only_user(path, WRITE_MASK)
            and access(path, os.R_OK | os.X_OK))


def file_is_trusted(path, info, mode=None):
    """info は lstat の結果。mode を渡すと、空でないことも確かめる。"""
    return (stat.S_ISREG(info.st_mode) and not _is_link(info) and (mode is None or info.st_size > 0)
            and _only_user(path, WRITE_MASK) and access(path, os.R_OK))


def open_nofollow(path, flags):
    """リンクなら開かない。親が directory_is_trusted なら、確認後に他人が差し替えることはできない。"""
    try:
        if _is_link(os.lstat(path)):
            raise PermissionError("refusing to open a link")
    except FileNotFoundError:
        pass
    return os.open(path, flags | os.O_BINARY | os.O_NOINHERIT, 0o600)


def open_private(path, flags):
    """実行ユーザーだけが読み書きできる、リンクのない通常ファイルだけを開く。"""
    import msvcrt
    security, kernel = _api()
    mode = flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR)
    desired = 0 if mode == os.O_WRONLY else 0x120089  # FILE_GENERIC_READ
    if mode != os.O_RDONLY:
        # 追記だけの権限なら、ハンドルを引き継いだ子の書き込みも、必ず末尾に足される。
        desired |= 0x120116 & ~(0x2 if flags & os.O_APPEND else 0) | 0x80  # FILE_GENERIC_WRITE、属性の読み取り
    disposition = 3 if not flags & os.O_CREAT else 1 if flags & os.O_EXCL else 4  # OPEN_EXISTING / CREATE_NEW / OPEN_ALWAYS
    descriptor = ctypes.c_void_p()
    # 親からの継承を切り、作った時点から本人・SYSTEM・Administrators だけに許す。
    sddl = "O:{0}D:P(A;;FA;;;{0})(A;;FA;;;SY)(A;;FA;;;BA)".format(_user_sid())
    _check(security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None))
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        # 共有は読み・書き・削除 (書き込み中のログの名前を変えるため)。リンクは、たどらずそれ自体を開く。
        handle = kernel.CreateFileW(str(path), desired, 0x7, ctypes.byref(attributes), disposition, 0x200080, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    try:
        fd = msvcrt.open_osfhandle(handle, flags & (os.O_APPEND | os.O_WRONLY | os.O_RDWR) | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        info = os.fstat(fd)
        if (stat.S_ISREG(info.st_mode) and not _is_link(info) and info.st_nlink == 1
                and _only_user(handle, READ_MASK | WRITE_MASK)):
            return fd
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    raise PermissionError("unsafe private file")


def while_shared(action):
    """ほかのプロセスが読んでいる間は、置き換えも削除も拒否される。一瞬のことなので、少しだけ待つ。"""
    until = time.monotonic() + .5
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= until:
                raise
            time.sleep(.01)


def set_mode(_fd, _mode):
    """権限は、本人だけが書ける親ディレクトリから継承する。"""


def fsync_directory(_path):
    """Windows ではディレクトリを同期できない。名前の変更は NTFS のジャーナルに任せる。"""


def lock_file(file):
    """閉じるまで排他ロックを保つ。取得済みなら BlockingIOError。"""
    import msvcrt
    fd = file if isinstance(file, int) else file.fileno()
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except PermissionError as error:
        raise BlockingIOError(error.errno, "already locked") from None


def lock_directory(path):
    """ディレクトリの排他ロックを、解放用のコンテキストとして返す。取得済みなら BlockingIOError。"""
    with ExitStack() as stack:  # ディレクトリ自体はロックできないので、中のファイルを使う。
        fd = open_nofollow(path / ".setup.lock", os.O_CREAT | os.O_RDWR)
        stack.callback(os.close, fd)
        lock_file(fd)
        return stack.pop_all()


def user_label():
    return f"elevated={'yes' if ctypes.windll.shell32.IsUserAnAdmin() else 'no'}"


def render_devices():
    """ディスプレイドライバーが登録した Vulkan ドライバーのマニフェスト。"""
    import winreg
    adapters = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, adapters) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as adapter:
                        value = winreg.QueryValueEx(adapter, "VulkanDriverName")[0]
                except OSError:
                    continue  # アダプターではないキーか、Vulkan に対応しないドライバー
                found += [Path(item) for item in ([value] if isinstance(value, str) else value) if item]
    except OSError:
        pass
    return list(dict.fromkeys(found))


def usable_render_devices(devices):
    return [path for path in devices if path.is_file()]


def vulkan_loader_available():
    try:
        ctypes.WinDLL(VULKAN_LOADER, winmode=0x800)  # System32 だけを探す。Vulkan API は呼ばずデバイスは開かない。
        return True
    except OSError:
        return False
