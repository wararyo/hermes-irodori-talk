import importlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


class PluginSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'plugin-data' / 'hermes-irodori-talk'
        self.plugin = importlib.import_module('hermes_plugin')
        self.settings = importlib.import_module('hermes_plugin.settings')

    def test_registration_and_check_only_register_callbacks(self):
        ctx = mock.Mock()
        ctx.get_config.side_effect = AssertionError('registration read settings')
        self.plugin.register(ctx)
        self.assertEqual(ctx.register_platform.call_args.kwargs['name'], 'hermes-irodori-talk')
        self.assertEqual(ctx.register_platform.call_args.kwargs['label'], 'Hermes Irodori Talk')
        ctx.register_platform.call_args.kwargs['check_fn']()
        self.assertEqual(ctx.register_hook.call_args.args[0], 'pre_tool_call')
        self.assertFalse(self.state.exists())
        # 検証プローブの state には profile_home が無い。登録だけは失敗させない。
        probe = mock.Mock()
        probe.state = SimpleNamespace(data_dir=self.state)
        self.plugin.register(probe)

    def test_profile_state_and_activation_default(self):
        options = self.settings.load_settings({}.get, self.state)
        self.assertEqual(options.state_dir, self.state)
        self.assertFalse(options.runtime_enabled)
        self.assertEqual(len({options.http_port, options.bridge_port, options.speech_port}), 3)
        self.assertTrue({options.http_port, options.bridge_port, options.speech_port}.isdisjoint({7860, 8765, 8790}))

    def test_only_known_settings_are_parsed_and_typed(self):
        overrides = {'runtime_enabled': True, 'http_port': 49200, 'speed': 1.5,
                     'advanced': {'turn': {'noise_prob': 0.3}}, 'repo_dir': '/wrong'}
        options = self.settings.load_settings(overrides.get, self.state)
        self.assertEqual(options.http_port, 49200)
        self.assertEqual(options.server_env['IRODORI_TALK_TTS_SPEED'], '1.5')
        self.assertEqual(options.server_env['IRODORI_TALK_TURN_NOISE_PROB'], '0.3')
        self.assertFalse(hasattr(options, 'repo_dir'))

    def test_rejects_address_runtime_path_and_type_overrides(self):
        for overrides in ({'runtime_enabled': 'true'}, {'speed': True}, {'http_port': 100, 'bridge_port': 100},
                          {'advanced': {'server': {'host': '0.0.0.0'}}},
                          {'advanced': {'tts': {'codec_decoder': 'external'}}},
                          {'state_dir': 'relative'}):
            with self.subTest(overrides=overrides), self.assertRaises(self.settings.ConfigError):
                self.settings.load_settings(overrides.get, self.state)

    def test_missing_artifacts_fail_before_runtime_state_is_created(self):
        runtime = importlib.import_module('hermes_plugin.runtime')
        options = self.settings.load_settings({'runtime_enabled': True}.get, self.state)
        with self.assertRaisesRegex(self.settings.ConfigError, 'setup'):
            runtime.RuntimeLayout(options).validate()
        self.assertFalse(self.state.exists())

    def test_nonempty_stubs_are_not_prepared_runtime(self):
        from hermes_plugin.runtime import GGUF, LIBRARIES, MMPROJ, SPEECH_FILE, RuntimeLayout
        self.state.mkdir(mode=0o700, parents=True)
        layout = RuntimeLayout(self.settings.load_settings({}.get, self.state))
        for path in (layout.python, layout.speech, layout.speech.parent / 'libspeech.so.4',
                     *(layout.lib / name for name in LIBRARIES), layout.options.model_dir / GGUF,
                     layout.options.model_dir / MMPROJ, layout.speech_models / SPEECH_FILE):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('stub')
            path.chmod(0o777)
        with self.assertRaises(self.settings.ConfigError):
            layout.validate()

    def test_launcher_environment_does_not_inherit_profile_secrets_or_overrides(self):
        runtime = importlib.import_module('hermes_plugin.runtime')
        options = self.settings.load_settings({'runtime_enabled': True, 'speed': 1.4}.get, self.state)
        with mock.patch.dict(os.environ, {'API_KEY': 'not-child-data', 'IRODORI_TALK_SERVER_HOST': '0.0.0.0',
                                          'IRODORI_TALK_CONFIG': '/wrong', 'HTTP_PROXY': 'ambient'}):
            env = runtime.launcher_env(options, Path(self.tmp.name) / 'profile')
        self.assertEqual(env['IRODORI_TALK_TTS_SPEED'], '1.4')
        self.assertEqual(env['HERMES_HOME'], str(Path(self.tmp.name) / 'profile'))
        self.assertTrue({'API_KEY', 'IRODORI_TALK_SERVER_HOST', 'IRODORI_TALK_CONFIG', 'HTTP_PROXY'}.isdisjoint(env))
