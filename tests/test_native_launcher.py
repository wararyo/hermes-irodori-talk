import asyncio
import http.client
import http.server
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name('fixtures') / 'native_child.py'


def ephemeral_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
        for listener in sockets:
            listener.bind(('127.0.0.1', 0))
        return [listener.getsockname()[1] for listener in sockets]


@unittest.skipUnless(sys.platform == 'linux', 'uses Linux ownership and parent death')
class NativeLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.ports = ephemeral_ports()

    def supervisor(self, behavior='serve', ports=None):
        from hermes_plugin.supervisor import Supervisor
        return Supervisor(self.argv(behavior, ports), cwd=ROOT, env={'PATH': os.defpath},
                          startup_grace=1, health_interval=.05, health_timeout=.7, retry_delays=(.05, .1),
                          term_timeout=1.7, stop_timeout=3.5)

    def argv(self, behavior='serve', ports=None):
        return [sys.executable, str(FIXTURE), 'launch', str(self.state), behavior,
                *map(str, ports or self.ports)]

    async def until(self, condition, sec=5):
        deadline = time.monotonic() + sec
        while time.monotonic() < deadline:
            if condition():
                return
            await asyncio.sleep(.02)
        self.fail('fixture condition did not become true')

    def pid(self, role):
        path = self.state / f'{role}.pid'
        return int(path.read_text()) if path.is_file() and path.stat().st_size else None

    @staticmethod
    def running(pid):
        if pid is None:
            return False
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
        os.kill(old, signal.SIGKILL)
        await self.until(lambda: self.pid('server') not in (None, old) and supervisor.state == 'ready')

    async def test_owner_sigkill_stops_all_roles(self):
        owner = subprocess.Popen([sys.executable, str(FIXTURE), 'owner', str(self.state), 'ignore-term',
                                  *map(str, self.ports)], cwd=ROOT)
        self.addCleanup(lambda: (owner.kill(), owner.wait(3)) if owner.poll() is None else owner.wait())
        await self.until(lambda: (self.state / 'ready').exists())
        children = [self.pid(role) for role in ('speech', 'bridge', 'server')]
        self.assertTrue(all(map(self.running, children)))
        owner.kill()
        owner.wait(3)
        await self.until(lambda: not any(map(self.running, children)), 4)

    async def test_real_bridge_uses_the_reserved_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            host, port = listener.getsockname()
            env = {'IRODORI_TALK_MANAGED': '1', 'IRODORI_TALK_NATIVE_MANAGED': '1', 'IRODORI_TALK_BRIDGE_GATEWAY': '0',
                   'IRODORI_TALK_BRIDGE_BASE': str(self.state), 'IRODORI_TALK_BRIDGE_PORT': str(port),
                   'IRODORI_TALK_LISTEN_FD': str(listener.fileno())}
            process = subprocess.Popen([sys.executable, '-I', str(ROOT / 'app/bridge.py')], env=env,
                                       pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                def health():
                    conn = http.client.HTTPConnection(host, port, timeout=1)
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
