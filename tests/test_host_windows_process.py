"""Windows の所有者チャネル、非公開ファイル、ポートの排他、ジョブによる子孫の回収。"""
import asyncio
import errno
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_native_launcher import FIXTURE, ROOT, Watched, ephemeral_ports


@unittest.skipUnless(sys.platform == 'win32', 'uses Windows sockets, ACLs and job objects')
class WindowsRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from hermes_plugin.host import channel, files, process
        self.channel, self.files, self.process = channel, files, process
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def pair(self):
        ends = self.channel.pair()
        for end in ends:
            self.addCleanup(end.close)
        return ends

    async def test_owner_ignores_stale_replies_and_launcher_answers_only_the_latest(self):
        gateway, child = self.pair()
        owner = self.channel.Owner(child)
        gateway.send(b'a' * 16 + b'b' * 16 + b'c' * 7)
        self.assertEqual(owner.receive(1000), b'b' * 16)
        self.assertIsNone(owner.receive(0))
        gateway.send(b'c' * 9)
        self.assertEqual(owner.receive(1000), b'c' * 16)
        owner.answer(b'c' * 16, 2)  # 誰も待っていない応答
        waiting = asyncio.create_task(self.channel.exchange(gateway, b'd' * 16))
        self.assertEqual(await asyncio.to_thread(owner.receive, 1000), b'd' * 16)
        owner.answer(b'd' * 16, 1)
        self.assertEqual(await asyncio.wait_for(waiting, 2), 1)

    async def test_close_is_seen_behind_an_unread_challenge(self):
        gateway, child = self.pair()
        owner = self.channel.Owner(child)
        self.assertTrue(owner.poll())
        gateway.send(b'a' * 16)
        gateway.close()
        self.assertFalse(owner.poll(1000))

    def test_reserved_port_cannot_be_taken_over(self):
        port = ephemeral_ports()[0]
        with self.process.bind('127.0.0.1', port) as reserved:
            reserved.listen()
            self.assertTrue(self.process.is_listening(0, '127.0.0.1', port))  # このプロセスが持つソケット
            for option in (None, socket.SO_REUSEADDR):
                with socket.socket() as other:
                    if option:
                        other.setsockopt(socket.SOL_SOCKET, option, 1)
                    with self.assertRaises(OSError):
                        other.bind(('127.0.0.1', port))
            with self.assertRaises(OSError) as caught:
                self.process.bind('127.0.0.1', port)
            self.assertEqual(caught.exception.errno, errno.EADDRINUSE)
        self.assertFalse(self.process.is_listening(os.getpid(), '127.0.0.1', port))

    def test_running_listener_is_a_conflict_whatever_address_it_uses(self):
        port = ephemeral_ports()[0]
        for family, address in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')):
            with self.subTest(address=address), socket.socket(family) as other:
                if family == socket.AF_INET6:
                    other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                other.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                other.bind((address, port))
                other.listen()
                with self.assertRaises(OSError) as caught:
                    self.process.bind('127.0.0.1', port)
                self.assertEqual(caught.exception.errno, errno.EADDRINUSE)

    def test_listener_left_by_a_dead_launcher_is_temporary(self):
        """前回のランチャーが作った待受を、子だけがまだ持っている。"""
        port = ephemeral_ports()[0]
        script = """if True:
            import subprocess, sys
            from hermes_plugin.host import process
            listener = process.bind('127.0.0.1', int(sys.argv[1]))
            listener.listen()
            listener.set_inheritable(True)
            info = subprocess.STARTUPINFO(lpAttributeList={'handle_list': [listener.fileno()]})
            child = subprocess.Popen([sys._base_executable, '-c', 'import time; time.sleep(60)'], startupinfo=info,
                                     creationflags=subprocess.DETACHED_PROCESS)
            print(child.pid)
        """
        # python.exe の中継は、終了時に孫も終わらせるので使わない。
        done = subprocess.run([sys._base_executable, '-c', script, str(port)], cwd=ROOT, capture_output=True,
                              text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        left = Watched(int(done.stdout))
        try:
            self.assertTrue(self.process._listener_pids('127.0.0.1', port))
            with self.assertRaises(BlockingIOError):
                self.process.bind('127.0.0.1', port)
        finally:
            left.close()
        deadline = time.monotonic() + 5
        while True:  # 強制終了は少し遅れて完了する
            try:
                self.process.bind('127.0.0.1', port).close()
                break
            except BlockingIOError:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)

    async def test_supervisor_recovers_once_the_port_is_released(self):
        from hermes_plugin.host import layout
        from hermes_plugin.supervisor import Supervisor
        ports = ephemeral_ports()
        for index in (0, 2):  # speech の事前確認と、server の予約
            with self.subTest(port=index):
                holder = self.process.bind('127.0.0.1', ports[index])  # 確保だけして待ち受けない
                self.addCleanup(holder.close)
                supervisor = Supervisor([sys.executable, str(FIXTURE), 'launch', str(self.root), 'serve', *map(str, ports)],
                                        cwd=ROOT, env=layout.system_env(), startup_grace=20, health_interval=.05,
                                        retry_delays=(.1,))
                self.addAsyncCleanup(supervisor.stop)
                supervisor.start()
                for wanted in ('retrying', 'ready'):
                    deadline = time.monotonic() + 30
                    while supervisor.state != wanted:
                        self.assertLess(time.monotonic(), deadline, supervisor.state)
                        self.assertNotEqual(supervisor.state, 'failed')
                        await asyncio.sleep(.01)
                    holder.close()
                await supervisor.stop()

    def test_port_is_reusable_after_its_connections_are_dropped(self):
        port = ephemeral_ports()[0]
        for _ in range(3):
            with self.process.bind('127.0.0.1', port) as listener:
                listener.listen()
                client = socket.create_connection(('127.0.0.1', port))
                self.addCleanup(client.close)
                listener.accept()[0].close()  # 待受側から閉じ、クライアントは開いたまま

    def test_private_file_is_restricted_even_inside_a_readable_directory(self):
        subprocess.run(['icacls', self.root, '/grant', '*S-1-5-32-545:(OI)(CI)(RX)'], check=True, capture_output=True)
        path = self.root / 'token'
        with os.fdopen(self.files.open_private(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY), 'wb') as file:
            file.write(b'a\n')
        with self.assertRaises(FileExistsError):
            self.files.open_private(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(self.files.open_private(path, os.O_RDONLY), 'rb') as file:
            self.assertEqual(file.read(), b'a\n')
        inherited = self.root / 'inherited'
        inherited.write_text('x')
        link = self.root / 'hard'
        os.link(path, link)
        for unsafe in (inherited, link):
            with self.subTest(unsafe=unsafe.name), self.assertRaises(PermissionError):
                self.files.open_private(unsafe, os.O_RDONLY)
        with self.assertRaises(FileNotFoundError):
            self.files.open_private(self.root / 'missing', os.O_RDONLY)

    def test_private_log_appends_from_children_and_can_be_rotated_while_open(self):
        path = self.root / 'role.log'
        for text in ('one', 'two'):
            with os.fdopen(self.files.open_private(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY), 'ab') as log:
                subprocess.run([sys.executable, '-c', f'print("{text}")'], stdout=log, check=True)
        self.assertEqual(path.read_text().split(), ['one', 'two'])
        with os.fdopen(self.files.open_private(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY), 'ab'):
            path.replace(self.root / 'role.log.1')

    def test_native_program_stays_in_the_launcher_scope(self):
        # Store 版の Python 同士の親子と違い、普通の .exe はジョブを引き継がないことがある。
        script = """if True:
            import os, subprocess, time
            from hermes_plugin.host import layout, process
            scope = process.ProcessScope()
            cmd, ping = (os.path.join(os.environ['SYSTEMROOT'], 'System32', name) for name in ('cmd.exe', 'PING.EXE'))
            child = scope.spawn((cmd, '/c', ping + ' -n 60 127.0.0.1 >nul'), env=layout.system_env(), cwd='.', log=subprocess.DEVNULL)
            time.sleep(.5)
            assert child.poll() is None and len(scope._others()) >= 2, scope._others()  # cmd とその子の ping
            assert scope.stop([child]) and child.poll() is not None and not scope._others()
        """
        from hermes_plugin.host import layout
        done = subprocess.run([sys.executable, '-c', script], env=layout.system_env(), cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_killed_launcher_takes_every_descendant_with_it(self):
        gateway, child = self.pair()
        options = self.channel.child_options(child)
        from hermes_plugin.host import layout
        env = {**layout.system_env(), **self.channel.child_env(child)}
        launcher = subprocess.Popen([sys.executable, FIXTURE, 'launch', self.root, 'orphan', *map(str, ephemeral_ports())], cwd=ROOT, env=env, stderr=subprocess.DEVNULL, **options)
        self.addCleanup(launcher.wait)
        self.addCleanup(launcher.kill)
        names = ('speech', 'bridge', 'server', 'grandchild')
        deadline = time.monotonic() + 20
        while not all((self.root / f'{name}.pid').is_file() and (self.root / f'{name}.pid').stat().st_size for name in names):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.02)
        watched = [Watched(int((self.root / f'{name}.pid').read_text())) for name in names]
        for item in watched:
            self.addCleanup(item.close)
            self.assertFalse(item.poll(0))
        launcher.kill()  # 所有者チャネルは開いたまま
        for name, item in zip(names, watched):
            self.assertTrue(item.poll(3000), name)
