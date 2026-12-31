import asyncio
import http.client
import http.server
import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hermes_plugin.host import layout

# Windows はプロセスの起動が遅い。
START = 10 if sys.platform == 'win32' else 1
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name('fixtures') / 'native_child.py'


def inherit(listener):
    if sys.platform != 'win32':
        return {'pass_fds': (listener.fileno(),)}
    listener.set_inheritable(True)
    return {'startupinfo': subprocess.STARTUPINFO(lpAttributeList={'handle_list': [listener.fileno()]})}


def ephemeral_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
        for listener in sockets:
            # OS が外向きの接続に割り当てる範囲を避ける。Windows の所有者チャネルもそこから取る。
            while True:
                try:
                    listener.bind(('127.0.0.1', random.randrange(20000, 32000)))
                    break
                except OSError:
                    pass
        return [listener.getsockname()[1] for listener in sockets]


class Watched:
    """PID の再利用に惑わされずに、一つのプロセスの終了を待つ。"""

    def __init__(self, pid):
        if sys.platform == 'win32':
            import ctypes
            self.kernel = ctypes.WinDLL('kernel32')
            self.kernel.OpenProcess.restype = ctypes.c_void_p
            self.handle = ctypes.c_void_p(self.kernel.OpenProcess(0x100001, False, pid))  # SYNCHRONIZE | TERMINATE
            assert self.handle, 'process is already gone'
        else:
            import select
            self.fd = os.pidfd_open(pid)
            self.selector = select.poll()
            self.selector.register(self.fd, select.POLLIN)

    def poll(self, timeout):
        """timeout ミリ秒以内に終わったか。"""
        if sys.platform == 'win32':
            return self.kernel.WaitForSingleObject(self.handle, timeout) == 0
        return bool(self.selector.poll(timeout))

    def close(self):
        alive = not self.poll(0)
        if sys.platform == 'win32':
            if alive:
                self.kernel.TerminateProcess(self.handle, 1)
            self.kernel.CloseHandle(self.handle)
        else:
            if alive:
                signal.pidfd_send_signal(self.fd, signal.SIGKILL)
            os.close(self.fd)


@unittest.skipUnless(sys.platform in ('linux', 'win32'), 'uses OS process ownership')
class NativeLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.ports = ephemeral_ports()

    def supervisor(self, behavior='serve', ports=None):
        from hermes_plugin.supervisor import Supervisor
        return Supervisor(self.argv(behavior, ports), cwd=ROOT, env={**layout.system_env(), 'PATH': os.defpath},
                          startup_grace=START, health_interval=.05, health_timeout=.7, retry_delays=(.05, .1),
                          term_timeout=1.7, stop_timeout=3.5)

    def argv(self, behavior='serve', ports=None):
        return [sys.executable, str(FIXTURE), 'launch', str(self.state), behavior,
                *map(str, ports or self.ports)]

    async def until(self, condition, sec=5 * START):
        deadline = time.monotonic() + sec
        while time.monotonic() < deadline:
            if condition():
                return
            await asyncio.sleep(.02)
        self.fail('fixture condition did not become true')

    def pid(self, role):
        path = self.state / f'{role}.pid'
        text = path.read_text() if path.is_file() else ''
        return int(text) if text else None  # 書きかけの間は空になる

    @staticmethod
    def running(pid):
        if pid is None:
            return False
        if sys.platform == 'win32':
            try:
                watched = Watched(pid)
            except AssertionError:
                return False
            try:
                return not watched.poll(0)
            finally:
                watched.kernel.CloseHandle(watched.handle)
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
        except FileNotFoundError:
            return False

    async def test_all_three_owned_roles_must_be_ready_and_stop_is_bounded(self):
        supervisor = self.supervisor('ignore-term')
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: supervisor.state == 'ready')
        children = [self.pid(role) for role in ('speech', 'bridge', 'server')]
        self.assertTrue(all(map(self.running, children)))
        before = time.monotonic()
        await supervisor.stop()
        self.assertLess(time.monotonic() - before, 4)
        self.assertEqual(supervisor.state, 'stopped')
        self.assertFalse(any(map(self.running, children)))

    async def test_challenge_split_across_the_startup_check_is_answered(self):
        """起動直後の所有者確認で読んだ分も、本処理に引き継がれる。"""
        from hermes_plugin import native
        from hermes_plugin.host import channel
        gateway, child = channel.pair()
        self.addCleanup(gateway.close)
        whole = sys.platform == 'linux'  # SEQPACKET は分割されない
        challenge = os.urandom(16)
        gateway.send(challenge if whole else challenge[:5])
        await asyncio.sleep(.05)
        seen = []

        def roles(_env):
            if not whole:
                gateway.send(challenge[5:])
            return self.state, ()

        def run(_state, _roles, owner):
            seen.append(owner.receive(1000))
            return 0

        env = {native.OWNER_FD: str(child.detach())}
        with mock.patch.dict(os.environ, env), mock.patch.object(native, 'make_roles', roles), \
                mock.patch.object(native, 'run', run), mock.patch.object(native.os, 'umask'):
            self.assertEqual(native.main(), 0)
        self.assertEqual(seen, [challenge])

    async def test_foreign_port_is_neither_adopted_nor_stopped(self):
        foreign = http.server.HTTPServer(('127.0.0.1', 0), http.server.BaseHTTPRequestHandler)
        self.addCleanup(foreign.server_close)
        supervisor = self.supervisor(ports=[self.ports[0], self.ports[1], foreign.server_port])
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: supervisor.state == 'failed')
        self.assertIsNone(self.pid('speech'))
        with socket.create_connection(foreign.server_address, timeout=.5):
            pass

    async def test_foreign_200_after_preflight_is_not_ready(self):
        import threading
        class Foreign(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
            def log_message(self, *_):
                pass
        supervisor = self.supervisor('no-speech-listener')
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: self.pid('speech') is not None)
        foreign = http.server.HTTPServer(('127.0.0.1', self.ports[0]), Foreign)
        self.addCleanup(foreign.server_close)
        worker = threading.Thread(target=foreign.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(foreign.shutdown)
        await self.until(lambda: supervisor.state == 'failed')
        self.assertIsNone(self.pid('server'))

    async def test_transient_child_exit_gets_a_fresh_attempt(self):
        supervisor = self.supervisor()
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: supervisor.state == 'ready')
        old = self.pid('server')
        os.kill(old, getattr(signal, 'SIGKILL', signal.SIGTERM))
        await self.until(lambda: self.pid('server') not in (None, old) and supervisor.state == 'ready')

    async def test_owner_sigkill_stops_all_roles(self):
        owner = subprocess.Popen([sys.executable, str(FIXTURE), 'owner', str(self.state), 'orphan',
                                  *map(str, self.ports)], cwd=ROOT)
        self.addCleanup(lambda: (owner.kill(), owner.wait(3)) if owner.poll() is None else owner.wait())
        await self.until(lambda: (self.state / 'ready').exists())
        children = [self.pid(role) for role in ('speech', 'bridge', 'server')]
        grandchild = self.watch_pid(self.pid('grandchild'))
        self.assertTrue(all(map(self.running, children)))
        owner.kill()
        owner.wait(3)
        await self.until(lambda: not any(map(self.running, children)), 4)
        self.assertTrue(await asyncio.to_thread(grandchild.poll, 1800), 'stubborn grandchild survived owner death')

    def watch_pid(self, pid):
        watched = Watched(pid)
        self.addCleanup(watched.close)
        return watched

    async def test_shutdown_reaps_stubborn_descendant_after_direct_child_dies(self):
        foreign = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
        self.addCleanup(lambda: (foreign.kill(), foreign.wait(3)) if foreign.poll() is None else foreign.wait())
        supervisor = self.supervisor('orphan')
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: supervisor.state == 'ready')
        grandchild = self.watch_pid(self.pid('grandchild'))
        before = time.monotonic()
        await supervisor.stop()
        self.assertLess(time.monotonic() - before, 1.7)
        self.assertIsNone(foreign.poll())
        self.assertTrue(grandchild.poll(0), 'direct child died but its descendant survived stop')

    async def test_real_bridge_without_gateway_is_degraded_without_restart(self):
        supervisor = self.supervisor('bridge-detached')
        supervisor.startup_grace, supervisor.failure_grace = START * .4, .4
        self.addAsyncCleanup(supervisor.stop)
        supervisor.start()
        await self.until(lambda: supervisor.state in ('ready', 'degraded'))
        self.assertEqual(supervisor.state, 'degraded')
        current = self.pid('server')
        await asyncio.sleep(1.05)
        self.assertEqual(supervisor.state, 'degraded')
        self.assertEqual(self.pid('server'), current)

    async def test_config_edit_cannot_disable_deadline_for_existing_launch(self):
        import hermes_plugin
        from hermes_plugin.runtime import RuntimeLayout

        class FakeBase:
            def __init__(self, config, _platform):
                self.config = config
            def _mark_connected(self):
                pass
            def _mark_disconnected(self):
                pass

        profile = {'runtime_enabled': True}
        ctx = mock.Mock(get_config=profile.get, state=SimpleNamespace(data_dir=self.state, profile_home=self.state))
        hermes_plugin.register(ctx)
        hook = ctx.register_hook.call_args.args[1]
        modules = {'gateway.config': SimpleNamespace(Platform=str),
                   'gateway.platforms.base': SimpleNamespace(BasePlatformAdapter=FakeBase, SendResult=SimpleNamespace)}
        with mock.patch.dict(sys.modules, modules), mock.patch.object(RuntimeLayout, 'validate'):
            adapter = ctx.register_platform.call_args.kwargs['adapter_factory'](SimpleNamespace(enabled=True))
            from hermes_plugin import adapter as adapter_module
            with mock.patch.object(adapter_module, 'Supervisor', return_value=self.supervisor()):
                self.addAsyncCleanup(adapter.disconnect)
                self.assertTrue(await adapter.connect())
                await self.until(lambda: adapter.state == 'ready')
        path = self.state / 'irodori-talk.deadline.json'
        path.write_text(json.dumps({'sid': 'live', 'wrap_at': time.time() - 1, 'expires_at': time.time() + 60}))
        self.assertEqual(hook(session_id='live')['action'], 'block')
        profile.update(runtime_enabled=False, state_dir=str(self.state / 'wrong'))
        self.assertEqual(adapter.state, 'ready')
        self.assertEqual((hook(session_id='live') or {}).get('action'), 'block')
        self.assertIsNone(hook(session_id='text-only'))
        path.unlink()
        self.assertIsNone(hook(session_id='live'))
        await adapter.disconnect()
        path.write_text(json.dumps({'sid': 'live', 'wrap_at': time.time() - 1, 'expires_at': time.time() + 60}))
        self.assertIsNone(hook(session_id='live'))

    async def test_runtime_enabled_after_connect_is_logged_and_applied_on_reconnect(self):
        import hermes_plugin
        from hermes_plugin.runtime import RuntimeLayout

        class FakeBase:
            def __init__(self, config, _platform):
                self.config = config
            def _mark_connected(self):
                pass
            def _mark_disconnected(self):
                pass

        profile = {}
        ctx = mock.Mock(get_config=profile.get, state=SimpleNamespace(data_dir=self.state, profile_home=self.state))
        hermes_plugin.register(ctx)
        modules = {'gateway.config': SimpleNamespace(Platform=str),
                   'gateway.platforms.base': SimpleNamespace(BasePlatformAdapter=FakeBase, SendResult=SimpleNamespace)}
        with mock.patch.dict(sys.modules, modules), mock.patch.object(RuntimeLayout, 'validate'):
            adapter = ctx.register_platform.call_args.kwargs['adapter_factory'](SimpleNamespace(enabled=True))
            from hermes_plugin import adapter as adapter_module
            with mock.patch.object(adapter_module, 'Supervisor', return_value=self.supervisor()) as supervisor:
                self.addAsyncCleanup(adapter.disconnect)
                with self.assertLogs(adapter_module._LOG, 'WARNING') as logs:
                    self.assertTrue(await adapter.connect())
                    await self.until(lambda: adapter.state == 'disabled')
                self.assertIn('runtime_enabled is false', logs.output[0])
                profile['runtime_enabled'] = True
                self.assertEqual(adapter.state, 'disabled')
                supervisor.assert_not_called()
                await adapter.disconnect()
                self.assertTrue(await adapter.connect())
                await self.until(lambda: adapter.state == 'ready')

    async def test_real_bridge_uses_the_reserved_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            host, port = listener.getsockname()
            env = {**layout.system_env(), 'IRODORI_TALK_MANAGED': '1', 'IRODORI_TALK_NATIVE_MANAGED': '1', 'IRODORI_TALK_BRIDGE_GATEWAY': '0',
                   'IRODORI_TALK_BRIDGE_BASE': str(self.state), 'IRODORI_TALK_BRIDGE_PORT': str(port),
                   'IRODORI_TALK_LISTEN_FD': str(listener.fileno())}
            process = subprocess.Popen([sys.executable, '-I', str(ROOT / 'app/bridge.py')], env=env,
                                       **inherit(listener), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                def health():
                    conn = http.client.HTTPConnection(host, port, timeout=START)
                    try:
                        conn.request('GET', '/health')
                        with conn.getresponse() as result:
                            return result.status
                    finally:
                        conn.close()
                self.assertEqual(await asyncio.to_thread(health), 200)
            finally:
                process.terminate()
                await asyncio.to_thread(process.wait, 3)
