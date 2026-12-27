"""Exercise the settings → launcher → server and bridge contracts without runtime assets."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from server.app import App
from server.config import load
from tests.test_session import FakeAsr, FakeBrain, FakeHermes, FakeTts


@unittest.skipUnless(sys.platform == 'linux', 'uses Linux loopback socket ownership')
class NativeNamesTest(unittest.IsolatedAsyncioTestCase):
    async def test_settings_and_health_reach_the_actual_server(self):
        from hermes_plugin.native import _healthy, make_roles
        from hermes_plugin.runtime import RuntimeLayout, launcher_env
        from hermes_plugin.settings import load_settings
        from hermes_plugin.supervisor import OWNER_FD

        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = load_settings({'speed': 1.4, 'bridge_budget': 0, 'emotion': False}.get, state)
        env = launcher_env(settings, state / 'profile')
        self.assertEqual(OWNER_FD, 'IRODORI_TALK_MANAGED_OWNER_FD')
        self.assertEqual(env['IRODORI_TALK_LAUNCH_STATE_DIR'], str(state))
        self.assertEqual(env['IRODORI_TALK_LAUNCH_BRIDGE_PORT'], str(settings.bridge_port))
        # The launcher's private control variables and bridge config must not reach the session server.
        env.update({OWNER_FD: '9', 'IRODORI_TALK_CONFIG': '/wrong',
                    'IRODORI_TALK_LISTEN_FD': '10', 'IRODORI_TALK_NATIVE_MANAGED': '0',
                    'IRODORI_TALK_MANAGED_HEALTH_KEY': 'ignored',
                    'IRODORI_TALK_HERMES_BIN': '/wrong', 'IRODORI_TALK_HERMES_HOME': '/wrong'})
        with patch.object(RuntimeLayout, 'validate'):
            _, (speech, bridge, server) = make_roles(env)
        self.assertEqual(bridge.env['IRODORI_TALK_BRIDGE_PORT'], str(settings.bridge_port))
        self.assertEqual(bridge.env['IRODORI_TALK_BRIDGE_BUDGET'], '0')
        self.assertEqual(bridge.env['IRODORI_TALK_NATIVE_MANAGED'], '1')
        self.assertEqual(bridge.env['IRODORI_TALK_MANAGED'], '1')
        self.assertEqual(bridge.env['HERMES_HOME'], str(state / 'profile'))
        self.assertNotIn('HERMES_HOME', speech.env)
        self.assertFalse(any(key.startswith(('IRODORI_TALK_BRIDGE_', 'IRODORI_TALK_LAUNCH_'))
                             for key in server.env))
        self.assertTrue({OWNER_FD, 'IRODORI_TALK_CONFIG', 'IRODORI_TALK_LISTEN_FD', 'IRODORI_TALK_NATIVE_MANAGED',
                         'IRODORI_TALK_HERMES_BIN', 'IRODORI_TALK_HERMES_HOME'}.isdisjoint(server.env))
        cfg = load(env=server.env)
        self.assertEqual(cfg.server.port, settings.http_port)
        self.assertEqual(cfg.tts.speed, 1.4)
        self.assertFalse(cfg.tts.emotion)
        self.assertEqual(cfg.hermes.url, f'http://127.0.0.1:{settings.bridge_port}')
        self.assertEqual(cfg.server.log, str(state / 'session.jsonl'))
        cfg.server.log = ''  # The health-only fixture does not write events.
        with patch.dict(os.environ, server.env, clear=True):
            app = App(cfg, FakeBrain(), FakeTts(), FakeAsr(), FakeHermes()).build()
        async with TestServer(app) as listener:
            # The fixture serves HTTP in this process; the native probe still checks the actual socket inode.
            child = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
            role = replace(server, port=listener.port)
            self.assertTrue(await asyncio.to_thread(_healthy, role, child))
