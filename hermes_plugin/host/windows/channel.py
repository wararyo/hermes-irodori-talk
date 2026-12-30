"""Gateway が持つ片端が閉じたことを、ランチャーがカーネル経由で知るためのソケットの組。

Windows には SEQPACKET も AF_UNIX の socketpair もないので、ループバックの TCP を使う。区切りのない
ストリームなので、ランチャーは 16 バイトごとに区切り、Gateway は自分の確認要求を目印に応答を探す。
"""
import asyncio
import select
import socket
import subprocess

OWNER_FD = "IRODORI_TALK_MANAGED_OWNER_FD"
CHALLENGE = 16


def pair():
    """(Gateway 側, ランチャー側) を返す。"""
    owner, child = socket.socketpair()
    # 3.12.4 以前の socketpair は、先に接続してきた別のプロセスを見分けない。
    if owner.getsockname() != child.getpeername() or child.getsockname() != owner.getpeername():
        owner.close()
        child.close()
        raise ConnectionError("owner channel was intercepted")
    for sock in (owner, child):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    owner.setblocking(False)
    return owner, child


def child_env(child):
    return {OWNER_FD: str(child.fileno())}


def child_options(child):
    """ランチャーを起動する subprocess の引数。渡すハンドルを限定し、コンソールは開かない。"""
    child.set_inheritable(True)
    return {"creationflags": subprocess.CREATE_NO_WINDOW,
            "startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [child.fileno()]})}


async def exchange(owner, challenge):
    """確認要求を送り、それに対する応答の1バイトを返す。閉じられたら None。古い応答は読み飛ばす。"""
    loop = asyncio.get_running_loop()
    await loop.sock_sendall(owner, challenge)
    data = b""
    while chunk := await loop.sock_recv(owner, 4096):
        data += chunk
        _, found, health = data.partition(challenge)
        if found and health:
            return health[0]
    return None


def owner_socket(fd):
    owner = socket.socket(fileno=fd)
    try:
        owner.set_inheritable(False)
        if (owner.family != socket.AF_INET or owner.type != socket.SOCK_STREAM
                or owner.getpeername()[0] != "127.0.0.1"):
            raise ValueError("invalid owner channel type")
        owner.setblocking(False)
    except BaseException:
        owner.close()
        raise
    return owner


class Owner:
    def __init__(self, channel):
        self.channel = channel
        self.closed = False
        self.pending = b""

    def poll(self, timeout=0):
        """届いた分を読み切る。未読が残ると、その後ろにある切断を見落とす。"""
        try:
            while not self.closed and select.select([self.channel], [], [], timeout / 1000)[0]:
                data = self.channel.recv(4096)
                self.pending += data
                self.closed = not data
                timeout = 0
        except BlockingIOError:
            pass
        except OSError:  # 相手が強制終了されると、切断ではなくリセットになる
            self.closed = True
        return not self.closed

    def receive(self, timeout=70):
        """最も新しい確認要求を返す。それより古い要求は、相手がもう待っていない。"""
        if not self.poll(0 if len(self.pending) >= CHALLENGE else timeout):
            return None
        end = len(self.pending) // CHALLENGE * CHALLENGE
        packet, self.pending = self.pending[max(0, end - CHALLENGE):end], self.pending[end:]
        return packet or None

    def answer(self, challenge, health):
        try:
            self.channel.send(challenge + bytes((health,)))
        except BlockingIOError:
            pass
        except OSError:
            self.closed = True
