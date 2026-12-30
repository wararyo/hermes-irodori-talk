"""Gateway が持つ片端が閉じたことを、ランチャーがカーネル経由で知るための SEQPACKET ソケット。"""
import asyncio
import select
import socket

OWNER_FD = "IRODORI_TALK_MANAGED_OWNER_FD"


def pair():
    """(Gateway 側, ランチャー側) を返す。"""
    owner, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    owner.setblocking(False)
    return owner, child


def child_env(child):
    return {OWNER_FD: str(child.fileno())}


def child_options(child):
    """ランチャーを起動する subprocess の引数。"""
    return {"start_new_session": True, "pass_fds": (child.fileno(),)}


async def exchange(owner, challenge):
    """確認要求を送り、それに対する応答の1バイトを返す。閉じられたら None。古い応答は読み飛ばす。"""
    loop = asyncio.get_running_loop()
    await loop.sock_sendall(owner, challenge)
    while reply := await loop.sock_recv(owner, 18):
        if len(reply) == 17 and reply[:16] == challenge:
            return reply[16]
    return None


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
