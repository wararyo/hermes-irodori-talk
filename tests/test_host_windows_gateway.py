"""Windows の名前付きパイプで、要求を送る相手とやり取りの上限を確かめる。"""
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


@unittest.skipUnless(sys.platform == 'win32', 'uses Windows named pipes')
class WindowsGatewayTest(unittest.TestCase):
    def setUp(self):
        from hermes_plugin.host import files, gateway
        self.files, self.gateway = files, gateway
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.seen = []

    def serve(self, reply, wait=None):
        from tests.fixtures.windows_pipe import PipeServer
        test = self

        class Handler:
            def handle(self):
                test.seen.append(self.rfile.readline())
                if wait is not None:
                    wait.wait(5)
                self.wfile.write(reply)

        server = PipeServer(self.home, Handler)
        self.addCleanup(server.close)

    def test_name_matches_hermes(self):
        home = self.home / 'Mixed Case'
        expected = hashlib.sha256(os.path.normcase(str(home.resolve())).encode()).hexdigest()[:16]
        self.assertEqual(self.gateway.pipe_name(home), '\\\\.\\pipe\\hermes-gateway-' + expected)
        self.assertEqual(self.gateway.pipe_name(home), self.gateway.pipe_name(Path(str(home).upper())))

    def test_missing_gateway(self):
        with self.assertRaises(FileNotFoundError):
            self.gateway.exchange(self.home, b'{}\n', 100)

    def test_large_reply_is_returned_whole_and_repeatedly(self):
        reply = b'x' * 200_000 + b'\n'
        self.serve(reply)
        for _ in range(3):
            self.assertEqual(self.gateway.exchange(self.home, b'{}\n', 512 * 1024), reply)
        self.assertEqual(self.seen, [b'{}\n'] * 3)

    def test_reply_is_bounded_and_may_be_cut_off(self):
        self.serve(b'x' * 5000)
        self.assertEqual(len(self.gateway.exchange(self.home, b'{}\n', 1000)), 1001)

    def test_nothing_is_sent_to_another_user_or_a_more_privileged_server(self):
        self.serve(b'{}\n')
        user, _ = self.files.process_user()
        for peer in (('S-1-5-21-1-2-3-1001', False), (user, True)):
            def identity(process=None, peer=peer):
                return peer if process else (user, False)
            with self.subTest(peer=peer), mock.patch.object(self.files, 'process_user', identity), \
                    self.assertRaises(PermissionError):
                self.gateway.exchange(self.home, b'secret\n', 100)
        self.assertEqual(self.seen, [])

    def test_silent_server_times_out(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.serve(b'{}\n', release)
        before = time.monotonic()
        with mock.patch.object(self.gateway, 'TIMEOUT', .3), self.assertRaises(TimeoutError):
            self.gateway.exchange(self.home, b'{}\n', 100)
        self.assertLess(time.monotonic() - before, 2)

    def test_deadline_file_is_replaced_after_a_reader_closes_it(self):
        target, new = self.home / 'deadline', self.home / 'new'
        target.write_text('old')
        new.write_text('new')
        reader = target.open()
        timer = threading.Timer(.1, reader.close)
        timer.start()
        self.addCleanup(timer.join)
        self.files.while_shared(lambda: new.replace(target))
        self.assertEqual(target.read_text(), 'new')
