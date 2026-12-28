"""Gateway のイベントループを塞がず、一試行一接続でランチャーの寿命を管理する。"""
from __future__ import annotations

import asyncio
import errno
import logging
import os
import socket
from enum import IntEnum

_LOG = logging.getLogger(__name__)
OWNER_FD = "IRODORI_TALK_MANAGED_OWNER_FD"
CONFIG_EXIT = 78


class Health(IntEnum):
    DOWN = 0
    READY = 1
    GATEWAY_DETACHED = 2


async def _probe_owner(owner, timeout):
    async def exchange():
        loop = asyncio.get_running_loop()
        challenge = os.urandom(16)
        await loop.sock_sendall(owner, challenge)
        while reply := await loop.sock_recv(owner, 18):
            if len(reply) == 17 and reply[:16] == challenge:
                return Health(reply[16])
        return Health.DOWN
    try:
        return await asyncio.wait_for(exchange(), timeout)
    except (OSError, TimeoutError, ValueError):
        return Health.DOWN


class Supervisor:
    def __init__(self, argv, *, cwd, env, startup_grace=900, health_interval=2, health_timeout=2,
                 failure_grace=60, retry_delays=(2, 5, 10, 30, 60, 120, 300), term_timeout=1.8,
                 stop_timeout=4, on_state_change=None):
        if not 0 < term_timeout < stop_timeout <= 4 or not retry_delays:
            raise ValueError("invalid supervisor stop budget or retry policy")
        self.argv, self.cwd, self.env = tuple(argv), cwd, dict(env)
        self.startup_grace, self.health_interval, self.health_timeout = startup_grace, health_interval, health_timeout
        self.failure_grace, self.retry_delays = failure_grace, tuple(retry_delays)
        self.term_timeout, self.stop_timeout = term_timeout, stop_timeout
        self._on_state_change = on_state_change
        self._state, self._task = "stopped", None
        self._stop = asyncio.Event()
        self._retries = 0

    @property
    def state(self):
        return self._state

    @property
    def active(self):
        return self._task is not None and not self._task.done()

    def _set(self, value):
        if self._state != value:
            self._state = value
            if self._on_state_change:
                try:
                    self._on_state_change()
                except Exception as error:
                    _LOG.warning("Irodori state report failed (%s)", type(error).__name__)

    def start(self):
        if self._task is not None and (not self._task.done() or self.state != "stopped"):
            return
        self._stop.clear()
        self._retries = 0
        self._set("starting")
        self._task = asyncio.create_task(self._run(), name="irodori-supervisor")

    async def stop(self):
        self._stop.set()
        if self._task is not None:
            # 呼び出し側のキャンセルで回収を取り消さない。
            _, pending = await asyncio.wait({self._task}, timeout=self.stop_timeout)
            if pending:
                self._set("failed")
                _LOG.warning("Irodori launcher cleanup is still pending")
                return
        self._set("stopped")

    async def _run(self):
        while not self._stop.is_set():
            self._set("starting")
            try:
                status = await self._attempt()
            except (OSError, ValueError) as error:
                number = getattr(error, "errno", None)
                _LOG.warning("Irodori launcher startup failed (%s, errno=%s)", type(error).__name__, number)
                status = CONFIG_EXIT if isinstance(error, ValueError) or number in {
                    errno.ENOENT, errno.EACCES, errno.ENOEXEC, errno.EPERM, errno.ENOTDIR, errno.EINVAL,
                } else None
            if self._stop.is_set():
                break
            if status == CONFIG_EXIT:
                self._set("failed")
                _LOG.warning("Irodori launch configuration conflict; see the launcher diagnostic")
                return
            _LOG.warning("Irodori launcher ended (status=%s); backing off", status)
            delay = self.retry_delays[min(self._retries, len(self.retry_delays) - 1)]
            self._retries += 1
            self._set("retrying")
            try:
                await asyncio.wait_for(self._stop.wait(), delay)
            except TimeoutError:
                pass
        self._set("stopped")

    async def _attempt(self):
        owner, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, child:
            owner.setblocking(False)
            # shield + late-close: 方針変更・イベントループ終了時も子に所有者がいないことを伝える。
            spawn = asyncio.create_task(asyncio.create_subprocess_exec(
                *self.argv, cwd=self.cwd, env={**self.env, OWNER_FD: str(child.fileno())},
                start_new_session=True, pass_fds=(child.fileno(),), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE))
            try:
                proc = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                # create_subprocess_exec がまだ fork していない場合は閉じた FD で起動に失敗する。
                # 既に fork 済みなら owner.close() で停止する。
                raise
            child.close()
            health = asyncio.create_task(self._watch_health(owner, proc))
            exited = asyncio.create_task(proc.wait())
            stop = asyncio.create_task(self._stop.wait())
            stderr = asyncio.create_task(self._diagnostics(proc.stderr))
            try:
                await asyncio.wait({health, exited, stop}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                health.cancel()
                stop.cancel()
                owner.close()  # 通常停止も親の SIGKILL と同じ経路で子に伝える。
                try:
                    await asyncio.wait_for(asyncio.shield(exited), self.term_timeout)
                except TimeoutError:
                    # 正常な回収はランチャーが行う。強制終了時は直接の子にだけ parent-death が届く。
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    await asyncio.shield(exited)
                finally:
                    await asyncio.gather(health, stop, stderr, return_exceptions=True)
            return proc.returncode

    @staticmethod
    async def _diagnostics(stream):
        # ランチャーは固定の診断のみを stderr に出す。子の出力は別の 0600 ログに保存する。
        from .native import DIAGNOSTICS
        while line := await stream.readline():
            text = line.decode("utf-8", errors="replace").strip()
            if text in DIAGNOSTICS:
                _LOG.warning("Irodori launcher: %s", text)

    async def _watch_health(self, owner, proc):
        loop = asyncio.get_running_loop()
        startup_until = loop.time() + self.startup_grace
        healthy_since = unhealthy_since = None
        was_live = False
        while proc.returncode is None:
            health = await _probe_owner(owner, self.health_timeout)
            if proc.returncode is not None or self._stop.is_set():
                return
            now = loop.time()
            if health is not Health.DOWN:
                # 生存が確認できれば再起動しない。Gateway 添付前/再添付中は通話準備済みではない。
                self._set("ready" if health is Health.READY else "degraded")
                was_live, unhealthy_since = True, None
                if healthy_since is None:
                    healthy_since = now
                if now - healthy_since >= 300:
                    self._retries = 0
            else:
                healthy_since = None
                if not was_live and now >= startup_until:
                    return
                if was_live:
                    self._set("degraded")
                    if unhealthy_since is None:
                        unhealthy_since = now
                    if now - unhealthy_since >= self.failure_grace:
                        return
            await asyncio.sleep(self.health_interval)
