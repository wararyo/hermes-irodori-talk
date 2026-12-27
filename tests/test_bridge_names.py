"""Verify the default voice session name and its persisted ID."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_bridge import load_bridge


class BridgeNamesTest(unittest.TestCase):
    def test_default_session_and_sid_file_match_the_project_name(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            bridge = load_bridge(folder)
            self.assertEqual(bridge.SESSION, 'irodori-talk')
            bridge._write_sid('fixture-session')
            self.assertEqual((Path(folder) / 'irodori-talk.sid').read_text(), 'fixture-session\n')
            self.assertEqual(bridge._read_sid(), 'fixture-session')
            bridge._clear_sid()
            self.assertFalse((Path(folder) / 'irodori-talk.sid').exists())
